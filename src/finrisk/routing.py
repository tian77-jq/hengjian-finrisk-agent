"""Task-based model assignment with server-side identity and scope guards.

Phase 4G adds explicit task_quality: Jev triage, DeepSeek daily explanation,
HY4 deep analysis. Monetary budget is not a routing prerequisite. Legacy
cost-focused strategies below retain their historical behavior for compatibility.

用户 2026-11-07 11:39 的核心约束：**HY4 单价高，后期大量调试、提问与
各类测试承担不起**，必须先把分工按成本定死，再谈真实接入。

本模块不把成本约束写成「提示词请模型注意省着用」——那是无效约束。它在
真实入口构造 `ModelRequest` **之前**判定角色并决定能否外发，CLI / HTTP /
页面共用同一路径，任何包装、升级或对照路径都不能绕过。

与任务书 §三 的差异（成本优先，见 `docs/Phase4C-model-routing.md`）：
- 任务书允许 `balanced` 把复杂解释升级到 HY4、并允许「复杂任务直接走 HY4」；
  这里把 **HY4 从所有在线策略中移除**（在线调用上限 0），复杂度信号只观测。
- HY4 只作为**离线评测基准**存在，且必须同时满足四道门：策略为
  `hy4_baseline`、调用方显式声明、用途为 `offline_evaluation`、预算已确认，
  并受独立调用数上限约束。
- 任务书只说「不要为每条确定性单测调用付费模型」；这里把**所有非生产用途**
  （test / regression / browser_drill / health / config_read）在 `real` 模式下
  一律拒绝，开发调试期天然零成本。
- Jev 对同一 `state` 的判断打包进**一次**请求（官方：state 只 ingest 一次、
  questions 并行、无问题数量限制、输出免费），不按问题逐个调用。

已核实的官方价目只写在文档用于预算预估，不参与本模块的判定逻辑，避免
价格过期后改变行为。不同币种（CNY / USD）分角色设限，**不无单位相加**。
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, replace
from enum import Enum
from typing import Iterable, Mapping

from .modelconfig import ModelConfig, ModelMode
from .modeladapter import WorkspaceBudget

ROUTE_ENV_PREFIX = "FINRISK_ROUTE_"


class ModelRole(str, Enum):
    NONE = "none"            # 不调用模型：确定性路径 / 复用命中 / 证据返工
    JEV = "jev"              # 受限语义判断（意图 / 候选筛选 / 断言支持度）
    DEEPSEEK = "deepseek"    # 日常解释生成（默认在线生成角色）
    HY4 = "hy4"              # 深入分析；旧策略仍限定为评测


class Purpose(str, Enum):
    PRODUCT_EXPLAIN = "product_explain"
    INTENT_ONLY = "intent_only"
    # 任务 C：逐断言支持度的**受限语义建议**。与 intent_only 同属 Jev 的
    # 受限判断用途，但独立成枚举，便于账本/门禁分别审计；它不是生成用途。
    # 该用途只允许由服务端在用户显式动作后发起，普通查看/刷新不得触发。
    ASSERTION_REVIEW = "assertion_review"
    OFFLINE_EVALUATION = "offline_evaluation"
    LIVE_EVALUATION = "live_evaluation"   # 受预算约束的真实小批评测（需服务端 env 确认）
    TEST = "test"
    REGRESSION = "regression"
    BROWSER_DRILL = "browser_drill"
    HEALTH = "health"
    CONFIG_READ = "config_read"


# real 模式下这些用途绝不外发付费请求；这是「大量调试不烧钱」的主闸门。
NON_PRODUCTION_PURPOSES = frozenset({
    Purpose.TEST, Purpose.REGRESSION, Purpose.BROWSER_DRILL,
    Purpose.HEALTH, Purpose.CONFIG_READ,
})


class Strategy(str, Enum):
    TASK_QUALITY = "task_quality"    # role by task; HY4 permitted for explicit/deep analysis
    ECONOMY = "economy"              # 默认：Jev + DeepSeek，HY4 = 0
    BALANCED = "balanced"            # 同 ECONOMY，允许更多 Jev 判断问题，HY4 = 0
    HY4_BASELINE = "hy4_baseline"    # 仅离线对照；需显式声明 + 独立预算
    DEVELOPMENT = "development"      # 全离线：real 一律拒绝


@dataclass(frozen=True, slots=True)
class RoleBudget:
    """按角色隔离的预算建议；币种不同的角色不得相加累计。"""
    role: ModelRole
    currency: str
    max_calls_total: int
    max_calls_per_task: int
    cost_budget: float            # 0 = 未确认预算，该角色不允许真实调用
    note: str = ""


@dataclass(frozen=True, slots=True)
class RoutePolicy:
    strategy: Strategy = Strategy.ECONOMY
    allow_real_calls: bool = True
    hy4_enabled: bool = False                 # 只有 hy4_baseline 策略可显式打开
    hy4_max_calls_total: int = 20            # 离线对照硬上限，跑完即止
    hy4_budget_cny: float = 0.0
    # 0 = 显式不限次数（产品对话不再被总次数卡死）；金额约束仍按币种独立生效。
    deepseek_max_calls_total: int = 0
    deepseek_budget_cny: float = 0.0
    jev_budget_usd: float = 0.0
    jev_max_calls_total: int = 0
    live_eval_enabled: bool = False           # 只有服务端 env 显式确认才为 True
    # 工作区总预算（独立于角色 cap）：默认不设置；设置后对所有角色统一约束
    workspace_max_calls_total: int = 0       # 0 = 未设置额外工作区总限额（仅角色硬上限生效）
    workspace_cost_budget_cny: float = 0.0
    workspace_cost_budget_usd: float = 0.0

    def budget_for(self, role: ModelRole) -> RoleBudget:
        if role is ModelRole.JEV:
            return RoleBudget(role, "USD", self.jev_max_calls_total, 0, self.jev_budget_usd,
                              "输出免费；按输入 token 计价，同一 state 打包多问题")
        if role is ModelRole.DEEPSEEK:
            # 次数不限（0）：用户名确定要求「每日调用模型次数不限」。
            # 金额/协议/凭据门禁不变，费用仍按 observe 记录，不宣称 0 成本。
            return RoleBudget(role, "CNY", self.deepseek_max_calls_total, 0,
                              self.deepseek_budget_cny,
                              "日常生成；次数不限（0），金额与协议门禁仍生效")
        if role is ModelRole.HY4:
            return RoleBudget(role, "CNY", self.hy4_max_calls_total,
                              0 if self.strategy is Strategy.TASK_QUALITY else 1,
                              self.hy4_budget_cny,
                              "深入分析角色" if self.strategy is Strategy.TASK_QUALITY
                              else "仅离线对照；在线路径调用上限为 0")
        return RoleBudget(role, "NONE", 0, 0, 0.0, "不产生模型调用")

    def as_dict(self) -> dict:
        d = asdict(self)
        d["strategy"] = self.strategy.value
        return d

    def workspace_budget(self) -> WorkspaceBudget:
        """导出独立的工作区预算（不与任何角色 cap 推导混合）。"""
        wb = {"CNY": self.workspace_cost_budget_cny,
              "USD": self.workspace_cost_budget_usd}
        return WorkspaceBudget(max_calls_total=self.workspace_max_calls_total,
                              cost_budget_by_currency=wb)


@dataclass(frozen=True, slots=True)
class RouteContext:
    purpose: Purpose = Purpose.PRODUCT_EXPLAIN
    strategy: Strategy = Strategy.ECONOMY
    mode: str = ModelMode.OFF.value
    provider: str = "hy4/tokenhub"    # 当前 ModelConfig 的 provider（已提交路线标识）
    evidence_ready: bool = True
    reusable: bool = False
    explicit_hy4: bool = False
    complexity_signal: bool = False
    hy4_budget_confirmed: bool = False
    hy4_calls_used: int = 0
    live_budget_confirmed: bool = False       # 来自服务端 env，不信前端提交
    requested_role: "ModelRole | None" = None  # 真实评测的目标角色（live/离线对照用）
    task_id: str = ""


@dataclass(frozen=True, slots=True)
class RouteDecision:
    """`gates` 语义按 `allowed` 区分，审计时不要只看它是否非空：

    - `allowed=False`：列出**未通过**的门禁项；
    - `allowed=True`（含 HY4 放行）：列出**已满足**的门禁清单。
    """
    role: ModelRole
    strategy: Strategy
    allowed: bool
    reason: str
    cost_class: str                  # none / cheap / low / high
    gates: tuple[str, ...] = ()
    jev_questions_packed: bool = False

    @property
    def blocks_real_call(self) -> bool:
        return not self.allowed

    def as_dict(self) -> dict:
        return {"role": self.role.value, "strategy": self.strategy.value,
                "allowed": self.allowed, "reason": self.reason,
                "cost_class": self.cost_class, "gates": list(self.gates),
                "jev_questions_packed": self.jev_questions_packed,
                "blocks_real_call": self.blocks_real_call}


def _blocked(ctx: RouteContext, reason: str, *gates: str) -> RouteDecision:
    return RouteDecision(ModelRole.NONE, ctx.strategy, False, reason,
                         "none", tuple(gates))


def _hy4_gates(ctx: RouteContext, pol: RoutePolicy) -> dict[str, bool]:
    """HY4 独立门禁全集：离线对照与真实 live 评测**共用**，禁止在 live 分支提前
    返回绕过。任一门禁未过 → 真实评测路径不得派发 HY4。"""
    return {
        "strategy=hy4_baseline": ctx.strategy is Strategy.HY4_BASELINE,
        "explicit_hy4=true": ctx.explicit_hy4,
        "purpose=bounded_evaluation": ctx.purpose in (Purpose.OFFLINE_EVALUATION,
                                                      Purpose.LIVE_EVALUATION),
        "hy4_budget_confirmed": ctx.hy4_budget_confirmed,
        "under_hy4_call_cap": _under_call_cap(ctx.hy4_calls_used, pol.hy4_max_calls_total),
        "policy.hy4_enabled": pol.hy4_enabled,
    }


def _under_call_cap(used: int, cap: int) -> bool:
    return cap == 0 or 0 <= used < cap


def decide_route(ctx: RouteContext, policy: RoutePolicy | None = None) -> RouteDecision:
    """唯一的角色/成本判定；顺序即责任层，不可被提示词或包装层改写。"""
    # 未显式给策略时，按 ctx 的策略推导一份最小策略；显式传入时以配置层为准，
    # 因此「代码里喊 hy4_baseline」不能绕过 `load_policy()` 的开关与预算。
    pol = policy if policy is not None else RoutePolicy(
        strategy=ctx.strategy,
        hy4_enabled=ctx.strategy is Strategy.HY4_BASELINE,
    )

    # ① 开发调试期：real 模式一律不外发。stub / off 不产生费用，仍记录决策。
    if ctx.mode == ModelMode.REAL.value and not pol.allow_real_calls:
        return _blocked(ctx, "real_calls_disabled: 策略禁止真实调用",
                        "policy.allow_real_calls=false")
    if ctx.mode == ModelMode.REAL.value and ctx.purpose in NON_PRODUCTION_PURPOSES:
        return _blocked(ctx,
                        f"non_production_purpose: {ctx.purpose.value} 不发起付费调用",
                        "purpose in NON_PRODUCTION_PURPOSES")
    if ctx.strategy is Strategy.DEVELOPMENT and ctx.mode == ModelMode.REAL.value:
        return _blocked(ctx, "development_strategy: 全离线策略拒绝真实调用",
                        "strategy=development")

    # ② 幂等复用命中 / ③ 证据不合格：都不调用模型。
    if ctx.reusable:
        return RouteDecision(ModelRole.NONE, ctx.strategy, True,
                             "idempotent_reuse: 复用既有草稿，不重复付费",
                             "none", ("reusable=true",))
    if not ctx.evidence_ready:
        return RouteDecision(ModelRole.NONE, ctx.strategy, True,
                             "evidence_rework: 回到取证/质检/澄清，不升级模型补造答案",
                             "none", ("evidence_ready=false",), False)

    # ④ 只需要语义判断：Jev，且同一 state 的多个判断打包成一次请求。
    if ctx.purpose is Purpose.INTENT_ONLY:
        return RouteDecision(ModelRole.JEV, ctx.strategy, True,
                             "intent_only: 受限判断交给 Jev，questions 打包一次请求",
                             "cheap", ("purpose=intent_only",), True)

    # 任务 C：逐断言支持度建议同样是「受限判断」而非生成。角色固定 Jev，
    # 同一 state 的多个断言打包成一次请求；门禁不放行时调用方必须如实记录
    # 不可用，绝不静默改派 DeepSeek / HY4（那会把语义建议偷换成生成任务）。
    if ctx.purpose is Purpose.ASSERTION_REVIEW:
        return RouteDecision(ModelRole.JEV, ctx.strategy, True,
                             "assertion_review: 逐断言支持度受限判断交给 Jev，"
                             "questions 打包一次请求",
                             "cheap", ("purpose=assertion_review",), True)

    # Current user policy: task suitability, not monetary budget, determines role.
    # Preserve legacy strategies; this explicit strategy admits product HY4 without
    # pretending a production task is an offline evaluation.
    if ctx.strategy is Strategy.TASK_QUALITY and ctx.purpose is Purpose.PRODUCT_EXPLAIN:
        wants_deep = ctx.explicit_hy4 or ctx.complexity_signal or _is_hy4_provider(ctx.provider)
        if wants_deep:
            if not pol.hy4_enabled:
                return _blocked(ctx, "hy4_disabled: 深入分析角色未启用", "policy.hy4_enabled")
            if not (ctx.explicit_hy4 or ctx.complexity_signal):
                return _blocked(ctx, "hy4_reason_required: 需要明确深入分析任务")
            if not _under_call_cap(ctx.hy4_calls_used, pol.hy4_max_calls_total):
                return _blocked(ctx, "hy4_call_cap: 达到有限调用上限")
            return RouteDecision(ModelRole.HY4, ctx.strategy, True,
                                 "deep_analysis: 明确深入任务交给HY4",
                                 "high", ("task_quality", "deep_task", "hy4_enabled"))
        return RouteDecision(ModelRole.DEEPSEEK, ctx.strategy, True,
                             "daily_analysis: 日常解释交给DeepSeek", "low", ("task_quality",))

    # ④′ live_evaluation：用户授权后的真实小批评测。预算确认必须来自服务端
    # env（`load_policy`），不接受前端/调用方提交的「已确认」。
    # 目标角色由调用方显式声明（ctx.requested_role），默认走日常生成角色；
    # HY4 目标必须再过一遍与离线对照**完全相同**的独立门禁，禁止提前返回绕过。
    if ctx.purpose is Purpose.LIVE_EVALUATION:
        if not pol.live_eval_enabled or not ctx.live_budget_confirmed:
            return _blocked(ctx,
                            "live_eval_unconfirmed: live_evaluation 需要服务端环境"
                            "显式确认（FINRISK_ROUTE_LIVE_EVAL），不接受调用方声明",
                            "policy.live_eval_enabled", "ctx.live_budget_confirmed")
        target = ctx.requested_role
        if (ctx.explicit_hy4 or _is_hy4_provider(ctx.provider)) and target not in (None, ModelRole.NONE, ModelRole.HY4):
            return _blocked(ctx, "evaluation_role_conflict: HY4请求不得改派其他付费角色")
        if target is None or target is ModelRole.NONE:
            # 未显式声明目标时按意图推断；声明了 HY4 意图（explicit_hy4 / HY4
            # provider）绝**不得**静默降级成 DeepSeek —— 那等于把「被门禁拒绝
            # 的 HY4」偷换成一次付费 DeepSeek 调用。仍走门禁：要么放行 HY4，
            # 要么明确拦截。
            target = (ModelRole.HY4 if (ctx.explicit_hy4
                                        or _is_hy4_provider(ctx.provider))
                      else ModelRole.DEEPSEEK)
        if target is ModelRole.HY4:
            gates = _hy4_gates(ctx, pol)
            failed = tuple(k for k, ok in gates.items() if not ok)
            if failed:
                return _blocked(ctx,
                                "hy4_gate_closed_in_live_eval: live HY4 仍需满足独立门禁"
                                "（不得在 live 分支提前返回绕过）", *failed)
            return RouteDecision(ModelRole.HY4, ctx.strategy, True,
                                 "live_eval_hy4: 有界真实评测，独立预算与调用上限",
                                 "high", tuple(sorted(gates)))
        if target in (ModelRole.JEV, ModelRole.DEEPSEEK):
            return RouteDecision(target, ctx.strategy, True,
                                 "live_eval_target: 有界真实小批评测",
                                 "cheap" if target is ModelRole.JEV else "low",
                                 ("live_eval_enabled", "live_budget_confirmed",
                                  f"target={target.value}"))
        return _blocked(ctx,
                        "invalid_evaluation_target: 真实评测目标角色必须是 jev/"
                        "deepseek/hy4", f"requested_role={target}")

    # ⑤ HY4 四道门：策略 + 显式声明 + 评测用途（离线或受控真实评测）+ 预算 + 上限。
    # 与 live 评测共用 _hy4_gates，确保两套入口的门禁语义完全一致。
    wants_hy4 = ctx.explicit_hy4 or _is_hy4_provider(ctx.provider)
    if wants_hy4:
        gates = _hy4_gates(ctx, pol)
        failed = tuple(k for k, ok in gates.items() if not ok)
        if failed:
            return _blocked(ctx, "hy4_gate_closed: 在线路径不使用 HY4", *failed)
        return RouteDecision(ModelRole.HY4, ctx.strategy, True,
                             "offline_baseline: 有界离线对照，独立预算与调用上限",
                             "high", tuple(sorted(gates)))

    # ⑥ 默认：DeepSeek 生成。复杂信号只观测，不自动升级到 HY4。
    note = "complexity_observed_not_upgraded" if ctx.complexity_signal else "default_daily_generation"
    return RouteDecision(ModelRole.DEEPSEEK, ctx.strategy, True,
                         "daily_generation: 默认 DeepSeek，HY4 在线调用上限 0",
                         "low", (note,))


def _is_hy4_provider(provider: str) -> bool:
    """默认配置 provider 就是已提交路线 hy4/tokenhub；默认 real 会因此被闸门拦下。

    这不是故障而是设计：想启用在线生成，必须显式换成 DeepSeek 配置并确认预算。
    注意：这只是身份判定**之一**；完整身份核对见 `infer_config_role()`，
    model_id 与 provider 不一致时一律拒绝派发。
    """
    return provider.strip().lower().startswith("hy4")


def _role_of_token(token: str) -> ModelRole | None:
    """从单个 provider 或 model_id 标记推断角色；无标记返回 None。"""
    t = (token or "").strip().lower()
    if not t:
        return None
    if t.startswith("hy4") or t == "hy4" or t.startswith("hy4/"):
        return ModelRole.HY4
    if "typesafe" in t or t.startswith("jev"):
        return ModelRole.JEV
    if t.startswith("deepseek"):
        return ModelRole.DEEPSEEK
    return None


def infer_config_role(cfg: ModelConfig) -> ModelRole | None:
    """从配置的 provider 与 model_id 推断角色。

    两者指向不同角色时返回 None——这不是「不可判定」，而是**本身就是冲突**；
    冲突判定见 `identity_conflict()`（provider 与 model 分别推断再比对）。
    """
    p_role = _role_of_token(cfg.provider)
    m_role = _role_of_token(cfg.model_id)
    if p_role is not None and m_role is not None:
        return p_role if p_role is m_role else None
    return p_role or m_role


def identity_conflict(cfg: ModelConfig, decision: RouteDecision) -> str | None:
    """配置身份与路由决定不一致时返回拒绝原因；一致或不可判定返回 None。

    - provider 与 model_id 各自指向不同角色（标签 DeepSeek、model 却是 hy4）
      → 直接冲突，**无论路由决定是什么**；
    - 配置唯一指向某角色而路由决定是另一角色 → 冲突；
    - 「完全无角色标记」的旧单模型配置不在本函数拦截，协议映射检查兜底。
    """
    p_role = _role_of_token(cfg.provider)
    m_role = _role_of_token(cfg.model_id)
    if p_role is not None and m_role is not None and p_role is not m_role:
        return (f"identity_conflict: provider 指向 {p_role.value}"
                f"（{cfg.provider!r}）而 model_id 指向 {m_role.value}"
                f"（{cfg.model_id!r}），拒绝派发")
    if decision.role is ModelRole.NONE:
        return None
    inferred = p_role or m_role
    if inferred is not None and inferred is not decision.role:
        return (f"identity_conflict: 配置身份指向 {inferred.value}"
                f"（provider={cfg.provider!r}, model_id={cfg.model_id!r}），"
                f"路由决定为 {decision.role.value}，拒绝派发")
    return None


def resolve_dispatch_config(cfg: ModelConfig, decision: RouteDecision,
                            policy: RoutePolicy | None = None
                            ) -> tuple[ModelConfig, tuple[str, ...]]:
    """把 `decision.role` 解析为实际派发配置；不一致或协议缺失时返回阻塞项。

    服务端责任层：路由决定 → 最终配置 → 实际适配器 → 调用回执，整条链的
    身份必须一致。这里核对：
    - 配置 provider/model_id 推断出的角色 == decision.role；
    - 协议映射版本与角色匹配（未知角色协议一律不猜）；
    - 角色与币种写入配置，供账本按角色/币种分账。
    """
    from .providers import ROLE_PROTOCOL      # 延迟导入避免循环依赖
    problems: list[str] = []
    if conflict := identity_conflict(cfg, decision):
        return cfg, (conflict,)
    role = decision.role
    if role is ModelRole.NONE:
        return cfg, ()
    expected = ROLE_PROTOCOL.get(role.value)
    if expected is None:
        problems.append(f"role_protocol_unknown: 角色 {role.value} 无已核实协议")
    elif cfg.request_mapping_version and cfg.request_mapping_version != expected:
        problems.append(f"protocol_mismatch: 配置声明 {cfg.request_mapping_version!r}"
                        f" 但角色 {role.value} 应使用 {expected!r}")
    resolved = replace(cfg,
                       role=role.value,
                       currency=(policy.budget_for(role).currency
                                 if policy is not None else cfg.currency),
                       request_mapping_version=cfg.request_mapping_version or expected or "")
    if role is ModelRole.HY4 and policy is not None:
        limits = (cfg.max_calls_total, policy.hy4_max_calls_total)
        bounded = [limit for limit in limits if limit != 0]
        resolved = replace(resolved, max_calls_total=min(bounded, default=0))
    return resolved, tuple(problems)


def pack_jev_questions(questions: Iterable[str]) -> dict:
    """把同一 state 的多个判断规划成一次 Jev 请求（适配器实现时消费）。

    官方：`state` 只 ingest 一次、questions 并行返回、无问题数量限制、
    输出 token 免费；因此按问题逐个调用是纯粹的成本浪费。
    """
    items = [str(q).strip() for q in questions if str(q).strip()]
    return {
        "requests": 1 if items else 0,
        "question_count": len(items),
        "questions": {f"q{i + 1}": q for i, q in enumerate(items)},
        "note": "同一 state 打包；该规划不发起任何请求",
    }


# --------------------------------------------------------------------------- #
# 策略加载与按角色配置模板（全部默认 off、预算 0、不猜测协议）
# --------------------------------------------------------------------------- #
ROLE_CONFIG_TEMPLATE: dict[ModelRole, dict] = {
    ModelRole.JEV: {
        "provider": "typesafe/jev",
        "endpoint": "https://api.typesafe.ai/v1/systemone",
        "model_id": "jev-1.14.0",
        "credential_env": "TYPESAFE_API_KEY",
        "auth_header": "Authorization", "auth_scheme": "Bearer",
        "currency": "USD",
    },
    ModelRole.DEEPSEEK: {
        "provider": "deepseek/tokenhub",
        "endpoint": "https://tokenhub.tencentmaas.com/v1/chat/completions",
        "model_id": "deepseek/deepseek-flash",
        "credential_env": "FINRISK_TOKENHUB_API_KEY",
        "auth_header": "Authorization", "auth_scheme": "Bearer",
        "currency": "CNY",
    },
    ModelRole.HY4: {
        "provider": "hy4/tokenhub",
        "endpoint": "https://tokenhub.tencentmaas.com/v1/chat/completions",
        "model_id": "hy4",
        "credential_env": "FINRISK_TOKENHUB_API_KEY",
        "auth_header": "Authorization", "auth_scheme": "Bearer",
        "currency": "CNY",
    },
}
# 上述字段来自 2026-11-07 已核实的官方文档入口（见
# var/threemodel/official-docs-verification.json）。它们是**配置模板**，不是
# 请求/响应映射；`PROVIDER_MAPPINGS` 仍为空，结构化输出与账号开通范围仍待核。


def default_policy() -> RoutePolicy:
    return RoutePolicy()


def load_policy(env: Mapping[str, str] | None = None) -> RoutePolicy:
    """从环境变量读策略；未知值一律回退最保守的 development（不猜测）。"""
    e = env if env is not None else os.environ

    def g(key: str) -> str:
        return (e.get(ROUTE_ENV_PREFIX + key) or "").strip()

    def num(key: str, default: float, cast):
        raw = g(key)
        if not raw:
            return default
        try:
            return cast(raw)
        except ValueError:
            from .errors import InvalidInput
            raise InvalidInput(f"模型路由数值配置非法：{key}")

    raw_strategy = g("STRATEGY") or Strategy.ECONOMY.value
    try:
        strategy = Strategy(raw_strategy)
    except ValueError:
        strategy = Strategy.DEVELOPMENT
    hy4_enabled = strategy in (Strategy.HY4_BASELINE, Strategy.TASK_QUALITY) and g("HY4_ENABLED").lower() in {"1", "true", "yes", "on"}
    return RoutePolicy(
        strategy=strategy,
        allow_real_calls=g("ALLOW_REAL").lower() not in {"0", "false", "no", "off"},
        hy4_enabled=hy4_enabled,
        hy4_max_calls_total=int(num("HY4_MAX_CALLS", 0 if strategy is Strategy.TASK_QUALITY else 20, int)),
        hy4_budget_cny=float(num("HY4_BUDGET_CNY", 0.0, float)),
        # 0 = 不限次数（2026-11-18 用户要求每日调用不限）。默认值必须与
        # RoutePolicy 字段一致，否则未设环境变量时又会退回 200 的隐式上限。
        deepseek_max_calls_total=int(num("DEEPSEEK_MAX_CALLS", 0, int)),
        deepseek_budget_cny=float(num("DEEPSEEK_BUDGET_CNY", 0.0, float)),
        jev_budget_usd=float(num("JEV_BUDGET_USD", 0.0, float)),
        jev_max_calls_total=int(num("JEV_MAX_CALLS", 0, int)),
        live_eval_enabled=g("LIVE_EVAL").lower() in {"1", "true", "yes", "on"},
        workspace_max_calls_total=int(num("WORKSPACE_MAX_CALLS", 0, int)),
        workspace_cost_budget_cny=float(num("WORKSPACE_COST_BUDGET_CNY", 0.0, float)),
        workspace_cost_budget_usd=float(num("WORKSPACE_COST_BUDGET_USD", 0.0, float)),
    )


def build_role_config(role: ModelRole, policy: RoutePolicy | None = None) -> ModelConfig:
    """按角色生成配置模板；默认 off / 未验证 / 预算 0，绝不隐式外发。

    预算按角色币种独立设置，不跨币种相加。真实启用需用户显式设置 mode、
    凭据环境变量名、预算与调用上限，并通过 `ModelConfig.preflight()`。
    """
    pol = policy or default_policy()
    tpl = ROLE_CONFIG_TEMPLATE[role]
    budget = pol.budget_for(role)
    return ModelConfig(
        mode=ModelMode.OFF.value,
        provider=tpl["provider"], endpoint=tpl["endpoint"],
        model_id=tpl["model_id"], credential_env=tpl["credential_env"],
        auth_header=tpl["auth_header"], auth_scheme=tpl["auth_scheme"],
        provider_contract_verified=False,
        # 生成回答角色不出本地输出上限（0 = 请求不带 max_tokens，交上游按模型
        # 上限处理）。这是产品策略，不是「无限」；费用预留仍按假设上限估算。
        max_output_tokens=0 if role is ModelRole.DEEPSEEK else 6000,
        max_calls_total=budget.max_calls_total,
        max_calls_per_task=budget.max_calls_per_task,
        cost_budget=budget.cost_budget,
        cost_policy="observe",  # user explicitly removed the numeric-budget prerequisite
        role=role.value, currency=budget.currency,
    )


ROLE_ENV_PREFIX = "FINRISK_ROLE_"
_ROLE_ENV_KEYS = ("MODE", "PROVIDER", "ENDPOINT", "MODEL_ID", "CREDENTIAL_ENV", "CREDENTIAL_SOURCE", "THINKING_MODE",
                  "CONTRACT_VERIFIED", "REQUEST_MAPPING", "RESPONSE_MAPPING",
                  "AUTH_HEADER", "AUTH_SCHEME", "TIMEOUT",
                  "MAX_OUTPUT_TOKENS", "MAX_CALLS_PER_TASK", "MAX_CALLS_TOTAL",
                  "COST_BUDGET", "COST_POLICY", "UNKNOWN_COST_RESERVE", "CURRENCY")


def load_role_config(role: ModelRole, env: Mapping[str, str] | None = None,
                     policy: RoutePolicy | None = None) -> ModelConfig:
    """读取**显式本地角色配置**（`FINRISK_ROLE_{ROLE}_*`），默认仍是模板 off。

    Phase 4E：三个角色可以在同一个产品进程里各自持有独立配置，不靠反复
    修改全局 `FINRISK_MODEL_*` 切换。规则：
    - 模板默认 off / provider_contract_verified=False / 预算 0 保留——
      **Key 存在不自动启用**；mode、协议版本、确认预算都显式设置且全部
      通过 preflight 才可能真实调用；
    - `CONTRACT_VERIFIED` 只表示「有依据的协议实现/配置状态」被显式确认，
      账号是否开通与近期真实调用健康另列（真实联调后才能整体为真）；
    - 预算与调用上限优先取 `load_policy()` 的角色预算建议，env 显式覆盖
      时以 env 为准；request_mapping_version 缺省用该角色的已核实协议；
    - 兼容旧单模型配置：`FINRISK_MODEL_*`（`load_config()`）仍服务
      explain 生成路径，本加载器只读 `FINRISK_ROLE_*`，互不覆写。
    """
    pol = policy or load_policy()
    base = build_role_config(role, pol)
    e = env if env is not None else os.environ
    prefix = ROLE_ENV_PREFIX + role.value.upper() + "_"

    def g(key: str) -> str:
        return (e.get(prefix + key) or "").strip()

    mode = g("MODE") or base.mode
    if mode not in {m.value for m in ModelMode}:
        mode = ModelMode.OFF.value              # 未知值一律按关闭，不猜测
    from .providers import ROLE_PROTOCOL        # 延迟导入避免循环依赖
    expected_protocol = ROLE_PROTOCOL.get(role.value, "")
    return ModelConfig(
        mode=mode,
        provider=g("PROVIDER") or base.provider,
        endpoint=g("ENDPOINT") or base.endpoint,
        model_id=g("MODEL_ID") or base.model_id,
        credential_env=g("CREDENTIAL_ENV") or base.credential_env,
        credential_source=g("CREDENTIAL_SOURCE") or "env",
        thinking_mode=g("THINKING_MODE"),
        provider_contract_verified=(
            g("CONTRACT_VERIFIED").lower() in {"1", "true", "yes", "on"}
            if g("CONTRACT_VERIFIED") else base.provider_contract_verified),
        request_mapping_version=g("REQUEST_MAPPING") or expected_protocol,
        response_mapping_version=g("RESPONSE_MAPPING")
        or g("REQUEST_MAPPING") or expected_protocol,
        auth_header=g("AUTH_HEADER") or base.auth_header,
        auth_scheme=g("AUTH_SCHEME") or base.auth_scheme,
        timeout_seconds=_env_num(g("TIMEOUT"), base.timeout_seconds, float),
        max_output_tokens=_env_num(g("MAX_OUTPUT_TOKENS"), base.max_output_tokens, int),
        max_calls_per_task=_env_num(g("MAX_CALLS_PER_TASK"),
                                    base.max_calls_per_task, int),
        max_calls_total=_env_num(g("MAX_CALLS_TOTAL"), base.max_calls_total, int),
        cost_budget=_env_num(g("COST_BUDGET"), base.cost_budget, float),
        cost_policy=g("COST_POLICY") or base.cost_policy,
        unknown_cost_reserve=_env_num(g("UNKNOWN_COST_RESERVE"),
                                      base.unknown_cost_reserve if hasattr(base, "unknown_cost_reserve") else 0.0, float),
        role=role.value,
        currency=(g("CURRENCY") or base.currency).upper(),
    )


def _env_num(raw: str, default, cast):
    if not raw:
        return default
    try:
        return cast(raw)
    except ValueError:
        from .errors import InvalidInput
        raise InvalidInput("角色数值配置非法，拒绝回退更宽松默认值")
