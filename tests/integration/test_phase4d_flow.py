"""Phase 4D（离线，真实 Workspace）：路由决定 → 实际派发的入口级验证。

核心命题（对应《Agent开发经》「约束写进了状态，但实际执行没有采用」）：
- 路由说「不调用」时，真实入口必须**零外发**（外发计数为 0，不是仅看决定）；
- 配置身份与路由决定不一致时，入口在派发前拒绝；
- 预算预占在真实入口生效；账本跨入口调用持久。

所有「生成成功」都来自显式注入的 StubProvider（test_double=True）；
派发计数用不联网的 CountingAdapter（test_double=False）。
本文件不发起任何真实网络调用。
"""
from __future__ import annotations

import json

import pytest

from finrisk import explain
from finrisk.enums import Confirmation, PeriodType, UnitCode
from finrisk.explainprompt import SCHEMA_VERSION
from finrisk.intent import IntentContext, JevIntentDecider, plan_operations
from finrisk.modeladapter import (BudgetLedger, ModelRequest, ModelResult,
                                  ModelRuntime, StubProvider)
from finrisk.modelconfig import for_tests
from finrisk.routing import Purpose, RouteContext, Strategy

STUB = for_tests(mode="stub")


class CountingAdapter:
    """不联网派发替身（test_double=False）：统计实际外发次数。"""

    is_test_double = False
    label = "p4d-flow-counter"

    def __init__(self):
        self.invokes = 0

    def invoke(self, req: ModelRequest) -> ModelResult:
        self.invokes += 1
        return ModelResult(request_id=req.request_id, status="ok",
                           raw_text="{}", model_identity="p4d/counting")


@pytest.fixture()
def ready(ws, task, doc, sample):
    from finrisk.service import FactRef
    calc = ws.run_calc(task, "SPEC-001", {
        "ocf": FactRef.of(sample["ocf_ytd_2026"]),
        "profit": FactRef.of(sample["profit_ytd_2026"])})
    return ws, task, doc, sample, calc


def _output(inp) -> str:
    cal = sorted(inp.ctx.calc_ids)
    fids = sorted(inp.ctx.fact_ids)[:1]
    ev = [f["evidence_id"] for f in inp.payload["facts"] if f["fact_id"] in fids]
    scope = inp.ctx.scope_of(fids[0]) if fids else None
    it = {
        "item_id": "EI-1", "phenomenon": "经营现金流与净利润的关系待解释",
        "kind": "disclosure_fact", "fact_refs": fids,
        "calc_refs": cal[:1], "evidence_refs": ev[:1], "candidate_refs": [],
        "support_extent": "披露原文支持到已列示期间与合并口径",
        "possible_causes": [], "hypotheses": [], "insufficient": [],
        "cannot_conclude": [],
        "entity_id": scope["entity_id"] if scope else sorted(inp.ctx.entity_ids)[0],
        "period": scope["period"] if scope else sorted(inp.ctx.periods)[0],
        "unit_code": scope["unit_code"] if scope else sorted(inp.ctx.unit_codes)[0],
        "value_ref": ({"calc_id": cal[0], "value": inp.ctx.calc_values[cal[0]]}
                      if cal and inp.ctx.scope_of(cal[0]) == scope else None),
    }
    return json.dumps({"schema_version": SCHEMA_VERSION,
                       "task_id": inp.task_id,
                       "explanation_items": [it], "global_gaps": [],
                       "global_cannot_conclude": []}, ensure_ascii=False)


def _stub_runtime(text):
    return ModelRuntime(STUB, StubProvider(text, config=STUB, label="p4d-flow"))


def _real_cfg(tmp_path, **kw):
    import os
    os.environ.setdefault("P4D_FLOW_FAKE_KEY", "not-a-real-secret")
    base = dict(mode="real", provider="deepseek/tokenhub",
                endpoint="https://example.invalid/v1/chat/completions",
                model_id="deepseek/deepseek-flash",
                credential_env="P4D_FLOW_FAKE_KEY",
                provider_contract_verified=True,
                request_mapping_version="deepseek-flash-json-v1",
                response_mapping_version="deepseek-flash-json-v1",
                auth_header="Authorization", auth_scheme="Bearer",
                cost_budget=5.0, max_calls_total=10, max_calls_per_task=5,
                role="deepseek", currency="CNY")
    base.update(kw)
    return for_tests(**base)


# --------------------------------------------------------------------------- #
# ① role=NONE：证据返工 → 零外发
# --------------------------------------------------------------------------- #
def test_evidence_rework_returns_without_any_dispatch(ready):
    ws, task, *_ = ready
    counter = CountingAdapter()
    rt = ModelRuntime(_real_cfg("x"), counter)     # 占位；入口应拒绝外发
    cfg = _real_cfg("x")
    ctx = RouteContext(mode="real", provider=cfg.provider,
                       strategy=Strategy.ECONOMY,
                       purpose=Purpose.PRODUCT_EXPLAIN,
                       evidence_ready=False)
    d = explain.generate_draft(ws, task_id=task.task_id, config=cfg,
                               runtime=rt, request_id="REQ-p4d-rework",
                               route_context=ctx)
    assert counter.invokes == 0, "证据返工不得外发任何请求"
    assert d["status"] == "failed"
    assert d["failure"]["status"] == "evidence_rework"
    view = explain.draft_view(d)
    assert "未发起" in view["display_kind"] or "取证" in view["display_kind"]


def test_evidence_rework_without_injected_context_uses_input_eligibility(ready):
    """产品路径：路由上下文由服务端构造——输入无合格事实时同样零外发。"""
    ws, task, doc, sample, _calc = ready
    # 停用唯一计算并新增一个未确认事实之外，直接构造空输入任务
    t2 = ws.new_task(seed="p4d-empty")
    counter = CountingAdapter()
    cfg = _real_cfg("x")
    d = explain.generate_draft(ws, task_id=t2.task_id, config=cfg,
                               runtime=ModelRuntime(cfg, counter),
                               request_id="REQ-p4d-empty")
    assert counter.invokes == 0
    assert d["failure"]["status"] == "evidence_rework"


def test_reuse_declared_but_not_found_does_not_fall_through_to_model(ready):
    ws, task, *_ = ready
    counter = CountingAdapter()
    cfg = _real_cfg("x")
    rt = ModelRuntime(cfg, counter)
    inp = explain.build_explanation_input(ws, task.task_id)
    ctx = RouteContext(mode="real", provider=cfg.provider,
                       strategy=Strategy.ECONOMY,
                       purpose=Purpose.PRODUCT_EXPLAIN,
                       evidence_ready=True, reusable=True)
    d = explain.generate_draft(ws, task_id=task.task_id, config=cfg,
                               runtime=rt, request_id="REQ-p4d-reuse-miss",
                               route_context=ctx)
    assert counter.invokes == 0, "声明复用但找不到时不得改调模型"
    assert d["failure"]["status"] == "reuse_declared_but_not_found"


def test_reuse_hit_still_works_for_stub_drafts(ready):
    """正常幂等复用路径不受 NONE 分流影响（stub 草稿仍可复用）。"""
    ws, task, *_ = ready
    inp = explain.build_explanation_input(ws, task.task_id)
    d1 = explain.generate_draft(ws, task_id=task.task_id, config=STUB,
                                runtime=_stub_runtime(_output(inp)),
                                request_id="REQ-p4d-reuse-1")
    assert d1["status"] == "generated"
    d2 = explain.generate_draft(ws, task_id=task.task_id, config=STUB,
                                runtime=_stub_runtime(_output(inp)),
                                request_id="REQ-p4d-reuse-2")
    assert d2["reused"] is True and d2["status"] == "generated"


# --------------------------------------------------------------------------- #
# ② 身份冲突 / 协议不匹配：派发前拒绝
# --------------------------------------------------------------------------- #
def test_identity_conflict_blocked_before_dispatch(ready):
    ws, task, *_ = ready
    counter = CountingAdapter()
    cfg = _real_cfg("x", model_id="hy4")      # 标签 deepseek、model 却是 hy4
    d = explain.generate_draft(ws, task_id=task.task_id, config=cfg,
                               runtime=ModelRuntime(cfg, counter),
                               request_id="REQ-p4d-conflict")
    assert counter.invokes == 0
    assert d["failure"]["status"] == "identity_conflict"
    assert "identity_conflict" in d["failure"]["error"]


def test_injected_runtime_cannot_bypass_identity_check(ready):
    """注入 runtime 不是绕过身份核对的通道：real 模式下同样拦截。"""
    ws, task, *_ = ready
    counter = CountingAdapter()
    cfg = _real_cfg("x", provider="hy4/tokenhub", model_id="hy4",
                    request_mapping_version="tokenhub-hy4-json-v1",
                    response_mapping_version="tokenhub-hy4-json-v1",
                    role="hy4")
    # 路由：provider 是 hy4 → wants_hy4 → 门禁关闭（默认策略）→ routing_blocked
    d = explain.generate_draft(ws, task_id=task.task_id, config=cfg,
                               runtime=ModelRuntime(cfg, counter),
                               request_id="REQ-p4d-hy4-gate")
    assert counter.invokes == 0
    assert d["failure"]["status"] == "routing_blocked"


def test_protocol_mismatch_blocked_at_entry(ready):
    ws, task, *_ = ready
    counter = CountingAdapter()
    cfg = _real_cfg("x", request_mapping_version="jev-state-v1",
                    response_mapping_version="jev-state-v1")
    d = explain.generate_draft(ws, task_id=task.task_id, config=cfg,
                               runtime=ModelRuntime(cfg, counter),
                               request_id="REQ-p4d-proto")
    assert counter.invokes == 0
    assert d["failure"]["status"] == "dispatch_config_unresolved"


# --------------------------------------------------------------------------- #
# ③ 预算预占在真实入口生效
# --------------------------------------------------------------------------- #
def test_persistent_budget_blocks_second_product_entry_call(ready):
    ws, task, *_ = ready
    cfg = _real_cfg("x", max_calls_total=1, max_calls_per_task=1,
                    unknown_cost_reserve=2.0)
    counter = CountingAdapter()
    d1 = explain.generate_draft(ws, task_id=task.task_id, config=cfg,
                                runtime=ModelRuntime(cfg, counter),
                                request_id="REQ-p4d-budget-1")
    assert d1["status"] == "failed"
    assert counter.invokes == 1, "第一次调用应真实派发（不联网替身）"
    ledger = BudgetLedger.load(explain._root(ws) / "budget.json")
    assert ledger.total_calls == 1
    # 第二次入口调用：持久账本在执行点拦截
    d2 = explain.generate_draft(ws, task_id=task.task_id, config=cfg,
                                request_id="REQ-p4d-budget-2")
    assert d2["failure"]["status"] == "budget_exceeded"
    assert BudgetLedger.load(explain._root(ws) / "budget.json").total_calls == 1


def test_budget_exceeded_draft_has_zero_dispatch_note(ready):
    ws, task, *_ = ready
    cfg = _real_cfg("x", max_calls_total=0 if False else 1,
                    max_calls_per_task=1, unknown_cost_reserve=2.0)
    explain.generate_draft(ws, task_id=task.task_id, config=cfg,
                           runtime=ModelRuntime(cfg, CountingAdapter()),
                           request_id="REQ-p4d-note-1")
    counter = CountingAdapter()
    d2 = explain.generate_draft(ws, task_id=task.task_id, config=cfg,
                                runtime=ModelRuntime(cfg, counter),
                                request_id="REQ-p4d-note-2")
    assert counter.invokes == 0
    assert d2["failure"]["status"] == "budget_exceeded"


# --------------------------------------------------------------------------- #
# ④ Jev 意图判定（advisory / executable=False；门禁关闭时诚实 unknown）
# --------------------------------------------------------------------------- #
def _jev_normalized_ok() -> str:
    """模拟 JevStateProvider **归一化后**的输出（Phase 4E 官方线协议形状：
    answers 按 question_id 组织，choice 读取 choice 并保留 selected_probability）。"""
    return json.dumps({"model": "jev-1.14.0", "parse_problems": [], "answers": {
        "q_intent": {"question_id": "q_intent", "type": "choice",
                     "choice": "explain", "status": "ok",
                     "selected_probability": 0.9,
                     "probabilities": {"explain": 0.9, "read": 0.05,
                                       "mixed": 0.02, "unknown": 0.03},
                     "confidence_provider_returned": 0.87},
        "q_applicable": {"question_id": "q_applicable", "type": "noul",
                         "noul": 0.95, "status": "ok", "confidence": None},
        "q_needs_clarification": {"question_id": "q_needs_clarification",
                                  "type": "noul", "noul": 0.10,
                                  "status": "ok", "confidence": None},
    }}, ensure_ascii=False)


def test_jev_decider_offline_returns_unknown_without_dispatch():
    dec = JevIntentDecider()      # 默认 off 配置：不外发
    decision = dec.decide(IntentContext(utterance="解释现金流下降", task_id="T"))
    assert decision.advisory is True
    assert decision.unknown and decision.needs_clarification
    plan = plan_operations(IntentContext(utterance="x"), decision)
    assert plan.executable is False


def test_jev_decider_with_stub_runtime_maps_answers_to_candidate():
    from finrisk.intent import READ_CAPABILITIES
    cfg = for_tests(mode="stub")
    rt = ModelRuntime(cfg, StubProvider(_jev_normalized_ok(), config=cfg,
                                        label="jev-stub"))
    dec = JevIntentDecider(cfg, runtime=rt)
    decision = dec.decide(IntentContext(
        utterance="核验这份财报", task_id="T",
        allowed=READ_CAPABILITIES))     # 候选由 allowed 能力映射出合法 IntentKind
    assert decision.advisory is True
    assert not decision.unknown
    assert decision.candidates and decision.candidates[0].kind == "explain"
    assert decision.candidates[0].confidence_kind == "probability"
    assert plan_operations(IntentContext(utterance="x",
                                         allowed=READ_CAPABILITIES),
                           decision).executable is False


def test_jev_decider_missing_answers_stay_unknown():
    from finrisk.intent import READ_CAPABILITIES
    cfg = for_tests(mode="stub")
    rt = ModelRuntime(cfg, StubProvider(json.dumps({"answers": {
        "q_intent": {"question_id": "q_intent", "type": "choice",
                     "choice": "explain", "status": "unresolved",
                     "reason": "缺少答案"}}}), config=cfg, label="jev-stub"))
    dec = JevIntentDecider(cfg, runtime=rt)
    decision = dec.decide(IntentContext(
        utterance="核验", task_id="T", allowed=READ_CAPABILITIES))
    assert decision.unknown and decision.needs_clarification, \
        "必需问题未解决不得形成可靠业务判断"


def test_jev_decider_mixed_choice_flags_mixed():
    """Choice 选 mixed（多子任务无法用单一类别表达）→ 标 mixed 不丢子任务。"""
    from finrisk.intent import READ_CAPABILITIES
    cfg = for_tests(mode="stub")
    payload = json.dumps({"model": "jev-1.14.0", "parse_problems": [], "answers": {
        "q_intent": {"question_id": "q_intent", "type": "choice",
                     "choice": "mixed", "status": "ok",
                     "selected_probability": 0.85,
                     "probabilities": {"read": 0.1, "explain": 0.05,
                                       "mixed": 0.8, "unknown": 0.05}},
        "q_applicable": {"question_id": "q_applicable", "type": "noul",
                         "noul": 0.9, "status": "ok", "confidence": None},
        "q_needs_clarification": {"question_id": "q_needs_clarification",
                                  "type": "noul", "noul": 0.8,
                                  "status": "ok", "confidence": None}}})
    rt = ModelRuntime(cfg, StubProvider(payload, config=cfg, label="jev-stub"))
    dec = JevIntentDecider(cfg, runtime=rt)
    decision = dec.decide(IntentContext(
        utterance="先解释收入同比，再列出原文出处", task_id="T",
        allowed=READ_CAPABILITIES))
    assert decision.mixed is True
    assert decision.needs_clarification is True
    assert decision.candidates == (), "混合意图不冒充单一意图完成整任务"


# --------------------------------------------------------------------------- #
# ⑤ draft_view 显示状态区分
# --------------------------------------------------------------------------- #
def test_draft_view_distinguishes_new_failure_states(ready):
    ws, task, *_ = ready
    # A：provider/model 都是 hy4 → 成本门禁拦截（HY4 默认拒绝）
    cfg_a = _real_cfg("x", provider="hy4/tokenhub", model_id="hy4",
                      request_mapping_version="tokenhub-hy4-json-v1",
                      response_mapping_version="tokenhub-hy4-json-v1",
                      role="hy4")
    d = explain.generate_draft(ws, task_id=task.task_id, config=cfg_a,
                               runtime=ModelRuntime(cfg_a, CountingAdapter()),
                               request_id="REQ-p4d-view")
    view = explain.draft_view(d)
    assert view["display_kind"] == "成本/资格门禁拦截（未发起模型调用、费用 0）"
    # B：标签 deepseek、model 却是 hy4 → 派发前身份核对失败
    cfg_b = _real_cfg("x", model_id="hy4")
    d_b = explain.generate_draft(ws, task_id=task.task_id, config=cfg_b,
                                 runtime=ModelRuntime(cfg_b, CountingAdapter()),
                                 request_id="REQ-p4d-view-conflict")
    view_b = explain.draft_view(d_b)
    assert view_b["display_kind"] == "派发前身份核对失败（未发起模型调用、费用 0）"
    # C：空任务 → 证据返工视图
    t2 = ws.new_task(seed="p4d-view-empty")
    d2 = explain.generate_draft(ws, task_id=t2.task_id, config=_real_cfg("x"),
                                request_id="REQ-p4d-view-empty")
    view2 = explain.draft_view(d2)
    assert view2["display_kind"] == "证据不合格：不调用模型，回到取证/质检/澄清（外发 0 次）"
