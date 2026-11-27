"""门禁：五层分别报告，互不冒充。

L1 结构 / L2 算术 / L3 引用定位 / L4 断言支持审查 / L5 人工复核。
几个布尔字段不构成"语义已证明"，`SupportReview.note` 明确写出这一点。

发布判定只有**一处实现**（`publish_reasons`）：`can_publish` 与 `export_gate`
都调它，避免两套规则各说各话。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from typing import Mapping

from .calc.engine import result_period
from .domain import Calculation, Claim, Review
from .enums import (CalcStatus, Confirmation, FactOrigin, FactStatus, RefKind, ReviewState,
                    SupportDimension, SupportStatus)
from .errors import TaskIsolationViolation


@dataclass(frozen=True, slots=True)
class GateFinding:
    code: str
    detail: str
    layer: str

    def __str__(self) -> str:  # pragma: no cover - 便捷
        return f"[{self.layer}] {self.code}: {self.detail}"


# --------------------------------------------------------------------------- #
# L1 结构
# --------------------------------------------------------------------------- #
def structural_check(rev) -> tuple[GateFinding, ...]:
    out: list[GateFinding] = []
    if rev.evidence_id is None:
        out.append(GateFinding("evidence_missing", "事实未绑定证据", "L1"))
    if rev.normalized_value is None:
        out.append(GateFinding("value_missing", "事实无数值", "L1"))
    if rev.status is FactStatus.REJECTED:
        out.append(GateFinding("rejected", "事实已被否定", "L1"))
    for flag in rev.ambiguity_flags:
        out.append(GateFinding(f"ambiguity:{flag}", "存在抽取歧义标记", "L1"))
    return tuple(out)


# --------------------------------------------------------------------------- #
# L2 算术
# --------------------------------------------------------------------------- #
def arithmetic_check(calc: Calculation) -> tuple[GateFinding, ...]:
    out: list[GateFinding] = []
    if calc.invalidated:
        out.append(GateFinding("calc_invalidated", "计算已因输入变化失效", "L2"))
    if calc.status is CalcStatus.NOT_SUPPORTED:
        out.append(GateFinding(f"not_supported:{calc.reason}",
                               "该指标在本版不支持计算", "L2"))
    elif calc.status is CalcStatus.BLOCKED:
        out.append(GateFinding(f"blocked:{calc.reason}", "该计算被阻断", "L2"))
    elif calc.status is CalcStatus.APPLIED:
        if calc.result is None:
            out.append(GateFinding("result_missing", "状态为 applied 但无结果", "L2"))
        elif result_period(calc) is None:
            out.append(GateFinding("result_period_unresolved", "计算结果所属期间无法核验", "L2"))
    return tuple(out)


# --------------------------------------------------------------------------- #
# L3 引用定位
# --------------------------------------------------------------------------- #
def citation_check(claim: Claim, store) -> tuple[GateFinding, ...]:
    out: list[GateFinding] = []
    if not claim.refs:
        out.append(GateFinding("no_refs", "线索没有任何引用", "L3"))
        return tuple(out)
    for ref in claim.refs:
        try:
            if ref.kind is RefKind.FACT:
                if ref.revision_no is None:
                    out.append(GateFinding("ref_no_revision",
                                           f"事实引用未指定修订：{ref.ref_id}", "L3"))
                    continue
                store.facts.get_revision(claim.task_id, ref.ref_id, ref.revision_no)
            elif ref.kind is RefKind.CALC:
                store.calcs.get(claim.task_id, ref.ref_id)
            elif ref.kind is RefKind.EVIDENCE:
                store.evidence.get(claim.task_id, ref.ref_id)
            elif ref.kind is RefKind.DOCUMENT:
                store.documents.get(claim.task_id, ref.ref_id)
        except (KeyError, TaskIsolationViolation) as exc:
            out.append(GateFinding("dangling_ref", f"{ref.kind}:{ref.ref_id} 无法解析（{exc}）", "L3"))
    return tuple(out)


# --------------------------------------------------------------------------- #
# L4 断言支持审查
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class SupportReview:
    dimensions: Mapping[str, bool]
    missing: tuple[str, ...]
    status: SupportStatus
    note: str = field(default=(
        "本结果为 8 维结构化核对，只说明各维是否被逐项检查过，"
        "不构成语义支持已被证明；未检查的维度一律不计为通过。"))

    @property
    def checked_all(self) -> bool:
        return not self.missing


def support_review(claim: Claim,
                   attestations: Mapping[SupportDimension, bool] | None = None) -> SupportReview:
    """`attestations` 由审查者（人或其他环节）给出每维结论；缺失维度记为未检查。"""
    attestations = dict(attestations or {})
    dims: dict[str, bool] = {}
    missing: list[str] = []
    for dim in SupportDimension:
        if dim in attestations:
            dims[dim.value] = bool(attestations[dim])
        elif dim.value in attestations:
            dims[dim.value] = bool(attestations[dim.value])
        else:
            dims[dim.value] = False
            missing.append(dim.value)

    if not claim.refs:
        return SupportReview(dimensions=dims, missing=tuple(missing),
                             status=SupportStatus.NO_EVIDENCE)
    if any(v is False for k, v in dims.items() if k not in missing):
        return SupportReview(dimensions=dims, missing=tuple(missing),
                             status=SupportStatus.UNSUPPORTED)
    if missing:
        return SupportReview(dimensions=dims, missing=tuple(missing),
                             status=SupportStatus.PARTIAL)
    return SupportReview(dimensions=dims, missing=(), status=SupportStatus.SUPPORTED)


# --------------------------------------------------------------------------- #
# 四种权限
# --------------------------------------------------------------------------- #
def can_persist(record) -> bool:
    """能否写库：恒真——失败与缺口同样必须留痕。"""
    return True


def fact_semantic_reasons(store, rev) -> tuple[str, ...]:
    """Fail closed for registered instant comparisons, including legacy rows.

    Field registration is a domain contract, not a suffix heuristic. Nothing is
    inferred or backfilled into historical records by this read-only function.
    """
    key = store.facts.key_of(rev.task_id, rev.fact_id)
    task = store.tasks.get(rev.task_id)
    if task.task_type == "invest_research":
        identity = store.documents.identity(rev.doc_id) if rev.doc_id else None
        if not identity or identity["status"] not in ("confirmed_rule", "confirmed_human"):
            return ("research_document_identity_unconfirmed",)
        conflict = store.conn.execute(
            "SELECT 1 FROM fact_candidate WHERE task_id=? AND fact_id=? AND status='pending' "
            "AND reason!='research_source_agreement' LIMIT 1", (rev.task_id, rev.fact_id)).fetchone()
        if conflict:
            return ("research_disclosure_conflict_pending",)
    if key.field_code != "total_assets_yoy":
        return ()
    basis = rev.comparison
    if basis is None:
        return ("comparison_basis_unverified: 比较基期/列来源未核定，需显式迁移",)
    from .enums import PeriodType, UnitCode
    if (key.period_type is not PeriodType.INSTANT or key.unit_code is not UnitCode.PCT
            or key.period_start != basis.current_at or key.period_end != basis.current_at
            or rev.column_label != basis.change_header):
        return ("comparison_basis_mismatch: 事实期间或列与比较来源不一致",)
    if rev.evidence_id:
        try:
            ev = store.evidence.get(rev.task_id, rev.evidence_id)
            if (ev.section_title != basis.change_header
                    or f"current={basis.current_header}" not in (ev.locator_hint or "")
                    or f"base={basis.base_header}" not in (ev.locator_hint or "")):
                return ("comparison_evidence_mismatch: 比较元数据与原文列定位不一致",)
        except (KeyError, TaskIsolationViolation):
            return ("comparison_evidence_unresolved",)
    return ()


def calculation_semantic_reasons(store, calc, seen=None) -> tuple[str, ...]:
    seen = set() if seen is None else set(seen)
    if calc.calc_id in seen:
        return ("comparison_dependency_cycle",)
    seen.add(calc.calc_id)
    reasons = []
    for inp in calc.inputs:
        try:
            if inp.kind is RefKind.FACT:
                rev = store.facts.get_revision(calc.task_id, inp.ref_id, inp.revision_no)
                reasons.extend(fact_semantic_reasons(store, rev))
            elif inp.kind is RefKind.CALC:
                dependency = store.calcs.get(calc.task_id, inp.ref_id)
                period = result_period(dependency)
                if period is None or (inp.period_start, inp.period_end, inp.period_type) != (
                        period.start, period.end, period.type):
                    reasons.append("calculation_input_period_mismatch")
                reasons.extend(calculation_semantic_reasons(store, dependency, seen))
        except (KeyError, TaskIsolationViolation):
            reasons.append("comparison_dependency_unresolved")
    return tuple(dict.fromkeys(reasons))


def claim_semantic_reasons(store, claim) -> tuple[str, ...]:
    reasons = []
    task = store.tasks.get(claim.task_id)
    if task.task_type == "invest_research":
        ctx = store.research.latest_context(claim.task_id)
        expected = f"RESEARCH:v{ctx.version}:" if ctx else ""
        if not expected or not (claim.metric_code or "").startswith(expected):
            reasons.append("research_context_unbound_or_changed")
    for ref in claim.refs:
        try:
            if ref.kind is RefKind.FACT and ref.revision_no is not None:
                reasons.extend(fact_semantic_reasons(store, store.facts.get_revision(
                    claim.task_id, ref.ref_id, ref.revision_no)))
            elif ref.kind is RefKind.CALC:
                reasons.extend(calculation_semantic_reasons(
                    store, store.calcs.get(claim.task_id, ref.ref_id)))
        except (KeyError, TaskIsolationViolation):
            reasons.append("comparison_dependency_unresolved")
    return tuple(dict.fromkeys(reasons))


def can_use_in_calc(rev, store=None) -> bool:
    if store is not None and fact_semantic_reasons(store, rev):
        return False
    if not rev.usable_in_calc():
        return False
    blocking = {"evidence_missing", "value_missing", "rejected"}
    return not any(f.code in blocking for f in structural_check(rev))


def can_use_in_calc_historical(rev) -> tuple[bool, tuple[str, ...]]:
    """历史复算通道：允许已被替代的修订（status=superseded），其余规则不放宽。

    仍拒绝：被否定、无证据、无数值、推导值、未确认/存疑。
    """
    reasons: list[str] = []
    if rev.status is FactStatus.REJECTED:
        reasons.append("rejected")
    if rev.normalized_value is None:
        reasons.append("value_missing")
    if rev.evidence_id is None:
        reasons.append("evidence_missing")
    if rev.derived_from_calc is not None:
        reasons.append("derived_value")
    if rev.confirmation not in (Confirmation.CONFIRMED_RULE, Confirmation.CONFIRMED_HUMAN):
        reasons.append(f"confirmation={rev.confirmation.value}")
    for flag in rev.ambiguity_flags:
        reasons.append(f"ambiguity:{flag}")
    return (not reasons, tuple(reasons))


# --------------------------------------------------------------------------- #
# 发布判定（唯一实现）
# --------------------------------------------------------------------------- #
def claim_basis_hash(store, claim: Claim) -> str:
    """线索当前"依据"的摘要：任一引用内容变化，摘要即变。"""
    parts: list[str] = []
    for ref in claim.refs:
        if ref.kind is RefKind.FACT and ref.revision_no is not None:
            rev = store.facts.get_revision(claim.task_id, ref.ref_id, ref.revision_no)
            parts.append(f"{ref.ref_id}#{ref.revision_no}:{rev.revision_hash}")
        elif ref.kind is RefKind.CALC:
            calc = store.calcs.get(claim.task_id, ref.ref_id)
            parts.append(f"{ref.ref_id}:{calc.result}:{int(calc.invalidated)}"
                         f":{int(calc.historical)}")
            period = result_period(calc)
            if period is not None and all(
                (i.period_start, i.period_end, i.period_type) != (period.start, period.end, period.type)
                for i in calc.inputs
            ):
                parts.append(f"{ref.ref_id}:result_period:{period.start}:{period.end}:{period.type.value}")
        else:
            parts.append(f"{ref.kind}:{ref.ref_id}")
    return sha256("|".join(sorted(parts)).encode("utf-8")).hexdigest()


def latest_decision(store, claim: Claim) -> Review | None:
    """当前适用的最新复核决定（按事件序号，不按时间戳）。"""
    return store.reviews.latest(claim.task_id, claim.claim_id)


# 能构成"正式发布资格"的事件来源，按工作区模式区分。
#
# 正常工作区：只有 `human` —— 一次明确的人工作业。`test`/`rule`/`system`/`unknown`
#             一律不算；自动化脚本在正常库里连事件都写不进去（service 入口拒收）。
# 演练工作区：额外允许 `test`，用来验证同一条状态机与导出路径。产物必须标为演练样例，
#             不能当作正常工作区的正式核验报告。
PUBLISH_REVIEW_SOURCES = {
    "normal": ("human",),
    "drill": ("human", "test"),
}


def publish_review_sources(mode: str | None) -> tuple[str, ...]:
    """未知模式按最严格的 normal 处理（不因为模式读不出来就放宽）。"""
    return PUBLISH_REVIEW_SOURCES.get(mode or "normal", PUBLISH_REVIEW_SOURCES["normal"])


def fact_publish_reasons(rev, store=None) -> tuple[str, ...]:
    """事实层面能不能作为"原文已验证"进入正式报告。

    人工覆盖（`MANUAL_OVERRIDE`）或与已抽取原文不一致的改写，只能用于
    隔离测试/明确标记的假设，不能冒称披露原文值。
    """
    reasons: list[str] = []
    if store is not None:
        reasons.extend(fact_semantic_reasons(store, rev))
    if rev.status is not FactStatus.ACTIVE:
        reasons.append(f"事实修订状态为 {rev.status.value}")
    if rev.normalized_value is None:
        reasons.append("事实修订无数值")
    if rev.evidence_id is None:
        reasons.append("事实修订没有证据")
    if rev.origin is FactOrigin.MANUAL_OVERRIDE:
        reasons.append("人工覆盖值，不是披露原文值")
    if "raw_mismatch" in rev.ambiguity_flags:
        reasons.append("人工改写与已抽取原文不一致")
    return tuple(reasons)


def publish_reasons(store, claim: Claim) -> tuple[str, ...]:
    """逐项重新检查"这条内容能不能进正式报告"。每一步都给出可读原因。"""
    reasons: list[str] = []

    if claim.superseded_by:
        reasons.append(f"线索已被 {claim.superseded_by} 替代")
    if claim.support_status is not SupportStatus.SUPPORTED:
        reasons.append(f"support_status={claim.support_status.value}")

    # L3：引用必须能解析，且事实引用必须带修订号
    for f in citation_check(claim, store):
        reasons.append(f"{f.code}:{f.detail}")

    # 引用语义：不能只看"ID 存在"
    for ref in claim.refs:
        if ref.kind is RefKind.FACT and ref.revision_no is not None:
            try:
                rev = store.facts.get_revision(claim.task_id, ref.ref_id, ref.revision_no)
            except (KeyError, TaskIsolationViolation):
                continue                      # 已在 L3 报 dangling
            reasons.extend(fact_semantic_reasons(store, rev))
            if rev.status is not FactStatus.ACTIVE:
                reasons.append(f"事实修订 {ref.ref_id}#{ref.revision_no} 状态为 "
                               f"{rev.status.value}")
            if rev.normalized_value is None:
                reasons.append(f"事实修订 {ref.ref_id}#{ref.revision_no} 无数值")
            if rev.origin is FactOrigin.MANUAL_OVERRIDE:
                reasons.append(f"事实修订 {ref.ref_id}#{ref.revision_no} 是人工覆盖值，"
                               "不是披露原文值")
            if "raw_mismatch" in rev.ambiguity_flags:
                reasons.append(f"事实修订 {ref.ref_id}#{ref.revision_no} 与已抽取原文不一致")
            if rev.evidence_id:
                try:
                    store.evidence.get(claim.task_id, rev.evidence_id)
                except (KeyError, TaskIsolationViolation):
                    reasons.append(f"事实修订 {ref.ref_id}#{ref.revision_no} 的证据无法解析")
        elif ref.kind is RefKind.CALC:
            try:
                calc = store.calcs.get(claim.task_id, ref.ref_id)
            except (KeyError, TaskIsolationViolation):
                continue
            reasons.extend(calculation_semantic_reasons(store, calc))
            if calc.status is not CalcStatus.APPLIED:
                reasons.append(f"计算 {ref.ref_id} 状态为 {calc.status.value}")
            if calc.invalidated:
                reasons.append(f"计算 {ref.ref_id} 已失效")
            if calc.historical:
                reasons.append(f"计算 {ref.ref_id} 为历史快照，不能作为当前结论依据")
            if calc.input_snapshot != "complete":
                reasons.append(f"计算 {ref.ref_id} 的输入快照不完整")
            elif calc.status is CalcStatus.APPLIED and result_period(calc) is None:
                reasons.append(f"计算 {ref.ref_id} 的结果所属期间无法核验")

    # 复核：必须是"当前适用的最新决定"，依据仍匹配，且来源足以构成复核资格
    review = latest_decision(store, claim)
    if claim.review_state is ReviewState.STALE:
        # 从未复核过的结论也会被标 stale（依据变了），这时不能说"复核已失效"——
        # 它从来没有过一次复核。措辞要能区分这两种情况。
        reasons.append("复核状态已失效" if review is not None
                       else "依据变化后未再复核")
    if review is None:
        reasons.append("缺少有效复核（未复核或已过期）")
    else:
        if review.decision != "accept":
            reasons.append(f"最新复核决定为 {review.decision}")
        if review.stale:
            reasons.append("最新复核已失效")
        if review.source not in publish_review_sources(getattr(store, "mode", None)):
            reasons.append(f"复核来源为 {review.source}，在当前工作区不构成人工复核"
                           "（规则/测试/系统/来源不明事件不能替代人工决定；"
                           "自动化演练请用演练工作区，产物会标为演练样例）")
        if review.review_basis_hash != claim_basis_hash(store, claim):
            reasons.append("复核依据已变化（引用内容与复核时不一致）")
    return tuple(reasons)


def can_publish(store, claim: Claim) -> bool:
    return not publish_reasons(store, claim)


# --------------------------------------------------------------------------- #
# L5 导出闸门（无 bypass 参数）
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class ExportDecision:
    allowed: bool
    included: tuple[str, ...]
    blocked: tuple[dict, ...]
    gaps: tuple[str, ...]


def export_gate(store, task_id: str) -> ExportDecision:
    """检查**本次报告实际纳入的内容**与任务级阻断项。

    - 未复核 / 已过期 / 无支持的条目被排除，并逐条给出原因；
    - 数据缺口如实列出，**不阻断**其余合格内容；
    - 没有 allow_stale 之类开关。
    """
    included: list[str] = []
    blocked: list[dict] = []
    gaps: list[str] = []

    for doc in store.documents.list(task_id):
        if doc.parse_status != "ok":
            gaps.append(f"文档 {doc.doc_id} 解析状态为 {doc.parse_status}")

    for claim in store.claims.list(task_id):
        if claim.superseded_by:
            continue
        reasons = list(publish_reasons(store, claim))
        if reasons:
            blocked.append({"claim_id": claim.claim_id, "reasons": reasons})
        else:
            included.append(claim.claim_id)

    # 没有任何通过门禁的结论时，不把"空报告"当允许导出
    allowed = bool(included)
    if not included:
        gaps.append("没有任何通过门禁的结论")
    for doc in store.documents.list(task_id):
        if doc.parse_status == "failed":
            allowed = False
            blocked.append({"claim_id": "-", "reasons": [f"文档 {doc.doc_id} 解析失败"]})
            break

    return ExportDecision(allowed=allowed, included=tuple(included),
                          blocked=tuple(blocked), gaps=tuple(gaps))
