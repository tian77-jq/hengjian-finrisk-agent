"""EVAL-071 真实场景实测：经产品 HTTP 入口跑真实模型，逐轮记录路由与调用轨迹。

不伪造、不重试、不改断言。每个 case 的输出落到 var/eval071/live/<case>.json，
失败也照记（status/http/错误文本）。

用法：
  python tools/eval071_live.py oral-wealth risk-report multi-turn ...
  python tools/eval071_live.py all
"""
from __future__ import annotations

import base64
import json
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8768"
OUT = ROOT / "var" / "eval071" / "live"
FIX = ROOT / "var" / "eval071" / "fixtures"
CHAT_DB = ROOT / "var" / "model-workbench.db.chat.sqlite3"

TRIPLE = FIX / "601328_2026Q3.pdf"
PRIOR = FIX / "601328_2025Q3.pdf"
REVIEW = FIX / "risk-review-report.txt"
PLAN = FIX / "investment-plan.txt"
BOC = FIX / "boc-product.pdf"

CASES = {
    "oral-wealth": {
        "goal": "口头提问：理财投教，不带附件",
        "uploads": [],
        "asks": ["夏普比率是什么？我该怎么用它判断一只基金？"],
    },
    "risk-report": {
        "goal": "上传已研判好的风险纪要，要求按原件核对而不是复述",
        "uploads": [REVIEW, TRIPLE],
        "asks": ["这是我同事已经写好的风险研判，请按报告原文逐条核对，指出哪些数字对不上、"
                 "原文是多少、在第几页哪一列，并说明结论是否还成立。"],
    },
    "multi-turn": {
        "goal": "同一会话多轮回指：先看风险，再追问现金流与利润的关系",
        "uploads": [TRIPLE],
        "asks": ["这份财报有什么值得关注的风险线索？逐条给依据和位置。",
                 "那经营现金流和利润的关系呢？按刚才那份报告说。"],
    },
    "research-compare": {
        "goal": "投研：两份三季报各取前三季度累计，计算三项同比",
        "uploads": [TRIPLE, PRIOR],
        "asks": ["@投研 比较这两份交通银行（601328）报告：2026 年第三季度报告对比 2025 年"
                 "第三季度报告，均取年初至 9 月 30 日前三季度累计口径，计算营业收入、"
                 "归属于母公司股东的净利润、经营活动产生的现金流量净额的同比百分比。"],
    },
    "wealth-terms": {
        "goal": "理财：核对产品说明书条款",
        "uploads": [BOC],
        "asks": ["这份理财产品说明书，帮我核对产品风险等级、管理人评级、产品期限和各项费率，"
                 "指出页码；锁定期如果没有写明就说明未定位，不要推断。"],
    },
    "search-visible": {
        "goal": "联网检索：候选资料应直接出现在对话里",
        "uploads": [],
        "asks": ["帮我搜一下交通银行 2026 年第三季度报告的公开报道。"],
    },
    "search-2025": {
        "goal": "联网检索（已披露期）：确认检索工具真的会被调用并展示候选",
        "uploads": [],
        "asks": ["请联网搜索交通银行 2025 年第三季度报告的公开报道，把找到的标题和链接列出来。"],
    },
    "plan-document": {
        "goal": "计划文档：不是已研判结论，而是让产品分析计划怎么执行",
        "uploads": [PLAN],
        "asks": ["这是我拟的投资计划，帮我看看该怎么执行：先做什么、后做什么，"
                 "有哪些风险点需要先确认。"],
    },
}


def token():
    with urllib.request.urlopen(BASE + "/", timeout=10) as response:
        page = response.read().decode("utf-8", errors="replace")
    found = re.search(r'name="finrisk-token" content="([^"]+)"', page)
    if not found:
        raise SystemExit("无法读取页面令牌")
    return found.group(1)


def call(path, body=None, *, timeout=180):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        BASE + path, data=data, method="POST" if data else "GET",
        headers={"X-Finrisk-Token": token(),
                 **({"Content-Type": "application/json"} if data else {})})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
            status = response.status
    except urllib.error.HTTPError as exc:
        payload = {"http_error": exc.code,
                   "body": exc.read().decode("utf-8", errors="replace")[:800]}
        status = exc.code
    return status, payload, round(time.monotonic() - started, 1)


def last_audit(conversation_id):
    """Read the internal audit receipt (the API deliberately strips it).

    Read-only: the product must not expose internal receipts to the browser, so
    the run record comes from the same SQLite sidecar the service writes.
    """
    if not CHAT_DB.exists():
        return None
    db = sqlite3.connect(f"file:{CHAT_DB}?mode=ro", uri=True)
    try:
        row = db.execute("SELECT receipt FROM message WHERE conversation_id=? "
                         "AND role='assistant' ORDER BY id DESC LIMIT 1",
                         (conversation_id,)).fetchone()
    finally:
        db.close()
    if not row:
        return None
    try:
        return json.loads(row[0])
    except (TypeError, ValueError):
        return None


def summarize(state):
    message = (state.get("messages") or [{}])[-1]
    presentation = message.get("presentation") or {}
    return {
        "status": message.get("status"),
        "reply": (message.get("text") or "")[:1600],
        "route": presentation.get("route"),
        "activity": presentation.get("activity"),
        "tool_calls": presentation.get("tool_calls"),
        "blocks": len(presentation.get("blocks") or []),
    }


def run(name):
    case = CASES[name]
    record = {"case": name, "goal": case["goal"], "turns": [], "uploads": [],
              "model_calls": 0}
    status, state, seconds = call("/api/chat/new", {"line": "auto"})
    if status != 200:
        record["error"] = state
        return record
    cid = state["conversation"]["id"]
    record["conversation_id"] = cid

    for path in case["uploads"]:
        data = base64.b64encode(Path(path).read_bytes()).decode()
        status, state, seconds = call("/api/chat/upload",
                                      {"conversation_id": cid, "name": Path(path).name,
                                       "data": data}, timeout=240)
        record["uploads"].append({"file": Path(path).name, "http": status,
                                  "ok": status == 200, "seconds": seconds,
                                  **({"error": state} if status != 200 else {})})
        if status != 200:
            record["error"] = "上传失败，后续轮次未执行"
            return record

    for index, text in enumerate(case["asks"], 1):
        status, state, seconds = call("/api/chat/send",
                                      {"conversation_id": cid, "text": text,
                                       "request_id": str(uuid.uuid4()), "expert": "auto"},
                                      timeout=300)
        turn = {"seq": index, "asked": text, "http": status, "seconds": seconds}
        if status == 200:
            turn.update(summarize(state))
            audit = last_audit(cid) or {}
            turn["calls"] = {key: (value.get("status") if isinstance(value, dict) else None)
                             for key, value in (audit.get("calls") or {}).items()}
            turn["attempts"] = (audit.get("calls") or {}).get("attempts")
            turn["workflow"] = [{"wf": item.get("wf_id"), "status": item.get("status"),
                                 "nodes": [step.get("skill_id") for step in item.get("steps", [])]}
                                for item in audit.get("workflow_receipts") or []]
            turn["audit"] = {key: audit.get(key) for key in
                             ("tool_failures", "self_heal", "idempotent_replays",
                              "duplicate_tool_request", "tool_limit_reached",
                              "schema_dropped_fields", "semantic_status")}
        else:
            turn["error"] = state
        record["turns"].append(turn)
    return record


def main(argv):
    names = list(CASES) if not argv or argv == ["all"] else argv
    OUT.mkdir(parents=True, exist_ok=True)
    overall = {}
    for name in names:
        if name not in CASES:
            print(f"未知 case：{name}")
            continue
        record = run(name)
        (OUT / f"{name}.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        overall[name] = record
        last = (record["turns"] or [{}])[-1]
        route = last.get("route") or {}
        print(f"{name:16s} http={last.get('http')} status={last.get('status')} "
              f"node={route.get('node')} source={route.get('source')} "
              f"tools={last.get('tool_calls')} {last.get('seconds')}s")
        if last.get("activity"):
            for step in last["activity"]:
                print(f"    #{step.get('seq')} {step.get('skill')} {step.get('status')} "
                      f"{step.get('ms')}ms {step.get('summary')} items={len(step.get('items') or [])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
