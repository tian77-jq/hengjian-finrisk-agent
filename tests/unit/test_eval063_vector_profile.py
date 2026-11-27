"""EVAL-063 单元层：向量通道性质、画像三档、混合召回的作用域与计数。

这些用例只钉**能力边界**，不钉"效果好不好"：
- 向量是哈希向量，不是训练语义模型 —— 跨语言改写召回不到，这是事实，钉住；
- 画像只有 `confirmed_human` 能进提示词，冲突不自动取值；
- 混合召回的向量通道**不得绕过作用域隔离**，且同一批条目只记一次召回。
"""
from __future__ import annotations

import math

import pytest

from finrisk.capability import memory, vector
from finrisk.capability import profile as profile_mod


def _mem(tmp_path):
    return memory.MemoryStore(tmp_path / "m.db")


# --------------------------------------------------------------------------- #
# 向量通道
# --------------------------------------------------------------------------- #
def test_vector_is_unit_length_bounded_and_deterministic():
    text = "交通银行 2024 年三季度营业收入 1234 百万元"
    vec = vector.vectorize(text)
    assert vec, "非空文本必须产出向量"
    assert all(0 <= idx < vector.DIM for idx in vec), "维度必须落在 [0, DIM)"
    norm = math.sqrt(sum(w * w for w in vec.values()))
    assert abs(norm - 1.0) < 1e-9, f"必须 L2 归一化，实际模长 {norm}"
    assert vector.vectorize(text) == vec, "同一文本必须给出同一向量"
    assert vector.vectorize("   ") == {}, "空白文本不应产出向量"


def test_vector_cosine_is_bounded_and_tf_is_sublinear():
    assert abs(vector.similarity("营业收入 1234", "营业收入 1234") - 1.0) < 1e-6
    # 重复不该把相似度放大到越界：词频用 1+ln(tf) 次线性缩放
    doubled = vector.similarity("营业收入", "营业收入 营业收入 营业收入")
    assert 0.9 <= doubled <= 1.0, doubled
    score = vector.similarity("营业收入", "不良贷款率")
    assert -1.0 <= score <= 1.0


def test_vector_does_not_understand_cross_language_or_synonyms():
    """能力边界：零共享字符的改写，余弦恰好为 0——不是 bug，是"不懂语义"。

    这条用测试钉死，防止以后对外写成"已支持语义检索"。
    """
    assert vector.similarity("净利润", "net profit") == 0.0
    # 同一语言里的换述仍要靠查询侧别名表，不靠向量
    assert vector.similarity("净利润", "net profit") < vector.similarity(
        "净利润", "归属净利润")


# --------------------------------------------------------------------------- #
# 混合召回
# --------------------------------------------------------------------------- #
def test_recall_hybrid_exposes_both_channels_and_keeps_bm25_wording(tmp_path):
    with _mem(tmp_path) as s:
        s.remember("交通银行 2024 年三季度营业收入 1234 百万元",
                   kind="fact_anchor", task_id="T1")
        s.remember("统一采用合并报表口径", kind="policy", scope="global")
        out = s.recall_hybrid("三季度营业收入", task_id="T1", k=3)

    assert out["contract"] == memory.HYBRID_CONTRACT
    assert "BM25" in out["explain"], "解释里必须保留 BM25 字样，便于对照旧契约"
    top = out["hits"][0]
    assert "交通银行" in top["text"]
    assert top["channels"]["bm25_rank"] == 1
    assert 0.0 < top["channels"]["cosine"] <= 1.0
    assert out["vector_scanned"] >= 1, "必须如实报告扫了多少条"


def test_recall_hybrid_respects_scope_isolation(tmp_path):
    """向量通道**不得**把别的任务的条目召回进来——这是最危险的一类串味。"""
    with _mem(tmp_path) as s:
        s.remember("交通银行 2024 年三季度营业收入 1234 百万元",
                   kind="fact_anchor", task_id="T-A")
        s.remember("工商银行 2024 年三季度营业收入 999 百万元",
                   kind="fact_anchor", task_id="T-B")
        hits = s.recall_hybrid("三季度营业收入", task_id="T-A", k=5)["hits"]

    texts = [h["text"] for h in hits]
    assert texts, "本任务条目必须能召回"
    assert all("工商银行" not in t for t in texts), texts


def test_recall_hybrid_counts_each_returned_item_once(tmp_path):
    """混合召回内部复用了 BM25 打分；计数必须在最终结果上加一次，不能双计。"""
    with _mem(tmp_path) as s:
        s.remember("交通银行 2024 年三季度营业收入",
                   kind="fact_anchor", task_id="T1")
        before = s.stats()["total_recalls"]
        out = s.recall_hybrid("三季度营业收入", task_id="T1", k=3)
        after = s.stats()["total_recalls"]

    assert out["hits"]
    assert after - before == len(out["hits"])


def test_recall_lexical_contract_still_unchanged(tmp_path):
    """拆出 `_score` 后，`recall` 的对外契约不能变。"""
    with _mem(tmp_path) as s:
        s.remember("交通银行 2024 年三季度营业收入", kind="fact_anchor", task_id="T1")
        out = s.recall("三季度营业收入", task_id="T1")

    assert out["contract"] == memory.CONTRACT
    assert out["hits"] and out["hits"][0]["score"] > 0
    assert out["hits"][0]["matched_terms"], "命中词项必须仍可查"
    assert "BM25" in out["explain"]


# --------------------------------------------------------------------------- #
# 用户画像
# --------------------------------------------------------------------------- #
def test_profile_applied_only_from_confirmed_human(tmp_path):
    with _mem(tmp_path) as s:
        s.remember("优先看营业收入和归母净利润", kind="preference", scope="global",
                   payload={"field": "preferred_metrics",
                            "value": ["营业收入", "归母净利润"],
                            "confirmation": "confirmed_human"})
        s.remember("回答短一点", kind="preference", scope="global",
                   payload={"field": "verbosity", "value": "short",
                            "confirmation": "proposed"})
        prof = profile_mod.build(s)

    assert prof["applied"] == {"preferred_metrics": ["营业收入", "归母净利润"]}
    assert prof["pending"] == {"verbosity": "short"}
    assert prof["counts"]["applied"] == 1 and prof["counts"]["pending"] == 1
    # 提示词只拿 applied；pending 不得出现在 preferred 里
    hints = profile_mod.as_prompt_hints(prof)
    assert hints["preferred"] == {"preferred_metrics": ["营业收入", "归母净利润"]}


def test_profile_conflict_is_reported_not_resolved(tmp_path):
    """同一字段两个已确认值：既不进提示词，也不替用户选一个。"""
    with _mem(tmp_path) as s:
        for value in ("keep_original", "convert_to_yuan"):
            s.remember(f"单位口径 {value}", kind="preference", scope="global",
                       payload={"field": "unit_policy", "value": value,
                                "confirmation": "confirmed_human"})
        prof = profile_mod.build(s)

    assert "unit_policy" not in prof["applied"]
    # 顺序按值排序而非读库顺序：同一秒写入的两条 created_at 相同，
    # 若按读库顺序排会退化成内容哈希，同一份库会给出不同顺序的问题。
    assert prof["conflicted"]["unit_policy"]["values"] == ["convert_to_yuan",
                                                          "keep_original"]
    assert prof["questions"], "冲突必须给出澄清问题"
    assert "单位口径" in prof["questions"][0]
    hints = profile_mod.as_prompt_hints(prof)
    assert "unit_policy" not in hints["preferred"]
    assert hints["unresolved"] == ["单位口径"]


def test_profile_ignores_unlisted_fields_and_missing_value(tmp_path):
    """白名单之外、缺值、缺 field 的条目一律不进画像，并计数留痕。"""
    with _mem(tmp_path) as s:
        s.remember("随便一个字段", kind="preference", scope="global",
                   payload={"field": "favorite_color", "value": "blue",
                            "confirmation": "confirmed_human"})
        s.remember("没有值", kind="preference", scope="global",
                   payload={"field": "verbosity",
                            "confirmation": "confirmed_human"})
        s.remember("没有字段", kind="preference", scope="global",
                   payload={"value": "x", "confirmation": "confirmed_human"})
        prof = profile_mod.build(s)

    assert prof["applied"] == {}
    assert prof["counts"]["ignored"] == 3
    joined = " ".join(item["reason"] for item in prof["ignored"])
    assert "白名单" in joined and "字段值为空" in joined


def test_profile_is_task_scoped_and_skips_expired(tmp_path):
    with _mem(tmp_path) as s:
        s.remember("T-A 的偏好", kind="preference", task_id="T-A",
                   payload={"field": "preferred_metrics", "value": ["营业收入"],
                            "confirmation": "confirmed_human"})
        assert profile_mod.build(s, task_id="T-B")["applied"] == {}
        assert profile_mod.build(s, task_id="T-A")["applied"] == {
            "preferred_metrics": ["营业收入"]}

        s.remember("会过期的偏好", kind="preference", scope="global",
                   payload={"field": "verbosity", "value": "long",
                            "confirmation": "confirmed_human"})
        # 直接把到期时间改到过去，模拟"过期条目不得参与画像"
        s._conn.execute("UPDATE memory_item SET expires_at='2000-01-01T00:00:00'"
                        " WHERE text='会过期的偏好'")
        s._conn.commit()
        assert "verbosity" not in profile_mod.build(s)["applied"]
