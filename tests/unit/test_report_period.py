"""报告期推断（BC-010）单测：唯一才认、冲突报错、找不到报错。

纪律：本模块是 fail-closed 的——**宁可不抽，也不默认一个期间**。
"""
from __future__ import annotations

from datetime import date

import pytest

from finrisk.extract.reportperiod import (ReportPeriodError, cross_check,
                                          infer_report_period)

COVER_A = """股票代码：601328股票简称：交通银行
交通银行股份有限公司
2026年第三季度报告
交通银行股份有限公司（以下简称“交通银行”或“本行”）董事会及全体董事保证本
公告内容不存在任何虚假记载、误导性陈述或者重大遗漏。
本行第十一届董事会第十次会议于2026年10月30日审议批准了本行及
附属公司（“本集团”）2026年第三季度报告。"""

COVER_B = """公司代码：601328公司简称：交通银行
交通银行股份有限公司
2026年半年度报告"""


def test_q3_report_period():
    p = infer_report_period([COVER_A])
    assert (p.year, p.kind) == (2026, "q3")
    assert (p.start, p.end) == (date(2026, 1, 1), date(2026, 9, 30))
    assert "2026年第三季度报告" in p.evidence


def test_half_year_report_period():
    p = infer_report_period([COVER_B])
    assert (p.year, p.kind) == (2026, "h1")
    assert (p.start, p.end) == (date(2026, 1, 1), date(2026, 6, 30))


def test_q3_2025_not_forced_to_2026():
    """同一版式的 2025 年三季报必须推断成 2025，不能被默认年份覆盖。"""
    p = infer_report_period([COVER_A.replace("2026", "2025")])
    assert (p.year, p.end) == (2025, date(2025, 9, 30))


def test_repeated_mention_of_same_period_is_not_a_conflict():
    """封面正文里重复提到同一报告期，只是同一事实，不算冲突。"""
    p = infer_report_period([COVER_A])
    assert p.kind == "q3"


def test_missing_title_raises_instead_of_defaulting():
    with pytest.raises(ReportPeriodError):
        infer_report_period(["某某股份有限公司\n2026年第三季度财务数据摘要"])


def test_empty_document_raises():
    with pytest.raises(ReportPeriodError):
        infer_report_period([])


def test_conflicting_periods_raise():
    text = "交通银行股份有限公司\n2026年第三季度报告\n详见 2025年半年度报告"
    with pytest.raises(ReportPeriodError) as exc:
        infer_report_period([text])
    assert "冲突" in str(exc.value)


def test_only_first_pages_are_scanned():
    """正文深处引用历史年报，不能盖过封面标题。"""
    pages = [COVER_A, "目录", "一、重要提示"] + ["2024年年度报告"] * 5
    p = infer_report_period(pages)
    assert (p.year, p.kind) == (2026, "q3")


def test_cross_check_accepts_matching_end():
    p = infer_report_period([COVER_A])
    assert cross_check(p, [date(2026, 9, 30), date(2025, 12, 31)]) is None


def test_cross_check_reports_mismatch():
    p = infer_report_period([COVER_A])
    why = cross_check(p, [date(2026, 6, 30)])
    assert why is not None and "2026-09-30" in why


def test_cross_check_without_any_table_period_is_a_failure():
    """没有任何带期间的表格列时，标题期间缺少内容佐证，必须报出来。"""
    p = infer_report_period([COVER_A])
    assert cross_check(p, []) is not None
