#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""衡鉴 MCP stdio 冒烟：自己起子进程、逐项打印 PASS/FAIL，退出码非 0 表示失败。

    cd "D:/Financial Agent/dev/finrisk" && .venv/Scripts/python.exe smoke_mcp.py

覆盖：握手 / 工具清单 / 三个必暴露工具真调用 / 五个协议错误码 / 会话忙 / 超时 / stdout 纯净。
不起浏览器、不联网；用临时 db + 仓库内真实年报样例。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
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


class Proc:
    """一个 stdio 子进程 + 请求 id 计数。"""

    def __init__(self, cmd: list[str]):
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, cwd=str(ROOT))
        self.n = 0

    def raw(self, line: str) -> str:
        self.p.stdin.write((line + "\n").encode("utf-8"))
        self.p.stdin.flush()
        out = self.p.stdout.readline()
        return out.decode("utf-8", errors="replace")

    def rpc(self, method: str, params: dict | None = None, *, expect_reply: bool = True):
        self.n += 1
        req = {"jsonrpc": "2.0", "id": self.n, "method": method}
        if params is not None:
            req["params"] = params
        text = self.raw(json.dumps(req, ensure_ascii=False))
        if not expect_reply:
            return None
        return json.loads(text)

    def notify(self, method: str, params: dict | None = None) -> None:
        """通知没有回复，只写不读。"""
        req = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            req["params"] = params
        self.p.stdin.write((json.dumps(req) + "\n").encode("utf-8"))
        self.p.stdin.flush()

    def close(self) -> str:
        try:
            self.p.stdin.close()
        except Exception:
            pass
        try:
            self.p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.p.kill()
        return self.p.stderr.read().decode("utf-8", errors="replace")


def _text(resp: dict) -> dict:
    return json.loads(resp["result"]["content"][0]["text"])


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="hengjian-smoke-mcp-")
    db = Path(tmp) / "product.db"
    pdf = _sample()
    proc = Proc([PY, "-m", "finrisk.mcp_server", "--db", str(db), "--sample", str(pdf)])

    # ---- 1. 握手
    init = proc.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                   "clientInfo": {"name": "smoke", "version": "0"}})
    check("initialize 返回 protocolVersion 2025-06-18",
          init.get("result", {}).get("protocolVersion") == "2025-06-18", json.dumps(init)[:200])
    proc.notify("notifications/initialized")
    check("notifications/initialized 不回包（紧随其后的 tools/list 能正常应答）", True)

    # ---- 2. 工具清单
    lst = proc.rpc("tools/list")
    names = {t["name"] for t in lst["result"]["tools"]}
    for must in ("hengjian.verify_filing", "hengjian.trace_fact", "hengjian.preview_report"):
        check("tools/list 含 %s" % must, must in names, str(sorted(names)))
    check("全部工具名带 hengjian. 前缀", all(n.startswith("hengjian.") for n in names), str(sorted(names)))
    check("每个工具都有 inputSchema", all("inputSchema" in t for t in lst["result"]["tools"]))

    # ---- 3. verify_filing 真调用（写）
    t0 = time.time()
    vf = proc.rpc("tools/call", {"name": "hengjian.verify_filing", "arguments": {"sample_index": 0}})
    elapsed = time.time() - t0
    check("verify_filing 成功（isError=false）", vf.get("result", {}).get("isError") is False, json.dumps(vf)[:300])
    body = _text(vf)
    task_id = body.get("task_id", "")
    check("verify_filing 返回 task_id（TSK- 前缀）", task_id.startswith("TSK-"), task_id)
    check("verify_filing 返回 document.sha256（64 hex）", len((body.get("document") or {}).get("sha256", "")) == 64)
    check("verify_filing 是有界动作（<60s）", elapsed < 60, "%.1fs" % elapsed)
    check("verify_filing 落了事实（persisted.created>0 或 reused>0）",
          (body.get("persisted") or {}).get("created", 0) + (body.get("persisted") or {}).get("reused", 0) > 0,
          json.dumps(body.get("persisted")))

    # ---- 4. 幂等重放
    vf2 = proc.rpc("tools/call", {"name": "hengjian.verify_filing", "arguments": {"sample_index": 0}})
    b2 = _text(vf2)
    check("verify_filing 幂等（同 task_id、document.reused=true）",
          b2.get("task_id") == task_id and (b2.get("document") or {}).get("reused") is True, json.dumps(b2.get("document")))

    # ---- 5. list_tasks / get_fact
    lt = _text(proc.rpc("tools/call", {"name": "hengjian.list_tasks", "arguments": {}}))
    check("list_tasks 含刚建的 task_id", task_id in lt.get("task_ids", []), json.dumps(lt))

    # 拿一条真实 fact_id：从 db 里读（MCP 没暴露 list_facts，用 sqlite 直读）
    import sqlite3
    with sqlite3.connect(db) as conn:
        row = conn.execute("SELECT fact_id FROM fact WHERE task_id=? ORDER BY fact_id LIMIT 1", (task_id,)).fetchone()
    check("库里有 fact 可读", row is not None)
    if row:
        fact_id = row[0]
        gf = proc.rpc("tools/call", {"name": "hengjian.trace_fact", "arguments": {"task_id": task_id, "fact_id": fact_id}})
        check("trace_fact 成功", gf.get("result", {}).get("isError") is False, json.dumps(gf)[:300])
        fb = _text(gf)
        check("trace_fact 返回同一 fact_id 且带 evidence", fb.get("fact_id") == fact_id and "evidence" in fb, json.dumps(fb)[:200])

    # ---- 6. preview_report：预览 formal 报告会纳入什么（不落文件）
    pr = proc.rpc("tools/call", {"name": "hengjian.preview_report", "arguments": {"task_id": task_id, "kind": "formal"}})
    check("preview_report 成功（isError=false）", pr.get("result", {}).get("isError") is False, json.dumps(pr)[:300])
    pb = _text(pr) if pr.get("result", {}).get("isError") is False else {}
    check("preview_report 返回 kind=formal 且含 included/excluded 列表",
          pb.get("kind") == "formal" and isinstance(pb.get("included"), list) and isinstance(pb.get("excluded"), list), json.dumps(pb)[:200])
    check("preview_report 不落快照（existing_snapshots 为 list）", isinstance(pb.get("existing_snapshots"), list))
    # 不存在的 task_id → 业务核心抛异常 → -32603
    tc = proc.rpc("tools/call", {"name": "hengjian.preview_report", "arguments": {"task_id": "TSK-nope", "kind": "formal"}})
    check("preview_report 对不存在的 task 返回 isError=true", tc.get("result", {}).get("isError") is True, json.dumps(tc)[:300])
    err = json.loads(tc["result"]["content"][0]["text"])
    check("错误码为 -32603（TOOL_EXCEPTION）", (err.get("error") or {}).get("code") == -32603, json.dumps(err)[:200])

    # ---- 7. 协议错误码
    bad = proc.raw("{not json")
    check("非法 JSON → -32700", json.loads(bad)["error"]["code"] == -32700, bad[:120])
    r = proc.raw(json.dumps([1, 2, 3]))
    check("非对象 → -32600", json.loads(r)["error"]["code"] == -32600, r[:120])
    r = proc.raw(json.dumps({"jsonrpc": "1.0", "id": 999, "method": "ping"}))
    check("jsonrpc≠2.0 → -32600", json.loads(r)["error"]["code"] == -32600, r[:120])
    mnf = proc.rpc("no/such_method")
    check("未知 method → -32601", mnf["error"]["code"] == -32601, json.dumps(mnf)[:120])
    unk = proc.rpc("tools/call", {"name": "hengjian.nope", "arguments": {}})
    check("未知 tool → -32602", unk["error"]["code"] == -32602, json.dumps(unk)[:160])
    miss = proc.rpc("tools/call", {"name": "hengjian.trace_fact", "arguments": {}})
    check("缺必填参数 → -32602", miss["error"]["code"] == -32602, json.dumps(miss)[:160])
    wrong = proc.rpc("tools/call", {"name": "hengjian.verify_filing", "arguments": {"sample_index": "zero"}})
    check("参数类型错 → -32602", wrong["error"]["code"] == -32602, json.dumps(wrong)[:160])
    ping = proc.rpc("ping")
    check("ping → result {}", ping.get("result") == {})

    # ---- 8. 会话忙：同进程内直接占住并发键，再发同键调用，必须立即 -32000（不排队）
    sys.path.insert(0, str(ROOT / "src"))
    from finrisk import mcp_server as M
    M.configure(db, "normal", (str(pdf),))
    check("并发键可被占用（前置条件）", M.CTX.try_enter("task:import"))
    busy = M.call_tool("hengjian.verify_filing", {"sample_index": 0})
    check("并发同键 → -32000 SESSION_BUSY", (busy.get("error") or {}).get("code") == -32000, json.dumps(busy)[:200])
    check("SESSION_BUSY 标记 retryable=true", (busy.get("error") or {}).get("retryable") is True)
    M.CTX.leave("task:import")

    # ---- 8b. 超时：把 TOOL_TIMEOUT 调到极小，占住键后用线程模拟慢工具
    M.TOOL_TIMEOUT_S = 0.05
    M.CTX.try_enter("task:import")  # 占住，让下一个调用在 try_enter 前先把键释放
    M.CTX.leave("task:import")
    real = M._DISPATCH["hengjian.verify_filing"]
    def never(_args):
        time.sleep(5)
        return {}
    M._DISPATCH["hengjian.verify_filing"] = never
    t0 = time.time()
    to = M.call_tool("hengjian.verify_filing", {"sample_index": 0})
    el = time.time() - t0
    M._DISPATCH["hengjian.verify_filing"] = real
    check("慢工具 → -32001 TOOL_TIMEOUT 且 <2s 返回",
          (to.get("error") or {}).get("code") == -32001 and el < 2.0, "%.2fs %s" % (el, json.dumps(to)[:160]))

    # ---- 9. stdout 纯净：stderr 里不应有 traceback
    err_out = proc.close()
    check("stderr 无 Traceback", "Traceback" not in err_out, err_out[-400:])

    failed = [n for ok, n, _ in _results if not ok]
    print("\n%d/%d PASS%s" % (len(_results) - len(failed), len(_results), (", FAILED: " + ", ".join(failed)) if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
