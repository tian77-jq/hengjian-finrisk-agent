"""唯一的只读视图层：CLI 与本地工作台都从这里取数据。

为什么要有这一层
----------------
"正文/面板/结构化结果/导出各算一套"是本项目要防的旧错。所有消费者必须：

- 从**同一批仓储与服务**读数，不重新计算任何指标（计算结果只来自 `calculation` 表）；
- 不解析 CLI 的字符串输出当作业务真值；
- 视图只读，不改状态：查看不触发版本变化、不写复核事件。

写操作仍然只经 `Workspace`（`service.py`）与 `report.py`；本模块**不提供**任何写函数。
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Iterable

from .calc.engine import result_period_view
from .domain import Claim, Task
from .modelconfig import PROMPT_VERSION as _PROMPT_VERSION, SCHEMA_VERSION as _SCHEMA_VERSION
from .extract.pipeline import Report
from .extract.persist import PersistResult, persist_report
from .extract.verify import CalcOutcome, DisclosureCheck, build_claims, disclosure_checks
from .extract.verify import derived_is_estimate, run_plan
from .gates import claim_basis_hash, fact_publish_reasons, latest_decision, publish_reasons
from .report import current_status, qualification_of
from .service import Workspace

# --------------------------------------------------------------------------- #
# 能力矩阵：页面必须如实展示"哪些能用、哪些不能"
# --------------------------------------------------------------------------- #
CAPABILITY_MATRIX = {
    # 入口按「客户要办的事」分组，不按功能名分组（学 NVIDIA/腾讯的做法：
    # 客户先认场景，再认产品名）。`name` 必须与 task_profiles 的 display_name
    # 一字不差，否则同一能力在页面上出现两个名字——由用例锁死。
    # `question` 会渲染在 208px 宽的侧栏里，必须 ≤12 字且断行不破词，
    # 否则「说法站 / 不住吗」会被读成反义——由用例锁死长度。
    "task_types": [
        {"code": "risk_review", "name": "财报核验",
         "question": "这份财报的数对不对？",
         "audience": "审计 · 风控 · 投后",
         "entry": "/", "available": True,
         "note": "单公司、单份定期报告；本地导入 PDF"},
        {"code": "invest_research", "name": "投研资料核对",
         "question": "两期数据能对上吗？",
         "audience": "投研 · 研究员",
         "entry": "/research", "available": True,
         "note": "限定两期累计营业收入；真人验收未完成"},
        {"code": "wealth_edu", "name": "产品资料核对与投教",
         "question": "产品材料站得住吗？",
         "audience": "投顾 · 产品经理",
         "entry": "/wealth", "available": True,
         "note": "独立入口：要素自洽 + 适当性匹配"},
    ],
    "pipeline": [
        {"node": "F1/N1 任务单", "state": "partial", "note": "本地建任务，未做自然语言解析"},
        {"node": "F2/N2 取数", "state": "not_implemented",
         "note": "本地导入样例；未接巨潮在线查询与下载"},
        {"node": "F3/N3 字段口径质检", "state": "implemented", "note": "期间/单位/列/行块结构检查"},
        {"node": "F4/N4 确定性计算", "state": "implemented", "note": "6 个 CalcSpec，代码计算"},
        {"node": "F5/N5 模型解释", "state": "partial",
         "note": "适配器与解释草稿入口已实现；真实调用与模型质量以具体请求及验证记录为准；"
                 "确定性结论与模型草稿分开显示"},
        {"node": "F6/N6 三方核验", "state": "partial",
         "note": "结构/算术/引用定位；语义支持未审"},
        {"node": "F7/N7 人工复核与导出", "state": "implemented",
         "note": "本地工作台 + 发布快照；reviewer 仅为审计标签"},
    ],
    "model": {"status_scope": "historical_static_not_runtime", "enabled": False, "mode": "off",
              "prompt_version": _PROMPT_VERSION,
              "schema_version": _SCHEMA_VERSION,
              "real_call_verified": False,
              "note": "此兼容字段是历史静态值，不代表本次请求或当前服务状态；"
                      "模型状态以本次调用结果和对应记录为准；测试替身单独标记"},
    "explanation": {"draft_endpoint": True, "real_call_verified": False,
                    "note": "解释草稿绑定依据版本；生成期间依据变化 / 取消后迟到结果 / "
                            "调用失败各有明确状态；不写正式事实、计算、复核或发布资格"},
    "retrieval": {"enabled": False, "note": "已有公开开发语料和本地候选检索；工作台产品检索接口未接入"},
    "platform": {"enabled": False, "note": "未接极智平台；无公网发布"},
}


# --------------------------------------------------------------------------- #
# 抽取 → 落库 → 计算 → 结论（CLI 与工作台共用一条流程）
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class IngestResult:
    task: Task
    report: Report
    persisted: PersistResult
    outcomes: dict[str, CalcOutcome]
    claims: list[Claim]
    claim_notes: list[str]
    checks: list[DisclosureCheck]
    derived: object


def ingest_report(ws: Workspace, task: Task, report: Report, *,
                  rule_confirm: bool = True, report_identity=None) -> IngestResult:
    """一条流程，两个入口共用；不在这里写任何人工确认或复核。"""
    persisted = persist_report(ws, task, report, rule_confirm=rule_confirm,
                               report_identity=report_identity)
    outcomes = run_plan(ws, task)
    claims, claim_notes = build_claims(ws, task, outcomes)
    checks = disclosure_checks(ws, task, outcomes)
    derived = derived_is_estimate(ws, task, outcomes)
    return IngestResult(task=task, report=report, persisted=persisted, outcomes=outcomes,
                        claims=claims, claim_notes=claim_notes, checks=checks,
                        derived=derived)


# --------------------------------------------------------------------------- #
# 任务
# --------------------------------------------------------------------------- #
def research_view(ws: Workspace, task: Task) -> dict:
    """Read-only research dossier. No implicit calculation or model dispatch."""
    from .errors import InvalidInput
    from .research_service import resolve_pair
    if task.task_type != "invest_research":
        raise InvalidInput("当前任务不是投研任务")
    context = ws.store.research.latest_context(task.task_id)
    comparisons = []
    metrics = context.selected_metric_codes if context else ()
    for metric in metrics:
        pair = resolve_pair(ws, task, metric_code=metric, relation="same_period_last_year")
        def reference(rev):
            if rev is None:
                return None
            key = ws.store.facts.key_of(task.task_id, rev.fact_id)
            return {"fact_id": rev.fact_id, "revision_no": rev.revision_no,
                    "value": str(rev.normalized_value), "unit": rev.unit_code.value,
                    "period_start": key.period_start.isoformat(),
                    "period_end": key.period_end.isoformat(),
                    "evidence_id": rev.evidence_id, "doc_id": rev.doc_id,
                    "confirmation": rev.confirmation.value}
        comparisons.append({"metric": metric, "relation": pair.relation,
                            "comparability": pair.comparability, "reasons": list(pair.reasons),
                            "current": reference(pair.current), "base": reference(pair.base)})
    return {"task_id": task.task_id, "task_version": task.version,
            "context": context.as_dict() if context else None,
            "status": "research_view" if context else "context_missing",
            "comparisons": comparisons,
            "documents": [{"doc_id": d.doc_id, "sha256": d.file_sha256,
                           "period_start": d.period_start.isoformat(),
                           "period_end": d.period_end.isoformat(),
                           "report_type": d.report_type,
                           "identity": ws.store.documents.identity(d.doc_id)}
                          for d in ws.store.documents.list(task.task_id)],
            "model_invoked_by_view": False, "formal_qualification": "not_evaluated"}


def task_rows(ws: Workspace) -> list[str]:
    return [r["task_id"] for r in ws.store.conn.execute(
        "SELECT task_id FROM task ORDER BY created_at, rowid")]


def task_summary(ws: Workspace, task: Task) -> dict:
    claims = ws.store.claims.list(task.task_id)
    docs = ws.store.documents.list(task.task_id)
    reviews = ws.store.reviews.list_for_task(task.task_id)
    accepted = [c for c in claims if not publish_reasons(ws.store, c)]
    return {
        "task_id": task.task_id,
        "task_type": task.task_type,
        "listing": task.listing_id,
        "issuer": task.issuer_id,
        "report_type": task.report_type,
        "period": f"{task.period_start.isoformat()}~{task.period_end.isoformat()}",
        "period_start": task.period_start.isoformat(),
        "period_end": task.period_end.isoformat(),
        "focus": list(task.focus),
        "data_asof": task.data_asof.isoformat(),
        "version": ws.store.tasks.version(task.task_id),
        "workspace_mode": ws.store.mode,
        "workspace_mode_origin": ws.store.mode_origin,
        "workspace_note": ws.store.meta("mode_note"),
        "documents": [{"doc_id": d.doc_id, "sha256": d.file_sha256,
                       "variant": d.variant_no, "parse_status": d.parse_status,
                       "page_count": d.page_count, "source_url": d.source_url,
                       "announcement_id": d.announcement_id,
                       "parser": f"{d.parser_name}/{d.parser_version}"} for d in docs],
        "claims": {"total": len(claims), "publishable": len(accepted),
                   "pending": len([c for c in claims
                                   if c.review_state.value == "pending"]),
                   "stale": len([c for c in claims if c.review_state.value == "stale"]),
                   "rejected": len([c for c in claims
                                    if c.review_state.value == "rejected"])},
        "reviews": {"total": len(reviews),
                    "by_source": {s: len([r for r in reviews if r.source == s])
                                  for s in sorted({r.source for r in reviews})},
                    "last": (None if not reviews else {
                        "review_id": reviews[-1].review_id,
                        "claim_id": reviews[-1].claim_id,
                        "decision": reviews[-1].decision,
                        "source": reviews[-1].source,
                        "reviewer": reviews[-1].reviewer})},
        "recent_decisions": [
            {"claim_id": c.claim_id, "metric": c.metric_code,
             "review_state": c.review_state.value,
             "latest_review": (latest_decision(ws.store, c).review_id
                               if latest_decision(ws.store, c) else None)}
            for c in claims],
        "candidates": [{"candidate_id": c.candidate_id, "fact_id": c.fact_id,
                        "field": c.field_code, "value": str(c.candidate_value),
                        "reason": c.reason}
                       for c in ws.store.candidates.list(task.task_id, "pending")],
        "assumptions": [{"assumption_id": a.assumption_id, "fact_id": a.fact_id,
                         "base_value": str(a.base_value),
                         "assumed_value": str(a.assumed_value), "reason": a.reason}
                        for a in ws.store.assumptions.list(task.task_id)],
    }


# --------------------------------------------------------------------------- #
# 事实
# --------------------------------------------------------------------------- #
def fact_view(ws: Workspace, task: Task, fact_id: str) -> dict:
    key = ws.store.facts.key_of(task.task_id, fact_id)
    revisions = ws.store.facts.revisions(task.task_id, fact_id)
    effective = ws.store.facts.effective(task.task_id, fact_id)
    doc = None
    if effective is not None and effective.doc_id:
        try:
            doc = ws.store.documents.get(task.task_id, effective.doc_id)
        except KeyError:
            doc = None
    evidence = None
    if effective is not None and effective.evidence_id:
        try:
            evidence = ws.store.evidence.get(task.task_id, effective.evidence_id)
        except KeyError:
            evidence = None
    return {
        "fact_id": fact_id,
        "field_code": key.field_code,
        "entity_id": key.entity_id,
        "basis": key.basis.value,
        "adjustment": key.adjustment.value,
        "period": {"start": key.period_start.isoformat(), "end": key.period_end.isoformat(),
                   "type": key.period_type.value},
        "unit": key.unit_code.value,
        "currency": key.currency,
        "current_revision": None if effective is None else effective.revision_no,
        "current_value": (None if effective is None or effective.normalized_value is None
                          else str(effective.normalized_value)),
        "current_confirmation": None if effective is None else effective.confirmation.value,
        "current_status": None if effective is None else effective.status.value,
        "origin": None if effective is None else effective.origin.value,
        "raw_value_str": None if effective is None else effective.raw_value_str,
        "flags": [] if effective is None else list(effective.ambiguity_flags),
        "publish_reasons": [] if effective is None else list(
            fact_publish_reasons(effective, ws.store)),
        "comparison": (effective.comparison.as_dict()
                       if effective is not None and effective.comparison else None),
        "source": None if doc is None else {
            "doc_id": doc.doc_id, "sha256": doc.file_sha256, "variant": doc.variant_no},
        "evidence": None if evidence is None else {
            "evidence_id": evidence.evidence_id, "page": evidence.page, "doc_id": evidence.doc_id,
            "section": evidence.section_title, "locator": evidence.locator_hint,
            "quote": evidence.quote},
        "history": [{"revision_no": r.revision_no, "origin": r.origin.value,
                     "confirmation": r.confirmation.value, "status": r.status.value,
                     "value": None if r.normalized_value is None else str(r.normalized_value),
                     "raw": r.raw_value_str, "note": r.note,
                     "flags": list(r.ambiguity_flags),
                     "created_at": r.created_at.isoformat()} for r in revisions],
        "candidates": [{"candidate_id": c.candidate_id, "value": str(c.candidate_value),
                        "raw": c.candidate_raw, "reason": c.reason}
                       for c in ws.store.candidates.list(task.task_id)
                       if c.fact_id == fact_id],
        "assumptions": [{"assumption_id": a.assumption_id,
                         "base_value": str(a.base_value),
                         "assumed_value": str(a.assumed_value),
                         "reason": a.reason, "author": a.author}
                        for a in ws.store.assumptions.list(task.task_id)
                        if a.fact_id == fact_id],
    }


def fact_rows(ws: Workspace, task: Task,
              fact_ids: Iterable[str] | None = None) -> list[dict]:
    """服务端事实视图。`fact_ids` 由已校验的对象范围给出（Phase 4H T1）。

    默认保持整任务视图；传入时按给定 ID 过滤，并仍只取当前任务的事实，
    不因为前端隐藏了其它行就让范围外事实留在服务端响应里。
    """
    all_ids = list(ws.store.facts.list_facts(task.task_id))
    if fact_ids is None:
        return [fact_view(ws, task, fid) for fid in all_ids]
    wanted = {str(x) for x in fact_ids}
    return [fact_view(ws, task, fid) for fid in all_ids if fid in wanted]


# --------------------------------------------------------------------------- #
# 结论
# --------------------------------------------------------------------------- #

def calculation_view(calc) -> dict:
    """完整计算记录的只读格式；关联视图与全列表共用。"""
    return {"calc_id": calc.calc_id, "spec": calc.spec_code,
                                  "spec_version": calc.spec_version,
                                  "result_period": result_period_view(calc),
                                  "formula": calc.formula,
                                  "status": calc.status.value,
                                  "result": None if calc.result is None else str(calc.result),
                                  "unit": None if calc.unit_code is None
                                  else calc.unit_code.value,
                                  "precision": calc.precision,
                                  "invalidated": calc.invalidated,
                                  "historical": calc.historical,
                                  "tolerance": calc.tolerance,
                                  "inputs": [{"role": i.role, "kind": i.kind.value,
                                              "ref_id": i.ref_id,
                                              "revision_no": i.revision_no,
                                              "value": str(i.value),
                                              "unit": i.unit_code.value,
                                              "period": [i.period_start.isoformat(),
                                                         i.period_end.isoformat(),
                                                         i.period_type.value]}
                                             for i in calc.inputs]}

def claim_view(ws: Workspace, task: Task, claim: Claim) -> dict:
    calc_refs, fact_refs, ev_refs = [], [], []
    for ref in claim.refs:
        if ref.kind.value == "calc":
            try:
                calc = ws.store.calcs.get(task.task_id, ref.ref_id)
                calc_refs.append(calculation_view(calc))
            except KeyError:
                calc_refs.append({"calc_id": ref.ref_id, "missing": True})
        elif ref.kind.value == "fact":
            try:
                rev = ws.store.facts.get_revision(task.task_id, ref.ref_id,
                                                  ref.revision_no)
                ev = None
                if rev.evidence_id:
                    try:
                        ev = ws.store.evidence.get(task.task_id, rev.evidence_id)
                    except KeyError:
                        ev = None
                fact_refs.append({
                    "fact_id": rev.fact_id, "revision_no": rev.revision_no,
                    "field_code": ws.store.facts.key_of(task.task_id, rev.fact_id).field_code,
                    "value": None if rev.normalized_value is None
                    else str(rev.normalized_value),
                    "unit": rev.unit_code.value, "confirmation": rev.confirmation.value,
                    "status": rev.status.value, "origin": rev.origin.value,
                    "raw_value_str": rev.raw_value_str,
                    "evidence": None if ev is None else {
                        "page": ev.page, "quote": ev.quote,
                        "section": ev.section_title, "locator": ev.locator_hint}})
            except KeyError:
                fact_refs.append({"fact_id": ref.ref_id, "missing": True})
        elif ref.kind.value == "evidence":
            try:
                ev = ws.store.evidence.get(task.task_id, ref.ref_id)
                ev_refs.append({"evidence_id": ev.evidence_id, "page": ev.page,
                                "quote": ev.quote})
            except KeyError:
                ev_refs.append({"evidence_id": ref.ref_id, "missing": True})
    review = latest_decision(ws.store, claim)
    return {
        "claim_id": claim.claim_id,
        "metric_code": claim.metric_code,
        "text": claim.text,
        "support_status": claim.support_status.value,
        "review_state": claim.review_state.value,
        "basis": claim_basis_hash(ws.store, claim),
        "publish_reasons": list(publish_reasons(ws.store, claim)),
        "calculations": calc_refs,
        "facts": fact_refs,
        "evidence": ev_refs,
        "reviews": [{"review_id": r.review_id, "seq": r.seq, "decision": r.decision,
                     "source": r.source, "reviewer": r.reviewer, "note": r.note,
                     "stale": r.stale, "basis": r.review_basis_hash,
                     "created_at": r.created_at.isoformat()}
                    for r in ws.store.reviews.list_for_claim(task.task_id, claim.claim_id)],
        "latest_review": None if review is None else review.review_id,
    }


def claim_rows(ws: Workspace, task: Task) -> list[dict]:
    return [claim_view(ws, task, c) for c in ws.store.claims.list(task.task_id)]


# --------------------------------------------------------------------------- #
# 产物
# --------------------------------------------------------------------------- #
def report_rows(ws: Workspace, task: Task) -> list[dict]:
    out = []
    for snap in ws.store.snapshots.list(task.task_id):
        state, why = current_status(ws, snap)
        out.append({"snapshot_id": snap.snapshot_id, "kind": snap.kind,
                    "task_version": snap.task_version, "digest": snap.digest,
                    "status": snap.status, "current": state, "why": why,
                    "file": snap.file_path,
                    "workspace_mode": snap.workspace_mode,
                    "qualification": qualification_of(snap.kind, snap.workspace_mode),
                    "included": len(snap.included), "excluded": len(snap.excluded),
                    "review_sources": list(snap.review_sources),
                    "created_at": snap.created_at.isoformat()})
    return out


def export_preview(ws: Workspace, task: Task, kind: str) -> dict:
    """只算"这次会纳入什么"，不落文件、不写快照。读取入口也可用。"""
    from .report import plan

    p = plan(ws, task, kind)
    return {"kind": kind, "task_version": p.task_version, "digest": p.digest,
            "included": [{"claim_id": e["claim_id"], "metric_code": e["metric_code"],
                          "text": e["text"]} for e in p.included],
            "excluded": [{"claim_id": e["claim_id"], "metric_code": e["metric_code"],
                          "reasons": e["reasons"]} for e in p.excluded],
            "review_sources": list(p.review_sources),
            "workspace_mode": p.workspace_mode,
            "qualification": p.qualification}


# --------------------------------------------------------------------------- #
# 受控文件引用（只读）
# --------------------------------------------------------------------------- #
def resolve_document_file(ws: Workspace, task: Task, doc_id: str,
                          allowed: Iterable[Path] = ()) -> Path | None:
    """只允许打开**启动时登记过**的本地文件，并且哈希要与文档登记一致。

    前端不能提交任意路径：`allowed` 来自服务启动参数，不来自请求。
    """
    try:
        doc = ws.store.documents.get(task.task_id, doc_id)
    except KeyError:
        return None
    import hashlib

    for path in allowed:
        p = Path(path)
        if not p.is_file():
            continue
        digest = hashlib.sha256(p.read_bytes()).hexdigest()
        if doc.file_sha256 and digest == doc.file_sha256:
            return p
    return None


def dec(value) -> str | None:
    """统一把 Decimal 变成字符串，避免前端拿到浮点。"""
    if value is None:
        return None
    return str(value) if isinstance(value, Decimal) else str(value)


def task_view(ws: Workspace, task: Task) -> dict:
    """调用方在同一 SQL 读取事务内构造；不含文件草稿的原子性承诺。"""
    import hashlib
    import json
    from datetime import datetime, timezone
    from . import actions, explain, scope

    refs = actions.referable_registry(ws, task.task_id)
    version = ws.store.tasks.version(task.task_id)
    result = {"task": task_summary(ws, task), "facts": fact_rows(ws, task),
              "claims": claim_rows(ws, task), "reports": report_rows(ws, task),
              "calculations": [calculation_view(c) for c in ws.store.calcs.list(task.task_id)],
              "referables": [r.as_dict() for r in refs],
              "registry_hash": scope.registry_fingerprint(task.task_id, version, refs),
              "basis_hash": explain.compute_basis_hash(ws, task.task_id)}
    result["gate_records"] = [
        {"id": key, "status": "not_recorded", "note": note}
        for key, note in [
            ("G1", "任务已登记；未提供独立的输入门禁执行记录"),
            ("G2", "文档解析状态见来源；解析成功不代表财务内容正确"),
            ("G3", "逐项查看事实标记和计算状态；未记录全局口径结论"),
            ("G4", "结构、引用与语义支持须分项查看解释草稿检查记录"),
            ("G5", "正式资格逐条取自结论发布门禁与导出预览；无全局通过结论")]]
    encoded = json.dumps(result, sort_keys=True, ensure_ascii=False, default=str)
    result["view_digest"] = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    result["loaded_at"] = datetime.now(timezone.utc).isoformat()
    return result
