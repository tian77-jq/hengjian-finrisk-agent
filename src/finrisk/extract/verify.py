"""抽取之后的核验：复用现有计算规格 + 发布门禁，不自建第二套判定。

三件事分开：

1. **计算**：一律走 `service.run_calc`（值/单位/期间/确认状态由服务端从仓储解析）；
   适配层只**如实转述内核状态**（applied / blocked / not_supported），
   门禁拒绝与程序异常分别记录，绝不把 blocked 包装成 applied。
2. **结论**：按指标原子化，一条结论只引用自己的计算、事实与证据；
   只使用真正可发布的计算，blocked 的绝不入结论。
3. **披露核对**：与本报告同一口径的披露值比较时，复用 `calc.specs` 的容差对象，
   不另立公式与阈值；找不到第二处披露就写"未取得第二处可比披露"，不算通过。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from ..domain import ClaimRef, Task
from ..enums import ClaimType, FactStatus, RefKind, SupportStatus
from ..errors import (CalcNotUsable, FactNotUsable, InvalidInput, StaleRevision, UnknownRole)
from ..service import FactRef, Workspace
from .spec import WANTS, period_context

# 计算计划：角色 → 抽取字段码。字段码只是"从哪个语义键取当前有效修订"，不含数值。
CALC_PLAN: dict[str, dict[str, str]] = {
    "SPEC-001": {"ocf": "ocf_ytd_2026", "profit": "profit_ytd_2026"},
    "SPEC-002A": {"profit": "profit_ytd_2026",
                  "profit_deducted": "profit_deducted_ytd_2026"},
    "SPEC-002B": {"profit": "profit_ytd_2026",
                  "profit_deducted": "profit_deducted_ytd_2026"},
    "SPEC-003": {"end": "assets_end_2026", "begin": "assets_begin_2026"},
    "SPEC-004": {"current": "revenue_ytd_2026", "prior_direct": "revenue_ytd_2025",
                 "disclosed_yoy": "revenue_yoy_disclosed"},
    "SPEC-005": {"current": "revenue_ytd_2026", "disclosed_yoy": "revenue_yoy_disclosed"},
}

# 门禁拒绝（可预期的业务结论）与程序异常（不该发生）分开记录
GATE_REJECTIONS = (FactNotUsable, CalcNotUsable, StaleRevision, UnknownRole, InvalidInput)

# 这些状态不是"算出来了"，也不允许被包装成 applied
_NON_APPLIED = {"blocked", "not_supported", "skipped", "failed"}


@dataclass
class CalcOutcome:
    code: str
    status: str                 # 内核真实状态：applied/blocked/not_supported/skipped/failed/error
    result: Decimal | None = None
    calc_id: str | None = None
    detail: str = ""
    tolerance: dict = field(default_factory=dict)
    error_class: str | None = None    # 程序异常类型（与门禁拒绝分开）
    publishable: bool = False

    @property
    def applied(self) -> bool:
        return self.status == "applied"

    def as_dict(self) -> dict:
        return {"code": self.code, "status": self.status,
                "result": str(self.result) if self.result is not None else None,
                "calc_id": self.calc_id, "detail": self.detail,
                "error_class": self.error_class,
                "publishable": self.publishable,
                "tolerance": self.tolerance}


# --------------------------------------------------------------------------- #
# 1. 计算：按当前有效事实，如实转述内核状态
# --------------------------------------------------------------------------- #
def want_of(want_code: str):
    for w in WANTS:
        if w.code == want_code:
            return w
    raise UnknownRole(f"没有这个抽取字段：{want_code}")


def _period_of(task: Task, want) -> object:
    return period_context(task.period_start, task.period_end)[want.period]


def _fact_id(ws: Workspace, task: Task, want_code: str) -> str | None:
    want = want_of(want_code)
    period = _period_of(task, want)
    return ws.store.facts.find_one(task.task_id, want.field_code,
                                   period_start=period.start, period_end=period.end,
                                   period_type=period.type)


def current_revision(ws: Workspace, task: Task, want_code: str):
    """按语义键找**当前有效修订**。找不到/已被拒绝就返回 None（不补数）。"""
    fid = _fact_id(ws, task, want_code)
    if fid is None:
        return None
    rev = ws.store.facts.effective(task.task_id, fid)
    if rev is None or rev.status is FactStatus.REJECTED:
        return None
    from ..gates import fact_semantic_reasons
    if fact_semantic_reasons(ws.store, rev):
        return None
    return rev


def resolve_current(ws: Workspace, task: Task, want_code: str) -> FactRef | None:
    rev = current_revision(ws, task, want_code)
    return FactRef.of(rev) if rev is not None else None


def run_plan(ws: Workspace, task: Task) -> dict[str, CalcOutcome]:
    """完整重算：6 个规格各自读当前有效事实。

    读的是**当前有效修订**，所以"人工改了值 → 重算"不需要重新解析 PDF。
    """
    out: dict[str, CalcOutcome] = {}
    for code, roles in CALC_PLAN.items():
        refs: dict[str, FactRef] = {}
        missing: list[str] = []
        for role, want_code in roles.items():
            ref = resolve_current(ws, task, want_code)
            if ref is None:
                missing.append(f"{role}={want_code}")
                continue
            refs[role] = ref
        if missing:
            out[code] = CalcOutcome(code, "blocked",
                                    detail=f"缺少可用输入：{', '.join(missing)}")
            continue
        try:
            calc = ws.run_calc(task, code, refs)
        except GATE_REJECTIONS as exc:
            out[code] = CalcOutcome(code, "blocked",
                                    detail=f"{type(exc).__name__}: {exc}")
            continue
        except Exception as exc:                  # noqa: BLE001 - 非预期错误单独归类
            out[code] = CalcOutcome(code, "error", detail=f"{type(exc).__name__}: {exc}",
                                    error_class=type(exc).__name__)
            continue

        status = calc.status.value
        out[code] = CalcOutcome(
            code, status, result=calc.result, calc_id=calc.calc_id,
            detail=(f"{calc.status.value}"
                    + (f"/{calc.reason.value}" if calc.reason else "")),
            tolerance=dict(calc.tolerance or {}),
            publishable=bool(calc.publishable and status not in _NON_APPLIED))
    return out


# --------------------------------------------------------------------------- #
# 2. 结论：按指标原子化
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Metric:
    metric_code: str
    spec_code: str
    name: str
    fact_codes: tuple[str, ...]
    emphasis: str


METRICS: tuple[Metric, ...] = (
    Metric("M-OCF-PROFIT", "SPEC-001", "经营活动现金流量净额与归母净利润之比",
           ("ocf_ytd_2026", "profit_ytd_2026"),
           "观察性指标，不构成盈余质量结论"),
    Metric("M-ASSET-GROWTH", "SPEC-003", "资产总额较上年末增长",
           ("assets_end_2026", "assets_begin_2026"),
           "重算值；是否与披露增幅一致见披露核对项"),
    Metric("M-REVENUE-YOY", "SPEC-004", "营业收入同比增长",
           ("revenue_ytd_2026", "revenue_ytd_2025", "revenue_yoy_disclosed"),
           "重算值；上年同期取自原文直接披露"),
)


def _fmt(value: Decimal | None) -> str:
    return "—" if value is None else str(value)


def claim_text(ws: Workspace, task: Task, metric: Metric,
               outcomes: dict[str, CalcOutcome]) -> tuple[str, tuple[ClaimRef, ...]]:
    """结论文字必须准确对应指标口径，并引用自己的计算/事实/证据。"""
    calc = outcomes[metric.spec_code]
    refs: list[ClaimRef] = [ClaimRef(kind=RefKind.CALC, ref_id=calc.calc_id)]
    values: dict[str, Decimal | None] = {}
    for code in metric.fact_codes:
        rev = current_revision(ws, task, code)
        if rev is None:                             # pragma: no cover - 上游已拦
            raise InvalidInput(f"{metric.metric_code} 缺少事实 {code}")
        refs.append(ClaimRef(kind=RefKind.FACT, ref_id=rev.fact_id,
                             revision_no=rev.revision_no))
        values[code] = rev.normalized_value
        if rev.evidence_id:
            refs.append(ClaimRef(kind=RefKind.EVIDENCE, ref_id=rev.evidence_id))

    if metric.spec_code == "SPEC-001":
        text = (f"经营活动现金流量净额 / 归属于母公司股东的净利润 = "
                f"{_fmt(calc.result)} 倍（重算值；观察性指标，不构成盈余质量结论）")
    elif metric.spec_code == "SPEC-003":
        text = (f"资产总额较上年末增长 {_fmt(calc.result)}%"
                f"（按期末 {_fmt(values['assets_end_2026'])} 与上年末 "
                f"{_fmt(values['assets_begin_2026'])} 重算，非披露增幅）")
    elif metric.spec_code == "SPEC-004":
        text = (f"营业收入同比增长 {_fmt(calc.result)}%"
                f"（按本期累计 {_fmt(values['revenue_ytd_2026'])} 与上年同期直接披露 "
                f"{_fmt(values['revenue_ytd_2025'])} 重算；"
                f"原文披露同比 {_fmt(values['revenue_yoy_disclosed'])}%）")
    else:                                            # pragma: no cover
        text = f"{metric.name} = {_fmt(calc.result)}"
    # 同一证据可能被多个事实共用：去重，但保留稳定顺序
    seen: dict[tuple, ClaimRef] = {}
    for ref in refs:
        seen.setdefault((ref.kind.value, ref.ref_id, ref.revision_no), ref)
    return text, tuple(seen.values())


def build_claims(ws: Workspace, task: Task,
                 outcomes: dict[str, CalcOutcome]) -> tuple[list, list[str]]:
    """一条指标一条结论。只用**可发布**的计算；blocked 的一律说明原因、不入结论。"""
    claims: list = []
    notes: list[str] = []
    for index, metric in enumerate(METRICS, start=1):
        calc = outcomes.get(metric.spec_code)
        if calc is None:
            notes.append(f"{metric.metric_code}：没有该规格的计算结果，未生成结论")
            continue
        if not calc.publishable:
            notes.append(f"{metric.metric_code}：计算 {calc.code} 状态为 {calc.status}"
                         f"（{calc.detail}），不生成结论")
            continue
        text, refs = claim_text(ws, task, metric, outcomes)
        claim = ws.add_claim(task, text=text, claim_type=ClaimType.NUMERIC, refs=refs,
                             support=SupportStatus.SUPPORTED, seq=index,
                             metric_code=metric.metric_code)
        for old in ws.store.claims.list_by_metric(task.task_id, metric.metric_code):
            if old.claim_id != claim.claim_id and old.superseded_by != claim.claim_id:
                ws.store.claims.supersede(task.task_id, old.claim_id, claim.claim_id)
        claims.append(claim)
    return claims, notes


# --------------------------------------------------------------------------- #
# 3. 披露核对：复用 CalcSpec 的容差对象，不另立阈值
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class DisclosureCheck:
    name: str
    ok: bool
    detail: str
    basis: str = ""

    def as_dict(self) -> dict:
        return {"name": self.name, "ok": self.ok, "detail": self.detail,
                "basis": self.basis}


def disclosure_checks(ws: Workspace, task: Task,
                      outcomes: dict[str, CalcOutcome]) -> list[DisclosureCheck]:
    """把"重算值 vs 同一口径披露值"的比较收敛到一处，只用已有精度规范。"""
    from ..calc.engine import decimals_of
    from ..calc.specs import half_unit

    out: list[DisclosureCheck] = []

    # a) 同比：SPEC-004 内部已用 half_unit 判过；这里只如实转述
    spec004 = outcomes.get("SPEC-004")
    yoy = current_revision(ws, task, "revenue_yoy_disclosed")
    if spec004 is not None and yoy is not None and yoy.normalized_value is not None:
        tol = spec004.tolerance or {}
        if spec004.applied:
            out.append(DisclosureCheck(
                "同比重算与披露值一致", True,
                f"重算 {_fmt(spec004.result)}% vs 披露 {_fmt(yoy.normalized_value)}%"
                f"（容差 {tol.get('kind')}={tol.get('value')}）",
                basis="CalcSpec SPEC-004 + half_unit"))
        else:
            out.append(DisclosureCheck(
                "同比重算与披露值一致", False,
                f"状态 {spec004.status}：{spec004.detail}；"
                f"披露 {_fmt(yoy.normalized_value)}%", basis="CalcSpec SPEC-004"))

    # b) 资产增幅：本期新增的直接披露值，用同一套 half_unit 精度规范比较
    growth = current_revision(ws, task, "assets_yoy_disclosed")
    spec003 = outcomes.get("SPEC-003")
    if growth is None or growth.normalized_value is None:
        out.append(DisclosureCheck(
            "资产增幅重算与披露值一致", False,
            "原文未取得资产总额增减(%)披露值，本条未覆盖（不以重算成功冒充已核验）",
            basis="未覆盖"))
    elif spec003 is None or not spec003.applied:
        out.append(DisclosureCheck(
            "资产增幅重算与披露值一致", False,
            "重算未完成，无法与披露增幅比较", basis="CalcSpec SPEC-003"))
    else:
        tol = half_unit(decimals_of(growth.normalized_value), source="披露精度")
        diff = abs(spec003.result - growth.normalized_value)
        out.append(DisclosureCheck(
            "资产增幅重算与披露值一致", tol.accepts(diff),
            f"重算 {_fmt(spec003.result)}% vs 披露 {_fmt(growth.normalized_value)}%"
            f"（差 {diff}，容差 {tol.kind}={tol.value}）",
            basis="CalcSpec SPEC-003 + half_unit（与同比同一精度规范）"))
    return out


def derived_is_estimate(ws: Workspace, task: Task,
                        outcomes: dict[str, CalcOutcome]) -> DisclosureCheck:
    """反算值（SPEC-005）只作精度检查，**不替代**直接披露的上年同期值。"""
    from ..calc.engine import judge_within_bound
    spec005 = outcomes.get("SPEC-005")
    prior = current_revision(ws, task, "revenue_ytd_2025")
    if spec005 is None or not spec005.applied or prior is None:
        return DisclosureCheck("反算值仅作估计", False, "反算未完成或缺少上年同期披露值")
    calc = ws.store.calcs.get(task.task_id, spec005.calc_id)
    ok = judge_within_bound(calc, prior.normalized_value)
    return DisclosureCheck(
        "反算值仅作估计", bool(ok),
        f"反算 {_fmt(spec005.result)} vs 直接披露 {_fmt(prior.normalized_value)}；"
        "反算值标为估算，不替代直接披露值",
        basis="SPEC-005 + SPEC-006 传播容差")
