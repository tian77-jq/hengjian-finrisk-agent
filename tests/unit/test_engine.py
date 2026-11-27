"""确定性计算引擎：状态、原因、期间/单位/主体校验。"""
from datetime import date
from decimal import Decimal

import pytest

from finrisk.calc import engine
from finrisk.enums import CalcReason, CalcStatus, PeriodType, RefKind, UnitCode
from finrisk.errors import InvalidInput


def calc(spec, inputs):
    return engine.evaluate(spec, inputs, task_id="TSK-T")


# --------------------------------------------------------------------------- #
def test_ocf_to_profit_applied(mkinput):
    r = calc("SPEC-001", {"ocf": mkinput("ocf", "212631"), "profit": mkinput("profit", "74262")})
    assert r.status is CalcStatus.APPLIED
    assert r.result == Decimal("2.8633")
    assert r.unit_code is UnitCode.TIMES


def test_zero_denominator(mkinput):
    r = calc("SPEC-001", {"ocf": mkinput("ocf", "100"), "profit": mkinput("profit", "0")})
    assert r.status is CalcStatus.NOT_SUPPORTED
    assert r.reason is CalcReason.ZERO_DENOMINATOR


def test_negative_profit_not_supported(mkinput):
    r = calc("SPEC-001", {"ocf": mkinput("ocf", "100"), "profit": mkinput("profit", "-50")})
    assert r.status is CalcStatus.NOT_SUPPORTED
    assert r.reason is CalcReason.NEGATIVE_BASE


def test_unit_family_mismatch(mkinput):
    r = calc("SPEC-001", {"ocf": mkinput("ocf", "100"),
                          "profit": mkinput("profit", "8.02", unit=UnitCode.PCT)})
    assert r.reason is CalcReason.UNIT_MISMATCH


def test_currency_mismatch(mkinput):
    r = calc("SPEC-001", {"ocf": mkinput("ocf", "100"),
                          "profit": mkinput("profit", "50", currency="USD")})
    assert r.reason is CalcReason.CURRENCY_MISMATCH


def test_entity_mismatch(mkinput):
    r = calc("SPEC-001", {"ocf": mkinput("ocf", "100", entity_id="ENT-A"),
                          "profit": mkinput("profit", "50", entity_id="ENT-B")})
    assert r.reason is CalcReason.ENTITY_MISMATCH


def test_period_mismatch_is_incomparable(mkinput):
    r = calc("SPEC-001", {
        "ocf": mkinput("ocf", "100"),
        "profit": mkinput("profit", "50", start=date(2025, 1, 1), end=date(2025, 9, 30))})
    assert r.reason is CalcReason.INCOMPARABLE


def test_ytd_vs_quarter_not_comparable(mkinput):
    r = calc("SPEC-001", {
        "ocf": mkinput("ocf", "100"),
        "profit": mkinput("profit", "50", ptype=PeriodType.DURATION_Q,
                          start=date(2026, 7, 1), end=date(2026, 9, 30))})
    assert r.reason is CalcReason.INCOMPARABLE


def test_missing_input(mkinput):
    r = calc("SPEC-001", {"ocf": mkinput("ocf", "100")})
    assert r.reason is CalcReason.MISSING_INPUT
    assert "missing_roles" in r.tolerance


def test_nonrecurring_gap(mkinput):
    r = calc("SPEC-002A", {"profit": mkinput("profit", "74262"),
                           "profit_deducted": mkinput("profit_deducted", "73966")})
    assert r.status is CalcStatus.APPLIED
    assert r.result == Decimal("296.00")
    assert r.unit_code is UnitCode.CNY_MM


def test_nonrecurring_ratio(mkinput):
    r = calc("SPEC-002B", {"profit": mkinput("profit", "74262"),
                           "profit_deducted": mkinput("profit_deducted", "73966")})
    assert r.result == Decimal("0.3986")
    assert r.unit_code is UnitCode.PCT


def test_growth_recalc_matches_sample(mkinput):
    r = calc("SPEC-003", {
        "end": mkinput("end", "16476080", ptype=PeriodType.INSTANT,
                       start=date(2026, 9, 30), end=date(2026, 9, 30)),
        "begin": mkinput("begin", "15548388", ptype=PeriodType.INSTANT,
                         start=date(2025, 12, 31), end=date(2025, 12, 31))})
    assert r.status is CalcStatus.APPLIED
    assert r.result == Decimal("5.9665")
    assert abs(r.result - Decimal("5.97")) < Decimal("0.005")


def test_growth_zero_base(mkinput):
    r = calc("SPEC-003", {
        "end": mkinput("end", "100", ptype=PeriodType.INSTANT,
                       start=date(2026, 9, 30), end=date(2026, 9, 30)),
        "begin": mkinput("begin", "0", ptype=PeriodType.INSTANT,
                         start=date(2025, 12, 31), end=date(2025, 12, 31))})
    assert r.reason is CalcReason.ZERO_DENOMINATOR


def test_growth_negative_base(mkinput):
    r = calc("SPEC-003", {
        "end": mkinput("end", "100", ptype=PeriodType.INSTANT,
                       start=date(2026, 9, 30), end=date(2026, 9, 30)),
        "begin": mkinput("begin", "-50", ptype=PeriodType.INSTANT,
                         start=date(2025, 12, 31), end=date(2025, 12, 31))})
    assert r.reason is CalcReason.NEGATIVE_BASE


def test_yoy_consistent_with_direct_prior(mkinput):
    r = calc("SPEC-004", {
        "current": mkinput("current", "215653"),
        "prior_direct": mkinput("prior_direct", "199645",
                                start=date(2025, 1, 1), end=date(2025, 9, 30)),
        "disclosed_yoy": mkinput("disclosed_yoy", "8.02", unit=UnitCode.PCT)})
    assert r.status is CalcStatus.APPLIED
    assert r.result == Decimal("8.0182")
    assert r.tolerance["consistent"] is True
    assert r.tolerance["uses"] == "prior_direct"


def test_yoy_mismatch_blocks(mkinput):
    r = calc("SPEC-004", {
        "current": mkinput("current", "215653"),
        "prior_direct": mkinput("prior_direct", "190000",
                                start=date(2025, 1, 1), end=date(2025, 9, 30)),
        "disclosed_yoy": mkinput("disclosed_yoy", "8.02", unit=UnitCode.PCT)})
    assert r.status is CalcStatus.BLOCKED
    assert r.reason is CalcReason.CONSISTENCY


def test_prior_must_be_direct_fact(mkinput):
    r = calc("SPEC-004", {
        "current": mkinput("current", "215653"),
        "prior_direct": mkinput("prior_direct", "199641.74", kind=RefKind.CALC, rev=None,
                                start=date(2025, 1, 1), end=date(2025, 9, 30)),
        "disclosed_yoy": mkinput("disclosed_yoy", "8.02", unit=UnitCode.PCT)})
    assert r.status is CalcStatus.NOT_SUPPORTED
    assert r.reason is CalcReason.OUT_OF_SCOPE


def test_prior_wrong_year_is_incomparable(mkinput):
    r = calc("SPEC-004", {
        "current": mkinput("current", "215653"),
        "prior_direct": mkinput("prior_direct", "199645",
                                start=date(2024, 1, 1), end=date(2024, 9, 30)),
        "disclosed_yoy": mkinput("disclosed_yoy", "8.02", unit=UnitCode.PCT)})
    assert r.reason is CalcReason.INCOMPARABLE


def test_derived_estimate_and_bound(mkinput):
    r = calc("SPEC-005", {"current": mkinput("current", "215653"),
                          "disclosed_yoy": mkinput("disclosed_yoy", "8.02", unit=UnitCode.PCT)})
    assert r.status is CalcStatus.APPLIED
    assert r.tolerance["is_estimate"] is True
    assert engine.judge_within_bound(r, Decimal("199645")) is True
    assert engine.judge_within_bound(r, Decimal("190000")) is False


def test_calc_id_changes_when_revision_changes(mkinput):
    a = calc("SPEC-001", {"ocf": mkinput("ocf", "100", rev=1),
                          "profit": mkinput("profit", "50", rev=1)})
    b = calc("SPEC-001", {"ocf": mkinput("ocf", "100", rev=2),
                          "profit": mkinput("profit", "50", rev=1)})
    assert a.calc_id != b.calc_id


def test_fact_input_requires_explicit_revision():
    with pytest.raises(InvalidInput):
        engine.make_fact_input(role="x", fact_id="F1", revision_no=None, value=Decimal("1"),
                               unit_code=UnitCode.CNY_MM, currency="CNY", entity_id="E",
                               period_start=date(2026, 1, 1), period_end=date(2026, 9, 30),
                               period_type=PeriodType.DURATION_YTD)


def test_determinism(mkinput):
    args = {"ocf": mkinput("ocf", "212631"), "profit": mkinput("profit", "74262")}
    assert calc("SPEC-001", args).result == calc("SPEC-001", args).result
