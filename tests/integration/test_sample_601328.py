"""样例闭环：交通银行 2026Q3（人工核对夹具）。

覆盖：五项计算、推导值与直接披露值、单季/累计不可比、合并/母公司不混用、
线索 → 复核 → 导出闸门。
"""
from decimal import Decimal

import pytest

from finrisk.service import CalcRef, FactRef
from finrisk.domain import ClaimRef
from finrisk.enums import (CalcReason, CalcStatus, ClaimType, RefKind, ReviewDecision,
                           SupportStatus, UnitCode)
from finrisk.numrefs import classify_numbers


@pytest.fixture()
def calcs(ws, task, sample, entity):
    def f(role, key):
        return FactRef.of(sample[key])
    return {
        "ocf_profit": ws.run_calc(task, "SPEC-001",
                                  {"ocf": f("ocf", "ocf_ytd_2026"),
                                   "profit": f("profit", "profit_ytd_2026")}),
        "gap": ws.run_calc(task, "SPEC-002A",
                           {"profit": f("profit", "profit_ytd_2026"),
                            "profit_deducted": f("profit_deducted", "profit_deducted_ytd_2026")}),
        "ratio": ws.run_calc(task, "SPEC-002B",
                             {"profit": f("profit", "profit_ytd_2026"),
                              "profit_deducted": f("profit_deducted",
                                                   "profit_deducted_ytd_2026")}),
        "growth": ws.run_calc(task, "SPEC-003",
                              {"end": f("end", "assets_end_2026"),
                               "begin": f("begin", "assets_begin_2026")}),
        "yoy": ws.run_calc(task, "SPEC-004",
                           {"current": f("current", "revenue_ytd_2026"),
                            "prior_direct": FactRef.of(sample["revenue_ytd_2025"]),
                            "disclosed_yoy": f("disclosed_yoy", "revenue_yoy_disclosed")}),
        "derived": ws.run_calc(task, "SPEC-005",
                               {"current": f("current", "revenue_ytd_2026"),
                                "disclosed_yoy": f("disclosed_yoy", "revenue_yoy_disclosed")}),
    }


def test_five_metrics_match_manual_verification(calcs):
    assert calcs["ocf_profit"].result == Decimal("2.8633")
    assert calcs["gap"].result == Decimal("296.00")
    assert calcs["ratio"].result == Decimal("0.3986")
    assert calcs["growth"].result == Decimal("5.9665")
    assert calcs["yoy"].result == Decimal("8.0182")
    assert all(c.status is CalcStatus.APPLIED for c in calcs.values())


def test_assets_growth_within_half_unit_tolerance(calcs, sample):
    disclosed = sample["assets_growth_disclosed"].normalized_value
    diff = abs(calcs["growth"].result - disclosed)
    assert diff == Decimal("0.0035")
    assert diff < Decimal("0.005")


def test_direct_prior_is_preferred_over_derived(calcs, sample):
    from finrisk.calc.engine import judge_within_bound
    derived = calcs["derived"]
    direct = sample["revenue_ytd_2025"].normalized_value
    assert derived.tolerance["is_estimate"] is True
    assert derived.result != direct                     # 199641.73 vs 199645
    assert judge_within_bound(derived, direct) is True  # 差值在传播容差内
    assert calcs["yoy"].tolerance["uses"] == "prior_direct"


def test_quarter_and_ytd_are_not_comparable(ws, task, sample, entity):
    calc = ws.run_calc(task, "SPEC-001", {
        "ocf": FactRef.of(sample["revenue_ytd_2026"]),
        "profit": FactRef.of(sample["revenue_q3_2026"])})
    assert calc.status is CalcStatus.NOT_SUPPORTED
    assert calc.reason is CalcReason.INCOMPARABLE


def test_parent_and_consolidated_not_mixed(ws, task, sample, entity):
    calc = ws.run_calc(task, "SPEC-003", {
        "end": FactRef.of(sample["assets_end_2026"]),
        "begin": FactRef.of(sample["assets_parent_2026"])})
    assert calc.status is CalcStatus.NOT_SUPPORTED
    assert calc.reason is CalcReason.ENTITY_MISMATCH


def test_claim_to_export_chain(ws, task, sample, calcs):
    claim = ws.add_claim(
        task, text="经营现金流为归母净利润的 2.8633 倍，资产总额较年初增长 5.9665%",
        claim_type=ClaimType.NUMERIC,
        refs=(ClaimRef(kind=RefKind.CALC, ref_id=calcs["ocf_profit"].calc_id),
              ClaimRef(kind=RefKind.CALC, ref_id=calcs["growth"].calc_id)),
        support=SupportStatus.SUPPORTED)

    scan = classify_numbers(claim.text,
                            allowed_values={calcs["ocf_profit"].result,
                                            calcs["growth"].result})
    assert scan.ok

    assert ws.export_decision(task).included == ()      # 未复核 → 不导出
    ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="复核人甲")
    decision = ws.export_decision(task)
    assert decision.included == (claim.claim_id,)
    assert decision.allowed is True


def test_fact_revision_used_by_calc_is_explicit(ws, task, sample, entity, calcs):
    """calc 引用具体修订；把事实改版后，旧计算失效而不是静默跟随新值。"""
    rev = sample["profit_ytd_2026"]
    ws.revise_fact(task, rev, new_value=Decimal("74262"), reason="人工复核确认",
                   expected_version=ws.store.tasks.version(task.task_id))
    assert ws.store.calcs.get(task.task_id, calcs["ocf_profit"].calc_id).invalidated is True

def test_result_period_is_shared_by_explanation_view_and_downstream(ws, task, sample, calcs, tmp_path):
    import json

    from finrisk import report
    from finrisk.api import calculation_view
    from finrisk.explain import build_explanation_input

    estimate = ws.store.calcs.get(task.task_id, calcs["derived"].calc_id)
    prior = {"start": "2025-01-01", "end": "2025-09-30", "type": "duration_ytd"}
    assert estimate.result == Decimal("199641.73")
    assert {i.period_end.isoformat() for i in estimate.inputs} == {"2026-09-30"}
    assert calculation_view(estimate)["result_period"] == prior
    inp = build_explanation_input(ws, task.task_id)
    row = next(c for c in inp.payload["calculations"] if c["calc_id"] == estimate.calc_id)
    assert row["result_period"] == prior
    assert inp.ctx.calc_scopes[estimate.calc_id]["period"] == "2025-01-01~2025-09-30"
    assert any(estimate.calc_id in p.ref_ids and p.end.isoformat() == "2025-09-30"
               for p in inp.ctx.trusted_periods)

    refs = {"derived": CalcRef(estimate.calc_id), "prior_direct": FactRef.of(sample["revenue_ytd_2025"])}
    comparison = ws.run_calc(task, "SPEC-006", refs)
    persisted = ws.store.calcs.get(task.task_id, comparison.calc_id)
    assert persisted.spec_version == "2"
    assert persisted.result == Decimal("-3.27")
    assert calculation_view(persisted)["result_period"] == prior
    assert {i.period_end.isoformat() for i in persisted.inputs} == {"2025-09-30"}

    refs["prior_direct"] = FactRef.of(sample["revenue_ytd_2026"])
    wrong = ws.run_calc(task, "SPEC-006", refs)
    assert wrong.status is CalcStatus.NOT_SUPPORTED
    assert wrong.reason is CalcReason.INCOMPARABLE
    assert wrong.result is None

    preview = report.plan(ws, task, "draft")
    binding = report.PreviewBinding.parse(preview.digest, preview.task_version)
    snapshot = report.prepare(ws, task, "draft", preview=binding)
    _, export_json = report.commit(ws, task, snapshot.snapshot_id, tmp_path / "reports")
    exported = json.loads(export_json.read_text(encoding="utf-8"))
    periods = {c["calc_id"]: c["result_period"] for c in exported["calculations"]}
    assert periods[estimate.calc_id] == periods[persisted.calc_id] == prior
    assert periods[wrong.calc_id] is None


def test_legacy_unchecked_comparison_remains_readable_but_out_of_gates(ws, task, calcs):
    from dataclasses import replace
    from finrisk.api import calculation_view
    from finrisk.explain import build_explanation_input
    from finrisk.gates import arithmetic_check

    # Simulate an old stored comparison whose arithmetic succeeded without period validation.
    estimate = calcs["derived"]
    legacy = replace(estimate, calc_id="CAL-legacy-unchecked-006", spec_code="SPEC-006",
                     formula="derived - prior_direct", result=Decimal("-16011.27"),
                     inputs=(replace(estimate.inputs[0], role="derived", kind=RefKind.CALC,
                                     ref_id=estimate.calc_id, revision_no=None, value=estimate.result),
                             replace(estimate.inputs[0], role="prior_direct")))
    ws.store.calcs.save(legacy)
    stored = ws.store.calcs.get(task.task_id, legacy.calc_id)
    assert stored.spec_version == "1" and stored.result == legacy.result
    assert calculation_view(stored)["result_period"] is None
    assert any(f.code == "result_period_unresolved" for f in arithmetic_check(stored))
    assert legacy.calc_id not in build_explanation_input(ws, task.task_id).ctx.calc_ids
    claim = ws.add_claim(task, text="旧计算引用", claim_type=ClaimType.NUMERIC,
                         refs=(ClaimRef(kind=RefKind.CALC, ref_id=legacy.calc_id),),
                         support=SupportStatus.SUPPORTED)
    ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="复核人甲")
    assert claim.claim_id not in ws.export_decision(task).included


def test_explanation_cannot_label_selected_prior_estimate_as_current(ws, task, sample, calcs):
    import json

    from finrisk.explain import build_explanation_input
    from finrisk.explainprompt import SCHEMA_VERSION, validate_output

    estimate = calcs["derived"]
    fact = sample["revenue_ytd_2026"]
    inp = build_explanation_input(ws, task.task_id)
    item = {
        "item_id": "EI-1", "phenomenon": "反推值199641.73百万元",
        "kind": "hypothesis", "fact_refs": [fact.fact_id],
        "calc_refs": [estimate.calc_id], "evidence_refs": [], "candidate_refs": [],
        "support_extent": "仅为估算", "possible_causes": [], "hypotheses": [],
        "insufficient": [], "cannot_conclude": [],
        **inp.ctx.scope_of(estimate.calc_id),
        "value_ref": {"calc_id": estimate.calc_id, "value": "199641.73"},
    }
    payload = {"schema_version": SCHEMA_VERSION, "task_id": task.task_id,
               "explanation_items": [item], "global_gaps": [], "global_cannot_conclude": []}
    assert validate_output(json.dumps(payload), inp.ctx).ok
    item["period"] = inp.ctx.scope_of(fact.fact_id)["period"]
    rejected = validate_output(json.dumps(payload), inp.ctx)
    assert not rejected.ok
    assert rejected.checks["numeric_refs_match_tool_results"] is False


def test_shifted_result_period_requires_fresh_formal_review(ws, task, calcs):
    from hashlib import sha256

    estimate = calcs["derived"]
    claim = ws.add_claim(task, text="上年同期反推估算，仅作精度检查",
                         claim_type=ClaimType.NUMERIC,
                         refs=(ClaimRef(kind=RefKind.CALC, ref_id=estimate.calc_id),),
                         support=SupportStatus.SUPPORTED)
    ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="复核人甲")
    assert claim.claim_id in ws.export_decision(task).included
    old_basis = sha256(f"{estimate.calc_id}:{estimate.result}:0:0".encode()).hexdigest()
    with ws.store.tx() as conn:
        conn.execute("UPDATE review SET review_basis_hash=? WHERE claim_id=?",
                     (old_basis, claim.claim_id))
    assert claim.claim_id not in ws.export_decision(task).included
    ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="复核人乙")
    assert claim.claim_id in ws.export_decision(task).included
