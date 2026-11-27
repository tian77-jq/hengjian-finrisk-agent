"""Patch：范围校验、版本冲突、幂等、下游失效。"""
from decimal import Decimal

import pytest

from finrisk.service import FactRef
from finrisk.domain import ClaimRef, NewFactRevision, PatchSpec
from finrisk.enums import (ClaimType, FactOrigin, RefKind, ReviewDecision, ReviewState,
                           SupportStatus)
from finrisk.errors import IdempotencyConflict, ScopeViolation, VersionConflict
from finrisk.tx.patch import apply_patch


def _calc_001(ws, task, sample, entity):
    return ws.run_calc(task, "SPEC-001", {
        "ocf": FactRef.of(sample["ocf_ytd_2026"]),
        "profit": FactRef.of(sample["profit_ytd_2026"])})


def test_revision_invalidates_calc_claim_and_review(ws, task, sample, entity):
    calc = _calc_001(ws, task, sample, entity)
    claim = ws.add_claim(task, text="经营现金流为净利润的 2.8633 倍",
                         claim_type=ClaimType.NUMERIC,
                         refs=(ClaimRef(kind=RefKind.CALC, ref_id=calc.calc_id),),
                         support=SupportStatus.SUPPORTED)
    ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="复核人甲")

    result = ws.revise_fact(task, sample["ocf_ytd_2026"], new_value=Decimal("212500"),
                            reason="人工核对第 2 页", expected_version=ws.store.tasks.version(task.task_id))

    assert calc.calc_id in result.invalidated_calcs
    assert ws.store.calcs.get(task.task_id, calc.calc_id).invalidated is True
    assert ws.store.claims.get(task.task_id, claim.claim_id).review_state is ReviewState.STALE
    assert ws.store.reviews.list_for_claim(task.task_id, claim.claim_id)[0].stale is True
    assert ws.store.tasks.version(task.task_id) == result.task_version


def test_declared_scope_violation_rolls_back(ws, task, sample):
    rev = sample["revenue_ytd_2026"]
    before = len(ws.store.facts.revisions(task.task_id, rev.fact_id))
    spec = PatchSpec(
        task_id=task.task_id, reason="越界修改", payload_hash="h1",
        changes=(NewFactRevision(fact_id=rev.fact_id, origin=FactOrigin.MANUAL_CORRECTION,
                                 normalized_value=Decimal("1"), unit_code=rev.unit_code,
                                 currency=rev.currency, doc_id=rev.doc_id,
                                 evidence_id=rev.evidence_id),),
        expected_version=ws.store.tasks.version(task.task_id),
        changed_fields=("fact:OTHER",))
    with pytest.raises(ScopeViolation):
        apply_patch(ws.store, spec, audit=ws.audit)
    assert len(ws.store.facts.revisions(task.task_id, rev.fact_id)) == before
    assert ws.store.tasks.version(task.task_id) == spec.expected_version


def test_version_conflict(ws, task, sample):
    rev = sample["revenue_ytd_2026"]
    spec = PatchSpec(
        task_id=task.task_id, reason="过期版本", payload_hash="h2",
        changes=(NewFactRevision(fact_id=rev.fact_id, origin=FactOrigin.MANUAL_CORRECTION,
                                 normalized_value=Decimal("1"), unit_code=rev.unit_code,
                                 currency=rev.currency, doc_id=rev.doc_id),),
        expected_version=99, changed_fields=(f"fact:{rev.fact_id}",))
    with pytest.raises(VersionConflict):
        apply_patch(ws.store, spec, audit=ws.audit)


def test_preserved_field_must_not_change(ws, task, sample):
    rev = sample["revenue_ytd_2026"]
    spec = PatchSpec(
        task_id=task.task_id, reason="声明保持却又改动", payload_hash="h3",
        changes=(NewFactRevision(fact_id=rev.fact_id, origin=FactOrigin.MANUAL_CORRECTION,
                                 normalized_value=Decimal("2"), unit_code=rev.unit_code,
                                 currency=rev.currency, doc_id=rev.doc_id),),
        expected_version=ws.store.tasks.version(task.task_id),
        changed_fields=(f"fact:{rev.fact_id}",),
        preserved_fields=(rev.fact_id,))
    with pytest.raises(ScopeViolation):
        apply_patch(ws.store, spec, audit=ws.audit)


def test_idempotent_replay_same_payload(ws, task, sample):
    rev = sample["revenue_ytd_2026"]
    first = ws.revise_fact(task, rev, new_value=Decimal("215653"), reason="同一次请求",
                           idem_key="k-1", expected_version=ws.store.tasks.version(task.task_id))
    second = ws.revise_fact(task, rev, new_value=Decimal("215653"), reason="同一次请求",
                            idem_key="k-1", expected_version=ws.store.tasks.version(task.task_id))
    assert first.replayed is False
    assert second.replayed is True
    assert second.patch_id == first.patch_id
    assert len(ws.store.facts.revisions(task.task_id, rev.fact_id)) == 2


def test_same_key_different_payload_conflicts(ws, task, sample):
    rev = sample["revenue_ytd_2026"]
    ws.revise_fact(task, rev, new_value=Decimal("215653"), reason="第一次", idem_key="k-2", expected_version=ws.store.tasks.version(task.task_id))
    with pytest.raises(IdempotencyConflict):
        ws.revise_fact(task, rev, new_value=Decimal("215700"), reason="第一次",
                           idem_key="k-2", expected_version=ws.store.tasks.version(task.task_id))


def test_multiple_changes_are_all_applied(ws, task, sample):
    a = sample["revenue_ytd_2026"]
    b = sample["profit_ytd_2026"]
    spec = PatchSpec(
        task_id=task.task_id, reason="两处人工纠正", payload_hash="h4",
        changes=(
            NewFactRevision(fact_id=a.fact_id, origin=FactOrigin.MANUAL_CORRECTION,
                            normalized_value=Decimal("215653"), unit_code=a.unit_code,
                            currency=a.currency, doc_id=a.doc_id),
            NewFactRevision(fact_id=b.fact_id, origin=FactOrigin.MANUAL_CORRECTION,
                            normalized_value=Decimal("74262"), unit_code=b.unit_code,
                            currency=b.currency, doc_id=b.doc_id),
        ),
        expected_version=ws.store.tasks.version(task.task_id),
        changed_fields=(f"fact:{a.fact_id}", f"fact:{b.fact_id}"))
    res = apply_patch(ws.store, spec, audit=ws.audit)
    assert len(res.applied) == 2
    assert ws.store.facts.effective(task.task_id, a.fact_id).revision_no == 2
    assert ws.store.facts.effective(task.task_id, b.fact_id).revision_no == 2
