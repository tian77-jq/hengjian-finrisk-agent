"""缺口 1：事实计算门禁没有接入服务入口。

现状（修复前）：
- `gates.can_use_in_calc` 只有测试在调，`Workspace.run_calc` 直接吃调用方自造的
  `CalcInput`，`Workspace.fact_input` 只检查"有没有数值"；
- 于是未确认事实、缺证据事实、旧修订、跨任务事实都能被算出来并落库；
- 主体、单位、币种、期间全部由调用方填，服务端不核。

下面每条断言的是**修复后必须成立**的行为，因此现在应当是失败的。
"""
import pytest

from finrisk.domain import CalcInput
from finrisk.enums import Confirmation, FactStatus, RefKind, UnitCode
from finrisk.errors import InvalidInput, TaskIsolationViolation
from finrisk.service import FactRef

from _helpers import fact, version


def _ref(rev) -> FactRef:
    return FactRef.of(rev)


# --------------------------------------------------------------------------- #
# 门禁：四种"不可用"都必须被服务入口挡住
# --------------------------------------------------------------------------- #
def test_unconfirmed_fact_cannot_enter_calc(ws, task, doc):
    rev = fact(ws, task, doc, field_code="ocf", value="212631",
               confirmation=Confirmation.UNCONFIRMED)
    other = fact(ws, task, doc, field_code="profit", value="74262")
    with pytest.raises(InvalidInput):
        ws.run_calc(task, "SPEC-001", {"ocf": _ref(rev), "profit": _ref(other)})


def test_evidence_missing_fact_cannot_enter_calc(ws, task, doc):
    rev = fact(ws, task, doc, field_code="ocf", value="212631", with_evidence=False)
    other = fact(ws, task, doc, field_code="profit", value="74262")
    with pytest.raises(InvalidInput):
        ws.run_calc(task, "SPEC-001", {"ocf": _ref(rev), "profit": _ref(other)})


def test_rejected_fact_cannot_enter_calc(ws, task, doc):
    rev = fact(ws, task, doc, field_code="ocf", value="212631")
    other = fact(ws, task, doc, field_code="profit", value="74262")
    ws.reject_fact(task, rev, note="原文不符", expected_version=version(ws, task))
    rev = ws.store.facts.get_revision(task.task_id, rev.fact_id, rev.revision_no)
    assert rev.status is FactStatus.REJECTED
    with pytest.raises(InvalidInput):
        ws.run_calc(task, "SPEC-001", {"ocf": _ref(rev), "profit": _ref(other)})


def test_superseded_revision_cannot_enter_calc(ws, task, doc):
    rev1 = fact(ws, task, doc, field_code="ocf", value="212631")
    other = fact(ws, task, doc, field_code="profit", value="74262")
    ws.revise_fact(task, rev1, new_value="210000", reason="人工核对",
                   expected_version=version(ws, task))
    # 旧修订已 superseded；服务入口不接受它当"当前值"用
    with pytest.raises(InvalidInput):
        ws.run_calc(task, "SPEC-001", {"ocf": _ref(rev1), "profit": _ref(other)})


def test_cross_task_fact_is_rejected(ws, task, doc):
    rev = fact(ws, task, doc, field_code="ocf", value="212631")
    profit = fact(ws, task, doc, field_code="profit", value="74262")
    task2 = ws.new_task(seed="t2")
    with pytest.raises(TaskIsolationViolation):
        ws.run_calc(task2, "SPEC-001", {"ocf": _ref(rev), "profit": _ref(profit)})


# --------------------------------------------------------------------------- #
# 不信任调用方填的值 / 主体
# --------------------------------------------------------------------------- #
def test_raw_calcinput_is_not_accepted_by_service(ws, task, doc):
    """调用方不能再自造 CalcInput 塞进服务入口。"""
    from datetime import date
    forged = CalcInput(role="ocf", kind=RefKind.FACT, ref_id="FCT-forged", revision_no=1,
                       value=__import__("decimal").Decimal("999999"),
                       unit_code=UnitCode.CNY_MM, currency="CNY", entity_id="ENT-X",
                       period_start=date(2026, 1, 1), period_end=date(2026, 9, 30),
                       period_type=task.period_type)
    with pytest.raises(InvalidInput):
        ws.run_calc(task, "SPEC-001", {"ocf": forged, "profit": forged})


def test_forged_entity_on_fact_is_rejected(ws, task, doc):
    """事实被写进别的发行人的主体，不能拿来算当前任务。"""
    rev = fact(ws, task, doc, field_code="ocf", value="212631",
               entity_id="ENT-ISS-SSE:999999::consolidated")
    profit = fact(ws, task, doc, field_code="profit", value="74262")
    with pytest.raises(InvalidInput):
        ws.run_calc(task, "SPEC-001", {"ocf": _ref(rev), "profit": _ref(profit)})


def test_unknown_role_is_rejected(ws, task, doc):
    rev = fact(ws, task, doc, field_code="ocf", value="212631")
    with pytest.raises(InvalidInput):
        ws.run_calc(task, "SPEC-001", {"ocf": _ref(rev), "surprise": _ref(rev)})


# --------------------------------------------------------------------------- #
# 正常路径：仍能算，且落库的是解析出来的值而不是调用方给的
# --------------------------------------------------------------------------- #
def test_confirmed_fact_still_computes(ws, task, doc):
    rev = fact(ws, task, doc, field_code="ocf", value="212631")
    profit = fact(ws, task, doc, field_code="profit", value="74262")
    calc = ws.run_calc(task, "SPEC-001", {"ocf": _ref(rev), "profit": _ref(profit)})
    assert str(calc.result) == "2.8633"
    stored = ws.store.calcs.get(task.task_id, calc.calc_id)
    by_role = {i.role: i for i in stored.inputs}
    assert by_role["ocf"].value == 212631
    assert by_role["ocf"].ref_id == rev.fact_id
    assert by_role["ocf"].revision_no == rev.revision_no


def test_entity_and_period_come_from_fact_not_caller(ws, task, doc):
    rev = fact(ws, task, doc, field_code="ocf", value="212631")
    profit = fact(ws, task, doc, field_code="profit", value="74262")
    calc = ws.run_calc(task, "SPEC-001", {"ocf": _ref(rev), "profit": _ref(profit)})
    stored = ws.store.calcs.get(task.task_id, calc.calc_id)
    for i in stored.inputs:
        assert i.entity_id == ws.entity(task)
        assert i.currency == "CNY"
        assert i.unit_code is UnitCode.CNY_MM
        assert (i.period_start, i.period_end) == (task.period_start, task.period_end)


# --------------------------------------------------------------------------- #
# 历史快照：单独一条显式路径，不能默认放行
# --------------------------------------------------------------------------- #
def test_historical_calc_requires_explicit_path(ws, task, doc):
    rev1 = fact(ws, task, doc, field_code="ocf", value="212631")
    profit = fact(ws, task, doc, field_code="profit", value="74262")
    ws.revise_fact(task, rev1, new_value="210000", reason="人工核对",
                   expected_version=version(ws, task))
    hist = ws.run_calc_historical(
        task, "SPEC-001", {"ocf": _ref(rev1), "profit": _ref(profit)},
        reason="复现上一版结论")
    assert hist.historical is True
    assert str(hist.result) == "2.8633"       # 用的是 r1 的 212631，不是新值
    stored = ws.store.calcs.get(task.task_id, hist.calc_id)
    assert stored.historical is True
