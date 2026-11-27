"""Deterministic risk observations from revision-bound financial disclosures."""
from __future__ import annotations

from .domain import ClaimRef
from .enums import ClaimType, RefKind, SupportStatus
from .errors import FactNotUsable
from .extract.spec import period_context
from .service import FactRef


SIGNALS = {
    "M-RISK-CASH-PROFIT": "经营现金流与利润",
    "M-RISK-REV-PROFIT": "营收与利润方向",
    "M-RISK-ASSET-DEBT": "资产与负债变化",
}


def current_measure(ws, task, metric: str, window: str):
    period = period_context(task.period_start, task.period_end)[window]
    fact_id = ws.store.facts.find_one(task.task_id, metric, period_start=period.start,
                                      period_end=period.end, period_type=period.type)
    return ws.store.facts.effective(task.task_id, fact_id) if fact_id else None


def _claim(ws, task, metric, text, calcs, facts):
    refs = [ClaimRef(kind=RefKind.CALC, ref_id=calc.calc_id) for calc in calcs]
    refs.extend(ClaimRef(kind=RefKind.FACT, ref_id=fact.fact_id, revision_no=fact.revision_no)
                for fact in facts)
    refs.extend(ClaimRef(kind=RefKind.EVIDENCE, ref_id=ref)
                for ref in dict.fromkeys(fact.evidence_id for fact in facts))
    result = ws.add_claim(task, text=text, claim_type=ClaimType.NUMERIC, refs=tuple(refs),
                          support=SupportStatus.SUPPORTED, seq=101 + list(SIGNALS).index(metric),
                          metric_code=metric)
    for prev in ws.store.claims.list_by_metric(task.task_id, metric):
        if prev.claim_id != result.claim_id and prev.superseded_by != result.claim_id:
            ws.store.claims.supersede(task.task_id, prev.claim_id, result.claim_id)
    return result


def _calc(ws, task, spec, sources):
    if any(fact is None for fact in sources.values()):
        return None
    try:
        result = ws.run_calc(task, spec, {role: FactRef.of(fact) for role, fact in sources.items()})
    except FactNotUsable:
        return None
    return result if result.applied else None


def build_risk_signals(ws, task):
    def measure(field, window="current_ytd"):
        return current_measure(ws, task, field, window)

    claims = []
    gaps = {}
    cash, profit = measure("ocf"), measure("net_profit_parent")
    cash_metric = "M-RISK-CASH-PROFIT"
    if ratio := _calc(ws, task, "SPEC-001", {"ocf": cash, "profit": profit}):
        if cash.normalized_value < 0:
            direction = "归母净利润为正、经营现金流为负，建议核查经营现金流出项目"
        elif cash.normalized_value < profit.normalized_value:
            direction = "经营现金流低于归母净利润，建议核查现金收付与利润确认差异"
        else:
            direction = "本期经营现金流不低于归母净利润"
        claims.append(_claim(ws, task, cash_metric,
                            f"{direction}；同期间比值 {ratio.result} 倍。该比例仅作观察。",
                            (ratio,), (cash, profit)))
    else:
        gaps[cash_metric] = "缺少可比较的经营现金流及正的归母净利润，现金利润比未计算。"

    revenue, base_revenue = measure("revenue"), measure("revenue", "prior_ytd")
    base_profit = measure("net_profit_parent", "prior_ytd")
    revenue_yoy = _calc(ws, task, "SPEC-R01", {"current": revenue, "prior_direct": base_revenue})
    profit_yoy = _calc(ws, task, "SPEC-R01", {"current": profit, "prior_direct": base_profit})
    growth_metric = "M-RISK-REV-PROFIT"
    if revenue_yoy and profit_yoy:
        r_direction = revenue.normalized_value.compare(base_revenue.normalized_value)
        p_direction = profit.normalized_value.compare(base_profit.normalized_value)
        direction = ("营收与归母净利润变动方向相反，建议核查收入结构及成本费用"
                     if r_direction * p_direction < 0 else
                     "未触发营收与归母净利润变动方向相反的观察条件")
        claims.append(_claim(ws, task, growth_metric,
                            f"{direction}；同口径累计营收同比 {revenue_yoy.result}%，"
                            f"归母净利润同比 {profit_yoy.result}%。",
                            (revenue_yoy, profit_yoy), (revenue, base_revenue, profit, base_profit)))
    else:
        gaps[growth_metric] = "缺少同口径的两期营收及正基数归母净利润，未判定变动方向。"

    assets, base_assets = (measure("total_assets", window) for window in ("current_end", "prior_year_end"))
    debt, base_debt = (measure("total_liabilities", window) for window in ("current_end", "prior_year_end"))
    assets_change = _calc(ws, task, "SPEC-003", {"end": assets, "begin": base_assets})
    debt_change = _calc(ws, task, "SPEC-003", {"end": debt, "begin": base_debt})
    debt_metric = "M-RISK-ASSET-DEBT"
    if assets_change and debt_change:
        cross_up = (debt.normalized_value * base_assets.normalized_value
                    > assets.normalized_value * base_debt.normalized_value)
        direction = ("负债相对资产的比例上升，建议结合负债期限及负债结构检查"
                     if cross_up else "未触发负债相对资产比例上升的观察条件")
        claims.append(_claim(ws, task, debt_metric,
                            f"{direction}；与上年末相比，资产变动 {assets_change.result}%，"
                            f"负债变动 {debt_change.result}%。",
                            (assets_change, debt_change), (assets, base_assets, debt, base_debt)))
    else:
        gaps[debt_metric] = "资产或负债缺少同口径期末、上年末的可用披露值，未比较变动。"
    return claims, gaps
