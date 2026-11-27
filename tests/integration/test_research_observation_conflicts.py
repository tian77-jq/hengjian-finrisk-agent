"""Synthetic disclosure observations, not evidence of real PDF extraction accuracy."""
from datetime import date
from decimal import Decimal

import pytest

from finrisk.enums import PeriodType, UnitCode
from finrisk.extract.persist import persist_report
from finrisk.extract.pipeline import Field, Report
from finrisk.extract.spec import Want
from finrisk.pdf.tables import Period
from finrisk.research import ReportIdentity
from finrisk.service import Workspace


def observation(task, year, value, sha):
    start, end = date(year, 1, 1), date(year, 9, 30)
    identity = ReportIdentity(task.issuer_id, task.listing_id, "q3", start, end,
                              ("synthetic cover",), status="confirmed_rule")
    report = Report("synthetic.pdf", sha * 64, 1, 1, start, end)
    report.fields.append(Field(
        Want("revenue", "revenue", "Revenue", "Revenue", "current_ytd"),
        status="ok", value=Decimal(value), unit=UnitCode.CNY_MM,
        period=Period(date(2025, 1, 1), date(2025, 9, 30), PeriodType.DURATION_YTD),
        page=1, quote=f"Revenue {value}", raw_value_str=value))
    return report, identity


@pytest.mark.parametrize("first,second", [("100", "120"), ("120", "100")])
def test_independent_disclosure_conflict_never_overwrites_effective_fact(tmp_path, first, second):
    with Workspace(tmp_path / "observations.db", requested_mode="drill") as ws:
        task = ws.new_task(task_type="invest_research")
        a, ai = observation(task, 2025, first, "a")
        b, bi = observation(task, 2026, second, "b")
        before = persist_report(ws, task, a, report_identity=ai).facts[0].revision
        result = persist_report(ws, task, b, report_identity=bi)
        after = ws.effective_fact(task, before.fact_id)
        assert after.revision_no == before.revision_no
        assert after.normalized_value == before.normalized_value
        assert len(result.conflicts) == 1


def test_agreeing_independent_source_keeps_revision_and_both_evidence(tmp_path):
    with Workspace(tmp_path / "agreement.db", requested_mode="drill") as ws:
        task = ws.new_task(task_type="invest_research")
        a, ai = observation(task, 2025, "100", "a")
        b, bi = observation(task, 2026, "100", "b")
        first = persist_report(ws, task, a, report_identity=ai).facts[0]
        second = persist_report(ws, task, b, report_identity=bi)
        assert second.facts[0].revision_no == first.revision_no
        assert ws.store.table_count("evidence") == 2
