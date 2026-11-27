"""事实与修订：不可变、分层、可用性判定。"""
from decimal import Decimal

from finrisk.domain import FactKey
from finrisk.enums import (Adjustment, Basis, Confirmation, FactOrigin, FactStatus,
                           PeriodType, UnitCode)
from finrisk.errors import InvalidInput


def test_first_revision_is_active(sample):
    rev = sample["revenue_ytd_2026"]
    assert rev.revision_no == 1
    assert rev.status is FactStatus.ACTIVE
    assert rev.normalized_value == Decimal("215653")
    assert rev.evidence_id is not None


def test_manual_correction_adds_revision_and_keeps_original(ws, task, doc, sample):
    rev1 = sample["revenue_ytd_2026"]
    key = ws.store.facts.key_of(task.task_id, rev1.fact_id)
    rev2 = ws.put_fact(task, key, value=Decimal("215653"), doc=doc, evidence=None,
                       origin=FactOrigin.MANUAL_CORRECTION,
                       confirmation=Confirmation.CONFIRMED_HUMAN, note="人工核对第 12 页")

    assert rev2.revision_no == 2
    assert rev2.supersedes == rev1.revision_id

    revisions = ws.store.facts.revisions(task.task_id, rev1.fact_id)
    assert len(revisions) == 2
    assert revisions[0].status is FactStatus.SUPERSEDED
    assert revisions[0].raw_text == rev1.raw_text      # 原文层未被改写
    assert revisions[0].normalized_value == Decimal("215653")
    assert ws.store.facts.effective(task.task_id, rev1.fact_id).revision_no == 2


def test_unconfirmed_fact_not_usable(ws, task, doc):
    key = ws.fact_key(task, field_code="revenue", period_start=task.period_start,
                      period_end=task.period_end, period_type=PeriodType.DURATION_YTD,
                      unit_code=UnitCode.CNY_MM)
    rev = ws.put_fact(task, key, value=Decimal("1"), doc=doc, evidence=None)
    assert rev.confirmation is Confirmation.UNCONFIRMED
    assert rev.usable_in_calc() is False
    assert "evidence_missing" in rev.requires_confirmation()


def test_confirm_makes_it_usable(ws, task, doc, sample):
    rev = sample["revenue_ytd_2026"]
    assert rev.usable_in_calc() is True     # conftest 已按 confirmed_human 建立


def test_ambiguity_flag_requires_confirmation(ws, task, doc, sample):
    key = ws.store.facts.key_of(task.task_id, sample["revenue_ytd_2026"].fact_id)
    rev = ws.put_fact(task, key, value=Decimal("73310"), doc=doc,
                      ambiguity_flags=("repaired_thousands",),
                      confirmation=Confirmation.AMBIGUOUS)
    reasons = rev.requires_confirmation()
    assert "ambiguity:repaired_thousands" in reasons
    assert rev.usable_in_calc() is False


def test_manual_origin_requires_confirmation(ws, task, doc, sample):
    key = ws.store.facts.key_of(task.task_id, sample["revenue_ytd_2026"].fact_id)
    rev = ws.put_fact(task, key, value=Decimal("215653"), doc=doc,
                      origin=FactOrigin.MANUAL_CORRECTION)
    assert "manual_origin" in rev.requires_confirmation()


def test_derived_fact_not_usable(ws, task, doc, sample):
    key = ws.store.facts.key_of(task.task_id, sample["revenue_ytd_2026"].fact_id)
    rev = ws.put_fact(task, key, value=Decimal("199641.74"), doc=doc,
                      derived_from_calc="CAL-abc",
                      confirmation=Confirmation.CONFIRMED_RULE)
    assert rev.usable_in_calc() is False
    assert "derived_value" in rev.requires_confirmation()


def test_different_year_yields_different_fact(sample):
    assert sample["revenue_ytd_2026"].fact_id != sample["revenue_ytd_2025"].fact_id


def test_quarter_and_ytd_are_distinct_facts(sample):
    assert sample["revenue_q3_2026"].fact_id != sample["revenue_ytd_2026"].fact_id


def test_parent_and_consolidated_are_distinct(sample):
    assert sample["assets_parent_2026"].fact_id != sample["assets_end_2026"].fact_id


def test_revision_hash_changes_with_value(ws, task, doc, sample):
    rev1 = sample["revenue_ytd_2026"]
    key = ws.store.facts.key_of(task.task_id, rev1.fact_id)
    rev2 = ws.put_fact(task, key, value=Decimal("215700"), doc=doc)
    assert rev1.revision_hash != rev2.revision_hash


def test_instant_fact_requires_equal_period_bounds():
    import pytest
    from datetime import date
    with pytest.raises(InvalidInput):
        FactKey(field_code="total_assets", entity_id="ENT-X", basis=Basis.CONSOLIDATED,
                adjustment=Adjustment.NOT_APPLICABLE, period_start=date(2026, 1, 1),
                period_end=date(2026, 9, 30), period_type=PeriodType.INSTANT,
                unit_code=UnitCode.CNY_MM, currency="CNY")


def test_money_fact_requires_currency():
    import pytest
    from datetime import date
    with pytest.raises(InvalidInput):
        FactKey(field_code="revenue", entity_id="ENT-X", basis=Basis.CONSOLIDATED,
                adjustment=Adjustment.NOT_APPLICABLE, period_start=date(2026, 1, 1),
                period_end=date(2026, 9, 30), period_type=PeriodType.DURATION_YTD,
                unit_code=UnitCode.CNY_MM, currency="")
