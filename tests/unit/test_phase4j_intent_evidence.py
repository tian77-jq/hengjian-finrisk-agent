"""Phase 4J J3：意图判定的**证据可回溯**契约（全离线，传输替身）。

背景（真实重测发现的问题）：
- 六条真实回执里，`c1`/`c3` 的对象选择与期望一致，但意图未形成合法候选；
  原始逐问题答案没保留，不能断言它们必然是 `choice=unknown`。
  以下unknown/非法答案/澄清概率都是独立合成反例，不是原模型回执的还原。
- 于是"选择对了但意图没判出来"这一类分叉无法归因，只能记成"模型没过"。

本文件锁住三条契约：
1. 未形成候选（`q_intent=unknown`）时，**仍保留**该选项的
   `selected_probability` —— 否则失败用例永远没有概率可看；
2. 澄清判断的 `noul` 值与对象的 pick/drop 结果**分别可见**，不被压成布尔；
3. 审计记录（持久证据）与回执一样带 `target_scope`/`analysis_depth`/
   `answer_view`/`triage_diagnostic`，且**不含**模型自由文本与用户原话。

这些用例只验证"记录了什么"，**不改变任何判定结果**，也不代表阈值已标定。
"""
from __future__ import annotations

import json

import pytest

from finrisk import scope as scope_mod
from finrisk.intent import (READ_CAPABILITIES, IntentContext, JevIntentDecider,
                            Referable, compact_answers, plan_operations,
                            record_decision)
from finrisk.modeladapter import ModelRuntime, StubProvider
from finrisk.modelconfig import for_tests

FP = "FPHASH00000000000000"
CFG = for_tests(mode="stub")

REFS = (
    Referable(kind="fact", ref_id="FCT-AAA", short="营业总收入", ordinal=1,
              revision_no=1),
    Referable(kind="fact", ref_id="FCT-BBB", short="净利润", ordinal=2,
              revision_no=1),
)


def _answers(*, intent: dict, clarify: float = 0.10, applicable: float = 0.95,
             picks=(1,), drops=(2,)) -> str:
    """构造 Jev **归一化后**的线协议答案（questions 为 question_id map）。"""
    body = {
        "q_intent": {"question_id": "q_intent", "type": "choice", **intent},
        "q_applicable": {"question_id": "q_applicable", "type": "noul",
                         "noul": applicable, "status": "ok",
                         "confidence": None},
        "q_needs_clarification": {"question_id": "q_needs_clarification",
                                  "type": "noul", "noul": clarify,
                                  "status": "ok", "confidence": None},
        scope_mod.scope_question_id(FP): {
            "question_id": scope_mod.scope_question_id(FP), "type": "choice",
            "choice": "refs", "status": "ok"},
    }
    for ordinal in picks:
        qid = scope_mod.pick_question_id(FP, ordinal)
        body[qid] = {"question_id": qid, "type": "noul", "noul": 0.95,
                     "status": "ok", "confidence": None}
    for ordinal in drops:
        qid = scope_mod.drop_question_id(FP, ordinal)
        body[qid] = {"question_id": qid, "type": "noul", "noul": 0.95,
                     "status": "ok", "confidence": None}
    return json.dumps({"model": "jev-1.14.0", "parse_problems": [],
                       "answers": body}, ensure_ascii=False)


def _decide(raw: str, *, utterance: str = "只看营业收入这一项"):
    rt = ModelRuntime(CFG, StubProvider(raw, config=CFG, label="jev-double"))
    dec = JevIntentDecider(CFG, runtime=rt, target_registry_hash=FP)
    ctx = IntentContext(utterance=utterance, task_id="TSK-1", task_version=1,
                        allowed=READ_CAPABILITIES, referable=REFS)
    return ctx, dec.decide(ctx)


class _Audit:
    """最小审计替身：只记录 write 调用，不碰任何表。"""

    def __init__(self):
        self.events = []

    def write(self, kind, **kwargs):
        self.events.append((kind, kwargs))
        return "AUD-test"


# --------------------------------------------------------------------------- #
# ① 未知选项的概率不得丢失（合成失败类型，不冒充c1/c3的确定根因）
# --------------------------------------------------------------------------- #
def test_unknown_choice_keeps_probability_and_picks():
    raw = _answers(intent={"choice": "unknown", "status": "ok",
                           "selected_probability": 0.51,
                           "confidence_provider_returned": 0.44})
    ctx, decision = _decide(raw)

    assert decision.unknown is True, "q_intent=unknown 不得形成候选"
    assert decision.candidates == ()
    # 关键：失败用例也要能看见"模型给 unknown 的分量是多少"
    assert decision.answer_view["q_intent"]["choice"] == "unknown"
    assert decision.answer_view["q_intent"]["selected_probability"] == 0.51
    assert decision.answer_view["q_intent"]["confidence_provider_returned"] == 0.44
    # 对象选择仍然被记录（这正是 J3 要分开看的那一项）
    assert decision.target_scope["scope"] == "refs"
    assert [p["ref_id"] for p in decision.target_scope["picks"]] == ["FCT-AAA"]
    assert [d["ref_id"] for d in decision.target_scope["drops"]] == ["FCT-BBB"]
    # 未请求深度时显式标注，不留空
    assert decision.analysis_depth["status"] == "not_requested"


def test_unknown_is_not_attributed_to_threshold():
    """unknown 来自模型判断，不来自 0.80：计划里不得出现阈值拦截话术。"""
    raw = _answers(intent={"choice": "unknown", "status": "ok",
                           "selected_probability": 0.79})
    ctx, decision = _decide(raw)
    plan = plan_operations(ctx, decision)
    assert plan.executable is False
    assert not any("低于阈值" in r for r in plan.reasons), \
        "0.80 是未标定占位值，不能把 unknown 说成被阈值拦下"


# --------------------------------------------------------------------------- #
# ② 澄清概率与意图概率分别可见（真实 c4 的失败类型）
# --------------------------------------------------------------------------- #
def test_clarification_probability_visible_separately():
    raw = _answers(intent={"choice": "read", "status": "ok",
                           "selected_probability": 0.74},
                   clarify=0.62, picks=())
    ctx, decision = _decide(raw, utterance="只看营业总收入，其他都不要")

    assert decision.unknown is False
    assert decision.candidates and decision.candidates[0].kind == "read"
    assert str(decision.candidates[0].confidence) == "0.74"
    assert decision.needs_clarification is True
    # 三个数分别留痕：意图概率 0.74、澄清 0.62、适用性 0.95
    assert decision.answer_view["q_intent"]["selected_probability"] == 0.74
    assert decision.answer_view["q_needs_clarification"]["noul"] == 0.62
    assert decision.answer_view["q_applicable"]["noul"] == 0.95
    assert "需澄清" in decision.reason


def test_clarification_below_boundary_does_not_block():
    raw = _answers(intent={"choice": "read", "status": "ok",
                           "selected_probability": 0.91},
                   clarify=0.10, picks=(1,))
    ctx, decision = _decide(raw, utterance="看第一项")
    assert decision.needs_clarification is False
    assert decision.answer_view["q_needs_clarification"]["noul"] == 0.10


# --------------------------------------------------------------------------- #
# ③ 审计记录必须带五项，且不含自由文本/用户原话
# --------------------------------------------------------------------------- #
def test_audit_payload_carries_split_views():
    raw = _answers(intent={"choice": "unknown", "status": "ok",
                           "selected_probability": 0.51},
                   clarify=0.62)
    ctx, decision = _decide(raw, utterance="只看营业收入这一项")
    audit = _Audit()
    record_decision(audit, task_id="TSK-1", ctx=ctx, decision=decision,
                    plan=plan_operations(ctx, decision))

    kind, kwargs = audit.events[0]
    assert kind == "intent_decision_recorded"
    dec = kwargs["payload"]["decision"]
    for key in ("target_scope", "analysis_depth", "answer_view",
                "triage_diagnostic", "reason", "candidates"):
        assert key in dec, f"审计缺 {key}：失败用例将无法回溯"
    assert dec["target_scope"]["picks"][0]["ref_id"] == "FCT-AAA"
    assert dec["answer_view"]["q_needs_clarification"]["noul"] == 0.62
    assert dec["analysis_depth"]["status"] == "not_requested"

    blob = json.dumps(kwargs["payload"], ensure_ascii=False)
    assert "只看营业收入这一项" not in blob, "用户原话不进审计"
    assert "messages" not in blob and "raw_text" not in blob


def test_compact_answers_is_a_whitelist_projection():
    view = compact_answers({
        "q_intent": {"choice": "read", "selected_probability": 0.8,
                     "reason": "模型自由文本不该落盘", "secret": "x"},
        "q_other": "not-a-mapping",
    })
    assert view == {"q_intent": {"choice": "read", "selected_probability": 0.8}}


def test_answer_view_reaches_receipt_dict():
    raw = _answers(intent={"choice": "unknown", "status": "ok",
                           "selected_probability": 0.51})
    _, decision = _decide(raw)
    as_dict = decision.as_dict()
    assert as_dict["answer_view"]["q_intent"]["selected_probability"] == 0.51
    assert as_dict["analysis_depth"]["status"] == "not_requested"
    assert as_dict["target_scope"]["scope"] == "refs"


@pytest.mark.parametrize("utterance", ["只看第二项", "第一项和第三项"])
def test_evidence_fields_never_enter_outbound_payload(utterance):
    """证据字段只在本地留痕：发送内容摘要里不得出现，否则等于多发数据。"""
    raw = _answers(intent={"choice": "read", "status": "ok",
                           "selected_probability": 0.9})
    ctx, decision = _decide(raw, utterance=utterance)
    sent = ctx.minimize()
    assert "answer_view" not in sent
    assert "target_scope" not in sent
    assert decision.answer_view, "本地视图必须有内容"
    # 指纹只由发送内容决定，可复算
    import hashlib
    recomputed = hashlib.sha256(json.dumps(
        sent, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    assert ctx.fingerprint() == recomputed
