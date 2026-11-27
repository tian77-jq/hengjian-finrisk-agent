"""Phase 4A：模型接入配置（与业务逻辑分离）。

用户任务书 §二 的硬约束：
- 配置与业务逻辑分离；`off` / `real` / `stub` 三种模式明确区分；
- 凭据只保存**本地安全来源的名称**（环境变量名），绝不把密钥值写入
  配置对象、日志、证据文件或聊天；
- 超时、输出长度、调用次数与费用边界显式配置；
- 提示词版本与输出 schema 版本可回查；
- 关闭、缺配置或调用失败时，绝不静默改用模板继续声称「模型已生成」。

2026-11-07 状态更新：HY4/TokenHub 的 endpoint、model ID、Bearer 鉴权、目录价
与折扣，以及 DeepSeek、Jev 的协议与价目，已由官方文档**独立核实**（证据见
`var/threemodel/official-docs-verification.json`）。Phase 4D（2026-11-07）起，
三套请求/响应适配器已按官方文档编码（`providers.py`），但 `provider_contract_verified`
仍默认 False——它表示「账号开通范围已确认、协议已经真实调用验证」的用户确认，
在首次真实调用成功之前不默认放开。结构化输出的 schema 兼容性也需真实联调确认。
本模块是**单模型**配置（三模型按角色配置见 `routing.py`）；真实调用须逐角色 preflight。
"""
from __future__ import annotations

import math
import os
from dataclasses import asdict, dataclass, replace
from enum import Enum
from typing import Mapping

PROMPT_VERSION = "n5-explain-v2"
SCHEMA_VERSION = "n5-explain-schema-v1"
ENV_PREFIX = "FINRISK_MODEL_"


class ModelMode(str, Enum):
    OFF = "off"      # 关闭：不发起任何调用
    REAL = "real"    # 真实产品后端调用
    STUB = "stub"    # 测试替身：仅离线测试，绝不冒充真实调用


@dataclass(frozen=True, slots=True)
class ModelConfig:
    mode: str = ModelMode.OFF.value
    provider: str = "hy4/tokenhub"       # 已提交路线标识，**不是**协议声明
    endpoint: str = ""
    model_id: str = ""
    credential_env: str = ""              # 只存环境变量「名」，不存值
    credential_source: str = "env"        # env or explicit current-user Windows Credential Manager
    thinking_mode: str = ""              # empty = provider default; enabled/disabled are explicit
    provider_contract_verified: bool = False
    request_mapping_version: str = ""
    response_mapping_version: str = ""
    auth_header: str = ""
    auth_scheme: str = ""
    timeout_seconds: float = 25.0
    # 输出预算：>0 = 本地上限（防截断需足够大）；**0 = 不由本地限制**，
    # 请求不发送 max_tokens，交由上游按模型上限处理。0 不是"无限"，它只表示
    # 这个数不由本项目决定；费用估算仍按保守假设值预留，回执标 estimated。
    max_output_tokens: int = 6000
    # 调用次数上限：>0 = 硬上限；**0 = 显式不限次数**（用户要求每日调用不限）。
    # 不限只放开「次数」，金额约束（cost_budget / unknown_cost_reserve）与
    # preflight 其余门禁照旧 fail-closed；负数仍非法。代码默认保持有限值，
    # 不限必须由 RoutePolicy/角色 env 显式给出，避免「没配」被误读成「无限」。
    max_calls_per_task: int = 3
    max_calls_total: int = 10
    cost_budget: float = 0.0              # 0 = 未确认预算，不产生费用
    cost_policy: str = "cap"             # legacy cap; new role configurations default to observe
    unknown_cost_reserve: float = 0.0     # provider 不返回费用时每次调用的保守预占
    role: str = ""                        # 路由角色（jev/deepseek/hy4）；空 = 未按角色配置
    currency: str = "CNY"                 # 本配置预算/费用的币种；不同币种不相加
    prompt_version: str = PROMPT_VERSION
    schema_version: str = SCHEMA_VERSION

    def __post_init__(self) -> None:
        # Freeze the effective setting before computing the call identity.
        if not self.thinking_mode and self.request_mapping_version in {
            "deepseek-flash-json-v1", "tokenhub-hy4-json-v1",
        }:
            object.__setattr__(self, "thinking_mode", "disabled")

    @property
    def credential_available(self) -> bool:
        """只判断凭据来源是否存在，**绝不读取、返回或记录其值**。"""
        from .credentials import credential_available
        return credential_available(self)

    @property
    def is_off(self) -> bool:
        return self.mode == ModelMode.OFF.value

    @property
    def is_real(self) -> bool:
        return self.mode == ModelMode.REAL.value

    @property
    def is_stub(self) -> bool:
        return self.mode == ModelMode.STUB.value

    def preflight(self) -> tuple[str, ...]:
        """真实调用前置条件；返回阻塞项（空元组表示条件齐全）。

        这是**唯一的**真实调用资格判定。任何阻塞项存在时，业务层只能记录
        「未生成 / 调用失败」，不得回退确定性模板并改称模型已生成。
        """
        if not self.is_real:
            return ()
        missing: list[str] = []
        if self.credential_source not in {"env", "windows"}:
            missing.append("credential_source_invalid")
        if self.thinking_mode not in {"", "enabled", "disabled"}:
            missing.append("thinking_mode_invalid")
        numeric_bad = self.numeric_problems()
        if numeric_bad:
            missing.append(f"config_numeric_invalid: {numeric_bad}")
        if not self.provider_contract_verified:
            missing.append("provider_contract_unverified: 请求/响应映射尚未依据官方协议"
                           "完成核对；账号开通与真实调用健康另行验证")
        if not self.endpoint:
            missing.append("endpoint_missing")
        if not self.model_id:
            missing.append("model_id_missing")
        if not self.credential_env:
            missing.append("credential_env_missing")
        elif not self.credential_available:
            missing.append("credential_not_available")
        if not self.auth_header:
            missing.append("auth_header_missing")
        if not self.request_mapping_version:
            missing.append("request_mapping_missing")
        if not self.response_mapping_version:
            missing.append("response_mapping_missing")
        if self.cost_policy not in {"cap", "observe"}:
            missing.append("cost_policy_invalid: 只允许cap或observe")
        if self.cost_budget <= 0 and self.cost_policy != "observe":
            missing.append("cost_budget_unconfirmed: 未确认费用边界，不自动产生费用")
        if self.max_calls_total < 0 or self.max_calls_per_task < 0:
            missing.append("call_budget_invalid: 调用次数不能为负（0 表示不限次数）")
        return tuple(missing)

    def numeric_problems(self) -> str:
        """数值边界校验：拒绝 NaN / 无穷 / 负值；返回问题描述（空串 = 合法）。"""
        problems: list[str] = []
        for name in ("cost_budget", "unknown_cost_reserve"):
            v = getattr(self, name)
            if not math.isfinite(v) or v < 0:
                problems.append(f"{name}={v!r} 必须为有限非负数")
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            problems.append(f"timeout_seconds={self.timeout_seconds!r} 必须为正有限数")
        if self.max_output_tokens < 0:
            problems.append(f"max_output_tokens={self.max_output_tokens!r} 不能为负（0 表示不由本地限制）")
        if self.max_calls_total < 0 or self.max_calls_per_task < 0:
            problems.append("call caps 必须为非负整数")
        return "; ".join(problems)

    def safe_dict(self) -> dict:
        """可安全落盘/展示的配置；不含任何凭据值。"""
        d = asdict(self)
        d["credential_available"] = self.credential_available
        d["preflight_blockers"] = list(self.preflight())
        return d


def _bool(v: str | None, default: bool = False) -> bool:
    if v is None or v == "":
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


def _num(v: str | None, default, cast):
    if v is None or v == "":
        return default
    try:
        return cast(v)
    except ValueError:
        return default


def load_config(env: Mapping[str, str] | None = None) -> ModelConfig:
    """从环境变量读配置（不给默认值以外的任何协议猜测）。

    可识别变量（值只在真正调用时使用，绝不打印）：
    FINRISK_MODEL_MODE / _PROVIDER / _ENDPOINT / _MODEL_ID /
    _CREDENTIAL_ENV / _CONTRACT_VERIFIED / _REQUEST_MAPPING /
    _RESPONSE_MAPPING / _AUTH_HEADER / _AUTH_SCHEME / _TIMEOUT /
    _MAX_OUTPUT_TOKENS / _MAX_CALLS_PER_TASK / _MAX_CALLS_TOTAL /
    _COST_BUDGET / _PROMPT_VERSION / _SCHEMA_VERSION
    """
    e = env if env is not None else os.environ

    def g(key: str) -> str:
        return (e.get(ENV_PREFIX + key) or "").strip()

    mode = g("MODE") or ModelMode.OFF.value
    if mode not in {m.value for m in ModelMode}:
        mode = ModelMode.OFF.value   # 未知模式一律按关闭处理，不猜测
    return ModelConfig(
        mode=mode,
        provider=g("PROVIDER") or "hy4/tokenhub",
        endpoint=g("ENDPOINT"),
        model_id=g("MODEL_ID"),
        credential_env=g("CREDENTIAL_ENV"),
        credential_source=g("CREDENTIAL_SOURCE") or "env",
        thinking_mode=g("THINKING_MODE"),
        provider_contract_verified=_bool(g("CONTRACT_VERIFIED"), False),
        request_mapping_version=g("REQUEST_MAPPING"),
        response_mapping_version=g("RESPONSE_MAPPING"),
        auth_header=g("AUTH_HEADER"),
        auth_scheme=g("AUTH_SCHEME"),
        timeout_seconds=_num(g("TIMEOUT"), 25.0, float),
        max_output_tokens=_num(g("MAX_OUTPUT_TOKENS"), 6000, int),
        max_calls_per_task=_num(g("MAX_CALLS_PER_TASK"), 3, int),
        max_calls_total=_num(g("MAX_CALLS_TOTAL"), 10, int),
        cost_budget=_num(g("COST_BUDGET"), 0.0, float),
        cost_policy=g("COST_POLICY") or "cap",
        unknown_cost_reserve=_num(g("UNKNOWN_COST_RESERVE"), 0.0, float),
        role=g("ROLE"),
        currency=g("CURRENCY") or "CNY",
        prompt_version=g("PROMPT_VERSION") or PROMPT_VERSION,
        schema_version=g("SCHEMA_VERSION") or SCHEMA_VERSION,
    )


def for_tests(*, mode: str = ModelMode.STUB.value, **overrides) -> ModelConfig:
    """离线测试用配置工厂；不触碰真实凭据。"""
    base = ModelConfig(mode=mode)
    return replace(base, **overrides)
