"""ID 规约：稳定性与区分度。"""
from datetime import date

from finrisk.domain import FactKey
from finrisk.enums import Adjustment, Basis, PeriodType, UnitCode
from finrisk.ids import calc_id, doc_id, fact_id, revision_id, task_id


def key(**over) -> FactKey:
    base = dict(field_code="revenue", entity_id="ENT-ISS-SSE:601328::consolidated",
                basis=Basis.CONSOLIDATED, adjustment=Adjustment.NOT_APPLICABLE,
                period_start=date(2026, 1, 1), period_end=date(2026, 9, 30),
                period_type=PeriodType.DURATION_YTD, unit_code=UnitCode.CNY_MM,
                currency="CNY")
    base.update(over)
    return FactKey(**base)


def test_fact_id_is_stable_for_same_key():
    assert key().fact_id("TSK-1") == key().fact_id("TSK-1")


def test_fact_id_differs_by_period_year():
    a = key().fact_id("TSK-1")
    b = key(period_start=date(2025, 1, 1), period_end=date(2025, 9, 30)).fact_id("TSK-1")
    assert a != b


def test_fact_id_differs_by_period_type():
    a = key().fact_id("TSK-1")
    b = key(period_start=date(2026, 7, 1), period_end=date(2026, 9, 30),
            period_type=PeriodType.DURATION_Q).fact_id("TSK-1")
    assert a != b


def test_fact_id_differs_by_entity():
    a = key().fact_id("TSK-1")
    b = key(entity_id="ENT-ISS-SSE:601328::parent", basis=Basis.PARENT).fact_id("TSK-1")
    assert a != b


def test_fact_id_differs_by_unit():
    a = key().fact_id("TSK-1")
    b = key(unit_code=UnitCode.CNY).fact_id("TSK-1")
    assert a != b


def test_fact_id_differs_by_task():
    assert fact_id("TSK-A", "k") != fact_id("TSK-B", "k")


def test_revision_id_format():
    rid = revision_id("FCT-abcdef0123456789", 3)
    assert rid == "REV-abcdef0123456789-r003"


def test_calc_id_depends_on_revision_number():
    a = calc_id("TSK-1", "SPEC-001", "1", [("ocf", "F1", 1), ("profit", "F2", 1)])
    b = calc_id("TSK-1", "SPEC-001", "1", [("ocf", "F1", 2), ("profit", "F2", 1)])
    assert a != b


def test_doc_id_changes_with_variant():
    a = doc_id("TSK-1", "LST-SSE:601328", "q3", date(2026, 1, 1), date(2026, 9, 30), 1)
    b = doc_id("TSK-1", "LST-SSE:601328", "q3", date(2026, 1, 1), date(2026, 9, 30), 2)
    assert a != b


def test_doc_id_is_task_scoped():
    """同一份报告在两个任务里必须是两个文档身份（否则主键冲突）。"""
    a = doc_id("TSK-1", "LST-SSE:601328", "q3", date(2026, 1, 1), date(2026, 9, 30), 1)
    b = doc_id("TSK-2", "LST-SSE:601328", "q3", date(2026, 1, 1), date(2026, 9, 30), 1)
    assert a != b


def test_task_id_seeded_is_deterministic():
    assert task_id("seed") == task_id("seed")
    assert task_id() != task_id()
