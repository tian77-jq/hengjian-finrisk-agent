"""Bounded research operations shared by CLI and HTTP.

Mechanism references: FinRobot earnings pipeline (compute before narrative) and
Open Deep Research (explicit research brief). No upstream code is copied.
"""
from dataclasses import replace
from datetime import date
import base64
import hashlib
import json
import uuid

from . import api
from .domain import Task, ClaimRef
from .enums import PeriodType, ClaimType, RefKind, SupportStatus
from .errors import InvalidInput, VersionConflict
from .ids import task_id, issuer_id, listing_id
from .research import ReportIdentity, ResearchContext


def _task(ws, body, *, writing=True):
    task = ws.store.tasks.get(body["task_id"])
    if task.task_type != "invest_research":
        raise InvalidInput("必须选择投研任务")
    if writing and (type(body.get("expect_version")) is not int
                    or body["expect_version"] != task.version):
        raise InvalidInput("任务版本已变化或缺失，请刷新后重试")
    ctx = ws.store.research.latest_context(task.task_id)
    if ctx is None:
        raise InvalidInput("缺少研究上下文")
    return task, ctx


def create(ws, body):
    try:
        request_id = str(uuid.UUID(body["request_id"]))
        year, prior = body["current_year"], body["base_year"]
        if type(year) is not int or type(prior) is not int or year != prior + 1:
            raise ValueError("首版要求连续两年同一季度")
        if (year, prior) != (2026, 2025):
            raise ValueError("当前验证范围为交通银行 2025/2026 三季报")
        question = body["question"]
        if not isinstance(question, str) or not question.strip() or len(question) > 2000:
            raise ValueError("研究问题须为 1–2000 字符")
        if body.get("listing_code", "601328") != "601328":
            raise ValueError("当前仅支持列明的交通银行样本")
        asof = date.fromisoformat(body["data_asof"])
    except (KeyError, ValueError, TypeError) as exc:
        raise InvalidInput(str(exc)) from None
    tid = task_id("research:" + request_id)
    iss, listing = issuer_id(market="SSE", code="601328"), listing_id("SSE", "601328")
    identities = tuple(ReportIdentity(iss, listing, "q3", date(y, 1, 1), date(y, 9, 30), ())
                       for y in (year, prior))
    ctx = ResearchContext(tid, 1, question.strip(), iss, identities, ("revenue_ytd",), asof)
    task = Task(tid, "invest_research", iss, listing, date(year, 1, 1), date(year, 9, 30),
                PeriodType.DURATION_YTD, "q3", ("revenue",), asof, "created")
    try:
        old = ws.store.tasks.get(tid)
    except KeyError:
        old = None
    if old is not None:
        if ws.store.research.list_contexts(tid)[0] != ctx:
            raise InvalidInput("请求身份已绑定不同研究内容")
        return {**api.research_view(ws, old), "replayed": True}
    ws.store.tasks.create(task, research_context=ctx)
    ws.audit.write("research_created", task_id=tid, payload={"request_id": request_id})
    return api.research_view(ws, task)


def import_pdf(ws, body, *, retain_file=True, current_only=False):
    from .extract.pipeline import extract_report
    from .extract.persist import persist_report
    from .extract.spec import WANTS
    from .pdf.objects import PdfDocument
    from .pdf.text import extract_page
    task, ctx = _task(ws, body)
    try:
        encoded = body["pdf_base64"]
        if not isinstance(encoded, str) or len(encoded) > 900_000:
            raise ValueError("首版 PDF 上传限制 650KB")
        data = base64.b64decode(encoded, validate=True)
        year = body["report_year"]
        if type(year) is not int:
            raise ValueError("报告年份必须是整数")
    except (KeyError, ValueError, TypeError) as exc:
        raise InvalidInput(str(exc)) from None
    identity = next((i for i in ctx.report_identities if i.period_end.year == year), None)
    if identity is None:
        raise InvalidInput("报告期不在研究范围")
    doc = PdfDocument(data)
    cover = extract_page(doc, 0).text
    compact = "".join(cover.split())
    # Deliberately scoped sample identity rule; no filename/year inference.
    if not all(x in compact for x in ("交通银行", str(year), "季度")):
        raise InvalidInput("文件封面不符合当前样本身份规则，未确认报告身份")
    identity = replace(identity, status="confirmed_rule", source_identity_refs=("page=1;" + cover,))
    sha = hashlib.sha256(data).hexdigest()
    existing = ws.store.documents.find_by_sha(task.task_id, sha)
    if existing is not None:
        ws.import_document(task, file_sha256=sha, report_identity=identity)
        return {**api.research_view(ws, task), "replayed": True}
    allowed_periods = ("current_ytd",) if current_only else ("current_ytd", "prior_ytd")
    parsed = extract_report(data, file_name=f"{year}Q3.pdf", start=identity.period_start,
                            end=identity.period_end,
                            wants=tuple(w for w in WANTS if w.field_code == "revenue"
                                        and w.period in allowed_periods))
    persisted = persist_report(ws, task, parsed, report_identity=identity)
    file = None
    if retain_file:
        staged = ws.file_store.stage_bytes(data, kind="document", task_id=task.task_id)
        file = ws.file_store.commit(staged, kind="document", task_id=task.task_id)
    with ws.store.tx() as conn:
        if file is not None:
            conn.execute("UPDATE document SET file_id=? WHERE doc_id=? AND task_id=?",
                         (file["file_id"], persisted.document.doc_id, task.task_id))
        ws.store.tasks.bump(task.task_id, task.version)
    ws.audit.write("research_imported", task_id=task.task_id, payload={"sha256": sha})
    return {**api.research_view(ws, ws.store.tasks.get(task.task_id)),
            "field_results": [f.as_dict() for f in parsed.fields]}


def calculate(ws, body):
    from .research_service import resolve_pair, compute_pair
    task, ctx = _task(ws, body)
    from .research_service import document_scope_reasons
    gaps = document_scope_reasons(ws, task)
    if gaps:
        raise InvalidInput('；'.join(gaps))
    resolved = resolve_pair(ws, task, metric_code="revenue_ytd", relation="same_period_last_year")
    pair = resolved.to_pair(basis_hash=hashlib.sha256(json.dumps(ctx.as_dict(), sort_keys=True).encode()).hexdigest())
    existing_pairs = ws.store.research.list_pairs(task.task_id, context_version=ctx.version)
    if not any(p.current_ref == pair.current_ref and p.base_ref == pair.base_ref for p in existing_pairs):
        ws.store.research.save_pair(pair, context_version=ctx.version)
    calc = compute_pair(ws, task, pair)
    if not calc.applied:
        return {"status": "blocked", "reason": str(calc.reason)}
    refs = (ClaimRef(RefKind.CALC, calc.calc_id),
            ClaimRef(RefKind.FACT, pair.current_ref[0], pair.current_ref[1]),
            ClaimRef(RefKind.FACT, pair.base_ref[0], pair.base_ref[1]))
    text = (f"营业收入累计：{resolved.current.normalized_value} 对比 "
            f"{resolved.base.normalized_value} 百万元，"
            f"{task.period_end.year}年前三季度同比 {calc.result}%。")
    ws.add_claim(task, text=text, claim_type=ClaimType.NUMERIC, refs=refs,
                 support=SupportStatus.SUPPORTED, metric_code=f"RESEARCH:v{ctx.version}:REVENUE-YOY")
    ws.audit.write("research_calculated", task_id=task.task_id, payload={"calc_id": calc.calc_id})
    return {**api.research_view(ws, task), "calc_id": calc.calc_id, "result": str(calc.result)}


def review_explanation(ws, body):
    from . import explain
    from .domain import ModelMeta
    from .enums import ModelMode
    task, ctx = _task(ws, body)
    draft = explain.load_draft(ws, body["draft_id"])
    if draft is None or draft.get("task_id") != task.task_id:
        raise InvalidInput("草稿不属于研究任务")
    call = draft.get("call") or {}
    if call.get("test_double") and not ws.store.is_drill:
        raise InvalidInput("测试替身不能成为正式模型解释")
    reviewed = explain.record_review(
        ws, draft_id=body["draft_id"], decision=body["decision"],
        reviewer=str(body.get("reviewer") or "local-reviewer"),
        expect_basis=body["expect_basis"],
        assertion_reviews=body.get("assertion_reviews"), expect_assertions=body.get("expect_assertions", ""),
        allow_partial=body.get("allow_partial") is True, allow_withheld=body.get("allow_withheld") is True)
    if body["decision"] != "accept":
        return explain.draft_view(reviewed)
    if reviewed["checks"]["semantic_support"]["status"] != "reviewed_supported":
        raise InvalidInput("未通过逐断言语义复核，未纳入资料包")
    for index, item in enumerate(reviewed["items"]):
        refs = [ClaimRef(RefKind.FACT, fid, ws.effective_fact(task, fid).revision_no)
                for fid in item["fact_refs"]]
        refs += [ClaimRef(RefKind.CALC, cid) for cid in item["calc_refs"]]
        refs += [ClaimRef(RefKind.EVIDENCE, eid) for eid in item["evidence_refs"]]
        text = "\n".join([item["phenomenon"]] + [f"{k}：{v}" for k in (
            "possible_causes", "hypotheses", "insufficient", "cannot_conclude") for v in item[k]])
        claim = ws.add_claim(task, text=text, claim_type=ClaimType.QUALITATIVE,
                             refs=tuple(refs), support=SupportStatus.SUPPORTED,
                             seq=100 + index, metric_code=f"RESEARCH:v{ctx.version}:EXPLANATION",
                             model_meta=ModelMeta(model_id=str(call.get("model_identity") or ""),
                               mode=ModelMode.STUB if call.get("test_double") else ModelMode.REAL))
        from . import actions
        actions.review_claim(ws, task_id=task.task_id, claim_id=claim.claim_id, decision="accept",
                             expect_version=task.version, expect_basis=ws.basis_hash(claim),
                             reviewer=str(body.get("reviewer") or "local-reviewer"),
                             note="依据绑定的逐断言复核后纳入", idem_key=body["draft_id"] + ":" + item["item_id"])
    return explain.draft_view(reviewed)


OPERATIONS = {"create": create, "import": import_pdf, "calculate": calculate,
              "review-explanation": review_explanation}


def execute(ws, operation, body):
    if not isinstance(body, dict) or operation not in OPERATIONS:
        raise InvalidInput("未知研究操作")
    return OPERATIONS[operation](ws, body)
