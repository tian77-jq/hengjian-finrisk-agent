"""衡鉴 · MCP stdio 入口（JSON-RPC 2.0 over stdio，对齐 MCP 握手）。

铁律：本入口**不含任何投研逻辑**。所有工具都直接调 `finrisk.api` / `Workbench.import_sample`，
与 Web 入口共用同一业务核心；A2A 入口（`finrisk.a2a_server`）再复用这里的 `call_tool()`，
三入口（web / stdio / A2A）不可能出现两套逻辑。

与既有 `finrisk.mcp_stdio` 的关系：那个是**任务绑定的只读快照**（--db --task，三工具，拒绝一切写），
由 `tests/integration/test_eval_and_mcp.py` 锁定契约，本文件**不替换它**。本文件是任务书 B2 §2
要求的门户入口：工具名按 `<project>.<verb>_<object>` 命名、补上写工具、不绑定单任务。

工具（对外名以 `_TOOL_NAMING_CANON.md` §2.1 为唯一契约；`adapter_name` 是底层实现名，底层函数一行不动）：
  hengjian.verify_filing         导入一份**已登记**的年报样例并抽取事实（单次有界动作，秒级；写）
                                 adapter_name: import_sample
  hengjian.trace_fact            读一条当前事实及其证据链（只读）            adapter_name: get_fact
  hengjian.preview_report        预览某类报告会纳入/排除什么（不落文件；只读） adapter_name: export_preview + list_report_snapshots
  hengjian.get_calculation       读一条计算记录及其输入（只读；契约外，保留）
  hengjian.list_report_snapshots 列出报告快照元数据与当前可用性（只读；契约外，保留）
  hengjian.list_tasks            列出库里全部任务 id（只读；契约外，保留）

已废弃（裁定 §2.1）：`hengjian.get_fact`（作为对外名）、`hengjian.trace_claim`。

"长任务 / 多轮对话 / 报告生成"**不在** MCP 里：那些有会话状态、可能跑几十秒到几分钟，一律走 A2A。

运行：
    py -3.12 -m finrisk.mcp_server --db <product.db> [--mode normal] [--sample <pdf> --period start:end]
样例登记规则与 `python -m finrisk.web --sample` 完全相同：只认启动时登记的编号，不接受任意路径。
错误码沿用：-32700 / -32600 / -32601 / -32602 / -32603 / -32000 SESSION_BUSY / -32001 TOOL_TIMEOUT。
stdout 只写协议行，日志一律 stderr。任何单条请求的问题都不会终止进程。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

PROTOCOL_VERSION = "2025-06-18"
SERVER_NAME = "hengjian-mcp"
SERVER_VERSION = "b2.1.0"

# JSON-RPC 2.0 标准码 + 服务端区间
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
SERVER_SESSION_BUSY = -32000
SERVER_TOOL_TIMEOUT = -32001

MAX_LINE_BYTES = int(os.environ.get("HENGJIAN_MCP_MAX_LINE") or (1024 * 1024))
TOOL_TIMEOUT_S = float(os.environ.get("HENGJIAN_MCP_TOOL_TIMEOUT") or 120)

RO = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True}
RW = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True}

_STR = {"type": "string", "minLength": 1}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "hengjian.verify_filing",
        "adapter_name": "import_sample",
        "description": ("导入一份**已登记**的年报样例（按编号，不接受任意路径或上传内容），抽取事实并落库；"
                        "返回 task_id / 文档 sha256 / 事实计数。单次有界动作，秒级返回。"),
        "inputSchema": {"type": "object", "required": ["sample_index"],
                        "properties": {"sample_index": {"type": "integer", "minimum": 0,
                                                        "description": "启动时登记的样例编号"}}},
        "annotations": RW,
    },
    {
        "name": "hengjian.trace_fact",
        "adapter_name": "get_fact",
        "description": "读一条当前事实（字段/实体/期间/值/确认状态/证据/对比），只读。底层 api.fact_view。",
        "inputSchema": {"type": "object", "required": ["fact_id"],
                        "properties": {"fact_id": _STR, "task_id": _STR}},
        "annotations": RO,
    },
    {
        "name": "hengjian.preview_report",
        "adapter_name": "export_preview",
        "description": ("预览某类报告（draft 诊断草稿 / formal 正式核验报告）**会纳入什么、排除什么**（claim_id / metric_code / 文本 / 排除原因），"
                        "不落文件、不写快照，只读。底层 api.export_preview + api.report_rows。"),
        "inputSchema": {"type": "object", "required": ["kind"],
                        "properties": {"kind": _STR, "task_id": _STR}},
        "annotations": RO,
    },
    {
        "name": "hengjian.get_calculation",
        "adapter_name": "get_calculation",
        "description": "读一条计算记录：公式、输入引用、结果与状态，只读。",
        "inputSchema": {"type": "object", "required": ["calc_id"],
                        "properties": {"calc_id": _STR, "task_id": _STR}},
        "annotations": RO,
    },
    {
        "name": "hengjian.list_report_snapshots",
        "adapter_name": "list_report_snapshots",
        "description": "列出报告快照元数据与当前可用性（status / current / why），只读。",
        "inputSchema": {"type": "object", "required": [], "properties": {"task_id": _STR}},
        "annotations": RO,
    },
    {
        "name": "hengjian.list_tasks",
        "adapter_name": "list_tasks",
        "description": "列出库里全部任务 id。多任务时其余工具必须显式传 task_id，不会自动合并。",
        "inputSchema": {"type": "object", "required": [], "properties": {}},
        "annotations": RO,
    },
]
_TOOL_BY_NAME = {t["name"]: t for t in TOOLS}


# ---------------------------------------------------------------- 业务上下文
class Context:
    """进程级业务上下文：一个 db 路径 + 登记样例 + 一把写锁 + 会话占用表。"""

    def __init__(self, db: Path, mode: str | None, samples: tuple = (), period: str = "2026-01-01:2026-09-30") -> None:
        self.db = db
        self.mode = mode
        self.samples = samples
        self.period = period
        self._lock = threading.Lock()
        self._busy: set[str] = set()
        self._busy_lock = threading.Lock()
        self._app = None

    def app(self):
        if self._app is None:
            from .web.server import Sample, Workbench
            start, _, end = self.period.partition(":")
            samples = tuple(Sample(path=Path(p), start=start, end=end or start) for p in self.samples)
            self._app = Workbench(db=self.db, requested_mode=self.mode, port=0, samples=samples,
                                  allow_files=tuple(Path(p) for p in self.samples))
        return self._app

    def workspace(self):
        return self.app().workspace()

    def try_enter(self, key: str) -> bool:
        with self._busy_lock:
            if key in self._busy:
                return False
            self._busy.add(key)
            return True

    def leave(self, key: str) -> None:
        with self._busy_lock:
            self._busy.discard(key)

    def resolve_task(self, task_id: str | None) -> str:
        from . import api
        from .errors import InvalidInput
        ws = self.workspace()
        try:
            if task_id:
                ws.store.tasks.get(task_id)
                return task_id
            ids = api.task_rows(ws)
            if len(ids) != 1:
                raise InvalidInput("必须指定 task_id（库里有 %d 个任务时不会自动合并）" % len(ids))
            return ids[0]
        finally:
            ws.close()


CTX: Context | None = None


# ---------------------------------------------------------------- 工具实现
def _tool_verify_filing(args: dict[str, Any]) -> dict[str, Any]:
    with CTX._lock:
        return CTX.app().import_sample(args["sample_index"])


def _with_task(task_id: str | None, fn):
    """按 task_id 开工作区执行 fn(ws, task)；未给 task_id 且库里恰有一个任务时自动选中。"""
    ws = CTX.workspace()
    try:
        task = ws.store.tasks.get(CTX.resolve_task(task_id))
        return fn(ws, task)
    finally:
        ws.close()


def _tool_get_fact(args: dict[str, Any]) -> dict[str, Any]:
    from . import api

    def fn(ws, task):
        view = api.fact_view(ws, task, args["fact_id"])
        fields = ("fact_id", "field_code", "entity_id", "basis", "period", "unit",
                  "currency", "current_revision", "current_value", "current_confirmation",
                  "current_status", "origin", "source", "evidence", "comparison", "flags")
        return {k: view[k] for k in fields}
    return _with_task(args.get("task_id"), fn)


def _tool_trace_claim(args: dict[str, Any]) -> dict[str, Any]:
    from . import api

    def fn(ws, task):
        claim = ws.store.claims.get(task.task_id, args["claim_id"])
        return api.claim_view(ws, task, claim)
    return _with_task(args.get("task_id"), fn)


def _tool_preview_report(args: dict[str, Any]) -> dict[str, Any]:
    """对外名 preview_report 的薄封装：底层 export_preview（算纳入/排除，不落文件）+ report_rows（已有快照）。
    底层函数一行不动，这里只做拼接。"""
    from . import api

    def fn(ws, task):
        preview = api.export_preview(ws, task, args["kind"])
        preview["existing_snapshots"] = [
            {k: v for k, v in row.items() if k != "file"} for row in api.report_rows(ws, task)
            if row.get("kind") == args["kind"]]
        preview["task_id"] = task.task_id
        return preview
    return _with_task(args.get("task_id"), fn)


def _tool_get_calculation(args: dict[str, Any]) -> dict[str, Any]:
    from . import api

    def fn(ws, task):
        return api.calculation_view(ws.store.calcs.get(task.task_id, args["calc_id"]))
    return _with_task(args.get("task_id"), fn)


def _tool_list_report_snapshots(args: dict[str, Any]) -> dict[str, Any]:
    from . import api

    def fn(ws, task):
        return {"snapshots": [{k: v for k, v in row.items() if k != "file"}
                              for row in api.report_rows(ws, task)]}
    return _with_task(args.get("task_id"), fn)


def _tool_list_tasks(_args: dict[str, Any]) -> dict[str, Any]:
    from . import api
    ws = CTX.workspace()
    try:
        return {"task_ids": api.task_rows(ws)}
    finally:
        ws.close()


_DISPATCH = {
    "hengjian.verify_filing": _tool_verify_filing,
    # 对外名 trace_fact → 底层 get_fact（裁定 §2.2 规则 4：底层不动，薄封装）
    "hengjian.trace_fact": _tool_get_fact,
    "hengjian.preview_report": _tool_preview_report,
    "hengjian.get_calculation": _tool_get_calculation,
    "hengjian.list_report_snapshots": _tool_list_report_snapshots,
    "hengjian.list_tasks": _tool_list_tasks,
}


# ---------------------------------------------------------------- 参数校验（照贺兰）
def _validate_args(schema: dict, args) -> list[str]:
    errs: list[str] = []
    if not isinstance(args, dict):
        return ["arguments 必须是 object，实际为 %s" % type(args).__name__]
    for k in schema.get("required", []):
        if k not in args or args[k] in (None, ""):
            errs.append("缺少必填参数：%s" % k)
    props = schema.get("properties", {}) or {}
    _PY = {"string": str, "array": list, "object": dict,
           "number": (int, float), "integer": int, "boolean": bool}
    for k, v in args.items():
        spec = props.get(k)
        if spec is None:
            continue
        want = spec.get("type")
        if want in _PY and (isinstance(v, bool) or not isinstance(v, _PY[want])):
            errs.append("参数 %s 类型应为 %s，实际 %s" % (k, want, type(v).__name__))
            continue
        if spec.get("enum") and v not in spec["enum"]:
            errs.append("参数 %s 取值必须属于 %s，实际 %r" % (k, spec["enum"], v))
        if want == "string" and isinstance(v, str) and len(v) < int(spec.get("minLength", 0)):
            errs.append("参数 %s 长度不得小于 %s" % (k, spec.get("minLength")))
        if want == "integer" and isinstance(v, int) and "minimum" in spec and v < spec["minimum"]:
            errs.append("参数 %s 不得小于 %s" % (k, spec["minimum"]))
    return errs


def _err(code, message, reason, **data):
    d = {"code": code, "reason": reason, "message": message}
    d.update(data)
    return d


def call_tool(name: str, args: dict[str, Any] | None):
    """执行一个工具并返回统一结构（MCP stdio 与 A2A HTTP 共用的唯一调用路径）。

    返回 {"ok": bool, "data": dict|None, "error": dict|None, "elapsed_ms": int}
      - 未知工具 / 参数不合法          : -32602
      - 会话忙（同一 task_id 并发写）  : -32000 SESSION_BUSY
      - 超时                          : -32001 TOOL_TIMEOUT
      - 业务核心抛异常（含对象不存在）  : -32603
    """
    t0 = time.time()
    spec = _TOOL_BY_NAME.get(name)
    if spec is None:
        return {"ok": False, "data": None, "elapsed_ms": 0,
                "error": _err(INVALID_PARAMS, "unknown tool: %s" % name, "UNKNOWN_TOOL",
                              tool=name, available_tools=sorted(_TOOL_BY_NAME))}
    if args is None:
        args = {}
    errs = _validate_args(spec.get("inputSchema") or {}, args)
    if errs:
        return {"ok": False, "data": None, "elapsed_ms": 0,
                "error": _err(INVALID_PARAMS, "invalid arguments for tool %s" % name,
                              "INVALID_ARGUMENTS", tool=name, errors=errs,
                              inputSchema=spec.get("inputSchema"))}
    # 并发键：读工具按 task_id 隔离；写工具（导入）全局单飞
    key = "task:import" if name == "hengjian.verify_filing" else "task:%s" % (args.get("task_id") or "default")
    if not CTX.try_enter(key):
        return {"ok": False, "data": None, "elapsed_ms": 0,
                "error": _err(SERVER_SESSION_BUSY,
                              "该任务正被另一个调用占用（或其超时后被放弃的线程尚未结束），请稍后重试",
                              "SESSION_BUSY", task_id=args.get("task_id"), tool=name, retryable=True)}
    box: dict[str, Any] = {}

    def _work():
        try:
            box["data"] = _DISPATCH[name](args)
        except BaseException as e:  # 线程里未捕获的异常会直接丢进 stderr 污染协议
            box["exc"] = "%s: %s" % (type(e).__name__, str(e)[:500])
        finally:
            CTX.leave(key)

    try:
        t = threading.Thread(target=_work, name="mcp-tool-%s" % name, daemon=True)
        t.start()
        t.join(TOOL_TIMEOUT_S)
        if t.is_alive():
            return {"ok": False, "data": None, "elapsed_ms": int((time.time() - t0) * 1000),
                    "error": _err(SERVER_TOOL_TIMEOUT,
                                  "工具 %s 超过 %.1fs 未返回，已放弃等待" % (name, TOOL_TIMEOUT_S),
                                  "TOOL_TIMEOUT", tool=name, retryable=True, session_still_busy=True)}
        if "exc" in box:
            return {"ok": False, "data": None, "elapsed_ms": int((time.time() - t0) * 1000),
                    "error": _err(INTERNAL_ERROR, box["exc"], "TOOL_EXCEPTION", tool=name)}
        return {"ok": True, "data": box.get("data"), "error": None,
                "elapsed_ms": int((time.time() - t0) * 1000)}
    except Exception as e:
        CTX.leave(key)
        return {"ok": False, "data": None, "elapsed_ms": int((time.time() - t0) * 1000),
                "error": _err(INTERNAL_ERROR, "%s: %s" % (type(e).__name__, str(e)[:300]),
                              "TOOL_EXCEPTION", tool=name)}


# ---------------------------------------------------------------- JSON-RPC 2.0
def _rpc_error(rid, code, message, data=None):
    e = {"code": code, "message": message}
    if data is not None:
        e["data"] = data
    return {"jsonrpc": "2.0", "id": rid, "error": e}


def _tool_result_payload(name, r):
    return {"tool": name, "error": r["error"], "elapsed_ms": r.get("elapsed_ms")}


def handle(req: dict):
    """处理一条已解析的 JSON-RPC 请求。返回响应 dict，或 None（通知无需回复）。"""
    if not isinstance(req, dict):
        return _rpc_error(None, INVALID_REQUEST, "invalid request: request must be a JSON object")
    rid = req.get("id")
    is_notification = "id" not in req
    if req.get("jsonrpc") != "2.0":
        return _rpc_error(None, INVALID_REQUEST, "invalid request: jsonrpc must be \"2.0\"")
    if not is_notification and (isinstance(rid, bool) or not isinstance(rid, (str, int))):
        return _rpc_error(None, INVALID_REQUEST, "invalid request: id must be a string or number")
    method = req.get("method")
    if not isinstance(method, str) or not method:
        return _rpc_error(None, INVALID_REQUEST, "invalid request: method must be a non-empty string")
    if is_notification:
        return None

    if method == "initialize":
        params = req.get("params")
        if params is not None and not isinstance(params, dict):
            return _rpc_error(rid, INVALID_PARAMS, "invalid params: initialize.params must be an object")
        return {"jsonrpc": "2.0", "id": rid,
                "result": {"protocolVersion": PROTOCOL_VERSION,
                           "capabilities": {"tools": {"listChanged": False}},
                           "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                           "instructions": ("先用 hengjian.list_tasks 看 task_id；多任务时其余工具必须显式传 task_id。"
                                            "多轮对话与报告生成请走 A2A 入口，不在 MCP 里。")}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = req.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return _rpc_error(rid, INVALID_PARAMS, "invalid params: tools/call.params must be an object")
        name = params.get("name")
        if not isinstance(name, str) or not name:
            return _rpc_error(rid, INVALID_PARAMS, "invalid params: tools/call.params.name is required",
                              {"field": "params.name"})
        args = params.get("arguments")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return _rpc_error(rid, INVALID_PARAMS,
                              "invalid params: tools/call.params.arguments must be an object",
                              {"tool": name, "actual_type": type(args).__name__})
        r = call_tool(name, args)
        code = (r.get("error") or {}).get("code")
        if not r["ok"] and code == INVALID_PARAMS:
            return _rpc_error(rid, INVALID_PARAMS, r["error"]["message"],
                              {k: v for k, v in r["error"].items() if k not in ("code", "message")})
        if not r["ok"]:
            return {"jsonrpc": "2.0", "id": rid,
                    "result": {"content": [{"type": "text", "text": json.dumps(
                        _tool_result_payload(name, r), ensure_ascii=False)}],
                        "isError": True}}
        return {"jsonrpc": "2.0", "id": rid,
                "result": {"content": [{"type": "text", "text": json.dumps(r["data"], ensure_ascii=False, default=str)}],
                           "isError": False}}
    return _rpc_error(rid, METHOD_NOT_FOUND, "method not found: %s" % method)


class LineTooLong(Exception):
    pass


def read_request_line(stream, limit=MAX_LINE_BYTES):
    """超长行整行丢弃再抛 LineTooLong，保证下一条请求从干净行边界开始。"""
    line = stream.readline(limit + 1)
    if not line:
        return None
    if len(line) > limit and not line.endswith(b"\n"):
        while True:
            chunk = stream.read1(65536) if hasattr(stream, "read1") else stream.read(65536)
            if not chunk or b"\n" in chunk:
                break
        raise LineTooLong()
    return line


def _write_line(obj) -> bool:
    try:
        text = json.dumps(obj, ensure_ascii=False, default=str)
    except Exception:
        text = json.dumps(obj, ensure_ascii=True, default=str)
    try:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
        return True
    except (BrokenPipeError, OSError, ValueError):
        return False


def configure(db: Path, mode: str | None = None, samples: tuple = (), period: str = "2026-01-01:2026-09-30") -> Context:
    """A2A 入口复用：在进程内装配业务上下文，不走命令行。"""
    global CTX
    CTX = Context(db, mode, samples, period)
    return CTX


def main(stdin=None, stdout=None, argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description="衡鉴 MCP stdio 入口")
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--mode", default="normal")
    parser.add_argument("--sample", action="append", default=[], metavar="PDF",
                        help="可导入的样例（可多次给出，与 Web 入口同一登记规则）")
    parser.add_argument("--period", default="2026-01-01:2026-09-30", help="样例的报告期 start:end")
    ns = parser.parse_args(argv)
    configure(ns.db, ns.mode, tuple(ns.sample), ns.period)

    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout
    try:
        stdout.reconfigure(encoding="utf-8", newline="\n")
    except Exception:
        pass
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    log_on = bool(os.environ.get("HENGJIAN_MCP_LOG"))
    while True:
        try:
            raw = read_request_line(stdin)
        except LineTooLong:
            if not _write_line(_rpc_error(None, INVALID_REQUEST,
                                          "request too large: single line exceeds %d bytes" % MAX_LINE_BYTES)):
                break
            continue
        except (BrokenPipeError, OSError, ValueError):
            break
        if raw is None:
            break
        try:
            req = json.loads(raw.decode("utf-8", errors="replace"))
        except Exception as e:
            _write_line(_rpc_error(None, PARSE_ERROR, "Parse error: %s" % str(e)[:160]))
            continue
        try:
            resp = handle(req)
        except Exception as e:
            resp = _rpc_error(req.get("id") if isinstance(req, dict) else None, INTERNAL_ERROR,
                              "Internal error: %s: %s" % (type(e).__name__, str(e)[:300]))
        if resp is None:
            continue
        if not _write_line(resp):
            break
        if log_on:
            sys.stderr.write("[mcp] %s -> %s\n" % (req.get("method") if isinstance(req, dict) else None,
                                                    "ERROR" if "error" in resp else "OK"))
            sys.stderr.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
