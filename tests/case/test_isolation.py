"""任务隔离：首版单用户本地，但逻辑隔离不省略。"""
from datetime import date
from decimal import Decimal

import pytest

from finrisk.service import FactRef
from finrisk.enums import ClaimType, PeriodType, RefKind, SupportStatus, UnitCode
from finrisk.domain import ClaimRef
from finrisk.errors import TaskIsolationViolation


def test_cross_task_fact_read_is_rejected(ws, task, sample):
    other = ws.new_task(seed="t2", listing_code="600519")
    rev = sample["revenue_ytd_2026"]
    with pytest.raises(TaskIsolationViolation):
        ws.store.facts.get_revision(other.task_id, rev.fact_id, rev.revision_no)


def test_cross_task_calc_read_is_rejected(ws, task, sample, entity):
    other = ws.new_task(seed="t2", listing_code="600519")
    calc = ws.run_calc(task, "SPEC-001", {
        "ocf": FactRef.of(sample["ocf_ytd_2026"]),
        "profit": FactRef.of(sample["profit_ytd_2026"])})
    with pytest.raises(TaskIsolationViolation):
        ws.store.calcs.get(other.task_id, calc.calc_id)


def test_fact_lists_are_per_task(ws, task, sample):
    other = ws.new_task(seed="t2", listing_code="600519")
    assert len(ws.store.facts.list_facts(task.task_id)) == len(sample)
    assert ws.store.facts.list_facts(other.task_id) == []


def test_calc_lists_are_per_task(ws, task, sample, entity):
    other = ws.new_task(seed="t2", listing_code="600519")
    ws.run_calc(task, "SPEC-001", {
        "ocf": FactRef.of(sample["ocf_ytd_2026"]),
        "profit": FactRef.of(sample["profit_ytd_2026"])})
    assert len(ws.store.calcs.list(task.task_id)) == 1
    assert ws.store.calcs.list(other.task_id) == []


def test_same_idem_key_in_two_tasks_are_independent(ws, task, sample):
    other = ws.new_task(seed="t2", listing_code="600519")
    rev = sample["revenue_ytd_2026"]

    r1 = ws.revise_fact(task, rev, new_value=Decimal("1"), reason="same",
                       idem_key="shared", expected_version=ws.store.tasks.version(task.task_id))
    # 另一个任务用同样的 key，不应被判为冲突
    doc2 = ws.add_document(other, variant_no=1)
    key2 = ws.fact_key(other, field_code="revenue", period_start=other.period_start,
                       period_end=other.period_end, period_type=PeriodType.DURATION_YTD,
                       unit_code=UnitCode.CNY_MM)
    rev2 = ws.put_fact(other, key2, value=Decimal("1"), doc=doc2)
    r2 = ws.revise_fact(other, rev2, new_value=Decimal("2"), reason="same",
                       idem_key="shared",
                       expected_version=ws.store.tasks.version(other.task_id))
    assert r1.patch_id != r2.patch_id


def test_claims_are_per_task(ws, task, sample):
    other = ws.new_task(seed="t2", listing_code="600519")
    claim = ws.add_claim(task, text="测试线索", claim_type=ClaimType.NUMERIC,
                         refs=(ClaimRef(kind=RefKind.FACT, ref_id=sample["revenue_ytd_2026"].fact_id,
                                        revision_no=1),),
                         support=SupportStatus.SUPPORTED)
    assert len(ws.store.claims.list(task.task_id)) == 1
    assert ws.store.claims.list(other.task_id) == []
