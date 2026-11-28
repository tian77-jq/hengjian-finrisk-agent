#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""衡鉴 A2A 冒烟：自己起子进程（随机端口）、逐项打印 PASS/FAIL，退出码非 0 表示失败。

    cd "D:/Financial Agent/dev/finrisk" && .venv/Scripts/python.exe smoke_a2a.py

覆盖：/health /.well-known/agent.json / message/send 三个 skill / -32700 -32600 -32601 -32602
      / 409 SESSION_BUSY / 504 TOOL_TIMEOUT / /trace/{task_id} / 三入口 trace 一致性。
不起浏览器、不联网；只绑 127.0.0.1。
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PY = sys.executable
SAMPLE_DIR = ROOT / "var" / "sources" / "files" / "44"

_results: list[tuple[bool, str, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    _results.append((bool(cond), name, detail))
    print(("PASS  " if cond else "FAIL  ") + name + (("  — " + detail) if detail and not cond else ""))


def _sample() -> Path:
    pdfs = sorted(SAMPLE_DIR.glob("*.pdf"))
    if not pdfs:
        raise SystemExit("找不到样例 PDF：%s" % SAMPLE_DIR)
    return pdfs[0]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _req(base: str, method: str, path: str, body: dict | None = None, ctype: str = "application/json"):
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": ctype} if data is not None else {}
    req = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"raw": raw}


def _msg(skill: str, data: dict, context_id: str | None = None) -> dict:
    parts = [{"kind": "data", "data": data}]
    message = {"role": "user", "parts": parts}
    if context_id:
        message["contextId"] = context_id
    return {"jsonrpc": "2.0", "id": int(time.time() * 1000) % 1_000_000, "method": "message/send",
            "params": {"message": message, "skill": {"id": skill}}}


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="hengjian-smoke-a2a-")
    db = Path(tmp) / "product.db"
    pdf = _sample()
    port = _free_port()
    base = "http://127.0.0.1:%d" % port
    env = dict(**os.environ, HENGJIAN_MCP_TOOL_TIMEOUT="60")
    proc = subprocess.Popen([PY, "-m", "finrisk.a2a_server", "--db", str(db), "--port", str(port),
                             "--sample", str(pdf)], cwd=str(ROOT), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        # ---- 就绪
        ready = False
        for _ in range(100):
            if proc.poll() is not None:
                break
            try:
                st, body = _req(base, "GET", "/health")
                if st == 200 and body.get("ok"):
                    ready = True
                    break
            except Exception:
                time.sleep(0.1)
        if not ready:
            err = proc.stderr.read().decode("utf-8", errors="replace") if proc.poll() is not None else "timeout"
            print("FAIL  服务未就绪 — " + err[-500:])
            return 1
        check("/health ok=true 且声明 subset 协议", body.get("protocolVersion") == "0.3.0-subset", json.dumps(body)[:200])

        # ---- Agent Card
        st, card = _req(base, "GET", "/.well-known/agent.json")
        check("Agent Card 200 且 name 非空", st == 200 and bool(card.get("name")), json.dumps(card)[:200])
        skill_ids = {s["id"] for s in card.get("skills", [])}
        for must in ("hengjian.verify_filing", "hengjian.trace_fact", "hengjian.preview_report"):
            check("Agent Card 含 skill %s" % must, must in skill_ids, str(sorted(skill_ids)))
        check("Agent Card 如实声明不支持 streaming/push", card.get("capabilities", {}).get("streaming") is False
              and card.get("capabilities", {}).get("pushNotifications") is False)

        # ---- message/send: verify_filing（写）
        st, r = _req(base, "POST", "/", _msg("hengjian.verify_filing", {"sample_index": 0}))
        check("message/send verify_filing → 200 kind=task", st == 200 and r.get("result", {}).get("kind") == "task",
              "HTTP %s %s" % (st, json.dumps(r)[:300]))
        task = (r.get("result") or {}).get("task") or {}
        art = (task.get("artifacts") or [{}])[0]
        data = ((art.get("parts") or [{}])[0]).get("data") or {}
        task_id = data.get("task_id", "")
        check("artifact.data.task_id 为 TSK-", task_id.startswith("TSK-"), task_id)
        check("响应带 execution_trace 引用（含 sha256）", bool((r.get("result") or {}).get("execution_trace", {}).get("sha256")),
              json.dumps((r.get("result") or {}).get("execution_trace"))[:200])
        sha_a2a = ((r.get("result") or {}).get("execution_trace") or {}).get("sha256")

        # ---- message/send: get_fact（读）
        import sqlite3
        with sqlite3.connect(db) as conn:
            row = conn.execute("SELECT fact_id FROM fact WHERE task_id=? ORDER BY fact_id LIMIT 1", (task_id,)).fetchone()
        check("库里有 fact", row is not None)
        if row:
            st, r = _req(base, "POST", "/message/send", _msg("hengjian.trace_fact", {"fact_id": row[0]}, context_id=task_id))
            d = (((r.get("result") or {}).get("task") or {}).get("artifacts") or [{}])[0].get("parts", [{}])[0].get("data") or {}
            check("message/send trace_fact → 200 且 fact_id 一致", st == 200 and d.get("fact_id") == row[0],
                  "HTTP %s %s" % (st, json.dumps(r)[:300]))

        # ---- message/send: preview_report（读；不落文件）
        st, r = _req(base, "POST", "/a2a", _msg("hengjian.preview_report", {"kind": "formal"}, context_id=task_id))
        d = (((r.get("result") or {}).get("task") or {}).get("artifacts") or [{}])[0].get("parts", [{}])[0].get("data") or {}
        check("preview_report → 200 且 kind=formal 含 included", st == 200 and d.get("kind") == "formal" and isinstance(d.get("included"), list),
              "HTTP %s %s" % (st, json.dumps(r)[:300]))

        # ---- /trace/{task_id}
        st, tr = _req(base, "GET", "/trace/%s" % task_id)
        check("/trace/{task_id} → 200 含 fact_count 与 sha256", st == 200 and "fact_count" in tr and "sha256" in tr,
              "HTTP %s %s" % (st, json.dumps(tr)[:200]))
        check("三入口 trace 摘要一致（A2A 响应内 sha256 == /trace sha256）", tr.get("sha256") == sha_a2a,
              "%s vs %s" % (tr.get("sha256"), sha_a2a))
        check("trace 的 sha256 剔除 entry/exported_at/sha256", set(tr.get("sha256_excludes", [])) >= {"entry", "exported_at"})
        st, _ = _req(base, "GET", "/trace/TSK-nope")
        check("/trace 不存在 → 404", st == 404)

        # ---- 错误码
        st, r = _req(base, "POST", "/", None, ctype="application/json")  # 空 body
        # 空 body 当作 Parse error 或 Invalid request 都接受（二者都是 400）
        check("空 body → HTTP 400", st == 400, "HTTP %s" % st)
        st, r = _req(base, "POST", "/", {"jsonrpc": "2.0", "id": 1, "method": "tasks/get"})
        check("未知 method → HTTP 404 + -32601", st == 404 and (r.get("error") or {}).get("code") == -32601,
              "HTTP %s %s" % (st, json.dumps(r)[:160]))
        st, r = _req(base, "POST", "/", _msg("hengjian.nope", {"x": 1}))
        check("未知 skill → HTTP 400 + -32602", st == 400 and (r.get("error") or {}).get("code") == -32602,
              "HTTP %s %s" % (st, json.dumps(r)[:160]))
        bad = {"jsonrpc": "2.0", "id": 2, "method": "message/send", "params": {"message": {"role": "user", "parts": []}}}
        st, r = _req(base, "POST", "/", bad)
        check("parts 为空 → HTTP 400 + -32600", st == 400 and (r.get("error") or {}).get("code") == -32600,
              "HTTP %s %s" % (st, json.dumps(r)[:160]))
        # ---- message/send: preview_report 对不存在 task → 业务错 500 -32603
        st, r = _req(base, "POST", "/a2a", _msg("hengjian.preview_report", {"kind": "formal"}, context_id="TSK-nope"))
        check("preview_report 不存在 task → HTTP 500 + code -32603", st == 500 and (r.get("error") or {}).get("code") == -32603,
              "HTTP %s %s" % (st, json.dumps(r)[:200]))
        st, r = _req(base, "POST", "/", _msg("hengjian.trace_fact", {"fact_id": ""}, context_id=task_id))
        check("参数不合法 → HTTP 400 + -32602", st == 400 and (r.get("error") or {}).get("code") == -32602,
              "HTTP %s %s" % (st, json.dumps(r)[:160]))

        # ---- 409 SESSION_BUSY：并发两路 verify_filing，至少一路 200；若撞上，另一路必须是 409/-32000（不能 500）
        outs = []
        def fire():
            outs.append(_req(base, "POST", "/", _msg("hengjian.verify_filing", {"sample_index": 0})))
        ths = [threading.Thread(target=fire) for _ in range(2)]
        [t.start() for t in ths]; [t.join() for t in ths]
        codes = [(s, (b.get("error") or {}).get("code")) for s, b in outs]
        ok = all(s == 200 or (s == 409 and c == -32000) for s, c in codes) and any(s == 200 for s, c in codes)
        check("并发两路：要么都 200，要么撞上的一路是 409/-32000（绝不 500）", ok, str(codes))

        # ---- 504 TOOL_TIMEOUT 由 smoke_mcp.py 的同进程用例覆盖（子进程里改不了超时值）；这里只验证健康透出超时值
        check("/health 透出 tool_timeout_s", isinstance(body.get("tool_timeout_s"), (int, float)))

        err_out = proc.stderr.read().decode("utf-8", errors="replace") if proc.poll() is not None else ""
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        tail = proc.stderr.read().decode("utf-8", errors="replace")
        err_out = (err_out or "") + tail
    check("stderr 无 Traceback", "Traceback" not in err_out, err_out[-500:])

    failed = [n for ok, n, _ in _results if not ok]
    print("\n%d/%d PASS%s" % (len(_results) - len(failed), len(_results), (", FAILED: " + ", ".join(failed)) if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
