"""能力实测一键复现：把"六项能力"变成可重跑的数字。

用法
----
    # 只跑离线项（意图 / 记忆 / 工具 / 任务指标 / 原子事实）
    python tools/capability_probe.py --out evidence.json

    # 服务已在跑时，追加延迟与短时稳定性
    python tools/capability_probe.py --base-url http://127.0.0.1:8765 --out evidence.json

设计原则
--------
1. 每一项都写清 `contract` 与 `boundary`，读证据的人不用猜口径；
2. 没有样本就返回 None，不补 0；
3. 输出里的数字就是本次真实测得的，脚本不设通过线。
"""
from __future__ import annotations

import argparse
import glob
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finrisk.capability import (atomic_facts, badcases, intent_baseline,  # noqa: E402
                                latency, memory, soak, task_metrics,
                                tool_registry)


def _intent() -> dict:
    rows = intent_baseline.load_dataset(ROOT / "tests" / "fixtures" / "intent_gold_v1.jsonl")
    out = intent_baseline.compare_splits(rows)
    out["dataset"] = "tests/fixtures/intent_gold_v1.jsonl"
    return out


def _memory() -> dict:
    with tempfile.TemporaryDirectory() as d:
        with memory.MemoryStore(Path(d) / "m.db") as s:
            s.remember("交通银行2024年三季度营业收入 1234 百万元", kind="fact_anchor", task_id="T1")
            s.remember("不良贷款率本期 1.32%", kind="fact_anchor", task_id="T2")
            s.remember("全局：营业收入采用合并报表口径", kind="policy", scope="global")
            hit = s.recall("三季度营业收入", task_id="T1", k=3)
            cross = s.recall("不良贷款率", task_id="T1", k=3)
            global_hit = s.recall("口径", task_id="T2", k=3)
            return {"contract": memory.CONTRACT, "stats": s.stats(),
                    "recall_top": hit["hits"][0]["text"] if hit["hits"] else None,
                    "recall_score": hit["hits"][0]["score"] if hit["hits"] else None,
                    "cross_task_leak": len(cross["hits"]),
                    "global_visible": bool(global_hit["hits"]),
                    "boundary": "词法召回，非向量语义检索"}


def _tools() -> dict:
    reg = tool_registry.build_default_registry()
    rejected = 0
    cases = [("export_preview", {"kind": "final"}),
             ("export_preview", {"kind": "draft", "x": 1}),
             ("task_summary", {"task_id": "T1"})]
    for name, args in cases:
        try:
            reg.invoke(name, args)
        except tool_registry.ToolCallRejected:
            rejected += 1
    return {"contract": tool_registry.CONTRACT, "tools": reg.names(),
            "catalog_size": len(reg.catalog()),
            "gate_cases": len(cases), "gate_rejected": rejected,
            "boundary": "本地参数校验 + 人工确认闸门；未接任何模型的 function calling"}


def _tasks() -> dict:
    dbs = sorted(glob.glob(str(ROOT / "var" / "*.db"))
                 + glob.glob(str(ROOT / "var" / "*" / "*.db")))
    return task_metrics.collect_many(dbs)


def _atomic() -> dict:
    return atomic_facts.analyze(
        "营业收入 1234 百万元，净利润 56 万元，同比 12.3%",
        ["营业收入 1234 百万元", "同比 12.3%"])


def _badcase_library() -> dict:
    cases = badcases.load(ROOT / "badcases" / "badcases.json")
    return badcases.validate_all(cases)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Agent 能力实测")
    ap.add_argument("--base-url", default=None,
                    help="已运行的工作台地址；给了才测延迟与稳定性")
    ap.add_argument("--n", type=int, default=50, help="延迟采样次数")
    ap.add_argument("--soak-seconds", type=float, default=30.0)
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    out: dict = {"intent": _intent(), "memory": _memory(), "tool_calling": _tools(),
                 "task_success": _tasks(), "atomic_facts": _atomic(),
                 "badcase_library": _badcase_library()}

    if args.base_url:
        url = args.base_url.rstrip("/") + "/healthz"
        out["latency"] = latency.probe_http(url, n=args.n, timeout=20, label="healthz")

        def one():
            op = latency._direct_opener()          # noqa: SLF001 - 同包内的显式无代理开/关
            with op.open(url, timeout=20) as resp:
                resp.read()

        out["soak"] = soak.run(one, duration_s=args.soak_seconds,
                               min_iterations=20, label=f"healthz-{args.soak_seconds}s")
    else:
        out["latency"] = {"contract": latency.CONTRACT, "measured": False,
                          "reason": "未提供 --base-url，本次不测延迟（不补 0）"}
        out["soak"] = {"contract": soak.CONTRACT, "measured": False,
                       "reason": "未提供 --base-url，本次不测稳定性（不补 0）"}

    text = json.dumps(out, ensure_ascii=False, indent=2)
    print(text)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"\n已写入 {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
