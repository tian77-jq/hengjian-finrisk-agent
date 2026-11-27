"""feature23 B2/B3：研究比较解析、可比性裁定与 SPEC-R01 计算。

- 本期/基期按完整语义键定位；缺基期 / 口径不一致 / 单位不可转换
  分别返回具体原因，不静默择一、不自动取绝对值；
- 引用对调（本期窗与基期窗互换）→ 期间策略拦截 incomparable；
- 未确认事实可登记比较关系，但计算入口拒绝使用（保存 ≠ 使用）；
- 只收入不夹带：范围外指标直接拒绝；
- SPEC-R01 基期禁止推导值替代（CalcRef → out_of_scope）。
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from finrisk.calc.specs import get_spec
from finrisk.domain import Task
from finrisk.enums import Basis, Confirmation, PeriodType, UnitCode
from finrisk.errors import FactNotUsable, InvalidInput
from finrisk.ids import issuer_id as mk_issuer, task_id as mk_task_id
from finrisk.research import ResearchPair
from finrisk.research_service import compute_pair, resolve_pair
from finrisk.service import CalcRef, FactRef, Workspace

ISS = mk_issuer(market="SZ", code="000001")


def _make_task(w: Workspace, seed: str) -> Task:
    t = Task(task_id=mk_task_id(seed), task_type="invest_research", issuer_id=ISS,
             listing_id="LST-SZ:000001", period_start=date(2026, 1, 1),
             period_end=date(2026, 9, 30), period_type=PeriodType.DURATION_YTD,
             report_type="q3", focus=("revenue_ytd",), data_asof=date(2026, 10, 31),
             state="created")
    w.store.tasks.create(t)
    return t


def _put(w: Workspace, t: Task, *, ps: date, pe: date, value: Decimal,
         confirmation: Confirmation = Confirmation.CONFIRMED_HUMAN,
         unit: UnitCode = UnitCode.CNY_MM, basis: Basis = Basis.CONSOLIDATED,
         field_code: str = "revenue"):
    variant = w.store.table_count("document") + 1
    d = w.add_document(t, page_count=1, variant_no=variant)
    w.store.documents.set_identity(d.doc_id, status="confirmed_rule", source_refs=("synthetic test cover",))
    e = w.add_evidence(t, d, page=1, quote=f"截至{pe.isoformat()}累计营业收入 {value}")
    pt = PeriodType.INSTANT if pe == ps else PeriodType.DURATION_YTD
    k = w.fact_key(t, field_code=field_code, period_start=ps, period_end=pe,
                   period_type=pt, unit_code=unit, basis=basis)
    return w.put_fact(t, k, value=value, doc=d, evidence=e, confirmation=confirmation,
                      raw_text=f"截至{pe.isoformat()}累计营业收入 {value}")


def _fids_by_end(w: Workspace, t: Task, field_code: str) -> dict:
    out = {}
    for f in w.store.facts.find_by_field(t.task_id, field_code):
        out[w.store.facts.key_of(t.task_id, f).period_end] = f
    return out


def test_spec_r01_registered_with_two_roles():
    spec = get_spec("SPEC-R01")
    assert spec.roles == ("current", "prior_direct")
    assert spec.period_policy == "prior_year_same_window"
    assert spec.result_unit is UnitCode.PCT


def test_compute_pair_rejects_metric_spoofing(tmp_path):
    """Two valid profit references cannot be submitted as a revenue comparison."""
    with Workspace(tmp_path / "spoof.db") as w:
        t = _make_task(w, "spoof")
        current = _put(w, t, ps=date(2026, 1, 1), pe=date(2026, 9, 30),
                       value=Decimal("110"), field_code="net_profit_parent")
        base = _put(w, t, ps=date(2025, 1, 1), pe=date(2025, 9, 30),
                    value=Decimal("100"), field_code="net_profit_parent")
        pair = ResearchPair(t.task_id, "", "revenue_ytd", "same_period_last_year",
                            (current.fact_id, current.revision_no),
                            (base.fact_id, base.revision_no), "forged", "comparable")
        with pytest.raises(InvalidInput, match="references"):
            compute_pair(w, t, pair)
        assert w.store.table_count("calculation") == 0


def test_resolve_pair_uses_actual_extractor_field_code(tmp_path):
    """The extractor records revenue, while the research metric is revenue_ytd."""
    with Workspace(tmp_path / "extractor-field.db") as w:
        t = _make_task(w, "extractor-field")
        _put(w, t, ps=date(2026, 1, 1), pe=date(2026, 9, 30),
             value=Decimal("215653"), field_code="revenue")
        _put(w, t, ps=date(2025, 1, 1), pe=date(2025, 9, 30),
             value=Decimal("199645"), field_code="revenue")
        result = resolve_pair(w, t, metric_code="revenue_ytd",
                              relation="same_period_last_year")
        assert result.comparability == "comparable", result.reasons


def test_normal_pair_resolves_and_computes(tmp_path):
    with Workspace(tmp_path / "ok.db") as w:
        t = _make_task(w, "b23-ok")
        _put(w, t, ps=date(2026, 1, 1), pe=date(2026, 9, 30), value=Decimal("215653"))
        _put(w, t, ps=date(2025, 1, 1), pe=date(2025, 9, 30), value=Decimal("199645"))
        res = resolve_pair(w, t, metric_code="revenue_ytd",
                           relation="same_period_last_year")
        assert res.comparability == "comparable", res.reasons
        pair = res.to_pair(basis_hash="bh-ok")
        w.store.research.save_pair(pair, context_version=1)
        got = w.store.research.list_pairs(t.task_id, context_version=1)
        assert len(got) == 1
        calc = compute_pair(w, t, pair)
        assert calc.status.value == "applied"
        # (215653-199645)/199645*100 = 8.0182…%（与披露 8.02% 一致到披露精度）
        assert calc.result == Decimal("8.0182"), calc.result
        assert calc.tolerance["uses"] == "prior_direct"


def test_swapped_refs_fail_period_check(tmp_path):
    """把基期引用填进本期角色：期间策略拦截，不静默换位。"""
    with Workspace(tmp_path / "swap.db") as w:
        t = _make_task(w, "b23-swap")
        _put(w, t, ps=date(2026, 1, 1), pe=date(2026, 9, 30), value=Decimal("215653"))
        _put(w, t, ps=date(2025, 1, 1), pe=date(2025, 9, 30), value=Decimal("199645"))
        fids = _fids_by_end(w, t, "revenue")
        cur = w.store.facts.effective(t.task_id, fids[date(2026, 9, 30)])
        base = w.store.facts.effective(t.task_id, fids[date(2025, 9, 30)])
        calc = w.run_calc(t, "SPEC-R01", {
            "current": FactRef.of(base),        # 对调：本期窗放了 2025 修订
            "prior_direct": FactRef.of(cur),
        })
        assert calc.status.value == "not_supported"
        assert calc.reason.value == "incomparable"
        assert "上年同期窗口" in calc.tolerance["detail"]


def test_missing_base_is_incomparable(tmp_path):
    with Workspace(tmp_path / "nobase.db") as w:
        t = _make_task(w, "b23-nobase")
        _put(w, t, ps=date(2026, 1, 1), pe=date(2026, 9, 30), value=Decimal("215653"))
        res = resolve_pair(w, t, metric_code="revenue_ytd",
                           relation="same_period_last_year")
        assert res.comparability == "incomparable"
        assert any("基期窗口" in r for r in res.reasons)
        with pytest.raises(InvalidInput, match="不可用"):
            res.to_pair(basis_hash="x")


def test_basis_mismatch_incomparable(tmp_path):
    with Workspace(tmp_path / "basis.db") as w:
        t = _make_task(w, "b23-basis")
        _put(w, t, ps=date(2026, 1, 1), pe=date(2026, 9, 30),
             value=Decimal("215653"), basis=Basis.CONSOLIDATED)
        _put(w, t, ps=date(2025, 1, 1), pe=date(2025, 9, 30),
             value=Decimal("199645"), basis=Basis.PARENT)
        res = resolve_pair(w, t, metric_code="revenue_ytd",
                           relation="same_period_last_year")
        assert res.comparability == "incomparable"
        assert any("口径不一致" in r or "主体不一致" in r for r in res.reasons)


def test_convertible_units_comparable_and_normalized(tmp_path):
    """同族单位可转换：百万 vs 亿元，计算时归一到同一单位。"""
    with Workspace(tmp_path / "unit.db") as w:
        t = _make_task(w, "b23-unit")
        _put(w, t, ps=date(2026, 1, 1), pe=date(2026, 9, 30),
             value=Decimal("215653"), unit=UnitCode.CNY_MM)
        _put(w, t, ps=date(2025, 1, 1), pe=date(2025, 9, 30),
             value=Decimal("1996.45"), unit=UnitCode.CNY_100MM)
        res = resolve_pair(w, t, metric_code="revenue_ytd",
                           relation="same_period_last_year")
        assert res.comparability == "comparable", res.reasons
        calc = compute_pair(w, t, res.to_pair(basis_hash="bh-u"))
        assert calc.status.value == "applied"
        assert calc.result == Decimal("8.0182")


def test_unconfirmed_fact_registerable_but_compute_rejected(tmp_path):
    with Workspace(tmp_path / "unc.db") as w:
        t = _make_task(w, "b23-unc")
        _put(w, t, ps=date(2026, 1, 1), pe=date(2026, 9, 30), value=Decimal("215653"))
        _put(w, t, ps=date(2025, 1, 1), pe=date(2025, 9, 30), value=Decimal("199645"),
             confirmation=Confirmation.UNCONFIRMED)
        res = resolve_pair(w, t, metric_code="revenue_ytd",
                           relation="same_period_last_year")
        assert res.comparability == "comparable"
        assert any("未确认" in r for r in res.reasons)
        pair = res.to_pair(basis_hash="bh-unc")
        w.store.research.save_pair(pair, context_version=1)
        with pytest.raises(FactNotUsable):
            compute_pair(w, t, pair)


def test_out_of_scope_metric_rejected_no_smuggling(tmp_path):
    """只收入不夹带：资产比较不是本轮支持指标。"""
    with Workspace(tmp_path / "scope.db") as w:
        t = _make_task(w, "b23-scope")
        with pytest.raises(InvalidInput, match="支持范围"):
            resolve_pair(w, t, metric_code="total_assets",
                         relation="instant_vs_year_begin")
        res = resolve_pair(w, t, metric_code="revenue_ytd",
                           relation="instant_vs_year_begin")
        assert res.comparability == "incomparable"
        assert any("后续验证项" in r for r in res.reasons)


def test_r01_rejects_derived_base(tmp_path):
    """SPEC-R01 基期禁止推导值替代：CalcRef 输入 → out_of_scope。

    注意：异期间输入的计算（如 SPEC-003）在进入 SPEC-R01 之前就被既有
    「输入期间不唯一」门禁拦截；本例用同期间计算（SPEC-002A）绕过该门禁，
    单独验证 SPEC-R01 自身的推导值纪律。
    """
    with Workspace(tmp_path / "derived.db") as w:
        t = _make_task(w, "b23-derived")
        _put(w, t, ps=date(2026, 1, 1), pe=date(2026, 9, 30), value=Decimal("215653"))
        _put(w, t, ps=date(2025, 1, 1), pe=date(2025, 9, 30), value=Decimal("199645"))
        # 同期间（2025YTD）的两个事实 → SPEC-002A 差额计算，输入期间唯一
        _put(w, t, ps=date(2025, 1, 1), pe=date(2025, 9, 30),
             value=Decimal("500"), field_code="profit_ytd")
        _put(w, t, ps=date(2025, 1, 1), pe=date(2025, 9, 30),
             value=Decimal("300"), field_code="profit_deducted_ytd")
        fids = _fids_by_end(w, t, "profit_ytd")
        fdids = _fids_by_end(w, t, "profit_deducted_ytd")
        base_calc = w.run_calc(t, "SPEC-002A", {
            "profit": FactRef(fact_id=fids[date(2025, 9, 30)], revision_no=1),
            "profit_deducted": FactRef(fact_id=fdids[date(2025, 9, 30)], revision_no=1),
        })
        assert base_calc.status.value == "applied"
        rev = _fids_by_end(w, t, "revenue")
        calc = w.run_calc(t, "SPEC-R01", {
            "current": FactRef(fact_id=rev[date(2026, 9, 30)], revision_no=1),
            "prior_direct": CalcRef(calc_id=base_calc.calc_id),
        })
        assert calc.status.value == "not_supported"
        assert calc.reason.value == "out_of_scope"
        assert "禁止用推导值替代" in calc.tolerance["detail"]
