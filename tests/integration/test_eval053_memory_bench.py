"""EVAL-053：记忆召回基准进 CI（防止"改坏了没人发现"）。

口径：语料与查询都是实现者自建的小样本，这里只断言**单调性**（开扩展不差于
关扩展）与**不串任务**，不把"召回率多少"写死成产品能力。
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "eval_memory_recall", ROOT / "tools" / "eval_memory_recall.py")
_mem_bench = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mem_bench)


def test_memory_bench_fixture_is_nontrivial():
    rows = _mem_bench.load_queries()
    assert len(rows) >= 10, "基准少于 10 条不足以说明问题"
    assert {r["split"] for r in rows} >= {"alias", "exact", "global", "isolation"}


def test_expansion_never_makes_recall_worse_and_never_leaks():
    narrow = _mem_bench.run(expand=False)
    wide = _mem_bench.run(expand=True)
    assert wide["recall_at_3"] >= narrow["recall_at_3"], (narrow, wide)
    assert wide["cross_task_leaks"] == 0, wide["leak_detail"]
    assert narrow["cross_task_leaks"] == 0, narrow["leak_detail"]
