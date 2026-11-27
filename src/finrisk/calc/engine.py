"""确定性计算引擎：唯一允许产生金额/比率/增长/差额的地方。

约定：
- 输入必须是 `CalcInput`，事实类输入必须带 `revision_no`（引用具体修订，不跟随"当前值"）；
- 单位/币种/主体/期间先校验后计算，不满足即返回显式状态，不静默比较；
- 结果用 Decimal 量化，量化位与舍入方式来自 spec。
"""
from __future__ import annotations

from datetime import date
from dataclasses import dataclass, replace
from decimal import Decimal

from .. import CODE_VERSION
from ..domain import CalcInput, Calculation, build_calc_id
from ..enums import CalcReason, CalcStatus, PeriodType, RefKind, UnitCode
from ..errors import InvalidInput
from ..numfmt import convert, family, quantize
from .specs import SPECS, Tolerance, UNDEFINED, get_spec, half_unit, propagated


def _years_before(d: date, n: int) -> date:
    try:
        return d.replace(year=d.year - n)
    except ValueError:  # 2/29
        return d.replace(year=d.year - n, day=28)


@dataclass(frozen=True, slots=True)
class ResultPeriod:
    start: date
    end: date
    type: PeriodType

    def as_dict(self) -> dict[str, str]:
        return {"start": self.start.isoformat(), "end": self.end.isoformat(),
                "type": self.type.value}


def result_period(calc: Calculation) -> ResultPeriod | None:
    """Derive a result period from the registered spec and the saved input snapshot."""
    spec = SPECS.get(calc.spec_code)
    if (calc.status is not CalcStatus.APPLIED or calc.result is None
            or calc.input_snapshot != "complete" or spec is None
            or spec.version != calc.spec_version):
        return None
    inputs = {i.role: i for i in calc.inputs}
    if len(calc.inputs) != len(spec.roles) or inputs.keys() != set(spec.roles):
        return None
    if any(i.period_start > i.period_end for i in inputs.values()):
        return None
    if _check_period(spec.period_policy, inputs, spec):
        return None
    if spec.result_period_role is None:
        periods = {ResultPeriod(i.period_start, i.period_end, i.period_type) for i in inputs.values()}
        return periods.pop() if len(periods) == 1 else None
    anchor = inputs[spec.result_period_role]
    years = spec.result_period_years_before
    if min(anchor.period_start.year, anchor.period_end.year) <= years:
        return None
    return ResultPeriod(_years_before(anchor.period_start, years),
                        _years_before(anchor.period_end, years), anchor.period_type)


def result_period_view(calc: Calculation) -> dict[str, str] | None:
    period = result_period(calc)
    return period.as_dict() if period is not None else None


def decimals_of(value: Decimal) -> int:
    exp = value.as_tuple().exponent
    return -exp if isinstance(exp, int) and exp < 0 else 0


def _source_of(i: CalcInput) -> tuple[Decimal, UnitCode]:
    """未记录原始值时就地补上"原始值 = 本次使用值"，让快照自解释。"""
    return (i.source_value if i.source_value is not None else i.value,
            i.source_unit_code if i.source_unit_code is not None else i.unit_code)


def make_fact_input(*, role: str, fact_id: str, revision_no: int, value: Decimal,
                    unit_code: UnitCode, currency: str, entity_id: str,
                    period_start: date, period_end: date,
                    period_type: PeriodType) -> CalcInput:
    if revision_no is None:
        raise InvalidInput("事实输入必须显式指定 revision_no，禁止跟随当前值")
    return CalcInput(role=role, kind=RefKind.FACT, ref_id=fact_id, revision_no=revision_no,
                     value=value, unit_code=unit_code, currency=currency,
                     entity_id=entity_id, period_start=period_start,
                     period_end=period_end, period_type=period_type)


def _calc(task_id: str, spec, inputs: tuple[CalcInput, ...], *, status: CalcStatus,
          reason: CalcReason | None = None, result: Decimal | None = None,
          unit: UnitCode | None = None, tolerance: Tolerance | None = None,
          extra: dict | None = None) -> Calculation:
    tol = None
    if tolerance is not None:
        tol = tolerance.to_dict()
        if extra:
            tol.update(extra)
    elif extra:
        tol = dict(extra)
    return Calculation(
        calc_id=build_calc_id(task_id, spec.code, spec.version, inputs),
        task_id=task_id, spec_code=spec.code, spec_version=spec.version,
        formula=spec.formula, result=result, unit_code=unit if result is not None else None,
        precision=spec.precision, rounding=spec.rounding, status=status, reason=reason,
        inputs=inputs, tolerance=tol, code_version=CODE_VERSION,
    )


def evaluate(spec_code: str, inputs: dict[str, CalcInput] | tuple[CalcInput, ...],
             *, task_id: str) -> Calculation:
    spec = get_spec(spec_code)
    if isinstance(inputs, dict):
        provided = dict(inputs)
        ordered = tuple(provided[r] for r in spec.roles if r in provided)
    else:
        provided = {i.role: i for i in inputs}
        ordered = tuple(i for i in inputs)

    missing = [r for r in spec.roles if r not in provided]
    if missing:
        return _calc(task_id, spec, ordered, status=CalcStatus.NOT_SUPPORTED,
                     reason=CalcReason.MISSING_INPUT,
                     extra={"missing_roles": missing})

    # ---- 主体 ----
    entities = {i.entity_id for i in ordered}
    if len(entities) > 1:
        return _calc(task_id, spec, ordered, status=CalcStatus.NOT_SUPPORTED,
                     reason=CalcReason.ENTITY_MISMATCH,
                     extra={"entities": sorted(entities)})

    # ---- 单位与币种 ----
    money = [i for i in ordered if family(i.unit_code) == "money"]
    if spec.roles in (("ocf", "profit"), ("profit", "profit_deducted"),
                      ("end", "begin"), ("derived", "prior_direct"),
                      ("current", "prior_direct")) and len(money) != len(ordered):
        return _calc(task_id, spec, ordered, status=CalcStatus.NOT_SUPPORTED,
                     reason=CalcReason.UNIT_MISMATCH,
                     extra={"units": {i.role: i.unit_code.value for i in ordered}})

    if money:
        currencies = {i.currency for i in money}
        if len(currencies) > 1:
            return _calc(task_id, spec, ordered, status=CalcStatus.NOT_SUPPORTED,
                         reason=CalcReason.CURRENCY_MISMATCH,
                         extra={"currencies": sorted(currencies)})
        base_unit = money[0].unit_code
        normalized: list[CalcInput] = []
        for i in ordered:
            source = _source_of(i)
            if family(i.unit_code) == "money" and i.unit_code != base_unit:
                normalized.append(replace(
                    i, value=convert(i.value, i.unit_code, base_unit), unit_code=base_unit,
                    source_value=source[0], source_unit_code=source[1]))
            else:
                normalized.append(replace(i, source_value=source[0],
                                          source_unit_code=source[1]))
        ordered = tuple(normalized)
        provided = {i.role: i for i in ordered}
    else:
        base_unit = None
        ordered = tuple(replace(i, source_value=_source_of(i)[0],
                                source_unit_code=_source_of(i)[1]) for i in ordered)
        provided = {i.role: i for i in ordered}

    # ---- 期间 ----
    period_problem = _check_period(spec.period_policy, provided, spec)
    if period_problem:
        reason, detail = period_problem
        return _calc(task_id, spec, ordered, status=CalcStatus.NOT_SUPPORTED,
                     reason=reason, extra=detail)

    handler = _HANDLERS[spec.code]
    return handler(task_id, spec, ordered, provided, base_unit)


# --------------------------------------------------------------------------- #
# 期间策略
# --------------------------------------------------------------------------- #
def _check_period(policy: str, provided: dict[str, CalcInput], spec):
    if policy == "same":
        first = provided[spec.roles[0]]
        for role in spec.roles[1:]:
            i = provided[role]
            if (i.period_start, i.period_end, i.period_type) != (
                    first.period_start, first.period_end, first.period_type):
                return (CalcReason.INCOMPARABLE, {
                    "detail": f"{role} 与 {spec.roles[0]} 期间/类型不同",
                    "a": f"{first.period_start}~{first.period_end}/{first.period_type.value}",
                    "b": f"{i.period_start}~{i.period_end}/{i.period_type.value}",
                })
        if spec.duration_only and first.period_type is PeriodType.INSTANT:
            return (CalcReason.INCOMPARABLE, {"detail": "该指标不适用于时点数据"})
        return None

    if policy == "prior_year_same_window":
        cur, prior = provided["current"], provided["prior_direct"]
        if cur.period_type is not prior.period_type:
            return (CalcReason.INCOMPARABLE, {"detail": "本期与上期期间类型不同（累计 vs 单季）"})
        if (min(cur.period_start.year, cur.period_end.year) <= 1
                or _years_before(cur.period_end, 1) != prior.period_end
                or _years_before(cur.period_start, 1) != prior.period_start):
            return (CalcReason.INCOMPARABLE, {
                "detail": "上期不是本期的上年同期窗口",
                "current": f"{cur.period_start}~{cur.period_end}",
                "prior": f"{prior.period_start}~{prior.period_end}"})
        # SPEC-004 必须携带披露同比；SPEC-R01 等两角色规格没有该输入，跳过此核对
        if "disclosed_yoy" in provided:
            disclosed = provided["disclosed_yoy"]
            if (disclosed.period_start, disclosed.period_end) != (cur.period_start, cur.period_end):
                return (CalcReason.INCOMPARABLE, {"detail": "披露同比与本期期间不一致"})
        return None

    if policy == "instant_sequential":
        a, b = provided["end"], provided["begin"]
        if a.period_type is not PeriodType.INSTANT or b.period_type is not PeriodType.INSTANT:
            return (CalcReason.INCOMPARABLE, {"detail": "增长率重算要求两端均为时点数据"})
        if b.period_end >= a.period_end:
            return (CalcReason.INCOMPARABLE, {"detail": "基期不早于报告期"})
        return None

    raise InvalidInput(f"未知期间策略：{policy}")


# --------------------------------------------------------------------------- #
# 各规格实现
# --------------------------------------------------------------------------- #
def _spec_001(task_id, spec, ordered, provided, base_unit):
    ocf, profit = provided["ocf"].value, provided["profit"].value
    if profit == 0:
        return _calc(task_id, spec, ordered, status=CalcStatus.NOT_SUPPORTED,
                     reason=CalcReason.ZERO_DENOMINATOR)
    if profit < 0:
        return _calc(task_id, spec, ordered, status=CalcStatus.NOT_SUPPORTED,
                     reason=CalcReason.NEGATIVE_BASE,
                     extra={"detail": "分母为负时该比值不解释为现金含量"})
    result = quantize(ocf / profit, spec.precision)
    return _calc(task_id, spec, ordered, status=CalcStatus.APPLIED,
                 result=result, unit=UnitCode.TIMES)


def _spec_002a(task_id, spec, ordered, provided, base_unit):
    profit, deducted = provided["profit"].value, provided["profit_deducted"].value
    result = quantize(profit - deducted, spec.precision)
    return _calc(task_id, spec, ordered, status=CalcStatus.APPLIED,
                 result=result, unit=base_unit)


def _spec_002b(task_id, spec, ordered, provided, base_unit):
    profit, deducted = provided["profit"].value, provided["profit_deducted"].value
    if profit == 0:
        return _calc(task_id, spec, ordered, status=CalcStatus.NOT_SUPPORTED,
                     reason=CalcReason.ZERO_DENOMINATOR)
    if profit < 0:
        return _calc(task_id, spec, ordered, status=CalcStatus.NOT_SUPPORTED,
                     reason=CalcReason.NEGATIVE_BASE)
    result = quantize((profit - deducted) / profit * 100, spec.precision)
    return _calc(task_id, spec, ordered, status=CalcStatus.APPLIED,
                 result=result, unit=UnitCode.PCT)


def _spec_003(task_id, spec, ordered, provided, base_unit):
    end, begin = provided["end"].value, provided["begin"].value
    if begin == 0:
        return _calc(task_id, spec, ordered, status=CalcStatus.NOT_SUPPORTED,
                     reason=CalcReason.ZERO_DENOMINATOR)
    if begin < 0:
        return _calc(task_id, spec, ordered, status=CalcStatus.NOT_SUPPORTED,
                     reason=CalcReason.NEGATIVE_BASE,
                     extra={"detail": "负基数下增长率无经济含义，本版不计算"})
    result = quantize((end - begin) / begin * 100, spec.precision)
    return _calc(task_id, spec, ordered, status=CalcStatus.APPLIED,
                 result=result, unit=UnitCode.PCT)


def _spec_004(task_id, spec, ordered, provided, base_unit):
    if provided["prior_direct"].kind is not RefKind.FACT:
        return _calc(task_id, spec, ordered, status=CalcStatus.NOT_SUPPORTED,
                     reason=CalcReason.OUT_OF_SCOPE,
                     extra={"detail": "上期值必须来自原文直接披露的事实，禁止用推导值替代"})
    current, prior = provided["current"].value, provided["prior_direct"].value
    disclosed = provided["disclosed_yoy"].value
    if prior == 0:
        return _calc(task_id, spec, ordered, status=CalcStatus.NOT_SUPPORTED,
                     reason=CalcReason.ZERO_DENOMINATOR)
    if prior < 0:
        return _calc(task_id, spec, ordered, status=CalcStatus.NOT_SUPPORTED,
                     reason=CalcReason.NEGATIVE_BASE)
    recalculated = quantize((current - prior) / prior * 100, spec.precision)
    tol = half_unit(decimals_of(disclosed), source="披露同比的小数位")
    diff = abs(recalculated - disclosed)
    consistent = tol.accepts(diff)
    return _calc(
        task_id, spec, ordered,
        status=CalcStatus.APPLIED if consistent else CalcStatus.BLOCKED,
        reason=None if consistent else CalcReason.CONSISTENCY,
        result=recalculated, unit=UnitCode.PCT, tolerance=tol,
        extra={"disclosed": str(disclosed), "diff": str(diff),
               "consistent": consistent, "uses": "prior_direct"})


def _spec_005(task_id, spec, ordered, provided, base_unit):
    current, yoy = provided["current"].value, provided["disclosed_yoy"].value
    if yoy == -100:
        return _calc(task_id, spec, ordered, status=CalcStatus.NOT_SUPPORTED,
                     reason=CalcReason.ZERO_DENOMINATOR)
    tol = propagated(current, yoy)
    result = quantize(current / (Decimal(1) + yoy / Decimal(100)), spec.precision)
    return _calc(task_id, spec, ordered, status=CalcStatus.APPLIED,
                 result=result, unit=base_unit, tolerance=tol,
                 extra={"is_estimate": True, "derived_from_yoy": str(yoy),
                        "note": "由舍入同比反算的估算值，不得作为已核实上期数据"})


def _spec_006(task_id, spec, ordered, provided, base_unit):
    derived, prior = provided["derived"].value, provided["prior_direct"].value
    result = quantize(derived - prior, spec.precision)
    return _calc(task_id, spec, ordered, status=CalcStatus.APPLIED,
                 result=result, unit=base_unit, tolerance=UNDEFINED,
                 extra={"note": "是否在传播容差内，用 SPEC-005 的 tolerance 判定"})


def _spec_r01(task_id, spec, ordered, provided, base_unit):
    """研究比较同比：只用两期直接披露值；上期禁止推导值替代（与 SPEC-004 同纪律）。"""
    if provided["prior_direct"].kind is not RefKind.FACT:
        return _calc(task_id, spec, ordered, status=CalcStatus.NOT_SUPPORTED,
                     reason=CalcReason.OUT_OF_SCOPE,
                     extra={"detail": "基期值必须来自原文直接披露的事实，禁止用推导值替代"})
    current, prior = provided["current"].value, provided["prior_direct"].value
    if prior == 0:
        return _calc(task_id, spec, ordered, status=CalcStatus.NOT_SUPPORTED,
                     reason=CalcReason.ZERO_DENOMINATOR,
                     extra={"detail": "基数为零：同比无定义，不自动改口径"})
    if prior < 0:
        return _calc(task_id, spec, ordered, status=CalcStatus.NOT_SUPPORTED,
                     reason=CalcReason.NEGATIVE_BASE,
                     extra={"detail": "负基数下同比无经济含义，本版不计算、不取绝对值"})
    result = quantize((current - prior) / prior * 100, spec.precision)
    return _calc(task_id, spec, ordered, status=CalcStatus.APPLIED,
                 result=result, unit=UnitCode.PCT,
                 extra={"uses": "prior_direct",
                        "base_ref": provided["prior_direct"].ref_id,
                        "current_ref": provided["current"].ref_id})


_HANDLERS = {
    "SPEC-001": _spec_001,
    "SPEC-002A": _spec_002a,
    "SPEC-002B": _spec_002b,
    "SPEC-003": _spec_003,
    "SPEC-004": _spec_004,
    "SPEC-005": _spec_005,
    "SPEC-006": _spec_006,
    "SPEC-R01": _spec_r01,
}


def judge_within_bound(derived_calc: Calculation, prior_value: Decimal) -> bool:
    """用 SPEC-005 结果携带的传播容差判断推导值与直接披露值是否相容。

    超出容差**不表示披露有错**，只表示用舍入同比反推不精确。
    """
    if derived_calc.result is None or not derived_calc.tolerance:
        return False
    tol = derived_calc.tolerance
    if tol.get("kind") != "derived_propagated" or tol.get("value") is None:
        return False
    return abs(derived_calc.result - prior_value) <= Decimal(tol["value"])
