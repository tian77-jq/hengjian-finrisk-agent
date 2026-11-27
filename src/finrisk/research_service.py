"""研究比较的统一服务入口（feature23/B2+B3，ResearchTaskContract.md §B2/B3）。

纪律：
- 本期/基期由服务端按「字段代码 + 期间窗口 + 类型 + 口径」的**完整语义键**定位，
  不按事实列表下标或「最新一条」选择；同一窗口存在多个候选时如实返回 pending
  并列全候选，不静默择一。
- 可比性按具体关系检查：主体、指标、口径、调整状态、币种、单位可转换、
  期间类型与窗口；返回 comparable / incomparable / pending 与理由。
- 代码检查通过仍不等于解释的因果语义成立（那归模型与人工复核）。
- 只收入不夹带：一次 resolve 只处理显式请求的一个指标。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from .domain import FactKey, FactRevision, Task
from .enums import Adjustment, Basis, PeriodType, UnitCode
from .errors import InvalidInput
from .numfmt import convert, family
from .research import COMPARABILITY, PAIR_RELATIONS, ResearchPair
from .service import Workspace

#: 指标编码 → 字段代码（受控映射；不从编码后缀猜期间或年份）
_METRIC_FIELD = {
    "revenue_ytd": "revenue",
    "net_profit_parent_ytd": "net_profit_parent",
    "ocf_ytd": "ocf",
}


def document_scope_reasons(w: Workspace, task: Task) -> tuple[str, ...]:
    """Both the comparison workflow and calculation require the same report set."""
    context = w.store.research.latest_context(task.task_id)
    if context is None:
        return ('缺少研究上下文',)
    actual = {(d.period_start, d.period_end) for d in w.store.documents.list(task.task_id)
              if w.store.documents.identity(d.doc_id)['status']
              in ('confirmed_rule', 'confirmed_human')}
    expected = {(i.period_start, i.period_end) for i in context.report_identities}
    return () if expected.issubset(actual) else ('请先导入两个报告期的原始文件',)


@dataclass(frozen=True)
class PairResolution:
    task_id: str
    metric_code: str
    relation: str
    comparability: str                    # comparable / incomparable / pending
    reasons: tuple[str, ...]
    current: FactRevision | None = None
    base: FactRevision | None = None
    #: 消歧所需候选（语义键摘要），仅在 pending 且多候选时非空
    candidates: tuple[str, ...] = field(default_factory=tuple)

    def to_pair(self, *, basis_hash: str) -> ResearchPair:
        if self.comparability != "comparable" or self.current is None or self.base is None:
            raise InvalidInput(
                f"比较关系不可用（{self.comparability}）：{'；'.join(self.reasons)}")
        return ResearchPair(
            task_id=self.task_id, pair_id="",   # ID 由仓储层按内容生成
            metric_code=self.metric_code, relation=self.relation,
            current_ref=(self.current.fact_id, self.current.revision_no),
            base_ref=(self.base.fact_id, self.base.revision_no),
            basis_hash=basis_hash, comparability=self.comparability,
            reasons=self.reasons)


def _require_metric(task: Task, metric_code: str) -> str:
    from .task_profiles import get_profile
    profile = get_profile(task.task_type)
    if metric_code not in profile.supported_metrics:
        raise InvalidInput(
            f"指标 {metric_code} 不在任务类型 {task.task_type} 的支持范围"
            f" {profile.supported_metrics} 内")
    return _METRIC_FIELD[metric_code]


def _find_facts(w: Workspace, task: Task, field_code: str, *,
                period_start: date, period_end: date,
                period_type: PeriodType) -> list[tuple[FactKey, FactRevision]]:
    """按完整语义键窗口找候选（有效修订）。多候选如实返回，不静默择一。"""
    out: list[tuple[FactKey, FactRevision]] = []
    for fid in w.store.facts.find_by_field(task.task_id, field_code):
        eff = w.store.facts.effective(task.task_id, fid)
        if eff is None:
            continue
        key = w.store.facts.key_of(task.task_id, fid)
        if ((key.period_start, key.period_end, key.period_type) ==
                (period_start, period_end, period_type)):
            out.append((key, eff))
    return out


def resolve_pair(w: Workspace, task: Task, *, metric_code: str,
                 relation: str) -> PairResolution:
    """服务端解析本期/基期引用并做可比性裁定；不执行计算（计算走 run_calc）。"""
    if relation not in PAIR_RELATIONS:
        raise InvalidInput(f"未知比较关系：{relation}；可选：{PAIR_RELATIONS}")
    field_code = _require_metric(task, metric_code)

    if relation == "same_period_last_year":
        if task.period_type is not PeriodType.DURATION_YTD:
            return PairResolution(
                task_id=task.task_id, metric_code=metric_code, relation=relation,
                comparability="incomparable",
                reasons=("same_period_last_year 目前只对累计期间定义；"
                         f"任务期间类型为 {task.period_type.value}",))
        cur_window = (task.period_start, task.period_end)
        base_window = (date(task.period_start.year - 1, task.period_start.month,
                            task.period_start.day),
                       date(task.period_end.year - 1, task.period_end.month,
                            task.period_end.day))
    elif relation == "instant_vs_year_begin":
        return PairResolution(
            task_id=task.task_id, metric_code=metric_code, relation=relation,
            comparability="incomparable",
            reasons=("instant_vs_year_begin 的资产时点比较属于后续验证项；"
                     "本轮最小范围只做营业收入累计同比，且必须独立说明比较基期",))
    else:  # restatement_check
        return PairResolution(
            task_id=task.task_id, metric_code=metric_code, relation=relation,
            comparability="pending",
            reasons=("重述核对需要明确的更正/重述来源关系，本轮未登记",))

    cur_hits = _find_facts(w, task, field_code, period_start=cur_window[0],
                           period_end=cur_window[1], period_type=task.period_type)
    base_hits = _find_facts(w, task, field_code, period_start=base_window[0],
                            period_end=base_window[1], period_type=task.period_type)
    reasons: list[str] = []
    if not cur_hits:
        reasons.append(f"本期窗口 {cur_window[0]}~{cur_window[1]} 没有有效修订")
    if not base_hits:
        reasons.append(f"基期窗口 {base_window[0]}~{base_window[1]} 没有有效修订")
    if reasons:
        return PairResolution(task_id=task.task_id, metric_code=metric_code,
                              relation=relation, comparability="incomparable",
                              reasons=tuple(reasons))
    if len(cur_hits) > 1 or len(base_hits) > 1:
        cand = [f"{k.field_code}/{k.basis.value}/{k.unit_code.value}/{k.currency}"
                for k, _r in cur_hits + base_hits]
        return PairResolution(task_id=task.task_id, metric_code=metric_code,
                              relation=relation, comparability="pending",
                              reasons=("同一窗口存在多个候选（口径/单位/币种不同），"
                                       "需显式消歧，不按导入顺序择一",),
                              candidates=tuple(sorted(cand)))

    ck, crev = cur_hits[0]
    bk, brev = base_hits[0]
    unresolved = w.store.conn.execute(
        "SELECT candidate_id FROM fact_candidate WHERE task_id=? "
        "AND fact_id IN (?,?) AND status='pending' AND reason!='research_source_agreement'",
        (task.task_id, crev.fact_id, brev.fact_id)).fetchall()
    if unresolved:
        return PairResolution(task_id=task.task_id, metric_code=metric_code,
                              relation=relation, comparability="pending",
                              reasons=("Independent disclosure conflict requires resolution",),
                              candidates=tuple(row[0] for row in unresolved))
    # 主体 / 口径 / 调整状态 / 币种 / 单位
    if ck.entity_id != bk.entity_id:
        reasons.append(f"主体不一致：{ck.entity_id} vs {bk.entity_id}")
    if ck.basis != bk.basis:
        reasons.append(f"合并口径不一致：{ck.basis.value} vs {bk.basis.value}")
    if ck.adjustment != bk.adjustment:
        reasons.append(f"调整状态不一致：{ck.adjustment.value} vs {bk.adjustment.value}")
    if ck.currency != bk.currency:
        reasons.append(f"币种不一致：{ck.currency} vs {bk.currency}")
    if family(ck.unit_code) != family(bk.unit_code):
        reasons.append(f"单位不可转换：{ck.unit_code.value} vs {bk.unit_code.value}")
    if reasons:
        return PairResolution(task_id=task.task_id, metric_code=metric_code,
                              relation=relation, comparability="incomparable",
                              reasons=tuple(reasons), current=crev, base=brev)
    # 未确认的事实可以进入比较关系登记，但计算入口会拒绝使用（保存 ≠ 使用）
    notes = []
    for label, rev in (("本期", crev), ("基期", brev)):
        if rev.confirmation.value not in ("confirmed_rule", "confirmed_human"):
            notes.append(f"{label}修订 r{rev.revision_no} 未确认"
                         f"（{rev.confirmation.value}），可登记但计算将被拒绝")
    return PairResolution(task_id=task.task_id, metric_code=metric_code,
                          relation=relation, comparability="comparable",
                          reasons=tuple(notes), current=crev, base=brev)


def compute_pair(w: Workspace, task: Task, pair: ResearchPair) -> object:
    """按已登记的比较关系执行 SPEC-R01；输入一律经 run_calc 服务解析。"""
    from .service import FactRef
    from .task_profiles import get_profile
    profile = get_profile(task.task_type)
    if pair.metric_code not in profile.supported_metrics:
        raise InvalidInput(f"指标 {pair.metric_code} 不在支持范围内")
    if "SPEC-R01" not in profile.calc_specs:
        raise InvalidInput(f"任务类型 {task.task_type} 未登记 SPEC-R01")
    if pair.comparability != "comparable":
        raise InvalidInput(f"比较关系不可用（{pair.comparability}），不执行计算")
    if pair.task_id != task.task_id:
        raise InvalidInput("Comparison belongs to another task")
    resolved = resolve_pair(w, task, metric_code=pair.metric_code, relation=pair.relation)
    if (resolved.comparability != "comparable" or resolved.current is None
            or resolved.base is None
            or pair.current_ref != (resolved.current.fact_id, resolved.current.revision_no)
            or pair.base_ref != (resolved.base.fact_id, resolved.base.revision_no)):
        raise InvalidInput("Comparison references are stale, conflicting or outside the selected metric")
    return w.run_calc(task, "SPEC-R01", {
        "current": FactRef(fact_id=pair.current_ref[0], revision_no=pair.current_ref[1]),
        "prior_direct": FactRef(fact_id=pair.base_ref[0], revision_no=pair.base_ref[1]),
    })


def normalized_value(rev: FactRevision, *, to_unit: UnitCode) -> Decimal:
    """展示辅助：把披露值换算到目标单位（同族）；不同族直接报错不猜。"""
    if family(rev.unit_code) != family(to_unit):
        raise InvalidInput(
            f"单位不可转换：{rev.unit_code.value} → {to_unit.value}")
    if rev.unit_code == to_unit or rev.normalized_value is None:
        return rev.normalized_value
    return convert(rev.normalized_value, rev.unit_code, to_unit)
