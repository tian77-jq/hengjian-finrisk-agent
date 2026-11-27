"""把抽取结果落成「证据 + 事实修订」，并复用服务门面里的既有约束。

重复处理同一份 PDF 的合并规则（Phase 2B）：

| 现状 | 处理 |
|---|---|
| 没有修订 | 新建 r1 |
| 同值 + 同证据（ACTIVE） | 复用，**确认状态原样保留**（人工确认不会被降回规则确认） |
| 上次修订被人工拒绝 | 不新建、不复活；记一条 `fact_candidate` 待处理 |
| 上次修订是人工确认/人工纠正/人工覆盖 | 不静默覆盖；记候选，等明确处理 |
| 其余（规则确认/未确认）且值不同 | 追加新修订（这是真正的"重新抽取产生了新结果"），并触发下游失效 |

确认状态**只用 `confirmed_rule`**：规则判定合格才确认；不合格保持 `unconfirmed`，
绝不冒充人工确认（`confirmed_human` 只能由人给出）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from ..domain import Document, FactCandidate, FactRevision, Task
from ..enums import (Adjustment, Basis, Confirmation, FactOrigin, FactStatus, UnitCode)
from ..ids import candidate_id as make_candidate_id
from ..service import Workspace
from .pipeline import Field, Report

_MANUAL_ORIGINS = (FactOrigin.MANUAL_CORRECTION, FactOrigin.MANUAL_OVERRIDE)


@dataclass
class PersistedFact:
    code: str
    fact_id: str
    revision_no: int
    value: Decimal | None
    unit: UnitCode | None
    confirmation: Confirmation
    reused: bool
    evidence_id: str | None
    revision: FactRevision | None = None
    decision: str = "created"      # created | reused | kept | conflict
    note: str = ""


@dataclass
class PersistResult:
    document: Document
    document_reused: bool
    facts: list[PersistedFact] = field(default_factory=list)
    unconfirmed: list[str] = field(default_factory=list)
    conflicts: list[FactCandidate] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def ref(self, code: str) -> PersistedFact | None:
        for f in self.facts:
            if f.code == code:
                return f
        return None


def _confirmation_for(field: Field, *, rule_confirm: bool) -> Confirmation:
    if not rule_confirm or not field.ok:
        return Confirmation.UNCONFIRMED
    if any(not c.ok for c in field.checks):
        return Confirmation.UNCONFIRMED
    if field.period is None or field.unit is None:
        return Confirmation.UNCONFIRMED
    return Confirmation.CONFIRMED_RULE


def _human_decided(rev: FactRevision) -> bool:
    return (rev.origin in _MANUAL_ORIGINS
            or rev.confirmation is Confirmation.CONFIRMED_HUMAN)


def persist_report(ws: Workspace, task: Task, report: Report, *,
                   rule_confirm: bool = True,
                   report_identity=None) -> PersistResult:
    if report_identity is not None and (report.start, report.end) != (
            report_identity.period_start, report_identity.period_end):
        from ..errors import InvalidInput
        raise InvalidInput("抽取报告期与文档身份不一致，未登记文档或事实")
    imp = ws.import_document(task, file_sha256=report.file_sha256,
                             page_count=report.page_count, byte_size=report.byte_size,
                             parser_name="finrisk-local-pdf", parser_version="2b-1",
                             report_identity=report_identity)
    doc = imp.document
    out = PersistResult(document=doc, document_reused=imp.reused)

    for field in report.fields:
        if field.period is None or field.unit is None:
            out.unconfirmed.append(field.want.code)
            out.skipped.append(f"{field.want.code}：期间或单位未确定")
            continue
        # 期间/单位未确定 → 连语义键都不成立，不能建事实；只留缺口说明

        location = (f"table={field.table_no};row_no={field.row_no};col_no={field.column_no};"
                    if field.table_no else "")
        comparison = str(field.comparison.as_dict()) if field.comparison else ""
        cell_identity = location + comparison
        evidence = ws.add_evidence(
            task, doc, page=field.page or 0, quote=field.quote,
            block_type="table_cell",
            source_identity=cell_identity or None,
            section_title=(field.table_title or field.column_label or None),
            locator_hint=(location + f"row={field.row_label};col={field.column_label}"
                          + (f";current={field.comparison.current_header};base={field.comparison.base_header}"
                             if field.comparison else "")))

        key = ws.fact_key(
            task, field_code=field.want.field_code,
            period_start=field.period.start, period_end=field.period.end,
            period_type=field.period.type, unit_code=field.unit,
            basis=Basis.CONSOLIDATED, adjustment=Adjustment.NOT_APPLICABLE,
            currency="CNY")

        confirmation = _confirmation_for(field, rule_confirm=rule_confirm)
        fid = key.fact_id(task.task_id)
        revisions = ws.store.facts.revisions(task.task_id, fid)
        last = revisions[-1] if revisions else None

        if field.comparison and last is None:
            legacy_ids = [other for other in ws.store.facts.list_facts(task.task_id)
                          if other != fid and ws.store.facts.key_of(task.task_id, other).field_code
                          == field.want.field_code]
            if legacy_ids:
                for other in legacy_ids:
                    out.conflicts.append(_candidate(ws, task, other, doc, field,
                        reason="comparison_identity_change: " + str(field.comparison.as_dict())))
                out.unconfirmed.append(field.want.code)
                out.skipped.append(field.want.code + "：旧比较事实身份待显式迁移，不自动新建")
                continue

        # 1) 没有修订：新建
        if last is None:
            rev = ws.put_fact(
                task, key, value=field.value, doc=doc, evidence=evidence,
                column_label=field.column_label, raw_text=field.quote,
                raw_value_str=field.raw_value_str, confirmation=confirmation,
                origin=FactOrigin.DISCLOSURE, comparison=field.comparison,
                ambiguity_flags=() if field.ok else ("extraction_gap",),
                note=None if field.ok else "；".join(field.gaps or ["抽取未通过校验"]))
            out.facts.append(_persisted(field.want.code, rev, reused=False, decision="created"))
            if confirmation is Confirmation.UNCONFIRMED:
                out.unconfirmed.append(field.want.code)
            continue

        # 2) 同值同证据：复用，确认状态不被降级
        if (last.status is FactStatus.ACTIVE
                and last.normalized_value == field.value
                and last.evidence_id == evidence.evidence_id
                and last.comparison == field.comparison):
            out.facts.append(PersistedFact(
                code=field.want.code, fact_id=fid, revision_no=last.revision_no,
                value=last.normalized_value, unit=last.unit_code,
                confirmation=last.confirmation, reused=True,
                evidence_id=last.evidence_id, revision=last, decision="reused"))
            if last.confirmation is Confirmation.UNCONFIRMED:
                out.unconfirmed.append(field.want.code)
            continue

        # 3) 人工已经作出决定：不覆盖、不复活，留候选
        if last.status is FactStatus.REJECTED:
            out.conflicts.append(_candidate(
                ws, task, fid, doc, field, reason="上次修订已被人工拒绝，重抽不自动恢复"))
            out.facts.append(PersistedFact(
                code=field.want.code, fact_id=fid, revision_no=last.revision_no,
                value=last.normalized_value, unit=last.unit_code,
                confirmation=last.confirmation, reused=True,
                evidence_id=last.evidence_id, revision=last, decision="kept",
                note="已被人工拒绝，保持拒绝"))
            out.unconfirmed.append(field.want.code)
            continue
        if _human_decided(last):
            out.conflicts.append(_candidate(
                ws, task, fid, doc, field,
                reason=(f"人工结果 {last.normalized_value}"
                        f"（{last.origin.value}/{last.confirmation.value}）"
                        f"与本次抽取 {field.value} 不同，等待明确处理")))
            out.facts.append(PersistedFact(
                code=field.want.code, fact_id=fid, revision_no=last.revision_no,
                value=last.normalized_value, unit=last.unit_code,
                confirmation=last.confirmation, reused=True,
                evidence_id=last.evidence_id, revision=last, decision="kept",
                note="保留人工结果，抽取差异进入待处理候选"))
            continue

        # Independent research disclosures are observations, not automatic revisions.
        if task.task_type == "invest_research" and last.doc_id != doc.doc_id:
            agrees = (last.normalized_value == field.value
                      and last.comparison == field.comparison)
            out.conflicts.append(_candidate(
                ws, task, fid, doc, field,
                reason="research_source_agreement" if agrees else "research_source_conflict"))
            out.facts.append(_persisted(
                field.want.code, last, reused=True, decision="kept",
                note="Additional source retained; effective revision unchanged"))
            if not agrees:
                out.unconfirmed.append(field.want.code)
            continue

        # 4) 其余：真正的"重新抽取产生了新结果"，追加修订
        rev = ws.put_fact(
            task, key, value=field.value, doc=doc, evidence=evidence,
            column_label=field.column_label, raw_text=field.quote,
            raw_value_str=field.raw_value_str, confirmation=confirmation,
            origin=FactOrigin.DISCLOSURE, comparison=field.comparison,
            ambiguity_flags=() if field.ok else ("extraction_gap",),
            note=None if field.ok else "；".join(field.gaps or ["抽取未通过校验"]))
        out.facts.append(_persisted(field.want.code, rev, reused=False, decision="created",
                                   note=f"重抽值由 {last.normalized_value} 变为 {rev.normalized_value}"))
        if confirmation is Confirmation.UNCONFIRMED:
            out.unconfirmed.append(field.want.code)

    return out


def _persisted(code: str, rev: FactRevision, *, reused: bool, decision: str,
              note: str = "") -> PersistedFact:
    return PersistedFact(code=code, fact_id=rev.fact_id, revision_no=rev.revision_no,
                         value=rev.normalized_value, unit=rev.unit_code,
                         confirmation=rev.confirmation, reused=reused,
                         evidence_id=rev.evidence_id, revision=rev,
                         decision=decision, note=note)


def _candidate(ws: Workspace, task: Task, fid: str, doc: Document, field: Field,
               *, reason: str) -> FactCandidate:
    cand = FactCandidate(
        candidate_id=make_candidate_id(task.task_id, fid, doc.doc_id,
                                      str(field.value), field.raw_value_str or ""),
        task_id=task.task_id, fact_id=fid, doc_id=doc.doc_id,
        field_code=field.want.field_code, candidate_value=field.value,
        candidate_raw=field.raw_value_str, reason=reason, status="pending")
    ws.store.candidates.add(cand)
    return cand
