"""Offline contract tests; model response fixtures do not prove live quality."""
import json
from decimal import Decimal

import pytest

from finrisk import scope
from finrisk.intent import (IntentContext, JevIntentDecider, READ_CAPABILITIES,
                            Referable, build_jev_questions, plan_operations,
                            record_decision)
from finrisk.modeladapter import ModelRuntime, StubProvider
from finrisk.modelconfig import for_tests

REFS = (Referable(kind="fact", ref_id="FCT-A", ordinal=1, revision_no=1,
                 short="营业收入"),
        Referable(kind="fact", ref_id="FCT-B", ordinal=2, revision_no=1,
                 short="净利润"))
SCOPE_REFS = tuple(scope.ScopeRef(r.ordinal, r.kind, r.ref_id, r.revision_no,
                                 r.short) for r in REFS)
FP = scope.registry_fingerprint("TSK-1", 1, SCOPE_REFS)


def decide(*, choice="scoped_only", probability=.95, picks=(2,), drops=(),
           clarify=.01, applicable=.99, refs=REFS, fp=FP, allowed=READ_CAPABILITIES,
           depth=True, utterance="只看第二项", audit=None, omit_question=None):
    answers = {
        "q_intent": {"type": "choice", "status": "ok", "choice": choice,
                     "selected_probability": probability,
                     "confidence_provider_returned": .87},
        "q_applicable": {"type": "noul", "status": "ok", "noul": applicable},
        "q_needs_clarification": {"type": "noul", "status": "ok", "noul": clarify},
        "q_analysis_depth": {"type": "choice", "status": "ok", "choice": "daily",
                             "selected_probability": .99},
        scope.scope_question_id(fp): {"type": "choice", "status": "ok",
                                      "choice": "refs"},
    }
    for r in refs:
        answers[scope.pick_question_id(fp, r.ordinal)] = {
            "type": "noul", "status": "ok", "noul": .99 if r.ordinal in picks else .01}
        answers[scope.drop_question_id(fp, r.ordinal)] = {
            "type": "noul", "status": "ok", "noul": .99 if r.ordinal in drops else .01}
    if omit_question:
        answers.pop(omit_question, None)
    cfg = for_tests(mode="stub")

    class Capture(StubProvider):
        def invoke(self, req):
            self.request = req
            return super().invoke(req)

    provider = Capture(json.dumps({"answers": answers, "model": "jev-1.14.0"}),
                       config=cfg, label="scope-only-offline")
    runtime = ModelRuntime(cfg, provider)
    ctx = IntentContext(utterance=utterance, task_id="TSK-1", task_version=1,
                        allowed=allowed, referable=refs)
    dec = JevIntentDecider(cfg, runtime=runtime, include_depth=depth,
                          target_registry_hash=fp).decide(ctx)
    plan = plan_operations(ctx, dec)
    if audit is not None:
        record_decision(audit, task_id="TSK-1", ctx=ctx, decision=dec, plan=plan)
    return dec, plan, provider.request


def test_option_is_offered_only_with_current_registry_and_read_capability():
    questions, mapping = build_jev_questions(READ_CAPABILITIES, include_depth=True,
                                            registry=SCOPE_REFS, registry_hash=FP)
    assert "scoped_only" in questions["q_intent"]["criteria"]
    assert mapping["scoped_only"] == "read.facts"
    for allowed, depth, refs in [(READ_CAPABILITIES, False, SCOPE_REFS),
                                (READ_CAPABILITIES, True, ()),
                                (frozenset({"correct.fact"}), True, SCOPE_REFS)]:
        q, m = build_jev_questions(allowed, include_depth=depth,
                                   registry=refs, registry_hash=FP)
        assert "scoped_only" not in q["q_intent"]["criteria"]
        assert "scoped_only" not in m


def test_scope_only_normalizes_to_read_and_preserves_raw_answer_and_probability():
    dec, plan, request = decide()
    assert dec.unknown is False and dec.needs_clarification is False
    assert dec.candidates[0].kind == "read"
    assert dec.candidates[0].refs == ("FCT-B",)
    assert dec.candidates[0].confidence == Decimal("0.95")
    assert dec.answer_view["q_intent"]["choice"] == "scoped_only"
    assert len(plan.steps) == 1 and plan.steps[0].kind == "read"
    assert plan.executable is False
    assert request.prompt_version == "jev-intent-depth-v5"


@pytest.mark.parametrize("kwargs", [
    {"refs": (), "fp": ""}, {"depth": False}, {"picks": ()},
    {"picks": (2,), "drops": (2,)}, {"fp": "stale-fingerprint"},
    {"omit_question": scope.drop_question_id(FP, 1)},
    {"allowed": frozenset({"correct.fact"})},
])
def test_alias_never_creates_a_proposal_without_valid_current_scope(kwargs):
    dec, plan, _ = decide(**kwargs)
    assert dec.unknown or dec.needs_clarification
    assert plan.steps == ()


@pytest.mark.parametrize("kwargs", [
    {"choice": "unknown"}, {"choice": "mixed"}, {"probability": .73},
    {"clarify": .9}, {"applicable": .1},
])
def test_scope_picks_do_not_bypass_original_intent_or_confidence_gates(kwargs):
    _, plan, _ = decide(**kwargs)
    assert plan.steps == ()


def test_explicit_explanation_is_not_normalized_to_read():
    dec, plan, _ = decide(choice="explain", allowed=frozenset({"read.facts", "explain"}),
                          utterance="解释第二项，其他不要")
    assert dec.candidates[0].kind == "explain"
    assert plan.steps[0].kind == "explain"


def test_recorded_candidate_and_raw_answer_both_survive_audit():
    class Audit:
        def write(self, kind, **kw):
            self.payload = kw["payload"]
    audit = Audit()
    decide(audit=audit)
    d = audit.payload["decision"]
    assert d["candidates"][0]["kind"] == "read"
    assert d["answer_view"]["q_intent"]["choice"] == "scoped_only"
    assert d["answer_view"]["q_intent"]["selected_probability"] == .95
