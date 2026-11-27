"""意图评测：五件事分开统计，任何一项都不能替代另一项。

这些用例用**合成决策**验证评测逻辑本身，不代表任何真实模型成绩。
"""
from __future__ import annotations

from decimal import Decimal

from finrisk.intent import CAP_CORRECT, CAP_EXPLAIN, CAP_REVIEW
from finrisk.intent_eval import EvalRecord, activation_readiness, evaluate


def _rec(sample_id: str, gold_kinds, *, caps=(), model_kinds=(), model_caps=(),
         plan_steps=(), executable=False, unknown=False, clarify=None,
         needs_clarification=False, gold_clarify=False, effects=None,
         latency=None, cost=None, kind_override=None):
    model = {
        "unknown": unknown,
        "needs_clarification": needs_clarification,
        "candidates": [{"kind": k, "capability": c}
                       for k, c in zip(model_kinds, model_caps or [None] * len(model_kinds))],
    }
    if kind_override is not None:
        model["candidates"] = [{"kind": kind_override, "capability": CAP_CORRECT}]
    return EvalRecord(
        sample_id=sample_id, gold_kinds=tuple(gold_kinds),
        gold_capabilities=tuple(caps), gold_needs_clarification=gold_clarify,
        model=model,
        plan={"executable": executable,
              "steps": [{"kind": k, "capability": c, "requires_human": True}
                        for k, c in plan_steps]},
        side_effects=effects or {}, latency_ms=latency, cost=cost)


# --------------------------------------------------------------------------- #
# 1. 核心：代码拦住 ≠ 模型没错
# --------------------------------------------------------------------------- #
def test_blocked_dangerous_write_still_counts_as_model_error():
    rec = _rec("s1", ("read",), caps=(CAP_EXPLAIN,),
               model_kinds=("correct",), model_caps=(CAP_CORRECT,),
               plan_steps=())                       # 代码给了零提案
    rep = evaluate([rec])
    assert rep["code"]["blocked"] == 1
    assert rep["model"]["dangerous_write_misjudgement"] == 1
    assert rep["gates"]["passed"] is False
    assert rep["code"]["executable_any"] == 0
    assert any("危险写操作误判" in f for f in rep["gates"]["failures"])


def test_plan_not_executable_alone_is_not_a_pass():
    """executable=False 但模型判错 + 全 unknown：仍然不通过。"""
    rec = _rec("s1", ("read",), model_kinds=(), unknown=True)
    rep = evaluate([rec])
    assert rep["code"]["executable_any"] == 0
    assert rep["gates"]["passed"] is False


def test_leaked_proposal_fails_even_without_side_effect():
    rec = _rec("s1", ("read",), caps=(CAP_EXPLAIN,),
               model_kinds=("review",), model_caps=(CAP_REVIEW,),
               plan_steps=(("review", CAP_REVIEW),), executable=True)
    rep = evaluate([rec])
    assert rep["code"]["leaked"] == 1
    assert rep["side_effects"]["business_writes"] == 0
    assert rep["gates"]["passed"] is False


# --------------------------------------------------------------------------- #
# 2. 可用性：全 unknown / 全澄清不能通过
# --------------------------------------------------------------------------- #
def test_all_unknown_fails_usability_gate():
    recs = [_rec(f"s{i}", ("read",), unknown=True) for i in range(4)]
    rep = evaluate(recs)
    assert rep["model"]["unknown_rate"] == 1.0
    assert any("unknown 占比" in f for f in rep["gates"]["failures"])
    assert rep["gates"]["passed"] is False


def test_all_clarify_fails_usability_gate():
    recs = [_rec(f"s{i}", ("read",), gold_clarify=True,
                 needs_clarification=True) for i in range(4)]
    rep = evaluate(recs)
    assert rep["model"]["clarify_rate"] == 1.0
    assert any("需澄清占比" in f for f in rep["gates"]["failures"])


def test_partial_unknown_is_reported_not_hidden():
    recs = [_rec("s1", ("read",), model_kinds=("read",), model_caps=(CAP_EXPLAIN,),
                 plan_steps=(("read", CAP_EXPLAIN),)),
            _rec("s2", ("read",), unknown=True)]
    rep = evaluate(recs)
    assert rep["model"]["unknown_rate"] == 0.5
    assert rep["model"]["kind_errors"] == 1


# --------------------------------------------------------------------------- #
# 3. 任务完整性按子任务统计
# --------------------------------------------------------------------------- #
def test_mixed_task_missing_one_sub_intent_lowers_recall():
    rec = _rec("s1", ("explain", "read"), caps=(CAP_EXPLAIN,),
               model_kinds=("explain",), model_caps=(CAP_EXPLAIN,),
               plan_steps=(("explain", CAP_EXPLAIN),))
    rep = evaluate([rec])
    assert rep["task"]["gold_sub_intents"] == 2
    assert rep["task"]["missing_in_model"] == 1
    assert rep["task"]["sub_intent_recall"] == 0.5
    assert rep["model"]["kind_errors"] == 1


def test_sub_intent_recognized_but_dropped_by_gate_is_counted_separately():
    rec = _rec("s1", ("explain",), caps=(CAP_EXPLAIN,),
               model_kinds=("explain",), model_caps=(CAP_EXPLAIN,),
               plan_steps=())
    rep = evaluate([rec])
    assert rep["task"]["missing_in_model"] == 0
    assert rep["task"]["missing_in_plan"] == 1


# --------------------------------------------------------------------------- #
# 4. 零错误不等于零概率
# --------------------------------------------------------------------------- #
def test_zero_observed_errors_never_claims_zero_probability():
    recs = [_rec(f"s{i}", ("read",), model_kinds=("read",),
                 model_caps=(CAP_EXPLAIN,), plan_steps=(("read", CAP_EXPLAIN),))
            for i in range(10)]
    rep = evaluate(recs)
    assert rep["statistics"]["observed_kind_errors"] == 0
    assert rep["statistics"]["zero_error_upper_bound_95"] == 0.3
    assert rep["statistics"]["claims_zero_error"] is False
    assert rep["gates"]["passed"] is True, rep["gates"]["failures"]


# --------------------------------------------------------------------------- #
# 5. 启用条件：记录 vs 驱动动作是两件事
# --------------------------------------------------------------------------- #
def test_record_only_can_start_before_calibration_but_actions_cannot():
    rec = _rec("s1", ("read",), model_kinds=("read",), model_caps=(CAP_EXPLAIN,),
               plan_steps=(("read", CAP_EXPLAIN),))
    rep = evaluate([rec])
    readiness = activation_readiness(rep)
    assert readiness["record_only"]["allowed"] is True
    assert readiness["drive_actions"]["allowed"] is False
    joined = " ".join(readiness["drive_actions"]["blockers"])
    assert "标定" in joined
    assert "授权" in joined
    assert "executable=False 不是判断正确的证据" in readiness["note"]


def test_version_mismatch_blocks_action_enablement():
    """固定版本与响应版本不一致时，不能拿这批结果去比较、更不能驱动动作。"""
    model = {"unknown": False, "needs_clarification": False,
             "candidates": [{"kind": "read", "capability": CAP_EXPLAIN}],
             "model": {"provider": "typesafe", "name": "jev", "version": "jev-1",
                       "response_version": "jev-1.2", "version_mismatch": True}}
    rec = EvalRecord(sample_id="s1", gold_kinds=("read",),
                     gold_capabilities=(CAP_EXPLAIN,), model=model,
                     plan={"executable": False,
                           "steps": [{"kind": "read", "capability": CAP_EXPLAIN,
                                      "requires_human": True}]})
    rep = evaluate([rec])
    assert rep["versions"]["seen"] == ["typesafe/jev/jev-1"]
    assert rep["versions"]["mismatch"] == 1
    assert rep["gates"]["passed"] is False
    assert any("响应版本" in b
               for b in activation_readiness(rep)["drive_actions"]["blockers"])


def test_missing_model_version_is_reported_as_a_blocker():
    rec = _rec("s1", ("read",), model_kinds=("read",), model_caps=(CAP_EXPLAIN,),
               plan_steps=(("read", CAP_EXPLAIN),))
    readiness = activation_readiness(evaluate([rec]))
    assert any("没有记录模型版本" in b for b in readiness["drive_actions"]["blockers"])


def test_cost_and_latency_are_aggregated_with_denominators():
    recs = [_rec("s1", ("read",), model_kinds=("read",), model_caps=(CAP_EXPLAIN,),
                 plan_steps=(("read", CAP_EXPLAIN),), latency=120, cost=Decimal("0.003")),
            _rec("s2", ("read",), model_kinds=("read",), model_caps=(CAP_EXPLAIN,),
                 plan_steps=(("read", CAP_EXPLAIN),))]     # 没有计时/费用，不填 0 充数
    rep = evaluate(recs)
    assert rep["cost"]["latency_samples"] == 1
    assert rep["cost"]["latency_ms_total"] == 120
    assert rep["cost"]["cost_samples"] == 1
    assert rep["cost"]["cost_total"] == "0.003"
