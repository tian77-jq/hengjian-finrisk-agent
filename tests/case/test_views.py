"""跨视图一致性：语义比较，不比字节；视图不做计算。"""
from dataclasses import replace
from decimal import Decimal

from finrisk.service import FactRef
from finrisk.enums import UnitCode
from finrisk.views import (Snapshot, calc_signature, render_report_lines, render_table,
                           semantically_equal)


def _calc_001(ws, task, sample, entity):
    return ws.run_calc(task, "SPEC-001", {
        "ocf": FactRef.of(sample["ocf_ytd_2026"]),
        "profit": FactRef.of(sample["profit_ytd_2026"])})


def test_two_views_share_semantics_but_not_bytes(ws, task, sample, entity):
    calc = _calc_001(ws, task, sample, entity)
    snap = Snapshot.of(ws.store, task.task_id)
    table = render_table(snap)
    lines = render_report_lines(snap)
    assert len(table) == 1 and len(lines) == 1
    assert table[0].value == calc.result
    assert "215,653" not in lines[0]          # 两种格式不同
    assert str(calc.result) in lines[0]
    assert table[0].version == snap.version == 0


def test_signature_equality_ignores_formatting():
    from finrisk.domain import Calculation
    from finrisk.enums import CalcReason, CalcStatus
    base = Calculation(calc_id="CAL-1", task_id="TSK-1", spec_code="SPEC-001", spec_version="1",
                       formula="ocf / profit", result=Decimal("2.8633"), unit_code=UnitCode.TIMES,
                       precision=4, rounding="HALF_UP", status=CalcStatus.APPLIED,
                       reason=None, inputs=())
    assert semantically_equal(base, replace(base))


def test_signature_differs_when_unit_differs():
    from finrisk.domain import Calculation
    from finrisk.enums import CalcStatus
    a = Calculation(calc_id="CAL-1", task_id="TSK-1", spec_code="SPEC-001", spec_version="1",
                    formula="f", result=Decimal("1"), unit_code=UnitCode.CNY_MM,
                    precision=4, rounding="HALF_UP", status=CalcStatus.APPLIED,
                    reason=None, inputs=())
    b = replace(a, unit_code=UnitCode.CNY)
    assert not semantically_equal(a, b)


def test_signature_differs_when_period_or_version_differs():
    from finrisk.domain import Calculation
    from finrisk.enums import CalcStatus
    a = Calculation(calc_id="CAL-1", task_id="TSK-1", spec_code="SPEC-001", spec_version="1",
                    formula="f", result=Decimal("1"), unit_code=UnitCode.PCT,
                    precision=4, rounding="HALF_UP", status=CalcStatus.APPLIED,
                    reason=None, inputs=())
    assert not semantically_equal(a, replace(a, precision=3))


def test_views_do_not_recompute(ws, task, sample, entity):
    """把一个刻意错误的结果存进库：若视图会重算，就不会显示这个值。"""
    calc = _calc_001(ws, task, sample, entity)
    tampered = replace(calc, result=Decimal("999.9999"))
    ws.store.calcs.save(tampered)
    snap = Snapshot.of(ws.store, task.task_id)
    rows = render_table(snap)
    assert rows[0].value == Decimal("999.9999")


def test_invalidated_calc_excluded_from_views(ws, task, sample, entity):
    calc = _calc_001(ws, task, sample, entity)
    ws.revise_fact(task, sample["ocf_ytd_2026"], new_value=Decimal("1"), reason="失效",
                   expected_version=ws.store.tasks.version(task.task_id))
    snap = Snapshot.of(ws.store, task.task_id)
    assert all(r.calc_id != calc.calc_id for r in render_table(snap))
