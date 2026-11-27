"""Execute the validated operations available to a conversation."""
from __future__ import annotations

from datetime import date
import hashlib
import json
import time
import uuid
from urllib.parse import urlsplit

from ..errors import InvalidInput
from ..skills import Node, SkillRegistry, SkillSpec, Workflow, run


OPERATIONS = {
    "read_financial_disclosure": ("risk_review", "财报披露核对"),
    "analyze_financial_risk": ("risk_review", "财报风险线索"),
    "check_product_terms": ("wealth_edu", "产品条款核对"),
    "compare_financial_reports": ("invest_research", "两期财报比较"),
    "search_public_sources": ("shared", "搜索公开资料"),
    "fetch_public_source": ("shared", "读取已选公开资料"),
}


ROUTE_NODE = "chat.route"


def execute(service, conversation, plan, *, question, request_id, step, route=None, authority=None):
    """Run one business operation as a real two-node graph.

    ``chat.route`` is the routing node: it carries the decision that selected
    this operation (see ``chat_router.decide``). ``chat.<operation>`` is the
    business node and the only place a tool runs. The graph is what makes the
    receipt show *which node* handled the turn, instead of a single opaque step.
    """
    from .chat_router import GUARD_VERSION, authorize

    started = time.monotonic()
    operation = plan.get("skill") if isinstance(plan, dict) else None
    # 统一派发门禁：首次执行、失败后重试、取网页后重规划、自动 next_fetch 都经过 execute。
    # 前置条件：调用方必须传入 chat_router.decide 的路由；route=None 或旧格式路由
    # 不再按 operation 补一个放行路由，而是在任何业务工具运行前阻断。
    denial = authorize(route, operation)
    if denial is not None:
        return _blocked(operation, route, denial, step,
                        int((time.monotonic() - started) * 1000))
    line, name = OPERATIONS[operation]
    node = "chat." + operation
    external = operation in ("search_public_sources", "fetch_public_source")
    web_tool = ("deepseek.search" if operation == "search_public_sources" else "deepseek.fetch")
    registry = SkillRegistry()
    problem = None

    def route_handler(_):
        nonlocal problem
        # 图内再核一次：路由节点不放行时抛错，工作流引擎随即停止，业务节点不会运行。
        again = authorize(route, operation)
        if again is not None:
            problem = InvalidInput(again["message"])
            raise problem
        return {**route, "status": "ok", "operation": operation, "skill": name,
                "guard": {"version": GUARD_VERSION, "code": "allowed"}}

    def handler(_):
        nonlocal problem
        try:
            if external:
                request = str(uuid.uuid5(uuid.UUID(request_id), f"web:{step}"))
                # 冻结的联网授权来自首次 plan，重试/重规划/next_fetch 都复用同一记录。
                effective = authority if authority is not None else route.get("web_authority") if isinstance(route, dict) else None
                outcome = _web(service, conversation["id"], plan, question, request, effective)
                return {**outcome, "status": "partial" if outcome["web_result"].get("status") == "ok" else "needs_info"}
            if operation == "compare_financial_reports":
                outcome = _compare(service, conversation["id"], plan, question, request_id, step)
                state = "partial" if outcome["comparison_gaps"] else "ok"
                return {"status": state if outcome["comparison_records"] else "needs_info", **outcome}
            outcome = service._tools(conversation, plan)
            if operation == "check_product_terms":
                status = {"passed": "ok", "blocked": "blocked", "needs_info": "needs_info"}
                return {**outcome, "status": status[outcome["result"]["verdict"]]}
            if operation == "analyze_financial_risk":
                return {**outcome, "status": ("partial" if outcome.get("risk_gaps") else "ok")
                        if outcome.get("risk_claims") else "needs_info"}
            return {**outcome, "status": "ok" if outcome.get("facts") or outcome.get("calculations") else "needs_info"}
        except InvalidInput as exc:
            problem = exc
            raise

    registry.register(SkillSpec(ROUTE_NODE, "识别业务方向", line,
        "记录本轮为何走到该业务节点，供执行与回执核对", ("plan",), ("route",),
        side_effect="read", handler=route_handler, result_policy="status"))
    registry.register(SkillSpec(node, name, line,
        "执行当前会话中已校验的业务操作", (ROUTE_NODE,), ("observation",),
        tools=(web_tool,) if external else (),
        side_effect="external" if external else "read", handler=handler, result_policy="status"))
    graph = Workflow("wf." + node, name, line, ROUTE_NODE,
                     (Node(ROUTE_NODE), Node(node, needs=(ROUTE_NODE,))))
    report = run(graph, registry, {"plan": plan})
    outcome = report.outputs.get(node)
    error = str(problem) if problem else ("该步骤未完成，请核对资料后重试" if outcome is None else None)
    return outcome, report.as_dict(), error, _activity(operation, name, line, outcome,
                                                       int((time.monotonic() - started) * 1000), step)


def _blocked(operation, route, denial, step, ms):
    """路由门禁在派发前阻断：业务工具 0 次调用，返回与 execute 相同的四元组。

    回执合同单独标为路由门禁（chat-route-guard-v1），不冒充工作流引擎的运行记录；
    outcome 为 None，与其他未完成步骤一致，不会被当作工具结果投影。
    """
    known = isinstance(operation, str) and operation in OPERATIONS
    name = OPERATIONS[operation][1] if known else "未登记操作"
    suffix = operation if known else "unknown"
    steps = [
        {"seq": 1, "skill_id": ROUTE_NODE, "name": "识别业务方向", "status": "blocked",
         "reasons": [denial["code"]], "optional": False, "business_status": "blocked",
         "execution_status": "succeeded", "requires_confirmation": False},
        {"seq": 2, "skill_id": "chat." + suffix, "name": name, "status": "skipped",
         "reasons": ["路由门禁阻断，未执行"], "optional": False, "business_status": "blocked",
         "execution_status": "not_run", "requires_confirmation": False},
    ]
    receipt = {"contract": denial["version"], "wf_id": "wf.chat." + suffix, "status": "blocked",
               "status_semantics": "route_guard", "execution_status": "not_run",
               "business_status": "blocked", "delivery_status": "not_requested",
               "error": denial["message"], "steps": steps, "optional_failures": [],
               "outputs": {ROUTE_NODE: {"status": "blocked", "guard": denial,
                                        "route": dict(route) if isinstance(route, dict) else None}}}
    activity = {"seq": step, "operation": operation if known else None, "skill": name,
                "node": denial.get("business_line") or "unknown", "ms": ms, "status": "blocked",
                "items": [], "summary": "路由门禁阻断，未执行业务工具：" + denial["message"],
                "guard": {"code": denial["code"], "business_line": denial.get("business_line")}}
    return None, receipt, denial["message"], activity


def _activity(operation, name, line, outcome, ms, step):
    """Customer-visible trace of what the code actually did (not model narration)."""
    entry = {"seq": step, "operation": operation, "skill": name, "node": line,
             "ms": ms, "status": (outcome or {}).get("status", "failed"),
             "items": [], "summary": ""}
    if not isinstance(outcome, dict):
        entry["summary"] = "本次未取得可用结果"
        return entry
    if "web_result" in outcome:
        result = outcome["web_result"]
        data = result.get("data")
        if isinstance(data, list):
            entry["items"] = [{"title": row.get("title") or "未取得标题", "url": row.get("url")}
                              for row in data if row.get("url")][:5]
            entry["summary"] = f"检索到 {len(data)} 条候选"
        elif isinstance(data, dict):
            url = (result.get("payload") or {}).get("url") or data.get("url")
            entry["items"] = [{"title": data.get("title") or "未取得标题", "url": url}]
            entry["summary"] = "读取了 1 个网页"
        else:
            entry["summary"] = "本次没有取得可用网页资料"
    elif "comparison_records" in outcome:
        entry["summary"] = (f"{len(outcome['comparison_records'])} 条原值，"
                            f"{len(outcome.get('comparison_calculations') or [])} 项同比")
    elif "risk_claims" in outcome:
        entry["summary"] = f"{len(outcome['risk_claims'])} 条风险线索"
    elif "clauses" in outcome:
        entry["summary"] = f"{len(outcome['clauses'])} 条条款"
    elif "facts" in outcome:
        entry["summary"] = (f"{len(outcome.get('facts') or [])} 条披露值，"
                            f"{len(outcome.get('calculations') or [])} 项计算")
    else:
        entry["summary"] = "本次未取得可用结果"
    return entry


def _grounded_keyword(query, question):
    """检索词必须整段来自用户本条原话（按顺序出现在原话里）。

    这个校验的职责是**不让附件内容进入检索服务**，不是要求逐字节引用：
    实测模型会把「交通银行 2025 年第三季度报告」转写成
    「交通银行 2025 年第三季度报告 公开报道」，严格子串匹配因此误拒，
    还把「请写出关键词」的错误推给已经写清关键词的用户。
    顺序子序列判定接受这种转写；而附件里才有的数字（如 74,262）在原话中
    没有出现路径，仍会被拒。
    """
    compact_query = "".join(ch for ch in query if not ch.isspace())
    if len(compact_query) < 4:
        return False
    remaining = iter("".join(ch for ch in question if not ch.isspace()))
    return all(ch in remaining for ch in compact_query)


def _web(service, cid, plan, question, request, authority=None):
    from ..websearch import WebSearchService
    from .chat_search import (WebAuthorityError, build_search_query, require_fetch_authority)
    # 没有服务端冻结的授权时一律 fail-closed：旧提案不能靠当前 plan 临时造允许。
    if not isinstance(authority, dict):
        raise InvalidInput("本轮缺少联网授权记录，未发起联网请求。")
    try:
        if plan["skill"] == "search_public_sources":
            # 查询只由本条原话的授权片段经代码切分重建，plan.web_query 永不外发。
            query = build_search_query(plan, question, authority)
        else:
            require_fetch_authority(question, authority)
            declared = plan.get("web_intent")
            if declared is not None and declared != authority["web_intent"]:
                raise WebAuthorityError("web_intent_conflict",
                                        "本次读取的联网意图与本轮冻结授权冲突，未外发。")
    except WebAuthorityError as exc:
        raise InvalidInput(str(exc)) from None
    client = WebSearchService(service.app.db)
    followup = None
    if plan["skill"] == "search_public_sources":
        result = client.execute("search", {"request_id": request, "query": query, "count": 5})
        if result.get("status") == "ok":
            with service.connect() as db:
                db.execute("INSERT OR IGNORE INTO chat_web_search VALUES (?,?)", (cid, request))
            domains = {part.removeprefix("site:").lower().rstrip(".") for part in query.split()
                       if part.startswith("site:") and part != "site:"}
            if plan.get("fetch_after_search") is True and len(domains) == 1:
                domain = next(iter(domains))
                for row in result["data"]:
                    host = (urlsplit(row["url"]).hostname or "").lower()
                    if host == domain or host.endswith("." + domain):
                        followup = {"search_id": request, "candidate_id": row["candidate_id"]}
                        break
    else:
        search_id = plan.get("search_id")
        with service.connect() as db:
            row = db.execute("SELECT 1 FROM chat_web_search WHERE conversation_id=? AND request_id=?",
                             (cid, search_id)).fetchone()
        if row is None:
            raise InvalidInput("无法读取这条来源：请先在同一会话中搜索。")
        result = client.execute("fetch", {"request_id": request, "search_id": search_id,
                                          "candidate_id": plan.get("candidate_id")})
    return {"skill": "公开网页取证", "web_result": result, "next_fetch": followup}


def _compare(service, cid, plan, question, request_id, step):
    from ..errors import FactNotUsable
    from ..extract.persist import persist_report
    from ..numfmt import UNIT_LABEL
    from ..pdf.objects import PdfDocument
    from ..pdf.text import extract_page
    from ..research import ResearchContext
    from ..research_service import compute_pair, resolve_pair
    from ..service import Workspace
    from .document_evidence import read_financial_report

    ids = plan.get("report_attachment_ids", [])
    if len(ids) != 2 or len(set(ids)) != 2:
        raise InvalidInput("请指定两份不同报告期的 PDF 原件。")
    labels = {"revenue": "营业收入", "net_profit_parent": "归母净利润", "ocf": "经营现金流净额"}
    metric_codes = {"revenue": "revenue_ytd", "net_profit_parent": "net_profit_parent_ytd", "ocf": "ocf_ytd"}
    metrics = plan.get("comparison_metrics") or ["revenue"]
    if any(metric not in labels for metric in metrics) or len(set(metrics)) != len(metrics):
        raise InvalidInput("当前可比较营业收入、归母净利润与经营现金流，请为每项指定一次。")
    raws = []
    with service.connect() as db:
        for aid in ids:
            row = db.execute("SELECT name FROM attachment WHERE id=? AND conversation_id=?",
                             (aid, cid)).fetchone()
            if row is None:
                raise InvalidInput("两份可读原件必须来自此会话。旧附件请重新上传 PDF 原件。")
            raws.append((aid, row["name"], service.original_pdf(cid, aid)))
    reports = []
    for aid, name, data in raws:
        cover = extract_page(PdfDocument(data), 0).text
        identity, report, receipt = read_financial_report(data, name, cover)
        if identity is None:
            raise InvalidInput(f"「{name}」的公司或报告期无法从原件确认。")
        reports.append((identity, report, receipt["identity"], aid))
    reports.sort(key=lambda entry: entry[0].period_end, reverse=True)
    current, prior = (entry[0] for entry in reports)
    if (current.issuer_id, current.listing_id, current.report_type) != (
            prior.issuer_id, prior.listing_id, prior.report_type):
        raise InvalidInput("两份财报的公司或报告种类不同，无法计算同口径同比。")
    if (current.period_end.year != prior.period_end.year + 1
            or (current.period_end.month, current.period_end.day) != (prior.period_end.month, prior.period_end.day)):
        raise InvalidInput("请提供连续两年同一报告期的两份原件。")
    frameworks = {entry[2]["accounting_framework"] for entry in reports}
    if None in frameworks or len(frameworks) != 1:
        raise InvalidInput("两份财报未能确认同一会计准则，未计算独立同比。")
    root = service.path.with_suffix(".research")
    root.mkdir(exist_ok=True)
    run_id = uuid.uuid5(uuid.UUID(request_id), f"research:{step}")
    ws = Workspace(root / f"{run_id}.db")
    try:
        header = reports[0][2]
        task = ws.new_task(listing_market=header["market"], listing_code=header["code"], task_type="invest_research",
                           period_start=current.period_start, period_end=current.period_end,
                           report_type=current.report_type, focus=tuple(metrics), seed=str(run_id), data_asof=date.today())
        context = ResearchContext(task.task_id, 1, question, task.issuer_id, (current, prior),
                                  tuple(metric_codes[key] for key in metrics), task.data_asof)
        ws.store.research.save_context(context)
        basis = hashlib.sha256(json.dumps(context.as_dict(), sort_keys=True).encode()).hexdigest()
        revisions = []
        for identity, report, _, _ in reports:
            report.fields = [field for field in report.ok_fields
                             if field.want.period == "current_ytd" and field.want.field_code in metrics]
            persisted = persist_report(ws, task, report, report_identity=identity)
            revisions.append({field.want.field_code: (field, persisted.ref(field.want.code).revision)
                              for field in report.fields})
        records, calculations, gaps = [], [], []
        for metric in metrics:
            label = labels[metric]
            if any(metric not in entries for entries in revisions):
                gaps.append(f"{label}：至少一份原件没有取得可定位的本期累计值。")
                continue
            (cf, cur), (bf, bas) = (entries[metric] for entries in revisions)
            if not cur or not bas or cur.doc_id == bas.doc_id:
                gaps.append(f"{label}：该指标未绑定两份独立原件。")
                continue
            for prefix, item, field, (_, report, _, aid) in zip(("本期累计", "同期累计"),
                    (cur, bas), (cf, bf), reports):
                records.append({"label": prefix + label, "value": str(item.normalized_value),
                                "unit": UNIT_LABEL.get(item.unit_code, item.unit_code.value),
                                "period": [field.period.start.isoformat(), field.period.end.isoformat()],
                                "page": field.page, "table": field.table_title, "row": field.row_label,
                                "column": field.column_label, "original_value": field.raw_value_str,
                                "reference": item.fact_id, "evidence_id": item.evidence_id,
                                "attachment_id": aid, "file": report.file_name, "sha256": report.file_sha256})
            try:
                resolved = resolve_pair(ws, task, metric_code=metric_codes[metric], relation="same_period_last_year")
                if resolved.comparability != "comparable":
                    gaps.append(f"{label}：{'；'.join(resolved.reasons)}")
                    continue
                pair = resolved.to_pair(basis_hash=basis)
                ws.store.research.save_pair(pair, context_version=context.version)
                calc = compute_pair(ws, task, pair)
            except FactNotUsable:
                calc = None
            if calc is None or not calc.applied:
                gaps.append(f"{label}：两期原值已列出；可比性或正基期条件未满足，未计算同比。")
                continue
            calculations.append({"reference": calc.calc_id, "label": label + "同比（代码计算）",
                                 "value": str(calc.result), "unit": "%"})
        return {"skill": "两期投研", "comparison_records": records,
                "comparison_calculation": calculations[0] if calculations else None,
                "comparison_calculations": calculations, "comparison_gaps": gaps}
    finally:
        ws.close()
