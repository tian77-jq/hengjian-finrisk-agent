"""Phase 4C：三模型分工与成本门禁的正反例（纯逻辑，零网络、零模型调用）。

用户 2026-11-07 11:39 的约束：HY4 单价高，后期大量调试/提问/测试承担不起。
这里验证的是**入口会不会花钱**，不是模型效果；不发起任何 provider 调用。
"""
from __future__ import annotations

import re

import pytest

from finrisk.routing import (ModelRole, Purpose, RouteContext, RoutePolicy,
                             Strategy, build_role_config, decide_route,
                             default_policy, load_policy, pack_jev_questions, resolve_dispatch_config)


@pytest.mark.parametrize("strategy", [Strategy.ECONOMY, Strategy.BALANCED])
def test_default_online_strategies_never_route_to_hy4(strategy):
    d = decide_route(RouteContext(mode="real", provider="deepseek/tokenhub",
                                  strategy=strategy))
    assert d.role is ModelRole.DEEPSEEK
    assert d.allowed and d.cost_class == "low"
    assert "HY4 在线调用上限 0" in d.reason


def test_default_submitted_hy4_provider_is_blocked_in_real_mode():
    """默认配置沿用的是已提交 HY4 路线；real 模式必须被成本闸门拦下。"""
    d = decide_route(RouteContext(mode="real"))
    assert not d.allowed and d.blocks_real_call
    assert "hy4_gate_closed" in d.reason
    assert "policy.hy4_enabled" in d.gates


def test_product_jev_and_hy4_unlimited_keep_explicit_role_gate():
    from dataclasses import replace
    policy = load_policy({"FINRISK_ROUTE_STRATEGY": "task_quality", "FINRISK_ROUTE_HY4_ENABLED": "1"})
    assert policy.budget_for(ModelRole.JEV).max_calls_total == 0
    assert policy.budget_for(ModelRole.JEV).max_calls_per_task == 0
    ctx = RouteContext(mode="real", provider="hy4", strategy=Strategy.TASK_QUALITY,
                       purpose=Purpose.PRODUCT_EXPLAIN, explicit_hy4=True, hy4_calls_used=1200)
    allowed = decide_route(ctx, policy)
    assert allowed.role is ModelRole.HY4 and not allowed.blocks_real_call
    cfg = build_role_config(ModelRole.HY4, policy)
    resolved, errors = resolve_dispatch_config(cfg, allowed, policy)
    assert not errors and (resolved.max_calls_total, resolved.max_calls_per_task) == (0, 0)
    finite = replace(policy, hy4_max_calls_total=5)
    assert decide_route(ctx, finite).blocks_real_call
    assert resolve_dispatch_config(cfg, allowed, finite)[0].max_calls_total == 5
    assert resolve_dispatch_config(replace(cfg, max_calls_total=5), allowed, policy)[0].max_calls_total == 5
    assert decide_route(replace(ctx, explicit_hy4=False), policy).blocks_real_call


@pytest.mark.parametrize("purpose", [
    Purpose.TEST, Purpose.REGRESSION, Purpose.BROWSER_DRILL,
    Purpose.HEALTH, Purpose.CONFIG_READ,
])
def test_non_production_purposes_never_spend(purpose):
    """大量调试 / 回归 / 浏览器演练 / 健康刷新 / 配置读取一律不外发。"""
    d = decide_route(RouteContext(mode="real", purpose=purpose,
                                  provider="deepseek/tokenhub"))
    assert not d.allowed
    assert "non_production_purpose" in d.reason


def test_development_strategy_blocks_real_calls():
    d = decide_route(RouteContext(mode="real", strategy=Strategy.DEVELOPMENT,
                                  provider="deepseek/tokenhub"))
    assert not d.allowed and "development_strategy" in d.reason


@pytest.mark.parametrize("mode", ["off", "stub"])
def test_off_and_stub_are_not_blocked_because_they_cost_nothing(mode):
    """离线路径照常可跑；决策仍记录，便于审计，但不产生费用。"""
    d = decide_route(RouteContext(mode=mode, provider="deepseek/tokenhub",
                                  purpose=Purpose.TEST))
    assert d.allowed and d.role is ModelRole.DEEPSEEK


def test_policy_can_disable_all_real_calls():
    d = decide_route(RouteContext(mode="real", provider="deepseek/tokenhub"),
                     RoutePolicy(allow_real_calls=False))
    assert not d.allowed and "real_calls_disabled" in d.reason


def test_evidence_not_ready_returns_rework_not_a_model_upgrade():
    d = decide_route(RouteContext(mode="real", provider="deepseek/tokenhub",
                                  evidence_ready=False, complexity_signal=True))
    assert d.role is ModelRole.NONE and d.allowed
    assert "evidence_rework" in d.reason
    assert "不升级模型补造答案" in d.reason


def test_reuse_hit_does_not_call_any_model():
    d = decide_route(RouteContext(mode="real", provider="deepseek/tokenhub",
                                  reusable=True))
    assert d.role is ModelRole.NONE and d.allowed
    assert "idempotent_reuse" in d.reason


def test_complexity_signal_is_observed_but_not_upgraded():
    d = decide_route(RouteContext(mode="real", provider="deepseek/tokenhub",
                                  complexity_signal=True))
    assert d.role is ModelRole.DEEPSEEK
    assert "complexity_observed_not_upgraded" in d.gates


def test_intent_only_uses_jev_and_packs_questions():
    d = decide_route(RouteContext(mode="real", provider="deepseek/tokenhub",
                                  purpose=Purpose.INTENT_ONLY))
    assert d.role is ModelRole.JEV and d.cost_class == "cheap"
    assert d.jev_questions_packed


def test_jev_questions_are_packed_into_one_request():
    plan = pack_jev_questions(["意图判断", "候选相关性", "断言支持度", "是否需澄清"])
    assert plan["requests"] == 1 and plan["question_count"] == 4
    assert plan["questions"]["q3"] == "断言支持度"
    assert pack_jev_questions([])["requests"] == 0


def _hy4_ctx(**over) -> RouteContext:
    base = dict(mode="real", strategy=Strategy.HY4_BASELINE,
                purpose=Purpose.OFFLINE_EVALUATION, explicit_hy4=True,
                hy4_budget_confirmed=True, hy4_calls_used=0,
                provider="hy4/tokenhub")
    base.update(over)
    return RouteContext(**base)


def test_hy4_allowed_only_when_all_gates_are_open():
    d = decide_route(_hy4_ctx())
    assert d.allowed and d.role is ModelRole.HY4
    assert d.cost_class == "high"
    # 放行时 gates 是「已满足的门禁清单」，不是空、也不是未通过项。
    assert len(d.gates) == 6 and "strategy=hy4_baseline" in d.gates


@pytest.mark.parametrize("override, missing_gate", [
    ({"strategy": Strategy.ECONOMY}, "strategy=hy4_baseline"),
    ({"explicit_hy4": False}, "explicit_hy4=true"),
    ({"purpose": Purpose.PRODUCT_EXPLAIN}, "purpose=bounded_evaluation"),
    ({"hy4_budget_confirmed": False}, "hy4_budget_confirmed"),
    ({"hy4_calls_used": 20}, "under_hy4_call_cap"),
])
def test_hy4_gate_closed_when_any_condition_is_missing(override, missing_gate):
    d = decide_route(_hy4_ctx(**override))
    assert not d.allowed and "hy4_gate_closed" in d.reason
    assert missing_gate in d.gates


def test_code_cannot_open_hy4_when_policy_switch_is_off():
    """只改代码里的 strategy 不能绕过配置层的 hy4_enabled 开关。"""
    pol = RoutePolicy(strategy=Strategy.HY4_BASELINE, hy4_enabled=False)
    d = decide_route(_hy4_ctx(), pol)
    assert not d.allowed and "policy.hy4_enabled" in d.gates


def test_hy4_budget_is_not_confused_with_deepseek_budget():
    pol = default_policy()
    assert pol.budget_for(ModelRole.HY4).currency == "CNY"
    assert pol.budget_for(ModelRole.JEV).currency == "USD"
    assert pol.budget_for(ModelRole.HY4).max_calls_total == 20
    assert pol.budget_for(ModelRole.DEEPSEEK).max_calls_total == 0
    assert pol.budget_for(ModelRole.JEV).max_calls_total == 0
    assert pol.budget_for(ModelRole.DEEPSEEK).max_calls_per_task == 0
    # 币种不同，不做无单位相加；NONE 角色由路由直接阻断，不靠计数上限。
    assert pol.budget_for(ModelRole.NONE).max_calls_total == 0


def test_unknown_strategy_fails_closed_to_development():
    pol = load_policy({"FINRISK_ROUTE_STRATEGY": "turbo-cheap"})
    assert pol.strategy is Strategy.DEVELOPMENT
    d = decide_route(RouteContext(mode="real", strategy=pol.strategy,
                                  provider="deepseek/tokenhub"), pol)
    assert not d.allowed


def test_default_policy_disables_hy4_even_with_env_absent():
    pol = load_policy({})
    assert pol.strategy is Strategy.ECONOMY
    assert pol.hy4_enabled is False
    assert pol.allow_real_calls is True
    # 环境变量缺失时不能偷偷回到 200 的隐式上限：默认必须与字段一致（0 = 不限次数）。
    assert pol.deepseek_max_calls_total == 0
    assert pol.workspace_max_calls_total == 0
    # 显式给出上限时仍照旧生效，不限不是“把配置忽略掉”。
    capped = load_policy({"FINRISK_ROUTE_DEEPSEEK_MAX_CALLS": "7"})
    assert capped.deepseek_max_calls_total == 7


def test_hy4_switch_requires_explicit_env_flag():
    pol = load_policy({"FINRISK_ROUTE_STRATEGY": "hy4_baseline"})
    assert pol.strategy is Strategy.HY4_BASELINE
    assert pol.hy4_enabled is False          # 只改策略名不够
    pol2 = load_policy({"FINRISK_ROUTE_STRATEGY": "hy4_baseline",
                        "FINRISK_ROUTE_HY4_ENABLED": "1"})
    assert pol2.hy4_enabled is True


@pytest.mark.parametrize("role, model_id, currency", [
    (ModelRole.JEV, "jev-1.14.0", "USD"),
    (ModelRole.DEEPSEEK, "deepseek/deepseek-flash", "CNY"),
    (ModelRole.HY4, "hy4", "CNY"),
])
def test_role_config_templates_are_off_budgetless_and_keyless(role, model_id, currency):
    cfg = build_role_config(role)
    assert cfg.mode == "off" and cfg.model_id == model_id
    assert cfg.provider_contract_verified is False
    assert cfg.cost_budget == 0.0
    # 变量名本身含 API_KEY 字样是合规的；禁止的是**密钥值**进入配置/日志。
    assert re.fullmatch(r"[A-Z0-9_]+", cfg.credential_env)
    safe = cfg.safe_dict()
    assert safe["credential_available"] is False
    assert "credential_value" not in safe and "api_key_value" not in safe
    assert default_policy().budget_for(role).currency == currency


def test_decision_as_dict_is_serializable_for_audit():
    d = decide_route(RouteContext(mode="real", provider="deepseek/tokenhub"))
    obj = d.as_dict()
    assert obj["role"] == "deepseek" and obj["allowed"] is True
    assert isinstance(obj["gates"], list)


def test_live_evaluation_respects_requested_role_not_forcing_deepseek():
    """B1：LIVE_EVALUATION 必须能表达 Jev 目标——之前 Jev 被误派给 DeepSeek。

    直接验证路由责任层：requested_role 决定目标角色，不回落到 DeepSeek；
    HY4 目标在 live 分支也必须过独立门禁（不提前 return 绕过）。
    """
    pol = RoutePolicy(strategy=Strategy.ECONOMY, live_eval_enabled=True)
    # Jev 目标：路由应判定 JEV，且不会被改成 DEEPSEEK。
    d_jev = decide_route(RouteContext(
        mode="real", provider="", strategy=Strategy.ECONOMY,
        purpose=Purpose.LIVE_EVALUATION, evidence_ready=True,
        live_budget_confirmed=True, requested_role=ModelRole.JEV, task_id="T"),
        pol)
    assert d_jev.role is ModelRole.JEV
    assert d_jev.allowed
    # DeepSeek 目标：仍是 DEEPSEEK，互不串。
    d_ds = decide_route(RouteContext(
        mode="real", provider="", strategy=Strategy.ECONOMY,
        purpose=Purpose.LIVE_EVALUATION, evidence_ready=True,
        live_budget_confirmed=True, requested_role=ModelRole.DEEPSEEK, task_id="T"),
        pol)
    assert d_ds.role is ModelRole.DEEPSEEK
    # HY4 目标：策略不是 hy4_baseline 时门禁应关闭 → 拦截、不派发（不提前 return）。
    d_hy4 = decide_route(RouteContext(
        mode="real", provider="", strategy=Strategy.ECONOMY,
        purpose=Purpose.LIVE_EVALUATION, evidence_ready=True,
        live_budget_confirmed=True, requested_role=ModelRole.HY4, task_id="T"),
        pol)
    assert not d_hy4.allowed
    assert d_hy4.role is ModelRole.NONE
    assert d_hy4.blocks_real_call
    assert "hy4_gate_closed_in_live_eval" in d_hy4.reason
    # 同一门禁在策略正确时应放行（证明 live 与离线共用 _hy4_gates，不双份逻辑）。
    pol2 = RoutePolicy(strategy=Strategy.HY4_BASELINE, hy4_enabled=True,
                       live_eval_enabled=True)
    d_hy4_ok = decide_route(RouteContext(
        mode="real", provider="", strategy=Strategy.HY4_BASELINE,
        purpose=Purpose.LIVE_EVALUATION, evidence_ready=True,
        live_budget_confirmed=True, hy4_budget_confirmed=True,
        explicit_hy4=True,
        requested_role=ModelRole.HY4, task_id="T"), pol2)
    assert d_hy4_ok.role is ModelRole.HY4
    assert d_hy4_ok.allowed


def test_live_eval_unconfirmed_is_blocked_even_with_requested_role():
    """live_eval_enabled 缺位（或调用方自报确认）一律拦截；不接受调用方声明。"""
    pol = RoutePolicy(strategy=Strategy.ECONOMY)        # live_eval_enabled 默认 False
    d = decide_route(RouteContext(
        mode="real", provider="", strategy=Strategy.ECONOMY,
        purpose=Purpose.LIVE_EVALUATION, evidence_ready=True,
        live_budget_confirmed=False, requested_role=ModelRole.JEV, task_id="T"),
        pol)
    assert not d.allowed
    assert "live_eval_unconfirmed" in d.reason


def test_live_eval_hy4_intent_without_target_never_downgrades_to_deepseek():
    """声明的 HY4 意图门禁关闭时必须拦截，绝不静默降级成 DeepSeek。

    否则「被门禁拒绝的 HY4」会变成一次真实付费的 DeepSeek 调用——既是
    成本逃逸，也让「HY4 未获授权」的事实被掩盖。
    """
    pol = RoutePolicy(strategy=Strategy.ECONOMY, hy4_enabled=False,
                      live_eval_enabled=True)
    ctx = RouteContext(
        mode="real", provider="", strategy=Strategy.ECONOMY,
        purpose=Purpose.LIVE_EVALUATION, evidence_ready=True,
        live_budget_confirmed=True, explicit_hy4=True,
        hy4_budget_confirmed=False, task_id="T")
    d = decide_route(ctx, pol)
    assert d.role is ModelRole.NONE
    assert not d.allowed
    assert d.blocks_real_call
    assert "hy4_gate_closed_in_live_eval" in d.reason

    # 显式 requested_role=HY4 与「只声明意图」两条路径结论必须一致。
    d2 = decide_route(RouteContext(
        mode="real", provider="", strategy=Strategy.ECONOMY,
        purpose=Purpose.LIVE_EVALUATION, evidence_ready=True,
        live_budget_confirmed=True, explicit_hy4=True,
        hy4_budget_confirmed=False, requested_role=ModelRole.HY4,
        task_id="T"), pol)
    assert d2.role is ModelRole.NONE and not d2.allowed
    assert d2.reason == d.reason


def test_live_eval_rejects_unknown_target_role():
    """目标角色只能是 jev/deepseek/hy4；其他值一律拦截，不猜测不回落。"""
    pol = RoutePolicy(strategy=Strategy.ECONOMY, live_eval_enabled=True)
    d = decide_route(RouteContext(
        mode="real", provider="", strategy=Strategy.ECONOMY,
        purpose=Purpose.LIVE_EVALUATION, evidence_ready=True,
        live_budget_confirmed=True, requested_role=ModelRole.NONE,
        explicit_hy4=False, task_id="T"), pol)
    # NONE 表示未声明 → 按默认产品角色 DeepSeek（不是非法目标）
    assert d.role is ModelRole.DEEPSEEK
