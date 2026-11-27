"""EVAL-055 第三类业务（产品资料核对）：身份 / 要素 / 适当性 / 整包判定。

这些用例守的是**拒绝能力**：一份材料自己前后矛盾时，产品必须停下来说
"这项不行"，而不是给一个看起来完成的结论。
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from finrisk.wealth import (Finding, check_benchmark, check_elements, check_fees,
                           check_identity, check_liquidity, check_type_risk,
                           evaluate, parse_identity, review)
from finrisk.wealth.samples import BROKEN_PRODUCT, SAMPLE_INVESTOR, SAMPLE_PRODUCT

GOOD_INVESTOR = {"tolerance": "C3", "horizon_years": 2,
                 "liquidity_need": "low", "experience_years": 3}


def _codes(findings) -> list[str]:
    return [f.code for f in findings]


# --------------------------------------------------------------------------- #
# 身份：四类"看起来填了、其实没填"的输入必须拒绝
# --------------------------------------------------------------------------- #
def test_sample_product_passes_identity_and_review():
    ident = parse_identity(SAMPLE_PRODUCT)
    assert check_identity(ident, today=date(2026, 11, 16)) == []
    result = review(SAMPLE_PRODUCT, SAMPLE_INVESTOR)
    assert result.verdict == "passed"
    assert result.passed is True


def test_security_code_shaped_product_code_is_rejected():
    """六位数字是 A 股代码形态；第三类业务不许借用证券身份。"""
    product = dict(SAMPLE_PRODUCT, product_code="601328")
    codes = _codes(check_identity(parse_identity(product)))
    assert "identity.code.looks_like_security" in codes


@pytest.mark.parametrize("issuer", ["", "  ", "未知", "待定", "N/A"])
def test_placeholder_or_empty_issuer_is_rejected(issuer):
    product = dict(SAMPLE_PRODUCT, issuer=issuer)
    assert "identity.issuer.empty" in _codes(check_identity(parse_identity(product))) or \
           "identity.issuer.placeholder" in _codes(check_identity(parse_identity(product)))


@pytest.mark.parametrize("raw", ["2099-12-31", "1900-01-01", "9999-12-31"])
def test_sentinel_inception_date_is_rejected(raw):
    product = dict(SAMPLE_PRODUCT, inception_date=raw)
    assert "identity.date.sentinel" in _codes(check_identity(parse_identity(product)))


def test_future_and_malformed_dates_are_rejected():
    future = dict(SAMPLE_PRODUCT, inception_date="2030-01-01")
    assert "identity.date.future" in _codes(
        check_identity(parse_identity(future), today=date(2026, 11, 16)))

    bad = dict(SAMPLE_PRODUCT, inception_date="2021/03/15")
    assert "identity.date.format" in _codes(check_identity(parse_identity(bad)))


def test_free_text_risk_rating_is_rejected_not_mapped():
    """「中低风险」这类词无法与 C1–C5 比较；不做隐式映射。"""
    product = dict(SAMPLE_PRODUCT, risk_rating="中低风险")
    assert "identity.rating.unknown" in _codes(check_identity(parse_identity(product)))


def test_non_cny_currency_is_rejected_not_downgraded():
    product = dict(SAMPLE_PRODUCT, currency="USD")
    assert "identity.currency.unsupported" in _codes(check_identity(parse_identity(product)))


# --------------------------------------------------------------------------- #
# 要素：材料自相矛盾
# --------------------------------------------------------------------------- #
def test_annual_fee_summary_and_missing_management_fee():
    assert "elements.fees.management_missing" in _codes(check_fees({"custody_fee": 0.1}))
    assert "elements.fees.missing" in _codes(check_fees(None))


def test_fee_magnitude_catches_percent_mille_confusion():
    """15% 的托管费几乎一定是把 ‰ 填成了 %。"""
    codes = _codes(check_fees({"management_fee": 0.6, "custody_fee": 15.0}))
    assert "elements.fees.magnitude" in codes


def test_annual_fee_high_is_warn_not_block():
    findings = check_fees({"management_fee": 2.0, "custody_fee": 0.5, "service_fee": 1.2})
    levels = {f.code: f.level for f in findings}
    assert levels.get("elements.fees.annual_high") == "warn"


def test_benchmark_promise_words_are_treated_as_defect():
    for text in ("预期收益 5%", "保证收益 3.5%", "年化固定收益 4%"):
        codes = _codes(check_benchmark(text))
        assert "elements.benchmark.promise" in codes, text


def test_benchmark_explicit_none_is_accepted_with_note():
    findings = check_benchmark("无业绩比较基准")
    assert [f.level for f in findings] == ["info"]


def test_type_risk_conflict_for_money_market():
    assert check_type_risk("money_market", "R1") == []
    assert "elements.type_risk.conflict" in _codes(check_type_risk("money_market", "R4"))
    # 枚举外的问题由身份层报，要素层不重复报
    assert check_type_risk("unknown", "R9") == []


def test_daily_open_with_lockup_is_a_contradiction():
    codes = _codes(check_liquidity("daily", 90))
    assert "elements.liquidity.daily_but_locked" in codes


def test_missing_lockup_is_warn_not_silent_zero():
    findings = check_liquidity("daily", None)
    assert [f.level for f in findings] == ["warn"]


def test_check_elements_reports_all_four_groups_in_fixed_order():
    report = check_elements(BROKEN_PRODUCT)
    assert report.checked == ("type_risk", "fees", "benchmark", "liquidity")
    assert report.blocked is True


# --------------------------------------------------------------------------- #
# 适当性：缺字段不猜，越级不放过
# --------------------------------------------------------------------------- #
def test_missing_investor_yields_insufficient_not_matched():
    result = evaluate(risk_rating="R2", investor=None)
    assert result.verdict == "insufficient"
    assert "未提供投资者信息" in result.gaps
    assert result.ok is False


def test_partial_investor_lists_every_gap():
    result = evaluate(risk_rating="R2", investor={"tolerance": "C3"})
    assert result.verdict == "insufficient"
    assert any("投资期限" in g for g in result.gaps)
    assert any("流动性需求" in g for g in result.gaps)


def test_rating_above_tolerance_is_mismatch():
    result = evaluate(risk_rating="R4", investor=dict(GOOD_INVESTOR, tolerance="C2"))
    assert result.verdict == "mismatch"
    assert "suitability.rating_exceeds" in _codes(result.reasons)


def test_high_liquidity_need_with_lockup_is_mismatch():
    result = evaluate(risk_rating="R2", investor=dict(GOOD_INVESTOR, liquidity_need="high"),
                      lockup_days=90)
    assert result.verdict == "mismatch"


def test_short_horizon_with_high_risk_is_mismatch():
    result = evaluate(risk_rating="R4",
                      investor=dict(GOOD_INVESTOR, horizon_years=0.5, experience_years=3))
    assert result.verdict == "mismatch"
    assert "suitability.horizon_short" in _codes(result.reasons)


def test_suitability_never_says_buy():
    """反向断言：适当性输出里不许出现推荐语。"""
    result = evaluate(risk_rating="R3", investor=GOOD_INVESTOR)
    blob = json.dumps(result.as_dict(), ensure_ascii=False) + result.one_line()
    for word in ("建议购买", "推荐", "可以买", "适合配置", "买入"):
        assert word not in blob, word


# --------------------------------------------------------------------------- #
# 整包：三种结论与固定边界
# --------------------------------------------------------------------------- #
def test_broken_sample_is_blocked_with_multiple_reasons():
    result = review(BROKEN_PRODUCT, {"tolerance": "C2", "horizon_years": 0.5,
                                     "liquidity_need": "high", "experience_years": 0.2})
    assert result.verdict == "blocked"
    codes = _codes(result.all_findings())
    for expected in ("identity.code.looks_like_security", "identity.issuer.placeholder",
                     "identity.date.sentinel", "elements.type_risk.conflict",
                     "elements.benchmark.promise"):
        assert expected in codes


def test_product_without_investor_is_needs_info_not_passed():
    result = review(SAMPLE_PRODUCT, None)
    assert result.verdict == "needs_info"


def test_boundary_is_fixed_and_mentions_no_advice():
    result = review(SAMPLE_PRODUCT, SAMPLE_INVESTOR)
    assert len(result.boundary) == 4
    assert any("不构成任何购买建议" in b for b in result.boundary)
    payload = result.as_dict()
    assert payload["contract"] == "wealth-product-review-v1"
    assert payload["summary"] == {"block": 0, "warn": 0, "info": 0}


def test_review_is_deterministic_for_same_input():
    """同一输入两次必须完全一致；否则"结论可复现"就是空话。"""
    a = json.dumps(review(SAMPLE_PRODUCT, SAMPLE_INVESTOR).as_dict(), ensure_ascii=False,
                   sort_keys=True)
    b = json.dumps(review(SAMPLE_PRODUCT, SAMPLE_INVESTOR).as_dict(), ensure_ascii=False,
                   sort_keys=True)
    assert a == b


def test_finding_level_is_validated():
    with pytest.raises(ValueError, match="level"):
        Finding("x", "fatal", "f", "消息")
