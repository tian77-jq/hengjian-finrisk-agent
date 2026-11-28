#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""衡鉴 · A2A（Agent-to-Agent）HTTP 入口。

用 Python 标准库 http.server 实现，不引入新依赖。默认 127.0.0.1:8220。

铁律：本入口**不含任何投研逻辑**。所有 skill 都路由到 `finrisk.mcp_server.call_tool()`，
再由它进入与 Web 入口相同的 `finrisk.api` / `Workbench`。三入口（web / stdio / A2A）同一业务核心。

端点：
  GET  /.well-known/agent.json   Agent Card（名称/版本/能力/skills）
  POST /            （亦接受 /message/send、/a2a）message/send，JSON-RPC 2.0 风格
  GET  /trace/{task_id}          该任务的可追溯快照（facts / claims / documents 计数与版本）
  GET  /health                   存活与能力自证

支持的子集（如实声明）：Agent Card + 同步 message/send。不支持流式、push、tasks/get、tasks/cancel。

错误统一为 {"jsonrpc":"2.0","id":<id>,"error":{"code":<int>,"message":<str>,"data":{...}}}：
  -32700 Parse error        请求体不是 JSON                      HTTP 400
  -32600 Invalid Request    请求体不是合法 JSON-RPC 请求对象      HTTP 400
  -32601 Method not found   method 不是 message/send              HTTP 404
  -32602 Invalid params     skill 未知 / 参数不合法               HTTP 400
  -32603 Internal error     业务核心抛异常                        HTTP 500
  -32000 SESSION_BUSY       同一任务正被占用（立即拒绝，不排队）     HTTP 409
  -32001 TOOL_TIMEOUT       超过 HENGJIAN_MCP_TOOL_TIMEOUT 秒未返回  HTTP 504

运行：py -3.12 -m finrisk.a2a_server --db <product.db> [--port 8220]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from . import mcp_server as M
from . import CODE_VERSION

HOST = os.environ.get("HENGJIAN_A2A_HOST") or "127.0.0.1"
PORT = int(os.environ.get("HENGJIAN_A2A_PORT") or 8220)
MAX_BODY_BYTES = int(os.environ.get("HENGJIAN_A2A_MAX_BODY") or (2 * 1024 * 1024))
TOOL_TIMEOUT_S = M.TOOL_TIMEOUT_S

AGENT_NAME = "衡鉴·年报事实核验"
AGENT_VERSION = "b2.1.0"
A2A_SUBSET_VERSION = "0.3.0-subset"

# skill -> MCP 工具。参数在 message 的 data part 里（JSON），文本 part 仅作说明。
SKILLS = [
    {
        "id": "hengjian.verify_filing", "tool": "hengjian.verify_filing",
        "name": "导入并核验年报",
        "description": "按编号导入一份已登记的年报样例，抽取事实并落库，返回 task_id / sha256 / 事实计数。单次有界动作。",
        "tags": ["filing", "import", "facts"],
        "examples": ['{"sample_index": 0}'],
        "input": {"required": ["data"], "optional": [],
                  "data": "JSON：{\"sample_index\": <int>}"},
        "output": {"data": "task_id / task_reused / version / document{doc_id,sha256,reused} / persisted{created,reused,kept}"},
    },
    {
        "id": "hengjian.trace_fact", "tool": "hengjian.trace_fact",
        "name": "追溯事实证据链",
        "description": "读一条当前事实（字段/期间/值/确认状态/证据/对比），只读。底层 get_fact。",
        "tags": ["fact", "read", "evidence"],
        "examples": ['{"fact_id": "FAC-...", "task_id": "TSK-..."}'],
        "input": {"required": ["data"], "optional": [],
                  "data": "JSON：{\"fact_id\": <str>, \"task_id\"?: <str>}"},
        "output": {"data": "fact_view 字段子集"},
    },
    {
        "id": "hengjian.preview_report", "tool": "hengjian.preview_report",
        "name": "预览报告纳入范围",
        "description": "预览某类报告会纳入/排除什么（claim_id / metric_code / 排除原因），不落文件、不写快照，只读。底层 export_preview。",
        "tags": ["report", "preview", "read"],
        "examples": ['{"kind": "formal", "task_id": "TSK-..."}'],
        "input": {"required": ["data"], "optional": [],
                  "data": "JSON：{\"kind\": <str>, \"task_id\"?: <str>}"},
        "output": {"data": "kind / task_version / digest / included[] / excluded[] / review_sources / qualification"},
    },
]
_SKILL_BY_ID = {s["id"]: s for s in SKILLS}

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
SERVER_SESSION_BUSY = -32000
SERVER_TOOL_TIMEOUT = -32001

_HTTP_STATUS = {
    PARSE_ERROR: 400, INVALID_REQUEST: 400, METHOD_NOT_FOUND: 404, INVALID_PARAMS: 400,
    INTERNAL_ERROR: 500, SERVER_SESSION_BUSY: 409, SERVER_TOOL_TIMEOUT: 504,
}


def _error(rid, code, message, data=None):
    e = {"code": code, "message": message}
    if data is not None:
        e["data"] = data
    return {"jsonrpc": "2.0", "id": rid, "error": e}


def trace_digest(payload: dict) -> str:
    """跨入口核对摘要：只剔除 entry 与 exported_at 后做规范化 JSON 的 SHA-256。"""
    body = {k: v for k, v in payload.items() if k not in ("entry", "exported_at")}
    canon = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()


def task_trace(task_id: str, entry: str) -> dict:
    """任务级可追溯快照。与 Web /api/task-view 同源数据，不含入口字段。"""
    from . import api
    ws = M.CTX.workspace()
    try:
        task = ws.store.tasks.get(task_id)
        facts = ws.store.facts.list_facts(task.task_id)
        claims = ws.store.claims.list(task.task_id)
        docs = ws.store.documents.list(task.task_id)
        body = {
            "schema": "hengjian.task_trace/1.0",
            "task_id": task.task_id,
            "task_version": task.version,
            "period": [task.period_start.isoformat(), task.period_end.isoformat()],
            "fact_count": len(facts), "claim_count": len(claims), "document_count": len(docs),
            "documents": [{"doc_id": d.doc_id, "sha256": d.file_sha256} for d in docs],
        }
    except KeyError:
        return {"error": "task not found: %s" % task_id}
    finally:
        ws.close()
    body["entry"] = entry
    body["exported_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    body["sha256"] = trace_digest(body)
    body["sha256_excludes"] = ["entry", "exported_at", "sha256"]
    return body


def agent_card(public_url: str) -> dict:
    return {
        "name": AGENT_NAME,
        "description": ("年报事实核验助手（同一 finrisk 业务核心同时服务 Web / MCP / A2A 三入口）。"
                        "可导入年报、读取事实与论断证据链；多轮对话与报告生成请走 Web 入口。"),
        "url": public_url,
        "version": AGENT_VERSION,
        "protocolVersion": A2A_SUBSET_VERSION,
        "provider": {"organization": "hengjian", "url": public_url},
        "codeVersion": CODE_VERSION,
        "capabilities": {
            "streaming": False, "pushNotifications": False, "stateTransitionHistory": False,
            "supportedSubset": ["agent-card", "message/send (sync)"],
        },
        "defaultInputModes": [{"mime_type": "text/plain"}, {"mime_type": "application/json"}],
        "defaultOutputModes": [{"mime_type": "application/json"}],
        "skills": [
            {"id": s["id"], "name": s["name"], "description": s["description"],
             "tags": s["tags"], "examples": s["examples"],
             "inputModes": ["text/plain", "application/json"], "outputModes": ["application/json"],
             "input": s["input"], "output": s["output"]}
            for s in SKILLS
        ],
        "execution_trace": {
            "schema": "hengjian.task_trace/1.0",
            "reference_fields": ["task_id", "task_version", "fact_count", "sha256"],
            "note": "响应里的 execution_trace 是引用；完整快照用 href 取回。",
        },
    }


def _text_of_message(msg) -> str:
    parts = msg.get("parts") if isinstance(msg, dict) else None
    if not isinstance(parts, list):
        return ""
    out = []
    for p in parts:
        if isinstance(p, str):
            out.append(p)
        elif isinstance(p, dict) and p.get("kind") in (None, "text") and isinstance(p.get("text"), str):
            out.append(p["text"])
    return "\n".join(t for t in out if t).strip()


def _data_of_message(msg) -> dict | None:
    """从 message.parts 里取第一个 kind=data 的 dict 作为工具参数。"""
    parts = msg.get("parts") if isinstance(msg, dict) else None
    if not isinstance(parts, list):
        return None
    for p in parts:
        if isinstance(p, dict) and p.get("kind") == "data" and isinstance(p.get("data"), dict):
            return p["data"]
    return None


def _pick_skill(params, msg) -> str:
    for holder in (params, msg):
        if not isinstance(holder, dict):
            continue
        cand = holder.get("skill")
        if isinstance(cand, dict):
            cand = cand.get("id") or cand.get("name")
        if isinstance(cand, str) and cand:
            return cand
        meta = holder.get("metadata")
        if isinstance(meta, dict):
            cand = meta.get("skillId") or meta.get("skill") or meta.get("skill_id")
            if isinstance(cand, str) and cand:
                return cand
    return "hengjian.verify_filing"


def _pick_context(params, msg) -> str:
    for holder in (msg, params):
        if not isinstance(holder, dict):
            continue
        for k in ("contextId", "sessionId", "task_id"):
            v = holder.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
    return "a2a-" + uuid.uuid4().hex[:12]


def handle_message_send(params):
    """message/send 的业务路由。返回 (http_status, body)。"""
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return 400, _error(None, INVALID_REQUEST, "invalid request: params must be an object")
    msg = params.get("message")
    if msg is None and isinstance(params.get("params"), dict):
        msg = params["params"].get("message")
    rid = params.get("_rpc_id")
    if not isinstance(msg, dict):
        return 400, _error(rid, INVALID_REQUEST,
                           "invalid request: params.message is required (A2A Message: role/parts)")
    if not isinstance(msg.get("parts"), list) or not msg["parts"]:
        return 400, _error(rid, INVALID_REQUEST, "invalid request: message.parts must be a non-empty array")

    skill_id = _pick_skill(params, msg)
    skill = _SKILL_BY_ID.get(skill_id)
    if skill is None:
        return 400, _error(rid, INVALID_PARAMS, "unknown skill: %s" % skill_id,
                           {"skill": skill_id, "available_skills": sorted(_SKILL_BY_ID)})
    data = _data_of_message(msg)
    if data is None:
        # 允许把 JSON 放在 text part 里（方便 curl）
        text = _text_of_message(msg)
        if text:
            try:
                data = json.loads(text)
            except Exception:
                data = None
        if not isinstance(data, dict):
            return 400, _error(rid, INVALID_PARAMS,
                               "invalid params: skill %s requires a data part (JSON object) with tool arguments" % skill_id,
                               {"skill": skill_id, "expected": skill["input"]["data"]})
    # contextId → task_id（读工具必须显式给；verify_filing 由业务侧决定 task）
    ctx = _pick_context(params, msg)
    args = dict(data)
    if skill["id"] != "hengjian.verify_filing" and "task_id" not in args and not ctx.startswith("a2a-"):
        args["task_id"] = ctx

    r = M.call_tool(skill["tool"], args)
    if not r["ok"]:
        code = (r["error"] or {}).get("code", INTERNAL_ERROR)
        return _HTTP_STATUS.get(code, 500), _error(
            rid, code, (r["error"] or {}).get("message", ""),
            {k: v for k, v in (r["error"] or {}).items() if k not in ("code", "message")})

    result = r["data"] if isinstance(r["data"], dict) else {"value": r["data"]}
    task_id = result.get("task_id") or args.get("task_id") or ctx
    ref = {"schema": "hengjian.task_trace/1.0", "entry": "a2a", "task_id": task_id,
           "href": "/trace/%s" % task_id,
           "mcp_equivalent": "tools/call %s" % skill["tool"],
           "web_equivalent": "/api/task-view?task_id=%s" % task_id,
           "elapsed_ms": r.get("elapsed_ms")}
    tr = task_trace(task_id, entry="a2a") if not task_id.startswith("a2a-") else {"error": "no task yet"}
    if not tr.get("error"):
        ref.update({"task_version": tr["task_version"], "fact_count": tr["fact_count"],
                    "sha256": tr["sha256"], "sha256_excludes": tr["sha256_excludes"]})
    else:
        ref["error"] = tr["error"]
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    return 200, {
        "jsonrpc": "2.0", "id": rid,
        "result": {
            "kind": "task",
            "task": {
                "id": "a2a-task-" + uuid.uuid4().hex[:12],
                "contextId": task_id,
                "status": {"state": "completed", "timestamp": now},
                "artifacts": [{
                    "artifactId": "artifact-" + uuid.uuid4().hex[:12],
                    "name": skill_id,
                    "parts": [{"kind": "data", "data": result}],
                    "metadata": {"execution_trace": ref, "elapsed_ms": r.get("elapsed_ms")},
                }],
                "metadata": {"skill": skill_id, "tool": skill["tool"], "agent": AGENT_NAME,
                             "agent_version": AGENT_VERSION},
            },
            "execution_trace": ref,
        },
    }


DOCS = {
    "protocol": "A2A subset: agent-card + message/send(sync)",
    "endpoints": {
        "GET /.well-known/agent.json": "Agent Card",
        "POST /": "message/send (JSON-RPC 2.0 body: method=message/send, params.message={role,parts:[{kind:data,data:{...}}]}, params.skill?={id})",
        "GET /trace/{task_id}": "task trace (same data as Web /api/task-view)",
        "GET /health": "liveness",
    },
    "skills": [s["id"] for s in SKILLS],
    "errors": {"-32700": "parse error", "-32600": "invalid request", "-32601": "method not found",
               "-32602": "invalid params / unknown skill", "-32603": "internal error",
               "-32000": "SESSION_BUSY (409)", "-32001": "TOOL_TIMEOUT (504)"},
}


class Handler(BaseHTTPRequestHandler):
    server_version = "hengjian-a2a/" + AGENT_VERSION
    protocol_version = "HTTP/1.1"
    # 不设的话，客户端连上不发数据 / 声明长度却只发一半，read() 会永久阻塞，
    # ThreadingHTTPServer 每条这样的连接永久占一个线程。
    timeout = 30

    def _send(self, status, body, close=False):
        payload = json.dumps(body, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _public_url(self):
        host = self.headers.get("Host") or ("%s:%d" % (HOST, PORT))
        return "http://%s" % host

    def log_message(self, fmt, *args):
        try:
            sys.stderr.write("[a2a] %s - %s\n" % (self.address_string(), fmt % args))
            sys.stderr.flush()
        except Exception:
            pass

    def do_GET(self):
        path = urlsplit(self.path).path.rstrip("/") or "/"
        if path == "/.well-known/agent.json":
            return self._send(200, agent_card(self._public_url()))
        if path == "/health":
            return self._send(200, {"ok": True, "agent": AGENT_NAME, "version": AGENT_VERSION,
                                    "protocolVersion": A2A_SUBSET_VERSION, "pid": os.getpid(),
                                    "tool_timeout_s": TOOL_TIMEOUT_S})
        if path == "/docs":
            return self._send(200, DOCS)
        if path.startswith("/trace/"):
            tid = path[len("/trace/"):].strip()
            if not tid:
                return self._send(400, _error(None, INVALID_REQUEST, "task_id is required"))
            tr = task_trace(tid, entry="a2a")
            if tr.get("error"):
                return self._send(404, _error(None, METHOD_NOT_FOUND, tr["error"], {"task_id": tid}))
            return self._send(200, tr)
        if path == "/":
            return self._send(200, DOCS)
        return self._send(404, _error(None, METHOD_NOT_FOUND, "not found: %s" % path,
                                      {"endpoints": sorted(DOCS["endpoints"])}))

    def _drain(self, length, cap):
        got, limit = 0, min(length, cap)
        try:
            while got < limit:
                chunk = self.rfile.read(min(65536, limit - got))
                if not chunk:
                    break
                got += len(chunk)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        return got, max(0, length - got)

    def _early(self, status, body, length):
        _, left = self._drain(length, MAX_BODY_BYTES * 4) if length > 0 else (0, 0)
        return self._send(status, body, close=bool(left))

    def do_POST(self):
        path = urlsplit(self.path).path.rstrip("/") or "/"
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0:
            return self._send(411, _error(None, INVALID_REQUEST, "Content-Length required"))
        if path not in ("/", "/message/send", "/a2a"):
            return self._early(404, _error(None, METHOD_NOT_FOUND, "not found: %s" % path), length)
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype and ctype != "application/json":
            return self._early(415, _error(None, INVALID_REQUEST,
                                           "unsupported content type: %s (use application/json)" % ctype), length)
        if length > MAX_BODY_BYTES:
            _, left = self._drain(length, MAX_BODY_BYTES * 4)
            return self._send(413, _error(None, INVALID_REQUEST,
                                          "request too large: %d > %d bytes" % (length, MAX_BODY_BYTES),
                                          {"max_body_bytes": MAX_BODY_BYTES}), close=bool(left))
        try:
            raw = self.rfile.read(length) if length else b""
        except (TimeoutError, OSError):
            self.close_connection = True
            return self._send(408, _error(None, INVALID_REQUEST, "request body timeout"), close=True)
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception as e:
            return self._send(400, _error(None, PARSE_ERROR, "Parse error: %s" % str(e)[:160]))
        if not isinstance(body, dict):
            return self._send(400, _error(None, INVALID_REQUEST, "request must be a JSON object"))
        rid = body.get("id")
        if body.get("jsonrpc") != "2.0":
            return self._send(400, _error(None, INVALID_REQUEST, "invalid request: jsonrpc must be \"2.0\""))
        method = body.get("method")
        if method != "message/send":
            return self._send(404, _error(rid, METHOD_NOT_FOUND, "method not found: %s" % method,
                                          {"supported": ["message/send"]}))
        params = body.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return self._send(400, _error(rid, INVALID_REQUEST, "params must be an object"))
        params = dict(params)
        params["_rpc_id"] = rid
        status, out = handle_message_send(params)
        return self._send(status, out)


def build_server(db: Path, host=HOST, port=PORT, mode: str | None = None,
                 samples: tuple = (), period: str = "2026-01-01:2026-09-30"):
    M.configure(db, mode, samples, period)
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.daemon_threads = True
    return srv


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description="衡鉴 A2A HTTP 入口")
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--mode", default="normal")
    parser.add_argument("--host", default=HOST)
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--sample", action="append", default=[], metavar="PDF")
    parser.add_argument("--period", default="2026-01-01:2026-09-30")
    ns = parser.parse_args(argv)
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        srv = build_server(ns.db, ns.host, ns.port, ns.mode, tuple(ns.sample), ns.period)
    except OSError as e:
        sys.stderr.write("[a2a] 无法监听 %s:%d（%s）\n" % (ns.host, ns.port, e))
        return 2
    sys.stderr.write("[a2a] %s v%s 监听 http://%s:%d  pid=%d  工具超时=%.0fs\n"
                     % (AGENT_NAME, AGENT_VERSION, ns.host, ns.port, os.getpid(), TOOL_TIMEOUT_S))
    sys.stderr.flush()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
