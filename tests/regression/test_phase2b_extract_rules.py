"""Phase 2B：抽取层规则的两条纠偏（把样例特征当业务约束 → 只保留结构判定）。

这两条缺口在真实样例上**不是**入口级现象（样例里单季值本来就不等于累计值，
营业收入也确实有两处披露），所以用**被测规则原文**做回归：

- `pipeline._cross_checks` 收到"单季值恰好等于累计值"的报告时，不得判错；
- 只把一处披露的表格交给它时，不得报告"跨表核验通过"。

正向对照（两处披露确实参与）放在 `tests/cli/test_phase2b_gaps.py` 的 CLI 层。
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from finrisk.extract import extract_report
from finrisk.extract import pipeline
from finrisk.extract.spec import period_context
from finrisk.extract.verify import disclosure_checks, run_plan
from finrisk.pdf.objects import PdfDocument
from finrisk.pdf.tables import find_tables
from finrisk.pdf.text import extract_page
from finrisk.extract.persist import persist_report
from finrisk.service import Workspace

PDF = Path(r"D:\Financial Agent\ECV2026-财报核验风险线索Agent\data\601328_2026Q3.pdf")
START, END = date(2026, 1, 1), date(2026, 9, 30)


@pytest.fixture(scope="session")
def pdf_bytes() -> bytes:
    assert PDF.exists(), f"样本 PDF 不存在：{PDF}"
    return PDF.read_bytes()


@pytest.fixture(scope="session")
def ctx():
    return period_context(START, END)


@pytest.fixture()
def report(pdf_bytes):
    return extract_report(pdf_bytes, file_name=PDF.name, start=START, end=END)


# --------------------------------------------------------------------------- #
# 缺口 4：单季值合法等于累计值 → 不得判错
# --------------------------------------------------------------------------- #
def test_single_quarter_equal_to_ytd_is_not_an_error(report, ctx):
    q3, ytd = report.by_code("revenue_q3_2026"), report.by_code("revenue_ytd_2026")
    assert q3.ok and ytd.ok
    q3.value = ytd.value                     # 合法情形：两个口径恰好同值

    checks = pipeline._cross_checks(report, [], ctx)
    names = [c.name for c in checks]
    assert not any("单季值不等于累计值" in n for n in names), names
    # 判定依据只看期间、列、位置，不看数值是否相等
    by_name = {c.name: c for c in checks}
    assert by_name["单季/累计同表同行"].ok
    assert by_name["单季/累计期间不同"].ok
    assert by_name["单季/累计取自不同列"].ok


def test_single_quarter_checks_still_catch_a_real_mix(report, ctx):
    """对照：真的取到同一列/同一期间时，结构判定必须失败。"""
    q3, ytd = report.by_code("revenue_q3_2026"), report.by_code("revenue_ytd_2026")
    q3.period, q3.column_label, q3.page = ytd.period, ytd.column_label, ytd.page
    by_name = {c.name: c for c in pipeline._cross_checks(report, [], ctx)}
    assert by_name["单季/累计期间不同"].ok is False
    assert by_name["单季/累计取自不同列"].ok is False


# --------------------------------------------------------------------------- #
# 缺口 5：一处披露 ≠ 跨表核验通过
# --------------------------------------------------------------------------- #
def _tables_of(pdf_bytes: bytes, page_index: int):
    return find_tables(extract_page(PdfDocument(pdf_bytes), page_index))


def test_single_page_disclosure_is_not_cross_table_pass(report, ctx, pdf_bytes):
    for page_index in (1, 11):
        checks = pipeline._cross_checks(report, _tables_of(pdf_bytes, page_index), ctx)
        cross = [c for c in checks if "营业收入" in c.name]
        assert cross, f"第 {page_index + 1} 页没有产生营业收入核对项"
        assert not any(c.name.endswith("跨表一致") and c.ok for c in cross), \
            f"第 {page_index + 1} 页只有一处披露，却报告跨表一致：{cross}"
        single = [c for c in cross if "单处披露" in c.name]
        assert single, cross
        assert "未取得第二处可比披露" in single[0].detail
        assert "不构成跨表核验" in single[0].detail


def test_two_pages_disclosure_is_a_real_cross_table_check(report, ctx, pdf_bytes):
    tables = _tables_of(pdf_bytes, 1) + _tables_of(pdf_bytes, 11)
    cross = [c for c in pipeline._cross_checks(report, tables, ctx)
             if c.name.endswith("跨表一致")]
    assert cross, "两处披露参与时应给出跨表核对项"
    pages = {p.split("@p")[-1] for p in cross[0].detail.split("；") if p}
    assert len(pages) >= 2, cross[0].detail


# --------------------------------------------------------------------------- #
# 资产增幅披露值：缺披露就写"未覆盖"，不拿重算成功冒充已核验
# --------------------------------------------------------------------------- #
def test_missing_asset_growth_disclosure_is_reported_as_uncovered(tmp_path):
    ws = Workspace(tmp_path / "finrisk.db")
    try:
        task = ws.new_task(seed="2b-uncovered")
        report = extract_report(PDF.read_bytes(), file_name=PDF.name,
                                start=START, end=END)
        growth = report.by_code("assets_yoy_disclosed")
        growth.value = None                  # 模拟原文没有这份披露
        growth.status = "missing"
        persist_report(ws, task, report)
        outcomes = run_plan(ws, task)
        checks = {c.name: c for c in disclosure_checks(ws, task, outcomes)}
        got = checks["资产增幅重算与披露值一致"]
        assert got.ok is False
        assert "未覆盖" in got.detail
        assert "不以重算成功冒充已核验" in got.detail
        assert got.basis == "未覆盖"
    finally:
        ws.close()


def test_asset_growth_uses_half_unit_not_hardcoded_tolerance(report):
    """披露增幅 5.97 与重算 5.9665 的差额按 ``half_unit`` 精度规范判定。"""
    from finrisk.calc.engine import decimals_of
    from finrisk.calc.specs import half_unit
    growth = report.by_code("assets_yoy_disclosed")
    assert growth.ok, "样例应能取到资产总额增减(%)"
    tol = half_unit(decimals_of(growth.value), source="披露精度")
    assert tol.kind == "half_unit"
    assert tol.value == Decimal("0.005")
    assert tol.accepts(abs(Decimal("5.9665") - growth.value))
