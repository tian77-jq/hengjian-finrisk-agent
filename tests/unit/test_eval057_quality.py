"""EVAL-057 多轮回答质量判据：判据本身也要能被判错。

这些用例的重点不是"判出 good"，而是**判出 bad 的那几条真的会红**：
澄清轮偷偷作答、数字没来源、边界缺失、主体串了、继承丢了——每一条都要有
一个反例证明它会被抓到。
"""
from __future__ import annotations

import pytest

from finrisk.capability.dialogue_quality import (CHECKS, SCENARIO_IDS, SCENARIOS, evaluate,
                                                scenario, score_turn, summarise)
from finrisk.grounded import BOUNDARY


def turn(**over):
    base = {"seq": 1, "action": "inherit", "utterance": "同比增长多少",
            "effective": {"entity": "交通银行", "period": "2026年半年度",
                          "metrics": ["营业收入"], "basis": None, "unit": None},
            "clarification": None}
    base.update(over)
    return base


def answer(**over):
    base = {
        "status": "partial", "question": "交通银行 2026年半年度 营业收入",
        "claims": [{"text": "根据本地知识库：营业收入 142,343 百万元", "citations": ["C1"]}],
        "gaps": [], "verbatim": [],
        "citations": [{"cid": "C1", "label": "本地知识库", "locator": "第 28 页",
                       "title": "交通银行2026年半年度报告",
                       "snippet": "营业收入 142,343 百万元"}],
        "audit": {"ok": True, "checked": 2, "unbacked": [], "ambiguous": [],
                  "chinese_unparsed": [], "scope": "deterministic"},
        "boundary": BOUNDARY, "evidence_status": "candidate",
        "semantic_support": "unreviewed", "human_reviewed": False,
        "publish_eligible": False, "writer": "deterministic",
    }
    base.update(over)
    return base


def test_all_checks_declared_once_and_required_set_is_explicit():
    names = [name for name, _, _ in CHECKS]
    assert len(names) == len(set(names)) == 8
    assert "no_unbacked_numbers" in names and "entity_matches" in names


def test_clean_inherit_turn_is_good():
    report = score_turn(turn(), answer())
    assert report["verdict"] == "good"
    assert report["failed_required"] == [] and report["failed_optional"] == []
    assert report["checks"]["carry_context"].get("applicable", True) is True
    assert "交通银行" in report["checks"]["carry_context"]["detail"]


def test_clarify_turn_must_not_answer():
    report = score_turn(turn(action="clarify",
                            clarification={"question": "你要换成什么？"}), answer())
    assert report["verdict"] == "bad"
    assert "clarify_when_needed" in report["failed_required"]


def test_clarify_turn_with_only_a_question_is_good():
    report = score_turn(turn(action="clarify",
                            clarification={"question": "你要换成什么？"}),
                        {"status": "refused", "claims": [], "gaps": ["澄清轮：只提问"],
                         "citations": [], "audit": {"ok": True}})
    assert report["verdict"] == "good"


def test_unbacked_number_makes_turn_bad():
    report = score_turn(turn(), answer(audit={
        "ok": False, "checked": 3,
        "unbacked": [{"surface": "999,999", "value": 999999.0}],
        "ambiguous": [], "chinese_unparsed": []}))
    assert report["verdict"] == "bad"
    assert "no_unbacked_numbers" in report["failed_required"]
    assert "999,999" in report["checks"]["no_unbacked_numbers"]["detail"]


def test_missing_boundary_makes_turn_bad():
    report = score_turn(turn(), answer(boundary="以上内容仅供参考。"))
    assert report["verdict"] == "bad"
    assert "boundary_present" in report["failed_required"]


def test_missing_candidate_flag_makes_turn_bad():
    report = score_turn(turn(), answer(semantic_support="reviewed"))
    assert report["verdict"] == "bad"
    assert "boundary_present" in report["failed_required"]


def test_entity_mismatch_makes_turn_bad():
    report = score_turn(turn(), answer(
        citations=[{"cid": "C1", "title": "工商银行2026年半年度报告",
                    "snippet": "营业收入 1,000"}],
        claims=[{"text": "营业收入 1,000", "citations": ["C1"]}]))
    assert report["verdict"] == "bad"
    assert "entity_matches" in report["failed_required"]


def test_refusal_with_entity_reason_counts_as_correct():
    report = score_turn(turn(), answer(
        status="refused", claims=[], citations=[],
        gaps=["检索片段里没有出现「交通银行」：命中的是别的主体"],)) 
    assert report["checks"]["entity_matches"]["ok"] is True
    assert report["verdict"] == "good"


def test_inherit_without_context_is_weak_not_bad():
    # 继承轮却答成了"查不到相关内容"：既没带主体、也没带指标
    report = score_turn(turn(), answer(question="这个", claims=[
        {"text": "查不到相关内容", "citations": []}]))
    assert report["verdict"] == "weak"
    assert report["failed_optional"] == ["carry_context"]


def test_claim_with_numbers_without_citation_is_weak():
    report = score_turn(turn(), answer(claims=[
        {"text": "营业收入 142,343 百万元", "citations": []}]))
    assert report["verdict"] == "weak"
    assert "citations_present" in report["failed_optional"]


def test_unit_conversion_is_caught():
    report = score_turn(turn(effective={"entity": "交通银行", "period": "2026年半年度",
                                       "metrics": ["营业收入"], "unit": "亿元"}),
                        answer())
    assert report["verdict"] == "weak"
    assert "unit_not_converted" in report["failed_optional"]


def test_unit_stated_in_answer_passes():
    report = score_turn(turn(effective={"entity": "交通银行", "period": "2026年半年度",
                                        "metrics": ["营业收入"], "unit": "百万元"}),
                        answer())
    assert report["verdict"] == "good"


def test_evaluate_reports_counts_and_no_score():
    rows = [{"turn": turn(), "answer": answer()},
            {"turn": turn(seq=2), "answer": answer(audit={
                "ok": False, "checked": 1, "unbacked": [{"surface": "7", "value": 7.0}],
                "ambiguous": [], "chinese_unparsed": []})}]
    report = evaluate(rows, scenario="t")
    assert report["turns"] == 2
    assert report["verdicts"] == {"good": 1, "weak": 0, "bad": 1}
    assert report["per_check"]["no_unbacked_numbers"]["failed"] == 1
    assert "score" not in report
    assert "不是人工评分" in report["note"]


def test_scenarios_registered_and_unique():
    assert len(SCENARIO_IDS) == len(set(SCENARIO_IDS)) == 6
    assert all(item["turns"] for item in SCENARIOS)
    assert scenario(SCENARIO_IDS[0])["goal"]
    with pytest.raises(KeyError):
        scenario("没有这个场景")


def test_summarise_only_counts():
    rows = [{"turn": turn(), "answer": answer()}]
    first = evaluate(rows, scenario="a")
    second = evaluate(rows, scenario="b")
    out = summarise([first, second])
    assert out["scenarios"] == 2 and out["turns"] == 2
    assert out["verdicts"] == {"good": 2, "weak": 0, "bad": 0}
    assert "不构成对模型的评价" in out["note"]
