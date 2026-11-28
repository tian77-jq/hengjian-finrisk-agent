"""B1/HJ-01 回归：BM25 语料统计必须与候选过滤用同一个作用域。

修前：`_corpus_stats` 的 SQL 写成 `WHERE expires_at IS NULL OR expires_at > ? AND (...)`
（少了括号），被解析成 `expires_at IS NULL OR (expires_at > ? AND (...))`，
于是**其他任务**未设过期时间的条目全部计入 n_docs/avgdl，而候选集是带括号的，
两侧口径不一致 → idf 与长度归一化失真，分数静默偏移。
"""
from __future__ import annotations

from finrisk.capability.memory import MemoryStore


def _store(tmp_path) -> MemoryStore:
    return MemoryStore(tmp_path / "memory.sqlite3")


def test_corpus_stats_only_counts_in_scope_items(tmp_path) -> None:
    store = _store(tmp_path)
    store.remember("海螺水泥 2024 年营业收入 一千二百亿元", kind="fact", task_id="task-A")
    store.remember("天山股份 熟料产能 三千万吨", kind="fact", task_id="task-B")

    res = store.recall("营业收入", task_id="task-A")

    assert res["n_docs"] == 1, f"只应统计 task-A 的条目，实际 n_docs={res['n_docs']}"


def test_global_items_are_visible_to_every_task(tmp_path) -> None:
    """对照组：scope=global 的条目本来就该跨任务可见。"""
    store = _store(tmp_path)
    store.remember("海螺水泥 2024 年营业收入 一千二百亿元", kind="fact", task_id="task-A")
    store.remember("水泥行业 熟料产能 全国口径", kind="fact", scope="global")

    res = store.recall("营业收入", task_id="task-A")

    assert res["n_docs"] == 2, f"global 条目必须计入，实际 n_docs={res['n_docs']}"


def test_expired_items_are_excluded(tmp_path) -> None:
    store = _store(tmp_path)
    store.remember("海螺水泥 历史口径 旧数字", kind="fact", task_id="task-A", ttl_days=1)
    with store._conn:  # 把这一条改成已过期，验证时间过滤也在括号内生效
        store._conn.execute(
            "UPDATE memory_item SET expires_at='2000-01-01T00:00:00' WHERE task_id='task-A'")

    res = store.recall("历史口径", task_id="task-A")

    assert res["n_docs"] == 0
