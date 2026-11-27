"""计算规格与容差。

容差是**对象**，不是一个数字：必须说明 kind / 公式依据 / 比较符号 / 来源。
没有任何依据时用 `undefined`，禁止自动判通过（见 docs/CalcSpec.md §4）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from ..enums import UnitCode
from ..errors import InvalidInput


@dataclass(frozen=True, slots=True)
class Tolerance:
    kind: str                 # half_unit | absolute | relative | derived_propagated | undefined
    value: Decimal | None
    comparison: str           # "<" | "<="
    basis: str                # 公式说明
    source: str               # 依据来源（披露精度 / 业务口径 / 误差传播）
    extra: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.kind != "undefined" and self.value is None:
            raise InvalidInput("有定义的容差必须给出 value")
        if self.comparison not in ("<", "<="):
            raise InvalidInput("comparison 只能是 '<' 或 '<='")

    def accepts(self, diff: Decimal) -> bool:
        if self.kind == "undefined" or self.value is None:
            return False
        diff = abs(diff)
        return diff < self.value if self.comparison == "<" else diff <= self.value

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "value": str(self.value) if self.value is not None else None,
            "comparison": self.comparison,
            "basis": self.basis,
            "source": self.source,
            **self.extra,
        }


def half_unit(decimals: int, *, source: str = "披露精度") -> Tolerance:
    """与已按 decimals 位舍入的披露值比较：最大误差严格小于半个最小单位。"""
    value = Decimal("0.5").scaleb(-decimals)
    return Tolerance(
        kind="half_unit",
        value=value,
        comparison="<",
        basis=f"0.5 × 10^(-{decimals}) = {value}；差值等于该值判为不一致（HALF_UP 下最大误差严格更小）",
        source=source,
        extra={"decimals": decimals},
    )


def propagated(current: Decimal, yoy_pct: Decimal, *, decimals_y: int = 2) -> Tolerance:
    """由舍入后的同比反算上期值时的误差传播上界。

    δ = |current| × (δ_y / 100) / (1 + y/100)² ，δ_y = 0.5 × 10^(-decimals_y)
    """
    delta_y = Decimal("0.5").scaleb(-decimals_y)
    denom = (Decimal(1) + yoy_pct / Decimal(100)) ** 2
    if denom == 0:
        raise InvalidInput("同比为 -100% 时反算无定义")
    delta = abs(current) * (delta_y / Decimal(100)) / denom
    return Tolerance(
        kind="derived_propagated",
        value=delta,
        comparison="<=",
        basis="δ = |current| × (δ_y/100) / (1+y/100)²",
        source="舍入误差传播",
        extra={"delta_y": str(delta_y), "yoy_pct": str(yoy_pct)},
    )


UNDEFINED = Tolerance(
    kind="undefined",
    value=None,
    comparison="<",
    basis="暂无可依据的容差定义",
    source="未定义",
)


@dataclass(frozen=True, slots=True)
class CalcSpec:
    code: str
    version: str
    name: str
    formula: str
    roles: tuple[str, ...]
    period_policy: str          # same | prior_year_same_window | instant_sequential
    result_unit: UnitCode | None
    precision: int
    rounding: str
    duration_only: bool
    description: str
    result_period_role: str | None = None  # None: all inputs must share one period
    result_period_years_before: int = 0


SPECS: dict[str, CalcSpec] = {
    "SPEC-001": CalcSpec(
        code="SPEC-001", version="1", name="经营现金流/归母净利润",
        formula="ocf / profit",
        roles=("ocf", "profit"), period_policy="same",
        result_unit=UnitCode.TIMES, precision=4, rounding="HALF_UP",
        duration_only=True,
        description="仅观察指标；分母<=0时不计算（公式级判定，非通用规则）",
    ),
    "SPEC-002A": CalcSpec(
        code="SPEC-002A", version="1", name="非经常性损益差额",
        formula="profit - profit_deducted",
        roles=("profit", "profit_deducted"), period_policy="same",
        result_unit=None, precision=2, rounding="HALF_UP",
        duration_only=True,
        description="差额单位随输入金额单位",
    ),
    "SPEC-002B": CalcSpec(
        code="SPEC-002B", version="1", name="非经常性损益占归母净利润比",
        formula="(profit - profit_deducted) / profit * 100",
        roles=("profit", "profit_deducted"), period_policy="same",
        result_unit=UnitCode.PCT, precision=4, rounding="HALF_UP",
        duration_only=True,
        description="分母必须为正",
    ),
    "SPEC-003": CalcSpec(
        code="SPEC-003", version="1", name="增长率重算",
        formula="(end - begin) / begin * 100",
        roles=("end", "begin"), period_policy="instant_sequential",
        result_unit=UnitCode.PCT, precision=4, rounding="HALF_UP",
        duration_only=False,
        description="基期<=0 不计算：零分母与负基数分别处理",
        result_period_role="end",
    ),
    "SPEC-004": CalcSpec(
        code="SPEC-004", version="1", name="同比一致性核对",
        formula="(current - prior_direct) / prior_direct * 100",
        roles=("current", "prior_direct", "disclosed_yoy"),
        period_policy="prior_year_same_window",
        result_unit=UnitCode.PCT, precision=4, rounding="HALF_UP",
        duration_only=True,
        description="必须使用原文直接披露的上年同期值，禁止用推导值替代",
        result_period_role="current",
    ),
    "SPEC-005": CalcSpec(
        code="SPEC-005", version="1", name="由同比反算上期估算值",
        formula="current / (1 + yoy/100)",
        roles=("current", "disclosed_yoy"), period_policy="same",
        result_unit=None, precision=2, rounding="HALF_UP",
        duration_only=True,
        description="结果为推导估算值，不得标为已核实上期数据",
        result_period_role="current", result_period_years_before=1,
    ),
    "SPEC-006": CalcSpec(
        code="SPEC-006", version="2", name="推导值与直接披露值比较",
        formula="derived - prior_direct",
        roles=("derived", "prior_direct"), period_policy="same",
        result_unit=None, precision=2, rounding="HALF_UP",
        duration_only=False,
        description="超出传播容差只说明反推不精确，不代表披露有错",
    ),
    # feature23/B3：研究比较只以两期直接披露值计算同比，不要求披露同比存在；
    # 有披露同比时的精度一致性核对仍走 SPEC-004，两者语义不合并。
    "SPEC-R01": CalcSpec(
        code="SPEC-R01", version="1", name="研究比较：两期披露值同比",
        formula="(current - prior_direct) / prior_direct * 100",
        roles=("current", "prior_direct"), period_policy="prior_year_same_window",
        result_unit=UnitCode.PCT, precision=4, rounding="HALF_UP",
        duration_only=True,
        description="仅两期直接披露值；基数为零/负分别返回原因，不自动取绝对值；"
                    "结果期来自本期，比较关系保留基期引用",
        result_period_role="current",
    ),
}


def get_spec(code: str) -> CalcSpec:
    try:
        return SPECS[code]
    except KeyError as exc:
        raise InvalidInput(f"未注册的计算规格：{code}") from exc
