"""表格期间解析与行标签归一（BC-012 / BC-013 / BC-014 / BC-016）。

这些都是"文本层明明抽到了字，却因为结构判定把它丢掉"的缺陷，
所以断言只看**结构产物**（列期间、行标签），不看金额。
"""
from __future__ import annotations

from datetime import date

from finrisk.enums import PeriodType
from finrisk.pdf.tables import normalize_label, parse_period


def test_dash_month_range_is_a_ytd_period():
    """“2026年1-6月”：半年报表头最常见的写法，连字符不是“至”（BC-012）。"""
    p = parse_period("2026年1-6月")
    assert p is not None
    assert (p.start, p.end) == (date(2026, 1, 1), date(2026, 6, 30))
    assert p.type is PeriodType.DURATION_YTD


def test_dash_and_cjk_range_agree():
    assert parse_period("2026年1-6月") == parse_period("2026年1月至6月")


def test_dash_range_with_inverted_months_is_rejected():
    """月份倒置不是合法期间，不能被硬凑成一段。"""
    assert parse_period("2026年9-3月") is None


def test_quarter_range_still_works():
    p = parse_period("2025年 7至9月")
    assert p is not None and p.type is PeriodType.DURATION_Q
    assert (p.start, p.end) == (date(2025, 7, 1), date(2025, 9, 30))


def test_instant_date_still_works():
    p = parse_period("2026年 6月30日")
    assert p is not None and p.type is PeriodType.INSTANT
    assert p.end == date(2026, 6, 30)


def test_no_year_no_hint_returns_none():
    """没有年份就不外推——这是原有纪律，不能被新分支破坏。"""
    assert parse_period("1-6月") is None


def test_deduction_label_two_legal_spellings_normalize_equal():
    """证监会口径的“损益后”与“损益的”是同一科目（BC-016）。"""
    a = normalize_label("扣除非经常性损益后的净利润（归属于母公司股东）")
    b = normalize_label("扣除非经常性损益的净利润（归属于母公司股东）")
    assert a == b
    assert a.startswith(normalize_label("扣除非经常性损益的净利润"))


def test_normalize_label_still_strips_sequence_prefix():
    assert normalize_label("（一）营业收入") == "营业收入"
