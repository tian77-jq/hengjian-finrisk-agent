"""门禁：五层分开、四种权限、导出闸门不得一刀切。"""
import inspect

import pytest

from finrisk.service import FactRef
from finrisk import gates
from finrisk.domain import ClaimRef
from finrisk.enums import (ClaimType, Confirmation, FactOrigin, RefKind, ReviewDecision,
                           ReviewState, SupportDimension, SupportStatus)
from finrisk.errors import TaskIsolationViolation


def test_structural_findings_are_layered(ws, task, doc):
    key = ws.fact_key(task, field_code="revenue", period_start=task.period_start,
                      period_end=task.period_end, period_type=task.period_type,
                      unit_code=__import__("finrisk.enums", fromlist=["UnitCode"]).UnitCode.CNY_MM)
    rev = ws.put_fact(task, key, value=None, doc=doc, evidence=None)
    findings = gates.structural_check(rev)
    assert findings and all(f.layer == "L1" for f in findings)
    assert {f.code for f in findings} >= {"evidence_missing", "value_missing"}


def test_failed_record_can_still_be_persisted(ws, task, sample):
    rev = sample["revenue_ytd_2026"]
    assert gates.can_persist(rev) is True          # 失败/缺口同样要留痕
    assert gates.can_use_in_calc(rev) is True


def test_unconfirmed_not_usable(ws, task, doc):
    from finrisk.enums import UnitCode
    key = ws.fact_key(task, field_code="revenue", period_start=task.period_start,
                      period_end=task.period_end, period_type=task.period_type,
                      unit_code=UnitCode.CNY_MM)
    rev = ws.put_fact(task, key, value=1, doc=doc, evidence=None)
    assert gates.can_use_in_calc(rev) is False


def test_support_review_all_checked(ws, task, sample):
    claim = _claim(ws, task, sample)
    att = {d: True for d in SupportDimension}
    review = gates.support_review(claim, att)
    assert review.status is SupportStatus.SUPPORTED
    assert review.checked_all


def test_support_review_partial_when_dimensions_missing(ws, task, sample):
    claim = _claim(ws, task, sample)
    review = gates.support_review(claim, {SupportDimension.ENTITY: True})
    assert review.status is SupportStatus.PARTIAL
    assert "value" in review.missing


def test_support_review_unsupported_on_failed_dimension(ws, task, sample):
    claim = _claim(ws, task, sample)
    att = {d: True for d in SupportDimension}
    att[SupportDimension.VALUE] = False
    review = gates.support_review(claim, att)
    assert review.status is SupportStatus.UNSUPPORTED


def test_support_review_no_evidence_without_refs(ws, task):
    claim = ws.add_claim(task, text="没有引用的线索", claim_type=ClaimType.QUALITATIVE,
                         refs=(), support=SupportStatus.NO_EVIDENCE)
    assert gates.support_review(claim).status is SupportStatus.NO_EVIDENCE


def test_can_publish_requires_supported_and_review(ws, task, sample):
    claim = _claim(ws, task, sample)
    assert gates.can_publish(ws.store, claim) is False
    ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="甲")
    claim2 = ws.store.claims.get(task.task_id, claim.claim_id)
    assert gates.can_publish(ws.store, claim2) is True


def test_export_includes_good_and_blocks_bad(ws, task, sample, entity):
    good = _claim(ws, task, sample, seq=1, text="营业收入 215,653 百万元")
    ws.review_claim(task, good, decision=ReviewDecision.ACCEPT, reviewer="甲")
    bad = ws.add_claim(task, text="毛利率异常 45.3%", claim_type=ClaimType.QUALITATIVE,
                       refs=(), support=SupportStatus.NO_EVIDENCE, seq=2)

    decision = ws.export_decision(task)
    assert decision.allowed is True                      # 不因一条坏线索永久禁止导出
    assert good.claim_id in decision.included
    assert any(b["claim_id"] == bad.claim_id for b in decision.blocked)


def test_export_blocked_when_document_parse_failed(ws, task):
    ws.add_document(task, parse_status="failed", variant_no=1)
    decision = ws.export_decision(task)
    assert decision.allowed is False


def test_export_lists_gaps_without_blocking(ws, task, sample):
    ws.add_document(task, parse_status="partial", variant_no=2)
    claim = _claim(ws, task, sample)
    ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="甲")
    decision = ws.export_decision(task)
    assert decision.gaps
    assert decision.allowed is True
    assert claim.claim_id in decision.included


def test_export_gate_has_no_bypass_parameter():
    params = list(inspect.signature(gates.export_gate).parameters)
    assert params == ["store", "task_id"]
    assert not any("stale" in p or "force" in p or "allow" in p for p in params)


def test_citation_check_flags_dangling_ref(ws, task):
    claim = ws.add_claim(task, text="引用不存在的事实", claim_type=ClaimType.NUMERIC,
                         refs=(ClaimRef(kind=RefKind.FACT, ref_id="FCT-deadbeef",
                                        revision_no=1),),
                         support=SupportStatus.SUPPORTED)
    findings = gates.citation_check(claim, ws.store)
    assert any(f.code == "dangling_ref" and f.layer == "L3" for f in findings)


def test_citation_check_requires_revision_number(ws, task, sample):
    claim = ws.add_claim(task, text="未指定修订", claim_type=ClaimType.NUMERIC,
                         refs=(ClaimRef(kind=RefKind.FACT,
                                        ref_id=sample["revenue_ytd_2026"].fact_id,
                                        revision_no=None),),
                         support=SupportStatus.SUPPORTED)
    findings = gates.citation_check(claim, ws.store)
    assert any(f.code == "ref_no_revision" for f in findings)


def test_arithmetic_findings_are_l2(ws, task, sample, entity):
    calc = ws.run_calc(task, "SPEC-001", {
        "ocf": FactRef.of(sample["ocf_ytd_2026"]),
        "profit": FactRef.of(sample["profit_ytd_2026"])})
    ws.revise_fact(task, sample["ocf_ytd_2026"], new_value=1, reason="触发失效",
                   expected_version=ws.store.tasks.version(task.task_id))
    calc2 = ws.store.calcs.get(task.task_id, calc.calc_id)
    findings = gates.arithmetic_check(calc2)
    assert any(f.code == "calc_invalidated" and f.layer == "L2" for f in findings)


def _claim(ws, task, sample, seq=1, text="营业收入 215,653 百万元"):
    return ws.add_claim(
        task, text=text, claim_type=ClaimType.NUMERIC,
        refs=(ClaimRef(kind=RefKind.FACT, ref_id=sample["revenue_ytd_2026"].fact_id,
                       revision_no=sample["revenue_ytd_2026"].revision_no),),
        support=SupportStatus.SUPPORTED, seq=seq)
