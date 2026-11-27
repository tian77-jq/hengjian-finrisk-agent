"""记忆召回的固定基准：同一语料、同一批查询，开/关同义扩展各跑一遍。

为什么要有这个工具
------------------
"记忆能力提升了"这句话必须有可复跑的数字支撑，且**改前改后同一基准**。
这里把语料写死在脚本里（12 条），查询写进 `tests/fixtures/memory_gold_v1.jsonl`，
输出 recall@1 / recall@3 / MRR / 跨任务串味条数。

口径边界（写进报告必须原样带上）
--------------------------------
- 语料与查询都是**实现者自建**，规模小、由实现者标注，存在作者偏差；
  同义扩展表也是照着领域简称整理的，**指标不可外推到真实用户流量**。
- 关掉扩展（`--no-expand`）那一组用来证明"提升来自扩展还是来自噪声"，
  两组都必须报，不能只报高的那一组。
- 串味（cross_task_leak）单独记：召回把别的任务的条目带出来，属于越权读取，
  就算 recall 更高也是缺陷。

用法：
    python tools/eval_memory_recall.py            # 两组都跑，写 var/eval053/memory-recall.json
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finrisk.capability.memory import MemoryStore  # noqa: E402

GOLD = ROOT / "tests" / "fixtures" / "memory_gold_v1.jsonl"

#: (自建语料 id, 作用域, 任务, 类型, 文本)
CORPUS = (
    ("T1-REV", "task", "T1", "fact_anchor", "交通银行2026年前三季度营业收入 133,368 百万元"),
    ("T1-NP", "task", "T1", "fact_anchor", "交通银行2026年前三季度归母净利润 68,942 百万元"),
    ("T1-NPL", "task", "T1", "fact_anchor", "交通银行2026年前三季度不良贷款率 1.32%"),
    ("T1-COVER", "task", "T1", "fact_anchor", "交通银行2026年前三季度拨备覆盖率 245.6%"),
    ("T1-NIM", "task", "T1", "fact_anchor", "交通银行2026年前三季度净息差 1.28%"),
    ("T1-OCF", "task", "T1", "fact_anchor", "交通银行2026年前三季度经营活动现金流量净额 210,345 百万元"),
    ("T2-REV", "task", "T2", "fact_anchor", "招商银行2025年营业收入 339,123 百万元"),
    ("T2-NP", "task", "T2", "fact_anchor", "招商银行2025年归母净利润 148,391 百万元"),
    ("T2-EPS", "task", "T2", "fact_anchor", "招商银行2025年基本每股收益 5.61 元/股"),
    ("T3-POLICY", "task", "T3", "decision", "上一轮复核结论：营业收入口径采用合并报表，不含少数股东权益"),
    ("T3-RECLASS", "task", "T3", "decision", "上一轮复核结论：同业存放款项重分类为拆出资金"),
    ("G-UNIT", "global", None, "policy", "全局口径：金额单位统一为人民币百万元"),
    ("G-PERIOD", "global", None, "policy", "全局口径：期间以报告期末日为准"),
)


def load_queries(path: Path = GOLD) -> list[dict]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            rows.append(json.loads(line))
    return rows


def build(path: Path) -> dict[str, str]:
    """按语料建库，返回 期望 id → 实际 item_id。"""
    mapping: dict[str, str] = {}
    with MemoryStore(path) as store:
        for label, scope, task, kind, text in CORPUS:
            mapping[label] = store.remember(text, kind=kind, scope=scope,
                                            task_id=task, source="fixture")
    return mapping


def run(expand: bool) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "memory.sqlite"
        mapping = build(db)
        rows = load_queries()
        top1 = top3 = 0
        rr = 0.0
        leaks: list[dict] = []
        detail: list[dict] = []
        with MemoryStore(db) as store:
            for row in rows:
                expected = mapping[row["expect"]]
                got = store.recall(row["query"], task_id=row["task_id"], k=3,
                                   expand=expand)
                ids = [h["item_id"] for h in got["hits"]]
                rank = ids.index(expected) + 1 if expected in ids else None
                top1 += 1 if rank == 1 else 0
                top3 += 1 if rank and rank <= 3 else 0
                rr += (1.0 / rank) if rank else 0.0
                for hit in got["hits"]:
                    if hit["scope"] == "task" and hit["task_id"] != row["task_id"]:
                        leaks.append({"query_id": row["id"], "leaked_item": hit["item_id"],
                                      "leaked_task": hit["task_id"]})
                detail.append({"query_id": row["id"], "query": row["query"],
                               "split": row["split"], "expected": row["expect"],
                               "expanded": got.get("expansions") or [],
                               "rank": rank,
                               "top": [h["text"][:28] for h in got["hits"]]})
    n = len(rows)
    return {
        "expand": expand, "n_queries": n, "corpus_items": len(CORPUS),
        "recall_at_1": round(top1 / n, 4), "recall_at_3": round(top3 / n, 4),
        "mrr": round(rr / n, 4), "cross_task_leaks": len(leaks),
        "leak_detail": leaks, "detail": detail,
        "boundary": ("自建小语料 + 实现者标注查询；同义扩展表按领域简称整理；"
                     "指标不可外推到真实用户流量"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "var" / "eval053" / "memory-recall.json"))
    ap.add_argument("--no-expand", action="store_true", help="只跑关闭扩展的一组")
    args = ap.parse_args()

    report = {"contract": "memory-recall-bench-v1"}
    if args.no_expand:
        report["without_expansion"] = run(False)
    else:
        report["without_expansion"] = run(False)
        report["with_expansion"] = run(True)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    for key in ("without_expansion", "with_expansion"):
        if key in report:
            d = report[key]
            print(f"{key:20s} recall@1={d['recall_at_1']:.4f} "
                  f"recall@3={d['recall_at_3']:.4f} mrr={d['mrr']:.4f} "
                  f"leaks={d['cross_task_leaks']}")
    print(f"written {out}")
    # 串味是缺陷，不是指标；有串味直接非零退出。
    groups = [report[k] for k in ("without_expansion", "with_expansion") if k in report]
    return 1 if any(g["cross_task_leaks"] for g in groups) else 0


if __name__ == "__main__":
    raise SystemExit(main())
