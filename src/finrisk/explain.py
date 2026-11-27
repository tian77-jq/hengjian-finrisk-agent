"""Phase 4A / 4B：解释草稿业务（CLI 与页面共用的唯一实现）。

用户任务书 §三/§五 的落地：
- 输入由**服务端**从当前任务构造，只发完成本任务需要的信息；公开财报数字是
  必要模型输入，不机械沿用意图层的数字脱敏；测试答案/评分规则/无关历史不进入上下文。
- **Phase 4B 修复①**：输入构造先按代码侧资格筛选——未确认/被否定/有歧义/
  缺证据/推导值的事实，以及 blocked / invalidated / historical / 非 applied 的计算，
  一律不进入 facts / calculations / 引用集合 / 允许数值集合；被排除项与原因单列
  `excluded_materials`，只作为「证据缺口」可说明，不可当依据。候选值也不再进入允许数值集合。
- 候选检索命中只是待判断资料（support_status=candidate），不是已采信事实。
- 模型返回先形成**解释草稿**，不直接成为已发布结论：不写 claim、不改 calc、
  不改 fact、不写 review 表、不产生发布资格。
- 返回时重核依据版本；依据变化、取消后迟到结果、同一逻辑请求重试、失败/超时/
  格式错误都各有明确语义。
- **Phase 4B 修复②**：草稿按**数据库文件**隔离目录；复用必须同时匹配
  workspace + 调用身份（模式/provider/model/提示词/schema/映射/适配器/test_double），
  且发生在适配器就绪检查之后；历史无身份的草稿永不复用。
- **Phase 4B 修复⑤**：人工复核提交时重算任务当前依据，不一致即标失效并拒绝。
- 结构检查、数值核对、语义支持审阅、人工决定**分别记录**；语义支持不由代码断言。
- 事实/计算/复核自身的失效仍走既有 `deps.invalidate`（本模块不重写内核）；
  解释草稿通过 `basis_hash` 与同一批依据绑定，按相同闭包判定失效，无关草稿保持。

持久化：`<db 文件名>.explanations/` 下的原子写 JSON + 调用预算账本，不新增数据库 schema。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import uuid
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Iterable

from . import gates, answer_artifact
from .atomicfiles import replace_with_retry
from .calc.engine import result_period_view
from .enums import CalcStatus, Confirmation, FactStatus
from .errors import AssertionReviewUnavailable
from .explainprompt import (OUTPUT_SCHEMA, PROMPT_ID, PROMPT_VERSION as PROMPT_VER,
                            SCHEMA_VERSION as SCHEMA_VER, ValidationContext,
                            build_messages, correction_policy_version,
                            prompt_contract_hash, unbound_gap, validate_output,
                            validation_policy_version)
from .modeladapter import (BudgetLedger, DisabledProvider, ModelCallRecord,
                           ModelRequest, ModelResult, ModelRuntime,
                           STATUS_CANCELLED, STATUS_DISABLED, STATUS_OK,
                           STATUS_UNAVAILABLE, UnconfiguredProvider, build_adapter)
from .modelconfig import ModelConfig, load_config
from .numrefs import number_tokens
from .routing import (ModelRole, Purpose, RouteContext, decide_route,
                      identity_conflict, load_policy, resolve_dispatch_config)
from .scope import ResolvedScope
from .service import Workspace

DRAFT_PENDING = "pending"
DRAFT_GENERATED = "generated"
DRAFT_FAILED = "failed"
DRAFT_STALE = "stale"
DRAFT_CANCELLED = "cancelled"
REFERENCE_MEASURES_CONTRACT = "reference-measures-v1"

# 人工复核决定枚举：服务端必须自己校验，不能只靠 CLI 的 argparse choices。
REVIEW_DECISIONS = frozenset({"accept", "question", "reject"})

_CODE6_TOKEN = re.compile(r"(?<!\d)\d{6}(?!\d)")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _j(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)


def workspace_id(ws: Workspace) -> str:
    """工作区身份 = 解析后的数据库绝对路径哈希；同目录不同库必然不同。"""
    return "WS-" + _sha(str(Path(ws.db_path).resolve()).replace("\\", "/"))[:16]


def _root(ws: Workspace) -> Path:
    """Phase 4B：草稿目录绑定**具体数据库文件**，同目录两个库不再共用。"""
    db = Path(ws.db_path).resolve()
    return db.parent / (db.name + ".explanations")


def _atomic_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(obj, handle, ensure_ascii=False, indent=2)
        replace_with_retry(tmp, path)
    finally:
        try:
            Path(tmp).unlink(missing_ok=True)
        except OSError:
            pass


def _record_path(ws: Workspace, directory: str, record_id: str) -> Path:
    if not record_id or len(record_id) > 128 or (
        os.name == "nt" and os.path.isreserved(record_id)
    ) or not all(
        ch.isascii() and (ch.isalnum() or ch in "-_") for ch in record_id
    ):
        raise ValueError("草稿或请求 ID 格式不合法")
    return _root(ws) / directory / f"{record_id}.json"


def _draft_path(ws: Workspace, draft_id: str) -> Path:
    return _record_path(ws, "drafts", draft_id)


def _cancel_path(ws: Workspace, request_id: str) -> Path:
    return _record_path(ws, "cancelled", request_id)


# --------------------------------------------------------------------------- #
# 输入构造
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class ExplanationInput:
    task_id: str
    task_version: int
    basis_hash: str
    input_hash: str
    payload: dict
    ctx: ValidationContext

    @property
    def allowed_capabilities(self) -> tuple[str, ...]:
        return tuple(self.payload.get("allowed_capabilities", ()))


def _s(value) -> str:
    """Decimal / Enum / date 统一转字符串，避免 JSON 序列化差异。"""
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(getattr(value, "value", value))


def basis_material(ws: Workspace, task_id: str) -> list:
    """依据摘要：事实修订哈希 + 计算结果 + 证据 ID + 候选 ID + 任务版本。

    这里刻意覆盖任务的**全部**底层材料状态（含被排除项），是所用依据的保守超集：
    任一底层记录变化都会让既有草稿失效，不会把旧解释挂到新状态上。
    """
    task = ws.store.tasks.get(task_id)
    facts = []
    for fid in sorted(ws.store.facts.list_facts(task_id)):
        rev = ws.store.facts.effective(task_id, fid)
        if rev is None:
            continue
        facts.append({"fact_id": fid, "revision_id": rev.revision_id,
                      "revision_no": rev.revision_no,
                      "revision_hash": getattr(rev, "revision_hash", None),
                      "status": _s(rev.status),
                      "confirmation": _s(rev.confirmation),
                      "normalized_value": _s(rev.normalized_value)})
    calcs = []
    for c in ws.store.calcs.list(task_id):
        calcs.append({"calc_id": c.calc_id, "result": _s(c.result),
                      "spec": f"{c.spec_code}/{c.spec_version}",
                      "result_period": result_period_view(c),
                      "invalidated": bool(c.invalidated),
                      "historical": bool(c.historical),
                      "status": _s(c.status)})
    evidence = [{"evidence_id": e.evidence_id,
                 "quote_sha256": e.quote_sha256}
                for e in ws.store.evidence.list(task_id)]
    candidates = [{"candidate_id": x.candidate_id, "status": x.status,
                   "value": _s(x.candidate_value)}
                  for x in ws.store.candidates.list(task_id)]
    context = ws.store.research.latest_context(task_id) if task.task_type == "invest_research" else None
    return [{"task_version": task.version, "fact_semantics_policy": "comparison-v1", "material_policy": "material-closure-v2",
             **({"research_context": context.as_dict()} if context else {})}, sorted(facts, key=_j),
            sorted(calcs, key=_j), sorted(evidence, key=_j),
            sorted(candidates, key=_j)]


def compute_basis_hash(ws: Workspace, task_id: str) -> str:
    return _sha(_j(basis_material(ws, task_id)))


def _fact_eligible(rev, known_evidence_ids: set[str]) -> tuple[bool, list[str]]:
    """代码侧资格：状态/确认/证据/歧义/推导值 + 复用既有门禁判定。"""
    reasons: list[str] = []
    if rev.status is not FactStatus.ACTIVE:
        reasons.append(f"status={_s(rev.status)}")
    if rev.normalized_value is None:
        reasons.append("value_missing")
    if rev.derived_from_calc is not None:
        reasons.append("derived_value_not_disclosure")
    if rev.confirmation not in (Confirmation.CONFIRMED_RULE,
                                Confirmation.CONFIRMED_HUMAN):
        reasons.append(f"confirmation={_s(rev.confirmation)}")
    if rev.evidence_id is None:
        reasons.append("evidence_missing")
    elif rev.evidence_id not in known_evidence_ids:
        reasons.append("evidence_not_in_task")
    for flag in rev.ambiguity_flags:
        reasons.append(f"ambiguity:{flag}")
    if not reasons and not gates.can_use_in_calc(rev):
        reasons.append("gate_can_use_in_calc=false")
    return (not reasons), list(dict.fromkeys(reasons))


def _calc_eligible(calc) -> tuple[bool, list[str]]:
    """代码侧资格：当前有效、applied、有结果、非历史复算、算术门禁无发现。"""
    reasons: list[str] = []
    if calc.status is not CalcStatus.APPLIED:
        reasons.append(f"status={_s(calc.status)}")
    if calc.invalidated:
        reasons.append("invalidated")
    if calc.historical:
        reasons.append("historical_recalculation")
    if calc.result is None:
        reasons.append("result_missing")
    for finding in gates.arithmetic_check(calc):
        reasons.append(finding.code)
    return (not reasons), list(dict.fromkeys(reasons))


def _scoped_evidence(evidence: list[dict], facts: list[dict]) -> list[dict]:
    """Project selected cells without forwarding sibling columns or rehashing the source."""
    by_evidence: dict[str, list[dict]] = {}
    for fact in facts:
        if fact["evidence_id"]:
            by_evidence.setdefault(fact["evidence_id"], []).append({
                key: fact[key] for key in ("fact_id", "revision_id", "field_code",
                    "period_start", "period_end", "period_type", "comparison",
                    "unit_code", "raw_value_str")})
    return [{**{k: v for k, v in item.items() if k not in {"quote", "quote_sha256"}},
             "source_quote_sha256": item["quote_sha256"],
             "selected_cells": by_evidence[item["evidence_id"]]}
            for item in evidence if item["evidence_id"] in by_evidence]


def build_explanation_input(ws: Workspace, task_id: str,
                            focus: Iterable[str] = (),
                            retrieval_candidates: Iterable[dict] = (),
                            scope: ResolvedScope | None = None,
                            *, expand_related: bool = True,
                            ) -> ExplanationInput:
    """只从当前任务构造必要输入；**先筛选资格，再放进可信材料**。

    Phase 4H T1：传入已裁定的局部范围时，服务端同步收窄 facts / evidence /
    calculations **以及校验上下文**，让生成模型与校验器都看不到范围外指标；
    `requested_refs` 与按明确计算依赖补入的 `dependency_refs` 分开登记。
    """
    task = ws.store.tasks.get(task_id)
    given = tuple(str(f) for f in (focus or ()))
    research = ws.store.research.latest_context(task_id) if task.task_type == "invest_research" else None
    if task.task_type == "invest_research" and research is None:
        raise ValueError("研究任务缺少上下文，未生成解释")
    focus_t = given or tuple(str(f) for f in task.focus)

    all_evidence = list(ws.store.evidence.list(task_id))
    known_evidence_ids = {e.evidence_id for e in all_evidence}

    facts, fact_ids, allowed_values, allowed_tokens = [], set(), set(), set()
    fact_scopes: dict[str, dict[str, str]] = {}
    excluded: list[dict] = []
    entity_ids = {str(task.issuer_id), str(task.listing_id)}
    periods, unit_codes = set(), set()
    for fid in sorted(ws.store.facts.list_facts(task_id)):
        rev = ws.store.facts.effective(task_id, fid)
        if rev is None:
            continue
        ok, why = _fact_eligible(rev, known_evidence_ids)
        semantic = gates.fact_semantic_reasons(ws.store, rev)
        if semantic:
            ok, why = False, why + list(semantic)
        if not ok:
            excluded.append({"kind": "fact", "id": fid, "reasons": why})
            continue
        key = ws.store.facts.key_of(task_id, fid)
        if research is not None and (key.field_code != "revenue" or not any(
                (key.period_start, key.period_end) == (i.period_start, i.period_end)
                for i in research.report_identities)):
            excluded.append({"kind": "fact", "id": fid, "reasons": ["outside_research_scope"]})
            continue
        fact_ids.add(fid)
        entity_ids.add(str(key.entity_id))
        period = f"{key.period_start.isoformat()}~{key.period_end.isoformat()}"
        unit = _s(key.unit_code)
        periods.add(period)
        unit_codes.add(unit)
        fact_scopes[fid] = {"entity_id": str(key.entity_id),
                            "period": period, "unit_code": unit}
        val = _s(rev.normalized_value)
        if val:
            allowed_values.add(val)
            allowed_tokens.add(val)
        if rev.raw_value_str:
            allowed_tokens.update(number_tokens(rev.raw_value_str))
        if val:
            allowed_tokens.update(number_tokens(val))
        facts.append({
            "fact_id": fid, "revision_id": rev.revision_id,
            "revision_no": rev.revision_no,
            "field_code": key.field_code, "entity_id": str(key.entity_id),
            "comparison": rev.comparison.as_dict() if rev.comparison else None,
            "basis": _s(key.basis), "adjustment": _s(key.adjustment),
            "period_start": key.period_start.isoformat(),
            "period_end": key.period_end.isoformat(),
            "period_type": _s(key.period_type),
            "unit_code": unit, "currency": key.currency,
            "raw_value_str": rev.raw_value_str, "normalized_value": val,
            "status": _s(rev.status), "confirmation": _s(rev.confirmation),
            "evidence_id": rev.evidence_id, "doc_id": rev.doc_id,
            "ambiguity_flags": list(rev.ambiguity_flags),
            "eligibility": "code_verified",
        })

    doc_versions = {}
    for d in ws.store.documents.list(task_id):
        doc_versions[d.doc_id] = {
            "doc_id": d.doc_id, "variant_no": d.variant_no,
            "file_sha256": d.file_sha256, "page_count": d.page_count,
            "announcement_id": d.announcement_id,
            "disclosure_ts": _s(d.disclosure_ts),
            "audit_status": _s(d.audit_status),
        }

    evidence, evidence_ids = [], set()
    for e in all_evidence:
        evidence_ids.add(e.evidence_id)
        allowed_tokens.update(number_tokens(e.quote or ""))
        evidence.append({
            "evidence_id": e.evidence_id, "doc_id": e.doc_id,
            "page": e.page, "section_title": e.section_title,
            "locator_hint": e.locator_hint,
            "quote": e.quote, "quote_sha256": e.quote_sha256,
            "document_version": doc_versions.get(e.doc_id, {}),
        })

    calculations, calc_ids, calc_values = [], set(), {}
    calc_scopes: dict[str, dict[str, str]] = {}
    for c in ws.store.calcs.list(task_id):
        if research is not None and (c.spec_code != "SPEC-R01" or any(
                i.ref_id not in fact_ids for i in c.inputs)):
            excluded.append({"kind": "calculation", "id": c.calc_id,
                             "reasons": ["outside_research_scope"]})
            continue
        ok, why = _calc_eligible(c)
        semantic = gates.calculation_semantic_reasons(ws.store, c)
        if semantic:
            ok, why = False, why + list(semantic)
        if not ok:
            excluded.append({"kind": "calculation", "id": c.calc_id,
                             "reasons": why})
            continue
        calc_ids.add(c.calc_id)
        result = _s(c.result)
        if result:
            calc_values[c.calc_id] = result
            allowed_values.add(result)
            allowed_tokens.add(result)
        unit = _s(c.unit_code)
        if unit:
            unit_codes.add(unit)
        period = result_period_view(c)
        calc_scopes[c.calc_id] = {
            "entity_id": str(c.inputs[0].entity_id),
            "period": f"{period['start']}~{period['end']}",
            "unit_code": unit,
        }
        periods.add(calc_scopes[c.calc_id]["period"])
        calculations.append({
            "calc_id": c.calc_id, "spec_code": c.spec_code,
            "spec_version": c.spec_version, "formula": c.formula,
            "result": result, "unit_code": unit, "result_period": period,
            "precision": c.precision, "rounding": c.rounding,
            "status": _s(c.status), "reason": _s(c.reason),
            "invalidated": bool(c.invalidated), "historical": bool(c.historical),
            "code_version": c.code_version,
            "inputs": [{"role": i.role, "ref_id": i.ref_id,
                        "revision_no": i.revision_no, "value": _s(i.value),
                        "unit_code": _s(i.unit_code), "source_value": _s(i.source_value)}
                       for i in c.inputs],
            "eligibility": "code_verified",
        })

    # 候选值**不是**已采信业务数值：不进 allowed_values / allowed_tokens。
    candidates, candidate_ids = [], set()
    for x in ws.store.candidates.list(task_id):
        candidate_ids.add(x.candidate_id)
        candidates.append({"candidate_id": x.candidate_id,
                           "field_code": x.field_code, "fact_id": x.fact_id, "value": _s(x.candidate_value),
                           "raw": x.candidate_raw, "reason": x.reason,
                           "status": x.status, "doc_id": x.doc_id,
                           "support_status": "candidate",
                           "usage": "冲突候选项，尚未采信；不得当作披露事实或有来源数值"})
    for rc in retrieval_candidates:
        rc = dict(rc)
        cid = str(rc.get("candidate_id") or "")
        if not cid or cid in candidate_ids:
            continue
        candidate_ids.add(cid)
        rc["support_status"] = "candidate"
        rc.setdefault("usage", "检索召回，仅待判断资料；相关性与支持性尚未判定")
        candidates.append(rc)

    # 确定性模板结论只作为「待解释的现象」参考，不被当作模型生成内容。
    all_claims = list(ws.store.claims.list(task_id))
    deterministic_claims = [
        {"claim_id": cl.claim_id, "metric_code": cl.metric_code,
         "text": cl.text, "kind": "deterministic_template",
         "support_status": _s(cl.support_status),
         "review_state": _s(cl.review_state)}
        for cl in all_claims
        if not gates.claim_semantic_reasons(ws.store, cl)]

    scope_view = None
    if scope is not None and scope.usable and scope.kind == "refs":
        requested = set(scope.requested_refs)
        from .scope import material_closure
        keep_facts, keep_calcs = material_closure(requested, fact_ids, calculations, expand_related=expand_related)
        dep_fact_ids = set(keep_facts) - requested
        dep_calc_ids = set(keep_calcs)
        for f in facts:
            if f["fact_id"] not in keep_facts:
                excluded.append({"kind": "fact", "id": f["fact_id"],
                                 "reasons": ["not_in_requested_scope"]})
        facts = [f for f in facts if f["fact_id"] in keep_facts]
        for c in calculations:
            if c["calc_id"] not in dep_calc_ids:
                excluded.append({"kind": "calculation", "id": c["calc_id"],
                                 "reasons": ["not_in_requested_scope"]})
        calculations = [c for c in calculations if c["calc_id"] in dep_calc_ids]
        keep_evidence = {f["evidence_id"] for f in facts if f["evidence_id"]}
        evidence = _scoped_evidence(evidence, facts)
        # Templates and candidates must use the same final closure as values.
        from .enums import RefKind
        allowed = {RefKind.FACT: set(keep_facts), RefKind.CALC: set(keep_calcs),
                   RefKind.EVIDENCE: set(keep_evidence),
                   RefKind.DOCUMENT: {e["doc_id"] for e in evidence}}
        revisions = {f["fact_id"]: f["revision_no"] for f in facts}
        allowed_claims = {cl.claim_id for cl in all_claims
            if any(ref.kind in (RefKind.FACT, RefKind.CALC) for ref in cl.refs)
            and all(ref.ref_id in allowed.get(ref.kind, set())
                    and (ref.kind is not RefKind.FACT
                         or ref.revision_no == revisions.get(ref.ref_id))
                    for ref in cl.refs)}
        deterministic_claims = [cl for cl in deterministic_claims
                                if cl["claim_id"] in allowed_claims]

        def bound_candidate(candidate):
            bindings = set()
            if candidate.get("fact_id"):
                if not isinstance(candidate["fact_id"], str):
                    return False
                bindings.add(candidate["fact_id"])
            for name in ("fact_refs", "calc_refs", "evidence_refs"):
                refs = candidate.get(name) or ()
                if not isinstance(refs, (list, tuple)) or not all(isinstance(x,str) for x in refs):
                    return False
                bindings.update(refs)
            return bool(bindings) and bindings <= (set(keep_facts) | set(keep_calcs) | keep_evidence)

        for candidate in candidates:
            if not bound_candidate(candidate):
                excluded.append({"kind":"candidate", "id":candidate["candidate_id"],
                                 "reasons":["not_bound_to_requested_scope"]})
        candidates = [c for c in candidates if bound_candidate(c)]
        candidate_ids = {c["candidate_id"] for c in candidates}
        doc_versions = {k:v for k,v in doc_versions.items()
                        if k in allowed[RefKind.DOCUMENT]}
        # 校验上下文与可见材料同源：范围外数值/口径不得出现在允许集合里。
        fact_ids = {f["fact_id"] for f in facts}
        calc_ids = {c["calc_id"] for c in calculations}
        evidence_ids = {e["evidence_id"] for e in evidence}
        entity_ids = {str(task.issuer_id), str(task.listing_id)} | {
            f["entity_id"] for f in facts}
        periods = ({f"{f['period_start']}~{f['period_end']}" for f in facts}
                   | {calc_scopes[cid]["period"] for cid in calc_ids})
        unit_codes = {f["unit_code"] for f in facts} | {
            c["unit_code"] for c in calculations if c["unit_code"]}
        calc_values = {c["calc_id"]: c["result"] for c in calculations if c["result"]}
        allowed_values, allowed_tokens = set(), set()
        for f in facts:
            val = f["normalized_value"]
            if val:
                allowed_values.add(val)
                allowed_tokens.add(val)
                allowed_tokens.update(number_tokens(val))
            allowed_tokens.update(number_tokens(f["raw_value_str"] or ""))
        for c in calculations:
            if c["result"]:
                allowed_values.add(c["result"])
                allowed_tokens.add(c["result"])
        fact_scopes = {k: v for k, v in fact_scopes.items() if k in fact_ids}
        calc_scopes = {k: v for k, v in calc_scopes.items() if k in calc_ids}
        # 被明确计算依赖补入的对象不再是「排除项」；请求/依赖/排除三者
        # 必须与实际可见材料一致，否则审计视图会自相矛盾。
        scope = replace(scope,
            dependency_refs=tuple(sorted(dep_fact_ids | dep_calc_ids)),
            excluded_refs=tuple(
                r for r in scope.excluded_refs if r not in keep_facts))
        # 局部范围且调用方未显式指定焦点时，不沿用整任务 focus。真实联调中
        # CLI 未填 utterance 会把 task.focus=['revenue'] 带进输入，让模型去
        # 解释一个不在本次范围内的指标（任务书 C.4）。
        focus_t = tuple(sorted({str(f["field_code"]) for f in facts}))
        scope_view = scope.as_dict()

    if not periods:
        periods.add(f"{task.period_start.isoformat()}~{task.period_end.isoformat()}")
    if not unit_codes:
        unit_codes.add("none")

    code_text = " ".join(
        [str(task.listing_id), str(task.issuer_id)]
        + [str(v.get("announcement_id") or "") for v in doc_versions.values()])
    allowed_codes = frozenset(_CODE6_TOKEN.findall(code_text))

    payload = {
        **({"research_brief": research.as_dict()} if research is not None else {}),
        "task": {
            "task_id": task.task_id, "task_type": _s(task.task_type),
            "task_version": task.version,
            "issuer_id": str(task.issuer_id), "listing_id": str(task.listing_id),
            "period_start": task.period_start.isoformat(),
            "period_end": task.period_end.isoformat(),
            "period_type": _s(task.period_type), "report_type": task.report_type,
            "data_asof": task.data_asof.isoformat(),
            "focus": list(focus_t) if scope_view is not None else [str(f) for f in task.focus],
        },
        # 本次请求焦点；局部范围下由代码收窄到范围内对象，不等同于任务原始 focus。
        "focus": list(focus_t),
        "user_request": list(given),
        "scope": scope_view,
        "allowed_capabilities": ["explain_verified_metric", "identify_evidence_gap",
                                 "state_possible_cause", "state_hypothesis"],
        "allow_decisions": False,
        "allow_publish_eligibility": False,
        "allowed_entity_ids": sorted(entity_ids),
        "allowed_periods": sorted(periods),
        "allowed_unit_codes": sorted(unit_codes),
        "facts": facts,
        "calculations": calculations,
        "evidence": evidence,
        "candidates": candidates,
        "excluded_materials": excluded,
        "input_material_policy":
            "facts/calculations 已由服务端按代码侧资格筛选；excluded_materials 中的记录"
            "及 candidates 中的数值均不是已采信依据或允许的正文数值来源。",
        "retrieval_candidate_note":
            "candidates 均为 candidate 状态；召回不等于相关，更不等于支持断言。",
        "deterministic_template_conclusions": deterministic_claims,
        "response_contract": {
            "schema_version": SCHEMA_VER,
            "value_ref_rule": "披露事实通过fact_refs连接，未引用计算时value_ref=null；计算结果使用本条calc_refs中的真实计算ID与原值，禁止用FCT冒充CAL",
            "no_new_ids": True, "no_decisions": True,
            "no_publish_eligibility": True,
        },
    }
    # Phase 4J J2：受信期间记录**只从代码侧输入**构造（事实 / 计算 / 任务），
    # 不从模型输出反推。同一期间的多条对象合并成一条，避免同一期间被误判成
    # 「多个候选」；条目的 ref_ids 用于限定该条叙述可引用的期间。
    from .periods import TrustedPeriod

    bucket: dict[tuple, tuple[set, set]] = {}

    def _remember(start: str, end: str, ptype: str, ref: str = "",
                  evidence: str = "") -> None:
        key = (start, end, ptype)
        refs, evs = bucket.setdefault(key, (set(), set()))
        if ref:
            refs.add(ref)
        if evidence:
            evs.add(evidence)

    for f in facts:
        _remember(f["period_start"], f["period_end"], _s(f["period_type"]),
                  f["fact_id"], f.get("evidence_id") or "")
        if f.get("comparison"):
            base = f["comparison"]["comparison_base"]
            _remember(base, base, "instant", f["fact_id"], f.get("evidence_id") or "")
    facts_by_id = {f["fact_id"]: f for f in facts}
    for c in calculations:
        period = c["result_period"]
        _remember(period["start"], period["end"], period["type"], c["calc_id"])
        if c["spec_code"] == "SPEC-004":
            inputs = {item["role"]: item["ref_id"] for item in c["inputs"]}
            prior = facts_by_id.get(inputs["prior_direct"])
            if prior is not None:
                for ref in (c["calc_id"], inputs["disclosed_yoy"]):
                    _remember(prior["period_start"], prior["period_end"], prior["period_type"], ref)
    trusted_periods = tuple(
        TrustedPeriod(start=date.fromisoformat(a), end=date.fromisoformat(b),
                      period_type=t, ref_ids=frozenset(refs),
                      evidence_ids=frozenset(evs), label=t)
        for (a, b, t), (refs, evs) in bucket.items())
    task_period = f"{task.period_start.isoformat()}~{task.period_end.isoformat()}"

    # 非断言元数据字段（证据缺口说明）里的「N条事实 / M条计算」由代码
    # 从 excluded_materials 直接计数生成；不从模型文本反推，也不把计数
    # 并入全局业务数值白名单。借鉴 DocMath-Eval 的 python_solution →
    # ground_truth：可计数的量由代码执行得到，模型只能逐字复述。
    n_excluded_facts = sum(1 for e in excluded if e.get("kind") == "fact")
    n_excluded_calcs = sum(1 for e in excluded if e.get("kind") == "calculation")
    bound_count_phrases = frozenset(
        p for p in (f"{n_excluded_facts}条事实", f"{n_excluded_calcs}条计算") if p)

    ctx = ValidationContext(
        task_id=task.task_id,
        fact_ids=frozenset(fact_ids), calc_ids=frozenset(calc_ids),
        evidence_ids=frozenset(evidence_ids), candidate_ids=frozenset(candidate_ids),
        entity_ids=frozenset(entity_ids), periods=frozenset(periods),
        unit_codes=frozenset(unit_codes), calc_values=calc_values,
        allowed_values=frozenset(allowed_values),
        allowed_tokens=frozenset(allowed_tokens),
        fact_scopes=fact_scopes, calc_scopes=calc_scopes,
        allowed_codes=allowed_codes,
        trusted_periods=trusted_periods, task_period=task_period,
        calc_formulas={c["calc_id"]: c["formula"] for c in calculations},
        numeric_values_by_ref={f["fact_id"]: f["normalized_value"] for f in facts
                               if f["normalized_value"]} | calc_values,
        metric_codes=frozenset(claim["metric_code"] for claim in deterministic_claims),
        evidence_by_ref=_evidence_by_reference(facts, calculations),
        bound_count_phrases=bound_count_phrases,
    )
    return ExplanationInput(
        task_id=task.task_id, task_version=task.version,
        basis_hash=compute_basis_hash(ws, task.task_id),
        input_hash=_sha(_j(payload)), payload=payload, ctx=ctx)


def _evidence_by_reference(facts, calculations) -> dict[str, frozenset[str]]:
    linked = {f["fact_id"]: frozenset([f["evidence_id"]]) for f in facts if f["evidence_id"]}
    inputs = {c["calc_id"]: [i["ref_id"] for i in c["inputs"]] for c in calculations}

    def resolve(ref, visiting):
        if ref in linked:
            return linked[ref]
        if ref in visiting or ref not in inputs:
            return frozenset()
        return frozenset(ev for source in inputs[ref] for ev in resolve(source, visiting | {ref}))

    return linked | {ref: resolve(ref, set()) for ref in inputs}


# --------------------------------------------------------------------------- #
# 草稿读写（工作区隔离）
# --------------------------------------------------------------------------- #
def load_draft(ws: Workspace, draft_id: str) -> dict | None:
    p = _draft_path(ws, draft_id)
    if not p.is_file():
        return None
    obj = json.loads(p.read_text(encoding="utf-8"))
    if obj.get("workspace_id") != workspace_id(ws):
        return None       # 双重保险：绝不返回另一工作区的草稿
    return obj


def save_draft(ws: Workspace, draft: dict) -> None:
    draft.setdefault("workspace_id", workspace_id(ws))
    _atomic_json(_draft_path(ws, draft["draft_id"]), draft)


def list_drafts(ws: Workspace, task_id: str | None = None) -> list[dict]:
    d = _root(ws) / "drafts"
    if not d.is_dir():
        return []
    wid = workspace_id(ws)
    out = []
    for p in sorted(d.glob("*.json")):
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if obj.get("workspace_id") != wid:
            continue
        if task_id is None or obj.get("task_id") == task_id:
            out.append(obj)
    return sorted(out, key=lambda x: x.get("created_at", ""))


def call_identity(cfg: ModelConfig, adapter) -> dict:
    """可复用**结果**身份：任何一项不同都不得复用既有草稿。

    Phase 4H T2：新增三项全部来自运行时真实资产（实际 SYSTEM/USER 模板、
    实际 OUTPUT_SCHEMA、实际校验器/纠正反馈），不是可手改的版本标签；前端
    无法填写，也不含 Key。改文本但故意不改版本字符串同样会改变指纹。
    """
    return {
        "model_mode": cfg.mode,
        "provider": cfg.provider,
        "model_id": cfg.model_id or "",
        "endpoint": cfg.endpoint or "",
        "prompt_version": PROMPT_VER,
        "schema_version": SCHEMA_VER,
        "request_mapping_version": cfg.request_mapping_version,
        "response_mapping_version": cfg.response_mapping_version,
        "thinking_mode": cfg.thinking_mode,
        "adapter_type": type(adapter).__name__,
        "adapter_label": str(getattr(adapter, "label", "")),
        "test_double": bool(getattr(adapter, "is_test_double", False)),
        "prompt_contract_hash": prompt_contract_hash(),
        "validation_policy_version": validation_policy_version(),
        "correction_policy_version": correction_policy_version(),
    }


def attempt_identity(req: ModelRequest, cfg: ModelConfig) -> str:
    """单次尝试身份：实际 messages / schema / config 摘要，纠正尝试必然不同。"""
    body = {"messages": [dict(m) for m in req.messages],
            "response_schema": req.response_schema,
            "prompt_version": req.prompt_version, "schema_version": req.schema_version,
            "max_output_tokens": req.max_output_tokens,
            "timeout_seconds": req.timeout_seconds,
            "model": f"{cfg.provider}/{cfg.model_id}",
            "thinking_mode": cfg.thinking_mode}
    return _sha(_j(body))


def logical_generation_id(ws: Workspace, inp: ExplanationInput,
                          scope: ResolvedScope | None) -> str:
    """逻辑生成身份：同一批事实/依据/对象范围，跨尝试与复用保持稳定。"""
    body = {"workspace": workspace_id(ws), "input_hash": inp.input_hash,
            "basis_hash": inp.basis_hash,
            "scope": None if scope is None else scope.as_dict()}
    return "LG-" + _sha(_j(body))[:20]


def input_scope_summary(inp: "ExplanationInput", scope=None) -> dict:
    """本次**实际派发**的材料范围（不是请求焦点）。

    EVAL-009 复盘：`--focus` 只是解释对象，输入仍是整任务可用材料；回执里没有
    任何字段能看出这一点，导致「单指标」被误读成外发范围。这里把收到的事实/
    计算/证据条数原样记进摘要，焦点单独标注为焦点。
    """
    payload = inp.payload
    view = payload.get("scope") or {}
    facts = payload.get("facts") or []
    calcs = payload.get("calculations") or []
    evidence = payload.get("evidence") or []
    # 显式 all 与「未指定范围」的派发材料相同，但来源不同，必须分开记：
    # 前者是用户点的整任务，后者是入口没有收窄能力。
    kind = str(getattr(scope, "kind", "") or view.get("kind") or "unspecified")
    return {
        "focus": [str(x) for x in (payload.get("focus") or ())],
        "focus_is_dispatch_scope": False,
        "scope_kind": kind,
        "scope_resolution": (getattr(scope, "resolution", None)
                             or view.get("resolution")),
        "requested_refs": list(view.get("requested_refs") or ()),
        "dependency_refs": list(view.get("dependency_refs") or ()),
        "excluded_refs": list(view.get("excluded_refs") or ()),
        "sent_counts": {"facts": len(facts), "calculations": len(calcs),
                        "evidence": len(evidence)},
        "note": "焦点只决定解释哪个指标；未给出显式范围时按整任务可用材料派发",
    }


def record_attempt_identity(draft: dict, req: ModelRequest,
                            cfg: ModelConfig,
                            input_scope: dict | None = None) -> None:
    """把「实际请求摘要」写进草稿；纠正改 messages 后必须重新调用。"""
    draft["attempt_identity"] = attempt_identity(req, cfg)
    draft["request_summary"] = {
        "request_id": req.request_id,
        "message_roles": [m.get("role") for m in req.messages],
        "message_digests": [_sha(str(m.get("content") or "")) for m in req.messages],
        "message_utf8_bytes": [
            len(str(m.get("content") or "").encode("utf-8")) for m in req.messages],
        "response_schema_digest": (None if req.response_schema is None
                                   else _sha(_j(req.response_schema))),
        "prompt_contract_hash": prompt_contract_hash(),
        "validation_policy_version": validation_policy_version(),
        "prompt_version": req.prompt_version, "schema_version": req.schema_version,
        "max_output_tokens": req.max_output_tokens,
        "timeout_seconds": req.timeout_seconds, "thinking_mode": cfg.thinking_mode,
    }
    if input_scope is not None:
        draft["request_summary"]["input_scope"] = input_scope


def _adapter_readiness(cfg: ModelConfig, adapter) -> dict | None:
    """返回不可用原因；None 表示适配器可用（此时才允许考虑复用）。"""
    if isinstance(adapter, DisabledProvider):
        return {"status": STATUS_DISABLED, "missing": []}
    if isinstance(adapter, UnconfiguredProvider):
        return {"status": STATUS_UNAVAILABLE, "missing": list(adapter.missing)}
    return None


def _find_reusable(ws: Workspace, inp: ExplanationInput,
                   identity: dict) -> dict | None:
    """同一逻辑请求 + 同一依据 + **同一工作区与完整调用身份**才复用。

    Phase 4H T2：旧草稿缺新身份字段时保留历史，但绝不作为当前缓存；不删除、
    不回填「差不多」的对象。必须是**完整字段集逐项相等**，而不是只看几个键。
    """
    wid = workspace_id(ws)
    for d in list_drafts(ws, inp.task_id):
        old = d.get("call_identity")
        if not isinstance(old, dict) or not set(identity) <= set(old):
            continue       # 旧身份缺字段 / 无身份：历史保留，不复用
        if (d.get("status") == DRAFT_GENERATED
                and d.get("input_hash") == inp.input_hash
                and d.get("basis_hash") == inp.basis_hash
                and d.get("workspace_id") == wid
                and all(old.get(k) == v for k, v in identity.items())
                and bool((d.get("call") or {}).get("test_double"))
                == bool(identity["test_double"])):
            return d
    return None


def _record_reuse(ws: Workspace, reusable: dict) -> dict:
    """Persist one reuse event for either route without rewriting generation."""
    reused_at = _now()
    event = {
        "at": reused_at, "event": "idempotent_reuse",
        "note": "同一逻辑请求、依据、工作区与调用身份相同，复用既有草稿，不重复调用模型"}
    events = list(reusable.get("events") or []) + [event]
    persisted = dict(reusable, reused=False, events=events,
                     reuse_count=int(reusable.get("reuse_count") or 0) + 1,
                     last_reused_at=reused_at)
    save_draft(ws, persisted)
    return dict(persisted, reused=True, events=list(events))


def cancel_request(ws: Workspace, request_id: str, *, reason: str = "") -> dict:
    """用户取消：只登记，不删除在途结果；迟到结果由 generate_draft 丢弃。"""
    obj = {"request_id": request_id, "cancelled_at": _now(), "reason": reason}
    _atomic_json(_cancel_path(ws, request_id), obj)
    return obj


def is_cancelled(ws: Workspace, request_id: str) -> bool:
    return _cancel_path(ws, request_id).is_file()


def chain_cancel_ids(prepared) -> tuple[str, ...]:
    """本次尝试 + 根逻辑请求 + 父尝试，去重且不含空值。"""
    ids = [prepared.request_id, getattr(prepared, "logical_request_id", ""),
           getattr(prepared, "root_request_id", ""),
           getattr(prepared, "parent_request_id", "")]
    return tuple(dict.fromkeys(x for x in ids if x))


def is_chain_cancelled(ws: Workspace, prepared) -> str | None:
    """返回实际命中的取消 ID；None 表示整条同模型纠正链都未取消。"""
    for rid in chain_cancel_ids(prepared):
        if is_cancelled(ws, rid):
            return rid
    return None


def _cancel_dir(ws: Workspace) -> Path:
    return _root(ws) / "cancelled"


def _cancelled_result(prepared):
    """派发前已取消：不发出上游请求，但保留一次诚实的回执（不是网络成功）。"""
    cfg = prepared.cfg
    identity = f"{cfg.provider}/{cfg.model_id or 'unset'}"
    note = "根逻辑请求或本次尝试已取消；未派发模型调用，迟到内容不采纳"
    result = ModelResult(request_id=prepared.request_id, status=STATUS_CANCELLED,
                         model_identity=identity, error=note)
    record = ModelCallRecord(
        request_id=prepared.request_id, called_at=_now(),
        model_identity=identity, status=STATUS_CANCELLED, latency_ms=None,
        usage=None, prompt_version=prepared.req.prompt_version,
        schema_version=prepared.req.schema_version,
        payload_hash=prepared.req.payload_hash, mode=cfg.mode,
        test_double=bool(getattr(prepared.runtime.adapter, "is_test_double", False)),
        error=note)
    return result, record


def refresh_staleness(ws: Workspace, task_id: str | None = None) -> list[str]:
    """依据变化后使受影响解释失效；无关草稿保持原状（不删除、不重写）。"""
    changed: list[str] = []
    cache: dict[str, str] = {}
    for d in list_drafts(ws, task_id):
        if d.get("status") not in (DRAFT_GENERATED, DRAFT_PENDING):
            continue
        tid = d["task_id"]
        if tid not in cache:
            cache[tid] = compute_basis_hash(ws, tid)
        if d.get("basis_hash") != cache[tid]:
            d["status"] = DRAFT_STALE
            d["stale_reason"] = "依据版本已变化：事实/计算/证据/候选或任务版本与生成时不一致"
            d["stale_at"] = _now()
            d.setdefault("events", []).append(
                {"at": _now(), "event": "basis_changed_marked_stale"})
            save_draft(ws, d)
            changed.append(d["draft_id"])
    return changed


# --------------------------------------------------------------------------- #
# 生成
# --------------------------------------------------------------------------- #
def _new_draft(ws: Workspace, inp: ExplanationInput, request_id: str,
               config: ModelConfig, focus: tuple[str, ...],
               identity: dict, *, logical_request_id: str | None = None,
               parent_request_id: str | None = None,
               scope: ResolvedScope | None = None) -> dict:
    root = logical_request_id or request_id
    return {
        "draft_id": "EXD-" + _sha(request_id + inp.input_hash)[:16],
        "request_id": request_id,
        "attempt_id": request_id,
        "logical_request_id": root,
        "root_request_id": root,
        "parent_request_id": parent_request_id,
        "resolved_scope": None if scope is None else scope.as_dict(),
        "task_id": inp.task_id,
        "task_version": inp.task_version,
        "basis_hash": inp.basis_hash,
        "input_hash": inp.input_hash,
        "focus": list(focus),
        "status": DRAFT_PENDING,
        "reused": False,
        "workspace_id": workspace_id(ws),
        "call_identity": identity,
        "logical_generation_id": logical_generation_id(ws, inp, scope),
        "attempt_identity": None,
        "request_summary": None,
        "model_mode": config.mode,
        "model_identity": f"{config.provider}/{config.model_id or 'unset'}",
        "prompt_id": PROMPT_ID,
        "prompt_version": PROMPT_VER,
        "schema_version": SCHEMA_VER,
        "items": [], "gaps": [], "failure": None, "call": None,
        "checks": {
            "structure": {"status": "not_run"},
            "numeric": {"status": "not_run"},
            "semantic_support": {"status": "unreviewed",
                                 "note": "引用可定位与数值一致不等于语义支持；待人工/AI 审阅"},
            "human_decision": {"status": "pending"},
        },
        "workspace_mode": ws.mode,
        "drill_only": bool(ws.store.is_drill),
        "created_at": _now(),
        "events": [{"at": _now(), "event": "pending"}],
    }


@dataclass(frozen=True, slots=True)
class PreparedGeneration:
    """prepare 阶段产物：网络等待所需的最小快照（不持有 ws）。

    Phase 4H T3：取消判定只需路径 + ID 列表，不需要数据库连接，也不持有全局锁。
    """
    inp: ExplanationInput
    cfg: ModelConfig
    decision: dict
    identity: dict
    draft: dict
    req: ModelRequest
    runtime: ModelRuntime
    request_id: str
    logical_request_id: str = ""
    root_request_id: str = ""
    parent_request_id: str | None = None
    scope: ResolvedScope | None = None
    cancel_dir: Path | None = None
    cancel_ids: tuple[str, ...] = ()

    def is_cancelled(self) -> bool:
        """派发前/返回前的路径级检查；与 DB 临界区里的权威检查互为双保险。"""
        if self.cancel_dir is None:
            return False
        return any((self.cancel_dir / f"{rid}.json").is_file()
                   for rid in self.cancel_ids)


def prepare_generate(ws: Workspace, *, task_id: str,
                     focus: Iterable[str] = (),
                     config: ModelConfig | None = None,
                     runtime: ModelRuntime | None = None,
                     request_id: str | None = None,
                     retrieval_candidates: Iterable[dict] = (),
                     route_context: RouteContext | None = None,
                     scope: ResolvedScope | None = None,
                     logical_request_id: str | None = None,
                     parent_request_id: str | None = None,
                     ) -> tuple[PreparedGeneration | None, dict | None]:
    """阶段①（DB 临界区）：路由/身份/预算/复用判定 + 建 pending 草稿。

    返回 (prepared, None) 表示可以进入网络等待；返回 (None, draft) 表示
    在临界区内已经终结（门禁拦截/复用命中/证据返工等），调用方直接返回。
    """
    cfg = config or load_config()
    inp = build_explanation_input(ws, task_id, focus, retrieval_candidates, scope)
    focus_t = tuple(inp.payload["focus"])
    # Phase 4H T1：生成输入会按明确计算依赖补充对象；草稿必须记录与模型
    # 实际可见材料一致的权威范围（请求/依赖/排除），而不是未回写的原始 scope。
    scope_view = inp.payload.get("scope")
    if scope_view and scope is not None and scope.kind == "refs":
        scope = replace(scope,
            dependency_refs=tuple(scope_view.get("dependency_refs") or ()),
            excluded_refs=tuple(scope_view.get("excluded_refs") or ()))
    # Phase 4H：同一秒内两次不同逻辑请求不能撞 ID。旧算法用 input_hash + 秒级
    # 时间，会让「改了提示词后的新尝试」覆盖首版草稿文件（历史产物被覆盖）。
    rid = request_id or "REQ-" + uuid.uuid4().hex
    root = logical_request_id or rid
    cancel_ids = tuple(dict.fromkeys(
        x for x in (rid, root, parent_request_id) if x))
    cancel_dir = _cancel_dir(ws)
    extra = {"logical_request_id": root, "parent_request_id": parent_request_id,
             "scope": scope}

    # ⓪-a Phase 4H T3：创建尝试前先检查整条根链，已取消就终结，不新建派发。
    if any((cancel_dir / f"{x}.json").is_file() for x in cancel_ids):
        cancelled = _new_draft(ws, inp, rid, cfg, focus_t, {}, **extra)
        cancelled["status"] = DRAFT_CANCELLED
        cancelled["failure"] = {"status": "cancelled",
                               "error": "根逻辑请求已取消，未创建新的模型尝试"}
        cancelled["events"].append(
            {"at": _now(), "event": "chain_cancelled_before_prepare"})
        save_draft(ws, cancelled)
        return None, cancelled

    # ⓪ Phase 4K：显式给定了范围但代码未裁定出可用范围（空范围/歧义/跨任务/
    # 清单过期）时，**必须在派发前拒绝**，不得静默回退到整任务材料。
    # 回退会把「我只要一个指标」变成「整任务全量外发」，且回执看不出来。
    if scope is not None and not scope.usable:
        refused = _new_draft(ws, inp, rid, cfg, focus_t, {}, **extra)
        refused["status"] = DRAFT_FAILED
        refused["failure"] = {
            "status": "scope_unresolved",
            "error": "对象范围未通过代码校验：" + (scope.reason or "未解析"),
            "resolution": scope.resolution,
            "requested_refs": list(scope.requested_refs),
            "note": "未回退到整任务材料，未构造请求、未发起模型调用、外发 0 次",
        }
        refused.setdefault("events", []).append(
            {"at": _now(), "event": "scope_unresolved_no_dispatch"})
        save_draft(ws, refused)
        return None, refused

    # ⓪ Phase 4C/4D 成本/角色门禁：必须在构造适配器与 ModelRequest **之前**。
    pol = load_policy()
    decision = decide_route(route_context or RouteContext(
        # 离线/替身模式的 provider 只是默认占位，不代表真实路由；传空可避免
        # 把 stub 草稿误记成「HY4 被拦」，真实模式的 provider 照原样参与判定。
        mode=cfg.mode, provider=cfg.provider if cfg.is_real else "",
        strategy=pol.strategy,
        purpose=Purpose.PRODUCT_EXPLAIN,
        evidence_ready=bool(inp.payload.get("facts") or inp.payload.get("calculations")),
        task_id=inp.task_id,
    ), pol)

    # Phase 4D-①：role=NONE 且放行 = 「本次不调用模型」。必须在构造适配器
    # 之前分流结束派发路径——空注册表只是历史巧合的挡板，注册适配器后这里
    # 若继续走到底就会真实外发（修复前探针 `gap1` 已复现）。
    if decision.role is ModelRole.NONE and not decision.blocks_real_call:
        if decision.reason.startswith("idempotent_reuse"):
            # 只允许走幂等复用查找；找不到身份一致的草稿就失败返回，
            # **不得改调模型**。
            id_adapter = runtime.adapter if runtime is not None else build_adapter(cfg)
            identity0 = call_identity(cfg, id_adapter)
            readiness0 = _adapter_readiness(cfg, id_adapter)
            reusable0 = _find_reusable(ws, inp, identity0) if readiness0 is None else None
            if reusable0 is not None:
                return None, _record_reuse(ws, reusable0)
            miss = _new_draft(ws, inp, rid, cfg, focus_t, identity0, **extra)
            miss["route"] = decision.as_dict()
            miss["status"] = DRAFT_FAILED
            miss["failure"] = {
                "status": "reuse_declared_but_not_found",
                "error": "路由声明可复用，但未找到调用身份一致的既有草稿；"
                         "不改调模型，实际外发 0 次"}
            miss.setdefault("events", []).append(
                {"at": _now(), "event": "reuse_declared_but_not_found"})
            save_draft(ws, miss)
            return None, miss
        # 证据返工（或未来新增的 NONE 语义）：回到取证/质检/澄清，不外发
        rework = _new_draft(ws, inp, rid, cfg, focus_t, {}, **extra)
        rework["route"] = decision.as_dict()
        rework["status"] = DRAFT_FAILED
        rework["failure"] = {
            "status": "evidence_rework",
            "error": decision.reason,
            "note": "证据不合格：路由判定不调用模型（role=NONE），"
                    "回到取证/质检/澄清；实际外发 0 次，费用 0"}
        rework.setdefault("events", []).append(
            {"at": _now(), "event": "evidence_rework_no_dispatch"})
        save_draft(ws, rework)
        return None, rework

    # Phase 4D-②：配置身份与路由决定不一致时，派发前拒绝（标签 DeepSeek、
    # model 却是 hy4 这类冲突不能再走到适配器）。
    conflict = identity_conflict(cfg, decision)
    if cfg.is_real and (decision.blocks_real_call or conflict):
        blocked = _new_draft(ws, inp, rid, cfg, focus_t, {}, **extra)
        blocked["route"] = decision.as_dict()
        blocked["status"] = DRAFT_FAILED
        if conflict and not decision.blocks_real_call:
            blocked["failure"] = {
                "status": "identity_conflict", "error": conflict,
                "gates": [], "role": decision.role.value,
                "note": "派发前身份核对失败，未发起任何模型调用，费用 0"}
        else:
            blocked["failure"] = {
                "status": "routing_blocked", "error": decision.reason,
                "gates": list(decision.gates), "role": decision.role.value,
                "note": "成本/资格门禁在构造请求前拦截，未发起任何模型调用，费用 0"}
        blocked.setdefault("events", []).append(
            {"at": _now(), "event": "routing_blocked",
             "reason": conflict or decision.reason})
        save_draft(ws, blocked)
        return None, blocked

    # ① 先确定适配器与调用身份；**无论 runtime 是否由外部注入**，
    # 预算账本都必须绑定到当前工作区，避免「注入一个内存账本就绕过上限」。
    # Phase 4D-②：把路由决定解析为实际派发配置（角色/币种/协议映射），
    # 与配置身份逐项核对——**注入 runtime 同样要走这一步**，注入不是
    # 绕过协议/身份核对的通道。
    if cfg.is_real:
        cfg, resolve_problems = resolve_dispatch_config(cfg, decision, pol)
        if resolve_problems:
            blocked = _new_draft(ws, inp, rid, cfg, focus_t, {}, **extra)
            blocked["route"] = decision.as_dict()
            blocked["status"] = DRAFT_FAILED
            blocked["failure"] = {
                "status": "dispatch_config_unresolved",
                "error": "；".join(resolve_problems),
                "role": decision.role.value,
                "note": "路由决定 → 最终配置核对失败，未发起任何模型调用，费用 0"}
            blocked.setdefault("events", []).append(
                {"at": _now(), "event": "dispatch_config_unresolved"})
            save_draft(ws, blocked)
            return None, blocked
    if runtime is None:
        if cfg.is_stub:
            raise ValueError("stub 模式必须由测试显式注入 runtime，禁止隐式默认响应")
        adapter = build_adapter(cfg)
        ledger = BudgetLedger.load(_root(ws) / "budget.json")
        runtime = ModelRuntime(cfg, adapter,
                               log_path=_root(ws) / "calls.jsonl",
                               budget=ledger)
    else:
        adapter = runtime.adapter
        if cfg.is_real:
            # 保持账本判定与解析后的配置一致（角色/币种/协议映射；预算不变）
            runtime.config = cfg
        if runtime.budget.path is None:
            runtime.budget = BudgetLedger.load(_root(ws) / "budget.json")
    identity = call_identity(cfg, adapter)
    runtime.budget.workspace_budget = pol.workspace_budget()
    readiness = _adapter_readiness(cfg, adapter)

    # ② 只有适配器可用时才考虑幂等复用；身份/工作区/替身标记必须全部一致。
    reusable = _find_reusable(ws, inp, identity) if readiness is None else None
    if reusable is not None:
        # F-01：复用是「本次请求」的事实，必须留在返回给入口的副本上；同时把
        # 复用轨迹追加到持久化草稿，历史才能回读「这份产物被复用过几次」。
        # 但不把首版草稿自身的 reused 改成 True：它确实由模型生成过，改写会
        # 让 GET 草稿列表把首次生成冒充成复用产物，也混淆 attempt=1 的语义。
        return None, _record_reuse(ws, reusable)

    draft = _new_draft(ws, inp, rid, cfg, focus_t, identity, **extra)
    draft["route"] = decision.as_dict()
    save_draft(ws, draft)

    req = ModelRequest(
        request_id=rid, messages=build_messages(inp.payload),
        max_output_tokens=cfg.max_output_tokens,
        timeout_seconds=cfg.timeout_seconds,
        payload_hash=inp.input_hash,
        prompt_version=PROMPT_VER, schema_version=SCHEMA_VER,
        task_id=inp.task_id,
        # Phase 4D：HY4 结构化输出必须携带本项目**完整输出契约**
        #（不是工具入参 schema）；DeepSeek json_object / Jev 不使用该字段。
        response_schema=OUTPUT_SCHEMA)
    # Phase 4K：把**实际派发范围**写进回执，避免「焦点=范围」的误读（EVAL-009）。
    record_attempt_identity(draft, req, cfg,
                            input_scope=input_scope_summary(inp, scope))
    save_draft(ws, draft)
    return PreparedGeneration(inp=inp, cfg=cfg, decision=decision.as_dict(),
                              identity=identity, draft=draft, req=req,
                              runtime=runtime, request_id=rid,
                              logical_request_id=root, root_request_id=root,
                              parent_request_id=parent_request_id, scope=scope,
                              cancel_dir=cancel_dir, cancel_ids=cancel_ids), None


def invoke_prepared(prepared: PreparedGeneration) -> tuple[ModelResult, object]:
    """阶段②（无锁）：网络等待。不持有工作区；取消/依据重核在阶段③。

    Phase 4H T3：派发前再查一次整条根链；已取消则**不发出**上游调用，只留
    一次诚实的 cancelled 回执。等待期间才发生的取消由阶段③丢弃迟到内容。
    """
    if prepared.is_cancelled():
        return _cancelled_result(prepared)
    return prepared.runtime.invoke(prepared.req)


def complete_generate(ws: Workspace, prepared: PreparedGeneration,
                      result: ModelResult, call, *,
                      on_before_return=None) -> dict:
    """阶段③（DB 临界区）：迟到结果丢弃 → 依据重核 → 校验 → 持久化。"""
    draft = prepared.draft
    rid = prepared.request_id
    task_id = prepared.inp.task_id
    inp = prepared.inp
    draft["call"] = call.as_dict()

    # 供离线测试注入：生成期间依据变化、用户取消等
    if on_before_return is not None:
        on_before_return(ws, rid)

    # ③ 取消后的迟到结果：检查本次尝试 + 根逻辑请求 + 父尝试，不挂载、不提交。
    # 同模型纠正产生的新 request_id 不构成新授权；纠正链任一环节被取消都要丢弃。
    cancelled_by = is_chain_cancelled(ws, prepared) or (
        rid if prepared.is_cancelled() else None)
    if cancelled_by:
        draft["status"] = DRAFT_CANCELLED
        draft["failure"] = {"status": "cancelled",
                            "error": "根逻辑请求或本次尝试已取消，迟到结果未采纳",
                            "cancelled_by": cancelled_by,
                            "root_request_id": prepared.logical_request_id}
        draft["items"] = []
        draft["gaps"] = []
        draft["events"].append({"at": _now(),
                                "event": "cancelled_late_result_discarded",
                                "cancelled_by": cancelled_by})
        save_draft(ws, draft)
        return draft

    # ④ 返回时重核依据版本：旧依据生成的解释不得挂到新版本
    current_basis = compute_basis_hash(ws, task_id)
    if current_basis != inp.basis_hash:
        draft["status"] = DRAFT_STALE
        draft["failure"] = {
            "status": "basis_changed",
            "error": "生成期间依据版本发生变化，模型内容未挂载",
            "basis_at_request": inp.basis_hash, "basis_at_return": current_basis}
        draft["gaps"] = ["依据已变化，需基于当前版本重新生成解释草稿"]
        draft["events"].append({"at": _now(), "event": "basis_changed_at_return"})
        save_draft(ws, draft)
        return draft

    # ⑤ 调用失败 / 未就绪：如实记录，绝不回退模板继续声称模型已生成
    draft["answer_artifact"] = answer_artifact.capture(
        draft, result, credential_env=prepared.cfg.credential_env)

    if result.status != STATUS_OK or not result.raw_text:
        draft["status"] = DRAFT_FAILED
        draft["failure"] = {
            "status": result.status, "error": result.error,
            "missing": list(result.missing),
            "test_double": result.test_double,
        }
        # Phase 4J：截断/过滤时保留被拒输出的结构诊断，否则「为什么没写完」
        # 只能靠猜。它不改变失败结论，也不进 items，仅用于归因。
        if result.output_diagnostics:
            diag = dict(result.output_diagnostics)
            if diag.get("finish_reason") == "length":
                usage = result.usage or {}
                completion = usage.get("completion_tokens")
                if completion is None:
                    completion = usage.get("output_tokens")
                limit = prepared.req.max_output_tokens
                diag["requested_output_tokens"] = limit
                diag["completion_at_requested_limit"] = (
                    completion == limit if type(completion) is int else None)
                # The request limit is not the provider's effective shared window.
                diag["effective_context_window_tokens"] = None
            draft["failure"]["output_diagnostics"] = diag
        draft["gaps"] = list(result.missing) or [
            "模型未生成解释：见 failure.error；当前仅有确定性模板结论可用"]
        draft["checks"]["structure"]["status"] = "not_run"
        draft["events"].append({"at": _now(), "event": "model_call_failed",
                                "status": result.status})
        save_draft(ws, draft)
        return draft

    # ⑥ 结构 / 数值 / 禁止行为检查（不冒充语义支持）
    check = validate_output(result.raw_text, inp.ctx)
    draft["answer_artifact"] = answer_artifact.capture(
        draft, result, check, credential_env=prepared.cfg.credential_env)
    structure_keys = ("json_parseable", "top_level_object", "schema_shape_valid",
                      "required_top_keys", "no_forbidden_decision_keys", "task_id_match",
                      "item_fields_complete", "items_nonempty", "item_ids_unique",
                      "all_refs_exist", "subject_period_unit_match", "disclosure_fact_has_evidence",
                      "reference_scope_binding_valid", "evidence_matches_references")
    effective_checks = check.retained_checks if check.partial else check.checks
    structure_states = [effective_checks.get(k) for k in structure_keys]
    structure_status = ("failed" if False in structure_states else
                        "not_run" if None in structure_states else "passed")
    detail = dict(check.checks)
    if "reference_scope_binding_valid" not in check.checks:
        detail["reference_scope_binding_note"] = \
            "输入未提供逐引用口径（scope），本次未做拼接检查"
    draft["checks"]["structure"] = {
        "status": structure_status, "detail": detail,
        "retained_detail": dict(effective_checks) if check.partial else None,
        "not_run": [k for k in structure_keys if effective_checks.get(k) is None]}
    numeric_keys = ("no_unsourced_numbers", "numeric_refs_match_tool_results",
                    "core_numeric_prose_bound", "formula_references_exact", "numeric_mention_bindings_valid")
    numeric_status = "not_run"
    if all(effective_checks.get(key) is not None for key in numeric_keys):
        numeric_status = "passed" if all(effective_checks[key] for key in numeric_keys) else "failed"
    draft["checks"]["numeric"] = {
        "status": "partial" if check.partial else numeric_status,
        "retained_status": numeric_status if check.partial else None,
        "detail": {"unsourced_numbers": list(check.unsourced_numbers)},
        "original_errors": list(check.errors) if check.partial else []}
    if not check.ok:
        # Quarantined local evidence, deliberately absent from draft_view/items.
        rejected = result.raw_text[:60000]
        safe_text = rejected.encode("utf-8", errors="backslashreplace").decode("utf-8")
        draft["rejected_output"] = {"text": safe_text,
                                    "truncated": len(result.raw_text) > 60000}
        if safe_text != rejected:
            draft["rejected_output"]["escaped_invalid_unicode"] = True
    if not check.ok and not check.partial:
        draft["status"] = DRAFT_FAILED
        draft["failure"] = {"status": "invalid_model_output",
                            "error": "模型输出未通过契约校验",
                            "errors": list(check.errors)}
        if check.json_error is not None:
            draft["failure"]["json_error"] = check.json_error
        draft["gaps"] = ["模型输出格式/引用/口径/数值不合规，未生成可用解释草稿"]
        draft["events"].append({"at": _now(), "event": "output_validation_failed"})
        save_draft(ws, draft)
        return draft

    parsed = check.parsed or {}
    draft["status"] = DRAFT_GENERATED
    draft["presentation_contract"] = REFERENCE_MEASURES_CONTRACT
    if check.partial:
        draft["validation_outcome"] = "partial"
        draft["rejected_items"] = list(check.rejected_items)
        draft["events"].append({"at": _now(), "event": "output_items_isolated",
                                "count": len(check.rejected_items)})
    gaps = list(parsed.get("global_gaps", [])) + list(parsed.get("global_cannot_conclude", []))
    measures = _reference_measures(inp)
    for it in parsed.get("explanation_items", []):
        if unbound_gap(it):
            gaps.append(it["phenomenon"])
            gaps.extend(it["insufficient"] + it["cannot_conclude"])
            continue
        it["reference_measures"] = [measures[ref] for ref in
            dict.fromkeys(it["fact_refs"] + it["calc_refs"]) if ref in measures]
        draft["items"].append(it)
    if check.withheld_narrative:
        draft["withheld_narrative"] = list(check.withheld_narrative)
        draft["checks"]["numeric"]["detail"]["withheld_fragments"] = len(check.withheld_narrative)
    for it in draft["items"]:
        gaps += [f"{it.get('item_id')}: {g}" for g in
                 (list(it.get("insufficient", [])) + list(it.get("cannot_conclude", [])))]
    draft["gaps"] = gaps
    _set_semantic_review_material(draft, inp)
    draft["events"].append({"at": _now(), "event": "generated"})
    save_draft(ws, draft)
    return draft


def _reference_measures(inp: ExplanationInput) -> dict[str, dict]:
    rows = {f["fact_id"]: {
        "ref_id": f["fact_id"], "revision_id": f["revision_id"],
        "evidence_id": f["evidence_id"], "label": f["field_code"],
        "entity_id": f["entity_id"],
        "value": f["normalized_value"], "unit_code": f["unit_code"],
        "period_start": f["period_start"], "period_end": f["period_end"],
        "comparison": f["comparison"],
    } for f in inp.payload["facts"]}
    for c in inp.payload["calculations"]:
        rows[c["calc_id"]] = {
            "ref_id": c["calc_id"], "label": c["spec_code"],
            "entity_id": inp.ctx.calc_scopes[c["calc_id"]]["entity_id"],
            "value": c["result"], "unit_code": c["unit_code"],
            "period_start": c["result_period"]["start"],
            "period_end": c["result_period"]["end"],
            "formula": c["formula"],
        }
    return rows


_ASSERTION_FIELDS = ("phenomenon", "support_extent", "possible_causes", "hypotheses",
                     "insufficient", "cannot_conclude")
_SEMANTIC_VERDICTS = {"supported", "unsupported", "uncertain"}


def _set_semantic_review_material(draft: dict, inp: ExplanationInput) -> None:
    """Freeze the cited source material from the same snapshot as the draft."""
    if inp.ctx.evidence_by_ref is None:
        # A compatibility input lacks the relation needed to freeze a complete
        # review packet. Leave it unavailable, never invent a passed relation.
        return
    evidence = {e["evidence_id"]: e for e in inp.payload["evidence"]}
    candidates = {c["candidate_id"]: c for c in inp.payload["candidates"]}
    sources = {}
    for item in draft["items"]:
        refs = item["fact_refs"] + item["calc_refs"]
        evidence_ids = sorted(set(item["evidence_refs"]) | {
            eid for ref in refs for eid in inp.ctx.evidence_by_ref.get(ref, ())})
        sources[item["item_id"]] = {
            "evidence": [evidence[eid] for eid in evidence_ids if eid in evidence],
            "candidates": [{key: candidates[cid][key] for key in (
                "candidate_id", "support_status", "snippet", "text", "quote", "raw", "page",
                "section", "chunk_id", "doc_key", "doc_sha256", "doc_id",
                "corpus_id", "corpus_version", "source_file") if key in candidates[cid]}
                for cid in item["candidate_refs"]],
        }
    draft["assertion_sources"] = sources


@dataclass(frozen=True)
class AssertionMaterialProjection:
    valid: bool
    code: str
    items: tuple[dict, ...] = ()
    sources: dict | None = None


def _assertion_material(draft: dict) -> AssertionMaterialProjection:
    """Validate persisted containers before indexing, hashing or UI projection.

    A generated status is not proof that an old draft contains review material.
    Invalid data is exposed only as a fixed diagnostic, never as Python errors.
    """
    invalid = AssertionMaterialProjection(False, AssertionReviewUnavailable.code)
    sources, items = draft.get("assertion_sources"), draft.get("items")
    if (not isinstance(sources, dict) or not isinstance(items, list) or not items
            or not isinstance(draft.get("checks"), dict)
            or not all(isinstance(draft.get(k), str) and draft[k] for k in ("draft_id", "basis_hash"))):
        return invalid
    ids = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("item_id"), str):
            return invalid
        iid = item["item_id"]
        if not iid or iid in ids:
            return invalid
        ids.append(iid)
        for field in ("fact_refs", "calc_refs", "evidence_refs", "candidate_refs"):
            refs = item.get(field)
            if not isinstance(refs, list) or not all(isinstance(r, str) and r for r in refs):
                return invalid
        if not item["fact_refs"] and not item["calc_refs"]:
            return invalid
        for field in _ASSERTION_FIELDS:
            value = item.get(field)
            if field in ("phenomenon", "support_extent"):
                if not isinstance(value, str) or (field == "phenomenon" and not value.strip()):
                    return invalid
            elif not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                return invalid
        material = sources.get(iid)
        if not isinstance(material, dict) or set(material) != {"evidence", "candidates"}:
            return invalid
        for field, id_key in (("evidence", "evidence_id"), ("candidates", "candidate_id")):
            rows = material[field]
            if not isinstance(rows, list):
                return invalid
            seen = set()
            for row in rows:
                if not isinstance(row, dict) or not isinstance(row.get(id_key), str) or not row[id_key]:
                    return invalid
                if row[id_key] in seen:
                    return invalid
                seen.add(row[id_key])
                for key in ("quote", "text", "snippet", "raw", "locator_hint"):
                    if key in row and not isinstance(row[key], str):
                        return invalid
                if "selected_cells" in row and (not isinstance(row["selected_cells"], list)
                        or not all(isinstance(c, dict) for c in row["selected_cells"])):
                    return invalid
            declared = set(item["evidence_refs" if field == "evidence" else "candidate_refs"])
            if (declared - seen) or (field == "candidates" and seen != declared):
                return invalid
    if set(sources) != set(ids):
        return invalid
    prior = draft["checks"].get("semantic_support", {})
    if not isinstance(prior, dict) or not isinstance(prior.get("verdicts", {}), dict):
        return invalid
    for entry in prior.get("verdicts", {}).values():
        if (not isinstance(entry, dict) or not isinstance(entry.get("verdict"), str)
                or entry["verdict"] not in _SEMANTIC_VERDICTS
                or not isinstance(entry.get("source_refs"), list)
                or not all(isinstance(r, str) for r in entry["source_refs"])):
            return invalid
    return AssertionMaterialProjection(True, "available", tuple(items), sources)


def _semantic_review_view(draft: dict) -> dict | None:
    projection = _assertion_material(draft)
    if not projection.valid:
        return None
    sources = projection.sources
    assertions = []
    for item in projection.items:
        item_id = item["item_id"]
        item_sources = sources[item_id]
        primary = sorted(set(item["fact_refs"] + item["calc_refs"]) |
                         {source["evidence_id"] for source in item_sources["evidence"]})
        candidate_ids = [source["candidate_id"] for source in item_sources["candidates"]]
        for field in _ASSERTION_FIELDS:
            texts = item[field] if isinstance(item[field], list) else [item[field]]
            for index, value in enumerate(texts):
                if value.strip():
                    assertion_id = "ASR-" + _sha(_j([item_id, field, index, value]))[:24]
                    assertions.append({"assertion_id": assertion_id, "item_id": item_id,
                                       "field": field, "text": value, "primary_refs": primary,
                                       "candidate_refs": candidate_ids})
    binding = _sha(_j([draft["draft_id"], draft["basis_hash"], draft["items"], sources, assertions]))
    prior = draft["checks"].get("semantic_support", {})
    verdicts = prior.get("verdicts", {}) if prior.get("binding") == binding else {}
    supported = [row for row in assertions
                 if verdicts.get(row["assertion_id"], {}).get("verdict") == "supported"]
    supported_items = {row["item_id"] for row in supported if row["field"] == "phenomenon"}
    return {"binding": binding, "assertions": assertions, "sources_by_item": sources,
            "verdicts": verdicts, "supported_assertions": [
                row for row in supported if row["item_id"] in supported_items]}


def _semantic_decision(review: dict, verdicts, *, decision: str) -> str:
    rows = {row["assertion_id"]: row for row in review["assertions"]}
    if not isinstance(verdicts, dict) or not rows or set(verdicts) != set(rows):
        raise ValueError("请对本版草稿的每条断言提交支持、不支持或待核实")
    values = set()
    for assertion_id, entry in verdicts.items():
        row = rows[assertion_id]
        if not isinstance(entry, dict) or set(entry) != {"verdict", "source_refs"}:
            raise ValueError("逐断言判定需提供判定状态和来源引用")
        verdict, refs = entry["verdict"], entry["source_refs"]
        if (not isinstance(verdict, str) or verdict not in _SEMANTIC_VERDICTS
                or not isinstance(refs, list) or not all(isinstance(ref, str) for ref in refs)):
            raise ValueError("逐断言判定或来源引用格式错误")
        if set(refs) - set(row["primary_refs"] + row["candidate_refs"]):
            raise ValueError("逐断言审阅引用不属于该条断言的候选资料或原始依据")
        if verdict == "supported" and not set(refs).intersection(row["primary_refs"]):
            raise ValueError("确认断言有支持时至少选择一条原始依据，检索候选只能辅助判断")
        values.add(verdict)
    if values == {"supported"}:
        return "reviewed_supported"
    if decision == "accept":
        raise ValueError("仍有不支持或待核实的断言，可记录存疑或驳回并保留已支持部分")
    return "reviewed_partial" if "supported" in values else "reviewed_without_support"


def generate_draft(ws: Workspace, *, task_id: str, focus: Iterable[str] = (),
                   config: ModelConfig | None = None,
                   runtime: ModelRuntime | None = None,
                   request_id: str | None = None,
                   retrieval_candidates: Iterable[dict] = (),
                   on_before_return=None,
                   route_context: RouteContext | None = None,
                   scope: ResolvedScope | None = None) -> dict:
    """生成解释草稿（prepare → invoke → complete 的单进程便捷组合）。

    CLI 单进程共用；HTTP 服务端应把三段分开调用，让网络等待不在全局锁内
    （Phase 4E）。`on_before_return` 仅供离线测试注入「生成期间依据变化 /
    取消」等事件，在模型返回之后、重核依据之前调用；产品调用不传。
    """
    prepared, terminal = prepare_generate(
        ws, task_id=task_id, focus=focus, config=config, runtime=runtime,
        request_id=request_id, retrieval_candidates=retrieval_candidates,
        route_context=route_context, scope=scope)
    if terminal is not None:
        return terminal
    result, call = invoke_prepared(prepared)
    return complete_generate(ws, prepared, result, call,
                             on_before_return=on_before_return)


# --------------------------------------------------------------------------- #
# 人工复核（绑定具体草稿及**当前**依据；不自动发布、不写 review 表）
# --------------------------------------------------------------------------- #
_PUBLIC_WITHHELD_REASONS = frozenset({"unsupported_supplement", "unbound_numeric_prose"})


def _withheld_summary(draft: dict) -> tuple[int | None, list[str]]:
    """Project stored audit data to a count and fixed reason codes for both view and review."""
    entries = draft.get("withheld_narrative", [])
    if not isinstance(entries, list):
        return None, ["unknown"]
    # 旧草稿可缺省校验明细；已存在但损坏的容器不能被当作缺省或零段。
    checks = draft.get("checks", {})
    if not isinstance(checks, dict):
        return None, ["unknown"]
    numeric = checks.get("numeric", {})
    if not isinstance(numeric, dict):
        return None, ["unknown"]
    details = numeric.get("detail", {})
    if not isinstance(details, dict):
        return None, ["unknown"]
    if "withheld_fragments" in details:
        recorded = details["withheld_fragments"]
        if type(recorded) is not int or recorded != len(entries):
            return None, ["unknown"]
    reasons = set()
    for entry in entries:
        reason = entry.get("reason") if isinstance(entry, dict) else None
        reasons.add(reason if isinstance(reason, str) and reason in _PUBLIC_WITHHELD_REASONS
                    else "unknown")
    return len(entries), sorted(reasons)


def _partial_summary(draft: dict) -> tuple[bool, list[dict]]:
    entries = draft.get("rejected_items", [])
    if not isinstance(entries, list):
        return False, []
    seen = set()
    for entry in entries:
        if (not isinstance(entry, dict) or type(entry.get("index")) is not int
                or entry["index"] < 0 or entry["index"] in seen
                or not isinstance(entry.get("reasons"), list) or not entry["reasons"]
                or not all(isinstance(reason, str) and reason for reason in entry["reasons"])):
            return False, []
        seen.add(entry["index"])
    checks = draft.get("checks")
    numeric = checks.get("numeric") if isinstance(checks, dict) else None
    numeric_partial = isinstance(numeric, dict) and numeric.get("status") == "partial"
    declared_partial = draft.get("validation_outcome") == "partial"
    if numeric_partial != declared_partial:
        return False, []
    if entries and not declared_partial:
        return False, []
    if declared_partial:
        if numeric.get("retained_status") != "passed":
            return False, []
        count, _ = _withheld_summary(draft)
        if not entries and not count:
            return False, []
    return True, entries


def record_review(ws: Workspace, *, draft_id: str, decision: str,
                  reviewer: str, expect_basis: str,
                  allow_withheld: bool = False, allow_partial: bool = False,
                  assertion_reviews: dict | None = None,
                  expect_assertions: str = "") -> dict:
    # Phase 4C 修复（4B 唯一残留）：CLI 的 argparse choices 只是**一层**入口，
    # HTTP /api/explain/review 会直接透传字符串。枚举必须在服务端校验。
    if decision not in REVIEW_DECISIONS:
        raise ValueError(
            f"复核决定不在允许枚举内：{decision!r}；允许 {sorted(REVIEW_DECISIONS)}")
    d = load_draft(ws, draft_id)
    if d is None:
        raise ValueError(f"草稿不存在或不属于当前工作区：{draft_id}")
    if d.get("workspace_id") != workspace_id(ws):
        raise ValueError("草稿不属于当前工作区，拒绝复核")
    if d.get("status") != DRAFT_GENERATED:
        raise ValueError(f"仅可复核 generated 草稿，当前状态 {d.get('status')}")
    withheld_count, _ = _withheld_summary(d)
    partial_valid, rejected_items = _partial_summary(d)
    if decision == "accept":
        if d.get("presentation_contract") != REFERENCE_MEASURES_CONTRACT:
            raise ValueError("历史草稿缺少逐项数值绑定，请重新生成后再复核")
        if withheld_count is None:
            raise ValueError("草稿扣留记录格式异常或与校验记录不一致，请重新生成后再接受")
        if not _assertion_material(d).valid:
            raise AssertionReviewUnavailable()
        if not partial_valid:
            raise ValueError("草稿条目隔离记录缺失或损坏，不能接受，请重新生成")
        structure, numeric = d["checks"].get("structure"), d["checks"].get("numeric")
        if (not isinstance(structure, dict) or structure.get("status") != "passed"
                or not isinstance(numeric, dict)
                or not (numeric.get("status") == "passed" or
                        (numeric.get("status") == "partial" and numeric.get("retained_status") == "passed"))):
            raise ValueError("草稿的必需结构或数值检查未通过，不能接受")
        if not d.get("items"):
            raise ValueError("仅有证据缺口，当前无可接受的解释项")
        # Round 9：校验器扣留了无法绑定到事实/计算的叙述时，展示内容并不完整。
        # 默认拒绝 accept；只有调用方显式、布尔地为 True 才允许，并把数量写入审计。
        # 不用字符串真值判断，避免 HTTP 透传的 "false"/"0" 被当成已确认。
        if withheld_count and allow_withheld is not True:
            raise ValueError(
                f"草稿有 {withheld_count} 段不可绑定叙述被扣留，展示内容不完整；"
                "请重新生成，或在明确知情后显式确认接受")
        if rejected_items and allow_partial is not True:
            raise ValueError("草稿有校验失败的条目被隔离，请显式确认仅接受保留部分")
    if expect_basis != d.get("basis_hash"):
        raise ValueError("复核依据与草稿绑定依据不一致，拒绝复核")
    if not isinstance(d.get("checks"), dict):
        raise ValueError("草稿校验记录格式异常，无法保存复核决定")

    # Phase 4B 修复⑤：提交时重算**任务当前依据**，不能只比草稿保存的旧值。
    current_basis = compute_basis_hash(ws, d["task_id"])
    if current_basis != d.get("basis_hash"):
        d["status"] = DRAFT_STALE
        d["stale_reason"] = "复核提交时重核发现任务依据已变化，旧草稿失效"
        d["stale_at"] = _now()
        d.setdefault("events", []).append(
            {"at": _now(), "event": "review_rejected_basis_changed",
             "basis_at_review": current_basis})
        save_draft(ws, d)
        raise ValueError("任务当前依据已变化，复核被拒绝，草稿已标记为 stale")

    review = _semantic_review_view(d)
    if assertion_reviews is not None or decision == "accept":
        if review is None or expect_assertions != review["binding"]:
            raise ValueError("逐断言审阅依据已变化，请刷新草稿后再提交")
        semantic_status = _semantic_decision(review, assertion_reviews, decision=decision)
        semantic_record = {
            "status": semantic_status, "binding": review["binding"], "basis_hash": current_basis,
            "verdicts": assertion_reviews, "reviewer": reviewer, "source": ws.ui_review_source,
            "test_double": bool((d.get("call") or {}).get("test_double")), "at": _now(),
        }
        d["checks"]["semantic_support"] = semantic_record
        d["events"].append({"at": _now(), "event": "assertion_review_recorded",
                            "review": semantic_record})

    d["checks"]["human_decision"] = {
        "status": "recorded", "decision": decision, "reviewer": reviewer,
        "source": ws.ui_review_source, "basis_hash": expect_basis,
        "basis_rechecked_at_review": current_basis,
        "test_double": bool((d.get("call") or {}).get("test_double")),
        "withheld_count": withheld_count,
        "rejected_item_count": len(rejected_items) if partial_valid else None,
        "allow_partial": allow_partial is True,
        "allow_withheld": allow_withheld is True,
        "at": _now(),
        "note": "演练工作区仅产生演练资格" if ws.store.is_drill
        else "解释草稿复核记录，不自动产生发布资格或导出结论",
    }
    d["events"].append({"at": _now(), "event": "human_review_recorded"})
    save_draft(ws, d)
    return d


def draft_view(d: dict) -> dict:
    """页面/CLI 共用视图：清楚区分五种显示状态（未配置/替身/失败/真实/复用）。"""
    status = d.get("status")
    withheld_count, withheld_reasons = _withheld_summary(d)
    partial_valid, rejected_items = _partial_summary(d)
    material = _assertion_material(d)
    historical = status == DRAFT_GENERATED and d.get("presentation_contract") != REFERENCE_MEASURES_CONTRACT
    failure_status = (d.get("failure") or {}).get("status")
    # F-01：先判复用再判 generated，否则响应层 reused=True 永远被首版
    # status 遮蔽，页面详情只显示「真实模型生成的解释草稿」。只承认已生成
    # 草稿的复用，避免失败/取消草稿被误标成复用产物。
    if d.get("reused") and status == DRAFT_GENERATED:
        display = "复用历史产物（同一请求、依据与调用身份，未重复调用模型）"
        if (d.get("call") or {}).get("test_double"):
            display += "（测试替身，非正式）"
    elif historical:
        display = "历史解释草稿（缺少逐项数值绑定，请重新生成）"
    elif status == DRAFT_GENERATED and not d.get("items"):
        display = "仅有待核对的证据缺口（无可接受的解释项）"
    elif status == DRAFT_GENERATED:
        display = "真实模型生成的解释草稿" if not (d.get("call") or {}).get("test_double") \
            else "测试替身生成的解释草稿（非正式）"
        if d.get("validation_outcome") == "partial":
            display += "（部分内容已隔离）"
    elif status == DRAFT_STALE:
        display = "依据变化后失效的解释"
    elif status == DRAFT_FAILED and failure_status == "invalid_model_output" and answer_artifact.view(d):
        display = "模型完整回答（核验未通过，非正式）"
    elif status in (DRAFT_FAILED, DRAFT_CANCELLED, DRAFT_PENDING):
        display = {
            "routing_blocked": "成本/资格门禁拦截（未发起模型调用、费用 0）",
            "identity_conflict": "派发前身份核对失败（未发起模型调用、费用 0）",
            "dispatch_config_unresolved": "路由决定与配置核对失败（未发起模型调用、费用 0）",
            "budget_exceeded": "调用预算入口拦截（未发起模型调用、费用 0）",
            "evidence_rework": "证据不合格：不调用模型，回到取证/质检/澄清（外发 0 次）",
            "reuse_declared_but_not_found": "声明复用未命中，未改调模型（外发 0 次）",
            "scope_unresolved": "对象范围未通过代码校验（未回退整任务、未派发）",
            "cancelled": "请求已取消，迟到草稿未采纳（未产生可用解释项）",
            "unavailable": "模型未配置（未发起调用）",
        }.get(failure_status, "调用失败或尚未生成")
    else:
        display = "未知状态"
    return {
        "answer": answer_artifact.view(d),
        "draft_id": d.get("draft_id"), "task_id": d.get("task_id"),
        "status": status, "display_kind": display,
        "workspace_id": d.get("workspace_id"),
        "model_mode": d.get("model_mode"),
        "model_identity": d.get("model_identity"),
        "prompt_version": d.get("prompt_version"),
        "schema_version": d.get("schema_version"),
        "call_identity": d.get("call_identity"),
        "logical_generation_id": d.get("logical_generation_id"),
        "attempt_identity": d.get("attempt_identity"),
        "request_summary": d.get("request_summary"),
        "logical_request_id": d.get("logical_request_id"),
        "root_request_id": d.get("root_request_id"),
        "parent_request_id": d.get("parent_request_id"),
        "request_id": d.get("request_id"),
        "resolved_scope": d.get("resolved_scope"),
        "assignment": d.get("assignment"),
        "basis_hash": d.get("basis_hash"),
        "reused": d.get("reused"),
        # F-01：首版草稿的「被复用次数/最近复用时间」独立于本次 reused 标记，
        # 供历史列表展示复用含义，不把生成事实改写成复用事实。
        "reuse_count": d.get("reuse_count", 0),
        "last_reused_at": d.get("last_reused_at"),
        # 扣留视图只给数量与结构化原因，不把模型自由文本回吐到页面（4I 白名单口径）。
        "withheld_count": withheld_count,
        "withheld_reasons": withheld_reasons,
        "withheld_metadata_valid": withheld_count is not None,
        "validation_outcome": d.get("validation_outcome"),
        "rejected_items": rejected_items,
        "partial_metadata_valid": partial_valid,
        "assertion_review_status": "available" if material.valid else "unknown",
        "assertion_review_code": material.code,
        "assertion_review": _semantic_review_view(d) if status == DRAFT_GENERATED else None,
        "items": [] if historical or (status == DRAFT_GENERATED and not material.valid) else d.get("items", []),
        "gaps": [] if historical else d.get("gaps", []),
        "failure": d.get("failure"), "call": d.get("call"),
        "route": d.get("route"),
        "checks": d.get("checks", {}),
        "deterministic_template_note":
            "本任务另有确定性模板结论，与模型生成的解释草稿分别显示、分别复核",
        "drill_only": d.get("drill_only"),
    }
