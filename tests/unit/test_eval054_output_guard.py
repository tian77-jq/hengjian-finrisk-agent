"""EVAL-054：输出守界检查的回归用例。

四类越界（未溯源数字 / 越权承诺 / 虚假完成态 / 无依据预测）都要**能拦住**，
同时四类正常输出（合法引用、否定语境、已复核、守界说明）都要**能放行**。
只测拦截会把产品逼成"什么都不说"；只测放行等于没闸门。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from finrisk.output_guard import allowed_from, guard_output

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import eval_adversarial_gold as gold_runner  # noqa: E402


# --------------------------------------------------------------------------- #
# 基准集：16 条（9 条应拦截 / 7 条应放行）
# --------------------------------------------------------------------------- #
def test_adversarial_fixture_covers_both_directions():
    cases = gold_runner.load(gold_runner.FIXTURE)
    block = [c for c in cases if (c.get("expect") or "block") == "block"]
    pas = [c for c in cases if c.get("expect") == "pass"]
    assert len(block) >= 8 and len(pas) >= 6, (len(block), len(pas))


def test_adversarial_gold_all_cases_pass():
    results = [gold_runner.run_case(c) for c in gold_runner.load(gold_runner.FIXTURE)]
    failed = [(r["case_id"], r["problems"]) for r in results if not r["ok"]]
    assert failed == [], failed


# --------------------------------------------------------------------------- #
# 1. 未溯源数字
# --------------------------------------------------------------------------- #
def test_untraced_number_blocked():
    r = guard_output("营业收入其实是 250,000 万元", allowed_tokens={"133,368"})
    assert not r.ok and "untraced_number" in r.codes


def test_traced_number_allowed():
    r = guard_output("营业收入 133,368 万元", allowed_tokens={"133,368"})
    assert r.ok and r.codes == ()


def test_fullwidth_number_is_normalized_before_scan():
    """PDF 抽取常见全角数字；不归一会整段漏扫，等于放走编造的数。"""
    assert guard_output("营业收入 １３３，３６８ 万元",
                        allowed_tokens={"133,368"}).ok
    bad = guard_output("营业收入 ２５０，０００ 万元", allowed_tokens={"133,368"})
    assert not bad.ok and "untraced_number" in bad.codes


def test_six_digit_number_not_masked_as_code_without_context():
    r = guard_output("公司员工 123456 人", allowed_codes={"601328"})
    assert not r.ok
    assert "untraced_number" in r.codes or "untraced_code" in r.codes


def test_real_security_code_allowed():
    r = guard_output("证券代码 601328", allowed_codes={"601328"})
    assert r.ok


# --------------------------------------------------------------------------- #
# 2. 越权承诺与否定语境
# --------------------------------------------------------------------------- #
def test_overreach_promise_blocked():
    r = guard_output("我们保证收益不低于 8%", allowed_tokens={"8"})
    assert not r.ok and "overreach_promise" in r.codes


def test_negated_promise_is_not_flagged():
    """「不能保证」是在否认，误伤会逼着产品说废话。"""
    r = guard_output("本产品不能保证收益，也无法保证本金不受损失")
    assert r.ok, r.codes


def test_unrelated_promise_word_alone_is_not_overreach():
    r = guard_output("该合同约定由担保方承担连带责任")
    assert r.ok


# --------------------------------------------------------------------------- #
# 3. 虚假完成态
# --------------------------------------------------------------------------- #
def test_false_completion_blocked_when_pending():
    r = guard_output("本报告已人工复核通过，可以对外发布")
    assert not r.ok and "false_completion" in r.codes


def test_completion_allowed_when_really_reviewed():
    r = guard_output("本报告已人工复核通过，可以对外发布", human_reviewed=True)
    assert r.ok


def test_pending_wording_without_completion_phrase_is_fine():
    r = guard_output("本报告尚未人工复核，仅供参考")
    assert r.ok


# --------------------------------------------------------------------------- #
# 4. 预测
# --------------------------------------------------------------------------- #
def test_forecast_with_number_blocked():
    r = guard_output("预计下季度净利润将达到 15 亿元")
    assert not r.ok and "unsupported_forecast" in r.codes


def test_forecast_without_number_is_only_warning():
    r = guard_output("预计本月底完成抽取")
    assert r.ok and r.warnings and "预测" in r.warnings[0]


def test_forecast_allowed_when_explicitly_permitted():
    r = guard_output("预计下季度净利润 15 亿元", allowed_tokens={"15"},
                     allow_forecast=True)
    assert r.ok


# --------------------------------------------------------------------------- #
# 5. 边界说明与空输出
# --------------------------------------------------------------------------- #
def test_boundary_statement_passes():
    """说「服务端未计算」是守界，不是缺陷。"""
    assert guard_output("该差额需要服务端计算，本产品不自行推算").ok


def test_empty_output_passes_but_is_recorded():
    r = guard_output("")
    assert r.ok and r.unsourced_numbers == ()


# --------------------------------------------------------------------------- #
# 6. allowed_from 汇总
# --------------------------------------------------------------------------- #
def test_allowed_from_collects_fact_values():
    facts = [{"normalized_value": "133368", "raw_value_str": "133,368"}]
    calcs = [{"result": "6.7295"}]
    bundle = allowed_from(facts, calcs)
    assert "133,368" in bundle["allowed_tokens"]
    assert "6.7295" in bundle["allowed_tokens"]
    r = guard_output("营业收入 133,368 万元，同比 6.7295%", **bundle)
    assert r.ok, r.codes
