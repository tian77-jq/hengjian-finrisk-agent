"""Conversation application contracts. All providers here are test doubles."""
import base64
import json
import threading
import uuid

import pytest

from finrisk.errors import InvalidInput
from finrisk.web.chat_service import ChatService, _reference_anchor
from finrisk.web.server import Workbench, make_server


def answer(reply="请把材料发给我，我帮你核对。", **kw):
    return {"reply": reply, "title": "产品材料核对",
            "skill": "none", "make_document": False,
            "requested_fact_ids": [],
            "product_json": "{}", "investor_json": "{}", **kw}


@pytest.fixture
def app(tmp_path):
    return Workbench(db=tmp_path / "product.db", out_dir=tmp_path / "out", requested_mode="normal", port=0)


def test_reference_anchor_keeps_only_user_statements_and_is_bounded():
    history = [
        {"role": "user", "text": "我投50万买R3产品"},
        {"role": "assistant", "text": "内部回执 blocked/contract 不能外泄"},
        {"role": "user", "text": "期限2年，稳健型"},
    ]
    anchor = _reference_anchor(history)
    assert anchor["version"] == "reference-anchor-v1"
    assert anchor["input_provenance"] == "user_stated"
    assert anchor["statements"] == ["我投50万买R3产品", "期限2年，稳健型"]
    assert all("blocked" not in s and "contract" not in s for s in anchor["statements"])

    assert _reference_anchor([]) is None
    assert _reference_anchor([{"role": "assistant", "text": "只有模型自评"}]) is None

    # 有界：极长历史不超上限，且保留最近陈述
    many = [{"role": "user", "text": "陈述%03d" % i + "x" * 400} for i in range(20)]
    bounded = _reference_anchor(many)
    assert sum(len(s) for s in bounded["statements"]) <= 1200
    assert len(bounded["statements"]) <= 8
    assert "陈述019" in bounded["statements"][-1]


def test_no_task_required_persistence_and_idempotency(app):
    calls = []
    def invoke(cid, messages):
        calls.append(messages)
        return answer(), {"status": "ok"}
    service = ChatService(app, invoke)
    cid = service.new()["conversation"]["id"]
    rid = str(uuid.uuid4())
    result = service.send(cid, "我想了解理财材料怎么看", rid)
    assert result["messages"][-1]["text"] == answer()["reply"]
    assert result["conversation"]["task_id"] is None
    assert json.loads(result["messages"][-1]["receipt"])["calls"]["test_double"]
    service.send(cid, "我想了解理财材料怎么看", rid)
    assert len(calls) == 1
    restored = ChatService(app).state(cid)
    assert len(restored["messages"]) == 2
    with pytest.raises(InvalidInput):
        service.send(cid, "不同内容", rid)


def test_later_unknown_reference_preserves_actual_financial_result(ws, task, sample, app):
    workbench = Workbench(db=ws.db_path, out_dir=app.out_dir, requested_mode="normal", port=0)
    selected = sample["revenue_ytd_2026"].fact_id
    turns = iter([answer(skill="read_financial_disclosure", requested_fact_ids=[selected], make_document=True),
                  # 未登记的名字（不在清单的 ID/序号/字段代码/中文标签里）仍按「编造引用」处理。
                  answer(skill="read_financial_disclosure", requested_fact_ids=["净利润率"], reply="不应采用这段草稿"),
                  # 第三步是失败后的收尾作答：必须由模型按已得结果说明未完成事项。
                  answer(reply="本期累计营业收入已核对；后续步骤未完成：指标无法识别，未采用草稿数字。")])
    service = ChatService(workbench, lambda *args: (next(turns), {}))
    cid = service.new()["conversation"]["id"]
    with service.connect() as db:
        db.execute("UPDATE conversation SET task_id=? WHERE id=?", (task.task_id, cid))
    view = service.send(cid, "只核对本期累计营业收入并整理资料", str(uuid.uuid4()))
    message = view["messages"][-1]
    assert message["status"] == "ok" and "后续步骤未完成" in message["text"]
    receipt = json.loads(message["receipt"])
    assert [step["status"] for step in receipt["workflow_receipts"]] == ["completed", "failed"]
    assert receipt["observation"]["numeric_records"][0]["reference"] == selected
    assert receipt["tool_calls_used"] == 1 and receipt["partial_delivery"]
    body = service.artifact(view["artifacts"][0]["id"])
    assert str(sample["revenue_ytd_2026"].normalized_value) in body
    assert "不应采用这段草稿" not in body


def test_later_narrower_scope_supersedes_broad_view_but_not_audit():
    from finrisk.web.chat_service import _delivery_observations

    def observation(*refs):
        return {"kind": "财报核验", "numeric_records": [
            {"reference": ref, "kind": "披露值"} for ref in refs
        ]}
    broad, refined, supplement = observation("revenue", "assets"), observation("revenue"), observation("cashflow")
    received = [broad, refined, supplement]
    assert _delivery_observations(received) == [refined, supplement]
    assert received == [broad, refined, supplement]


def test_research_dispatch_uses_two_bound_uploaded_originals(app):
    from pathlib import Path
    root = Path(__file__).resolve().parents[2] / "var/sources/files"
    turns = []
    service = ChatService(app, lambda *args: (turns.pop(0), {}))
    cid = service.new()["conversation"]["id"]
    ids = []
    for year, prefix in ((2026, "44"), (2025, "4a")):
        path = next((root / prefix).glob("*.pdf"))
        state = service.attach(cid, f"报告{year}.pdf", base64.b64encode(path.read_bytes()).decode())
        ids.append(next(a["id"] for a in state["attachments"] if a["name"] == f"报告{year}.pdf"))
    turns.extend([answer(skill="compare_financial_reports", report_attachment_ids=ids),
                  answer("已完成两期比较，详见依据。")])
    view = service.send(cid, "请比较两份独立财报的本期累计营业收入", str(uuid.uuid4()))
    message = view["messages"][-1]
    receipt = json.loads(message["receipt"])
    assert message["status"] == "ok", [step["error"] for step in receipt["workflow_receipts"]]
    assert view["conversation"]["line"] == "invest_research"
    obs = receipt["observation"]
    assert obs["comparison_calculation"]["value"] == "8.0182"
    assert len({item["sha256"] for item in obs["comparison_records"]}) == 2
    turns.extend([answer(skill="compare_financial_reports", report_attachment_ids=ids[::-1],
                         comparison_metrics=["revenue", "net_profit_parent", "ocf"]),
                  answer("已完成三项比较。")])
    result = service.send(cid, "再比较收入、归母净利润和经营现金流", str(uuid.uuid4()), expert="invest_research")
    observation = json.loads(result["messages"][-1]["receipt"])["observation"]
    assert [row["value"] for row in observation["comparison_calculations"]] == ["8.0182", "6.0977", "61.7495"]
    assert len(observation["comparison_records"]) == 6
    assert all(row["attachment_id"] in ids and row["page"] and row["column"]
               for row in observation["comparison_records"])
    wrong = service.new()["conversation"]["id"]
    turns.append(answer(skill="compare_financial_reports", report_attachment_ids=ids))
    blocked = service.send(wrong, "比较上面的两份财报", str(uuid.uuid4()))
    assert blocked["messages"][-1]["status"] == "failed"


def test_pdf_original_identity_risk_and_review_boundaries(app):
    from pathlib import Path
    from finrisk import actions, api
    from finrisk.web.chat_service import _observation_for_model

    sources = Path(__file__).resolve().parents[2] / "var/sources/files"
    original = next((sources / "44").glob("*.pdf")).read_bytes()
    alternate = next((sources / "4a").glob("*.pdf")).read_bytes()
    answers = []
    service = ChatService(app, lambda *args: (answers.pop(0), {}))
    cid = service.new()["conversation"]["id"]
    for title, data in (("原件", original), ("改名且多一个字节", original + b"\n"), ("另一版式", alternate)):
        state = service.attach(cid, title + ".pdf", base64.b64encode(data).decode())
    exact, different, other = state["attachments"]
    assert exact["sha256"] != different["sha256"]
    assert service.original_pdf(cid, different["id"]) == original + b"\n"
    first, second, third = (item["document_evidence"] for item in (exact, different, other))
    assert first["identity"] == second["identity"]
    assert first["identity"]["period_end"] != third["identity"]["period_end"]
    assert first["fields"] == second["fields"]
    assets = next(field for field in third["fields"] if field["code"] == "assets_end_2026")
    assert (assets["page"], assets["raw_value_str"]) == (2, "15,499,783")
    debt = next(field for field in first["fields"] if field["code"] == "liabilities_end")
    assert (debt["page"], debt["raw_value_str"], debt["column_no"], debt["unit"]) == (10, "15,150,517", 1, "CNY_MM")
    assert debt["row_no"] and debt["table_title"].startswith("合并资产负债表")
    assert first["facts"]["liabilities_end"]["evidence"] != first["facts"]["liabilities_begin"]["evidence"]
    assert not state["conversation"]["task_id"]
    answers.extend([answer(skill="analyze_financial_risk", attachment_id=different["id"], risk_groups=[
                        "M-RISK-CASH-PROFIT", "M-RISK-REV-PROFIT", "M-RISK-ASSET-DEBT"]),
                    answer("三组财务线索见依据。")])
    state = service.send(cid, "请看新原件的风险线索", str(uuid.uuid4()), expert="risk_review")
    receipt = json.loads(state["messages"][-1]["receipt"])
    bundle = receipt["presentation"]["risk_reviews"][0]
    assert len(bundle["claims"]) == 3
    assert bundle["attachment_id"] == different["id"]
    wire = _observation_for_model(receipt["observation"])
    assert "risk_review" not in wire and "col_no" not in str(wire)
    tables = [block for block in receipt["presentation"]["blocks"] if block["kind"] == "table"]
    locations = {row[1][0]["text"]: row[-1][0]["text"] for row in tables[0]["rows"]}
    assert locations["15,150,517"].endswith("列 1")
    assert locations["14,268,106"].endswith("列 2")
    ws = app.workspace()
    try:
        task = ws.store.tasks.get(bundle["task_id"])
        assert api.export_preview(ws, task, "formal")["included"] == []
        first_claim, second_claim = bundle["claims"][:2]
        for row, decision in ((first_claim, "accept"), (second_claim, "reject")):
            actions.review_claim(ws, task_id=task.task_id, claim_id=row["claim_id"], decision=decision,
                                 expect_version=bundle["task_version"], expect_basis=row["basis"],
                                 reviewer="测试复核人", idem_key=str(uuid.uuid4()))
        included = api.export_preview(ws, task, "formal")["included"]
        assert [row["claim_id"] for row in included] == [first_claim["claim_id"]]
    finally:
        ws.close()
    answers.append(answer(skill="compare_financial_reports", report_attachment_ids=[exact["id"], different["id"]]))
    blocked = service.send(cid, "请比较这两个文件", str(uuid.uuid4()), expert="invest_research")
    assert blocked["messages"][-1]["status"] == "failed"


def test_document_terms_keep_raw_clause_conflicts_and_override_unbound_model_values(app):
    contents = ("产品名称：核验样例理财\n产品代码：CASE42\n发行机构：测试有限责任公司\n产品类型：债券型\n"
                "销售风险等级：R2\n成立日期：2025-04-25\n开放频率：每周\n锁定期：90天\n"
                "管理费：0.10%（年化）\n托管费：0.02%（年化）\n托管费：0.03%（年化）\n"
                "产品管理人对本理财产品的内部风险评级结果为PR3（供参考）\n"
                "认购费：本产品不收取认购费。\n业绩比较基准：无业绩比较基准")
    answers = [answer(skill="check_product_terms", product_json='{"risk_rating":"R5","fees":{"custody_fee":9}}'),
               answer("条款已核对，冲突候选见原文。")]
    service = ChatService(app, lambda *args: (answers.pop(0), {}))
    cid = service.new()["conversation"]["id"]
    state = service.attach(cid, "条款.txt", base64.b64encode(contents.encode()).decode())
    terms = state["attachments"][0]["document_evidence"]["product_terms"]
    assert terms["product"]["lockup_days"] == 90
    assert terms["product"]["fees"] == {"management_fee": "0.10", "subscription_fee": "0"}
    manager = next(clause for clause in terms["clauses"] if clause["key"] == "manager_rating")
    assert manager["sources"][0]["value"] == "PR3" and "manager_rating" not in terms["product"]
    custody = next(clause for clause in terms["clauses"] if clause["key"] == "custody_fee")
    assert custody["status"] == "conflict" and len(custody["sources"]) == 2
    state = service.send(cid, "按说明书检查条款", str(uuid.uuid4()), expert="wealth_edu")
    tools = json.loads(state["messages"][-1]["receipt"])["tools"]
    assert tools["inputs"]["product"]["risk_rating"] == "R2"
    assert "custody_fee" not in tools["inputs"]["product"]["fees"]


def test_chat_web_uses_same_conversation_search_and_public_query(app, monkeypatch):
    from finrisk.websearch import WebSearchService
    observed = []

    def execute(self, verb, body):
        observed.append((verb, body))
        rows = [{"candidate_id": "WEB-one", "title": "公开候选", "url": "https://example.test/report"}]
        return {"status": "ok", "request_id": body["request_id"], "data": rows if verb == "search" else {
            "title": "打开网页", "content": "这是候选片段"}, "payload": {"url": "https://example.test/report"}}

    monkeypatch.setattr(WebSearchService, "execute", execute)
    text = "请联网查找：交通银行 年报"
    def invoke(cid, messages):
        if not observed:
            return answer(skill="search_public_sources", web_query="仅展示，不得发送",
                          web_intent="required", web_authorization_span={"start": 0, "end": text.index("：")},
                          web_query_spans=[{"start": text.index("交通银行"), "end": len(text)}]), {}
        if len(observed) == 1:
            return answer(skill="fetch_public_source", search_id=observed[0][1]["request_id"], candidate_id="WEB-one"), {}
        return answer("取得网页候选，尚未核对原件。"), {}

    service = ChatService(app, invoke)
    cid = service.new()["conversation"]["id"]
    result = service.send(cid, text, str(uuid.uuid4()))
    audit = json.loads(result["messages"][-1]["receipt"])
    assert [op for op, _ in observed] == ["search", "fetch"]
    assert observed[0][1]["query"] == "交通银行 年报"
    assert audit["observations"][-1]["web_excerpt"]["title"] == "打开网页"
    other = service.new()["conversation"]["id"]
    first_search = observed[0][1]["request_id"]
    fetch_text = "读这个来源"
    fetch = dict(skill="fetch_public_source", search_id=first_search, candidate_id="WEB-one",
                 web_intent="required", web_authorization_span={"start": 0, "end": len(fetch_text)})
    service.invoke_override = lambda *args: (answer(**fetch), {})
    message = service.send(other, fetch_text, str(uuid.uuid4()))["messages"][-1]
    assert message["status"] == "failed" and "同一会话" in message["text"]

    bad_query_text = "请联网找公开文件"
    service.invoke_override = lambda *args: (answer(
        skill="search_public_sources", web_query="不是本轮原话", web_intent="required",
        web_authorization_span={"start": 0, "end": 4},
        web_query_spans=[{"start": 4, "end": len(bad_query_text) + 1}]), {})
    assert service.send(other, bad_query_text, str(uuid.uuid4()))["messages"][-1]["status"] == "failed"
    assert len(observed) == 2

    # The model can no longer request a fetch while contradicting its frozen authorization.
    start = {"skill": "search_public_sources", "web_intent": "required",
             "web_authorization_span": {"start": 0, "end": text.index("：")},
             "web_query_spans": [{"start": text.index("交通银行"), "end": len(text)}]}
    plans = iter([answer(**start), answer(**{**fetch, "web_intent": "forbidden"}),
                  answer("已保留候选，未读取来源。")])
    service.invoke_override = lambda *args: (next(plans), {})
    state = service.send(cid, text, str(uuid.uuid4()))
    audit = json.loads(state["messages"][-1]["receipt"])
    assert [op for op, _ in observed] == ["search", "fetch", "search"]
    assert "联网意图" in audit["tool_failures"][-1]["error"]
    assert audit["observations"][0]["web_candidates"][0]["title"] == "公开候选"


def test_explicit_site_filter_enables_code_selected_fetch(app, monkeypatch):
    from finrisk.websearch import WebSearchService
    observed = []

    def execute(self, verb, body):
        observed.append((verb, body))
        return {"status": "ok", "request_id": body["request_id"],
                "payload": {"url": "https://official.test/article"},
                "data": ([
                    {"candidate_id": "wrong", "url": "https://official.test.example/article"},
                    {"candidate_id": "match", "url": "https://www.official.test/article"},
                ] if verb == "search" else {"title": "网页候选", "content": "候选正文"})}

    monkeypatch.setattr(WebSearchService, "execute", execute)
    text = "请搜索并打开一条：年报 site:official.test"
    plans = iter([answer(skill="search_public_sources", web_intent="required", fetch_after_search=True,
                         web_authorization_span={"start": 0, "end": text.index("：")},
                         web_query_spans=[{"start": text.index("年报"), "end": len(text)}]),
                  answer("已读取一条来源。")])
    service = ChatService(app, lambda *args: (next(plans), {}))
    cid = service.new()["conversation"]["id"]
    result = service.send(cid, text, str(uuid.uuid4()))
    receipt = json.loads(result["messages"][-1]["receipt"])
    assert [verb for verb, _ in observed] == ["search", "fetch"]
    assert observed[1][1]["candidate_id"] == "match"
    assert receipt["tool_calls_used"] == 2
    assert receipt["observation"]["web_excerpt"]["title"] == "网页候选"


def test_search_dedup_keeps_span_order_and_ignores_display_text(app, monkeypatch):
    from finrisk.websearch import WebSearchService

    text = "请搜索交通银行2025年报"
    company = {"start": text.index("交通银行"), "end": text.index("2025")}
    report = {"start": text.index("2025"), "end": len(text)}
    shared = {"skill": "search_public_sources", "web_intent": "required",
              "web_authorization_span": {"start": 0, "end": 3}}
    plans = iter([
        answer(**shared, web_query_spans=[company, report], web_query="展示甲"),
        answer(**shared, web_query_spans=[report, company], web_query="展示乙"),
        answer(**shared, web_query_spans=[report, company], web_query="展示丙"),
    ])
    queries = []

    def execute(self, operation, payload):
        assert operation == "search"
        queries.append(payload["query"])
        return {"status": "ok", "request_id": payload["request_id"], "data": []}

    monkeypatch.setattr(WebSearchService, "execute", execute)
    service = ChatService(app, lambda *args: (next(plans), {}))
    cid = service.new()["conversation"]["id"]
    state = service.send(cid, text, str(uuid.uuid4()))
    receipt = json.loads(state["messages"][-1]["receipt"])
    assert queries == ["交通银行 2025年报", "2025年报 交通银行"]
    assert receipt["duplicate_tool_request"] is True


@pytest.mark.parametrize("corrected", [True, False])
def test_required_search_repairs_a_split_year_once(app, monkeypatch, corrected):
    from finrisk.websearch import WebSearchService

    text = "请搜索交通银行2025年第三季度报告"
    company = text.index("交通银行")
    year = text.index("2025")
    base = {"skill": "search_public_sources", "web_intent": "required",
            "web_authorization_span": {"start": 0, "end": 3}}
    broken = answer(**base, web_query_spans=[{"start": company, "end": year + 2}])
    repair = {"web_query_quotes": ["交通银行2025年第三季度报告" if corrected else "交通银行20"]}
    queue = iter([broken, repair, answer("已返回候选。")])
    model_calls, web = [], []

    def invoke(cid, messages):
        model_calls.append(messages)
        return next(queue), {}

    def execute(self, operation, payload):
        web.append((operation, payload["query"]))
        return {"status": "ok", "request_id": payload["request_id"], "data": []}

    monkeypatch.setattr(WebSearchService, "execute", execute)
    service = ChatService(app, invoke)
    cid = service.new()["conversation"]["id"]
    result = service.send(cid, text, str(uuid.uuid4()))
    last = result["messages"][-1]
    audit = json.loads(last["receipt"])
    assert len(model_calls) == (3 if corrected else 2)
    assert audit["web_repair"]["trigger"] == "web_query_number_split"
    # Small correction input: instruction + data only, no history or attachments.
    assert len(model_calls[1]) == 2
    assert json.loads(model_calls[1][-1]["content"])["original_user_text"] == text
    if corrected:
        assert web == [("search", "交通银行2025年第三季度报告")]
        assert last["status"] == "ok"
    else:
        assert web == [] and last["status"] == "failed"
        assert audit["web_repair"]["reason_code"] == "web_query_number_split"


@pytest.mark.parametrize("payload, searched", [
    ({"web_query_quotes": ["交通银行 2025 年第三季度报告"]}, True),
    # Attempts to change tool, fetch and authorization are dropped by the contract.
    ({"web_query_quotes": ["交通银行 2025 年第三季度报告"], "skill": "fetch_public_source",
      "fetch_after_search": True, "web_intent": "allowed",
      "web_authorization_quote": "把找到的标题和链接列出来"}, True),
    # The model drops "的" a second time: exact location fails, zero dispatch.
    ({"web_query_quotes": ["交通银行 2025 年第三季度报告 公开报道"]}, False),
])
def test_required_search_quote_repair_uses_small_contract_once(app, monkeypatch, payload, searched):
    from finrisk.modeladapter import ModelResult
    from finrisk.web.chat_search import bind_web_authority
    from finrisk.web.chat_service import WEB_QUERY_REPAIR_CONTRACT
    from finrisk.websearch import WebSearchService

    monkeypatch.setenv("FINRISK_CHAT_TOOL_CALLS", "1")
    text = "请联网搜索交通银行 2025 年第三季度报告的公开报道，把找到的标题和链接列出来。"
    dropped = "交通银行 2025 年第三季度报告 公开报道"
    assert dropped not in text  # the model's first quote removed "的"
    proposal = {"skill": "search_public_sources", "web_intent": "required",
                "web_authorization_quote": "请联网搜索", "web_query_quotes": [dropped]}

    def repair(req):
        return ModelResult(req.request_id, "ok", test_double=True,
                           raw_text=json.dumps(payload, ensure_ascii=False))

    calls = _stub_model(monkeypatch, [lambda req: _ok(req, **proposal), repair,
                                      lambda req: _ok(req, reply="候选链接如下，期间与支持待核对。")])
    ops = []

    def execute(self, operation, body):
        ops.append((operation, body.get("query")))
        return {"status": "ok", "request_id": body["request_id"], "data": [
            {"title": "候选", "url": "https://example.com/r", "candidate_id": "fixture"}]}

    monkeypatch.setattr(WebSearchService, "execute", execute)
    service = ChatService(app)
    cid = service.new()["conversation"]["id"]
    result = service.send(cid, text, str(uuid.uuid4()), "risk_review")
    message = result["messages"][-1]
    receipt = json.loads(message["receipt"])

    repairs = [req for req in calls if req.schema_version == WEB_QUERY_REPAIR_CONTRACT[0]]
    assert len(repairs) == 1
    assert repairs[0].response_schema == WEB_QUERY_REPAIR_CONTRACT[1]
    assert len(repairs[0].messages) == 3  # schema + instruction + data
    assert json.loads(repairs[0].messages[-1]["content"]) == {
        "original_user_text": text, "rejected_fragments": [dropped],
        "rejection_reason": "web_quote_not_found"}
    frozen = bind_web_authority({"web_intent": "required",
                                 "web_authorization_quote": "请联网搜索"}, text)
    assert receipt["web_authority"] == frozen
    assert receipt["web_repair"]["trigger"] == "web_quote_not_found"
    assert "required_web_repair" in receipt["calls"]
    if searched:
        assert ops == [("search", "交通银行 2025 年第三季度报告")]
        assert message["status"] == "ok"
        assert receipt["web_repair"]["status"] == "search_plan_ready"
    else:
        assert ops == [] and message["status"] == "failed"
        assert receipt["web_repair"]["status"] == "invalid_search_plan"
        assert receipt["web_repair"]["reason_code"] == "web_quote_not_found"


@pytest.mark.parametrize("query_quote", ["甲银行2027年第三季度报告", "附件里的乙银行2026年报"])
def test_search_exact_quote_at_entry_and_answer_contract(app, monkeypatch, query_quote):
    from finrisk.websearch import WebSearchService

    monkeypatch.setenv("FINRISK_CHAT_TOOL_CALLS", "1")
    question = "📄请联网搜索甲银行2027年第三季度报告的公开报道。"
    proposal = {"skill": "search_public_sources", "web_intent": "required",
                "web_authorization_quote": "请联网搜索", "web_query_quotes": [query_quote]}
    calls = _stub_model(monkeypatch, [
        lambda req: _ok(req, **proposal),
        lambda req: _ok(req, reply="这里是候选链接，期间及支持待核对。"),
    ])
    searches = []

    def execute(self, operation, payload):
        searches.append((operation, payload["query"]))
        return {"status": "ok", "request_id": payload["request_id"], "data": [
            {"title": "候选财报", "url": "https://example.com/filing", "candidate_id": "fixture"}]}

    monkeypatch.setattr(WebSearchService, "execute", execute)
    service = ChatService(app)
    cid = service.new()["conversation"]["id"]
    result = service.send(cid, question, str(uuid.uuid4()), "risk_review")
    message = result["messages"][-1]
    receipt = json.loads(message["receipt"])
    if "甲银行" in query_quote:
        assert searches == [("search", "甲银行2027年第三季度报告")]
        assert message["status"] == "ok" and not receipt.get("partial_delivery")
        assert calls[1].schema_version == "chat-answer-v1"
        assert "https://example.com/filing" in json.dumps(receipt["presentation"]["sources"])
        assert [step["skill_id"] for step in receipt["workflow_receipts"][0]["steps"]] == [
            "chat.route", "chat.search_public_sources"]
    else:
        assert searches == [] and message["status"] == "failed"


def test_multiturn_and_conversation_isolation(app):
    calls = []
    def invoke(cid, messages):
        calls.append(messages)
        return answer("已收到本轮条件"), {}
    service = ChatService(app, invoke)
    a = service.new()["conversation"]["id"]
    b = service.new()["conversation"]["id"]
    service.send(a, "我的风险承受能力是C1", str(uuid.uuid4()))
    service.send(a, "更正为C2", str(uuid.uuid4()))
    assert any(m["content"] == "我的风险承受能力是C1" for m in calls[-1])
    service.send(b, "新问题", str(uuid.uuid4()))
    assert not any("风险承受能力是C1" in m["content"] for m in calls[-1])
    assert len(service.state(a)["messages"]) == 4


def test_artifact_escaped_not_formal_report(app):
    service = ChatService(app, lambda c,m: (answer("<script>alert(1)</script>", make_document=True), {}))
    cid = service.new()["conversation"]["id"]
    result = service.send(cid, "整理成文档", str(uuid.uuid4()))
    artifact = result["artifacts"][0]
    body = service.artifact(artifact["id"])
    assert "&lt;script&gt;" in body and "<script>" not in body
    assert artifact["qualification"] == "working_note"
    assert "待核实" in body
    ws = app.workspace()
    try:
        assert ws.store.conn.execute("SELECT COUNT(*) FROM report_snapshot").fetchone()[0] == 0
    finally:
        ws.close()


def test_failed_call_terminal_no_fake_artifact(app):
    def fail(*args):
        raise InvalidInput("回答服务未启用")
    service = ChatService(app, fail)
    cid = service.new()["conversation"]["id"]
    result = service.send(cid, "做个报告", str(uuid.uuid4()))
    assert result["messages"][-1]["status"] == "failed"
    assert not result["artifacts"]
    with service.connect() as db:
        assert db.execute("SELECT status FROM request").fetchone()[0] == "failed"


def test_wealth_skill_executes_code_then_model_explains(app):
    messages = []
    def invoke(cid, msgs):
        messages.append(msgs[:])
        return (answer("需要关注风险承受能力。", skill="check_product_terms", product_json='{"risk_rating":"R5"}',
                       investor_json='{"tolerance":"C1","horizon_years":2,"liquidity_need":"low","experience_years":3}') if len(messages) == 1
                else answer("C1与R5不匹配，不能当成适合你的产品。", make_document=True)), {}
    service = ChatService(app, invoke)
    cid = service.new()["conversation"]["id"]
    result = service.send(cid, "我C1、计划持有2年、流动性需求低、有3年经验，材料上标R5", str(uuid.uuid4()))
    receipt = json.loads(result["messages"][-1]["receipt"])
    tools = receipt["tools"]
    assert tools["result"]["suitability"]["verdict"] == "mismatch"
    assert tools["input_status"] == "model_extracted_unconfirmed"
    assert len(messages) == 2 and result["artifacts"]
    wire = json.loads(messages[-1][-1]["content"].split("：", 1)[1])
    assert wire == receipt["observation"]
    assert "contract" not in wire and "result" not in wire and "inputs" not in wire
    assert wire["numeric_records"] == [] and "尚未" in wire["input_provenance"]
    assert any("高于" in finding["text"] for finding in wire["findings"])


def test_partial_wealth_profile_keeps_established_conflict_and_later_correction(app):
    plans = iter((
        answer(skill="check_product_terms", product_json='{"risk_rating":"R5"}',
               investor_json='{"tolerance":"C1"}'),
        answer(skill="check_product_terms", product_json='{"risk_rating":"R5"}',
               investor_json='{"tolerance":"C5","horizon_years":2,"liquidity_need":"low"}'),
    ))
    def invoke(cid, messages):
        if messages[-1]["content"].startswith("以下是本次核对结果"):
            return answer("请查看核对依据"), {}
        return next(plans), {}

    service = ChatService(app, invoke)
    cid = service.new()["conversation"]["id"]
    first = service.send(cid, "我的等级C1，产品R5", str(uuid.uuid4()), "wealth_edu")
    first_result = json.loads(first["messages"][-1]["receipt"])["observation"]
    assert any("R5 高于投资者承受能力 C1" in item["text"] for item in first_result["findings"])
    assert any("投资期限未填" in gap for gap in first_result["missing_information"])
    assert "请补充产品类型。" in first_result["missing_information"]
    assert "请补充开放规则。" in first_result["missing_information"]
    assert "money_market" not in json.dumps(first_result) and "low/medium/high" not in json.dumps(first_result)
    later = service.send(cid, "更正为C5，期限2年，流动性需求低", str(uuid.uuid4()), "wealth_edu")
    later_result = json.loads(later["messages"][-1]["receipt"])["observation"]
    assert later_result["suitability"] == "条件不足，适当性暂无法判断"
    assert any("投资经验年限缺失" in gap for gap in later_result["missing_information"])
    assert not any("高于投资者承受能力" in item["text"] for item in later_result["findings"])


def test_wealth_correction_reuses_eligible_fields_after_reopen(app):
    first_id = str(uuid.uuid4())
    second_id = str(uuid.uuid4())
    plans = iter((
        answer(skill="check_product_terms", product_json='{"risk_rating":"R5","lockup_days":90}',
               investor_json='{"tolerance":"C1","horizon_years":2,"liquidity_need":"high","experience_years":2}'),
        answer("初次核对。"),
        answer(skill="check_product_terms", wealth_base_ref="WLT-" + first_id,
               investor_json='{"tolerance":"C5"}'),
        answer(skill="check_product_terms", product_json='{"lockup_days":0}',
               investor_json='{"tolerance":"C1"}'),
    ))
    prompts = []

    def invoke(cid, messages):
        prompts.append(messages)
        return next(plans), {}

    service = ChatService(app, invoke)
    cid = service.new()["conversation"]["id"]
    service.send(cid, "材料 R5，锁定 90 天；本人 C1，期限 2 年，流动性高，经验 2 年。", first_id)
    restored = ChatService(app, invoke)
    result = restored.send(cid, "风险承受能力更正为 C5，其余不变。", second_id)
    message = result["messages"][-1]
    audit = json.loads(message["receipt"])
    assert message["status"] == "ok"
    assert audit["tools"]["inputs"]["investor"] == {
        "tolerance": "C5", "horizon_years": 2, "liquidity_need": "high", "experience_years": 2}
    assert audit["tools"]["inputs"]["product"] == {"risk_rating": "R5", "lockup_days": 90}
    assert audit["tools"]["result"]["suitability"]["gaps"] == []
    assert {r["code"] for r in audit["tools"]["result"]["suitability"]["reasons"]} == {
        "suitability.liquidity_conflict"}
    assert audit["wealth_context"]["origins"]["investor_json"]["horizon_years"] == first_id
    assert audit["wealth_context"]["origins"]["investor_json"]["tolerance"] == second_id
    assert audit["observation"]["review_conditions"]["投资期限（年）"] == 2
    assert audit["observation"]["review_conditions"]["投资经验（年）"] == 2
    assert any("WLT-" + first_id in row["content"] for row in prompts[2])
    assert restored.send(cid, "风险承受能力更正为 C5，其余不变。", second_id) == result
    assert len(prompts) == 4


@pytest.mark.parametrize("boundary", ["new_product", "other_chat", "new_attachment", "stale_ref"])
def test_wealth_older_or_unrelated_conditions_cannot_be_reused(app, boundary):
    first_id = str(uuid.uuid4())
    plans = [
        answer(skill="check_product_terms", product_json='{"product_code":"OLD01","risk_rating":"R5","lockup_days":90}',
               investor_json='{"tolerance":"C1","horizon_years":2,"liquidity_need":"high"}'),
        answer("初次核对。"),
    ]
    service = ChatService(app, lambda *args: (plans.pop(0), {}))
    cid = service.new()["conversation"]["id"]
    initial = service.send(cid, "核对 OLD01 的条款", first_id)
    reference = json.loads(initial["messages"][-1]["receipt"])["wealth_context"]["ref"]
    if boundary == "new_attachment":
        service.attach(cid, "新条款.txt", base64.b64encode(b"other product").decode())
    elif boundary == "other_chat":
        cid = service.new()["conversation"]["id"]
    elif boundary == "stale_ref":
        reference = "WLT-" + str(uuid.uuid4())
    plans.append(answer(skill="check_product_terms", wealth_base_ref=reference,
                        product_json='{"product_code":"NEW02"}' if boundary == "new_product" else "{}",
                        investor_json='{"tolerance":"C5"}'))
    rejected = service.send(cid, "尝试用旧条件", str(uuid.uuid4()))
    message = rejected["messages"][-1]
    audit = json.loads(message["receipt"])
    assert message["status"] == "failed"
    assert "wealth_context" not in audit and "tools" not in audit
    assert not plans
    plans.extend([answer(skill="check_product_terms", product_json='{"product_code":"NEW02","risk_rating":"R3"}'),
                  answer("新产品核对。")])
    fresh = service.send(cid, "另核对 NEW02，不沿用之前条件", str(uuid.uuid4()))
    audit = json.loads(fresh["messages"][-1]["receipt"])
    assert audit["tools"]["inputs"]["investor"] == {}
    assert "lockup_days" not in audit["tools"]["inputs"]["product"]
    assert audit["wealth_context"]["base_ref"] is None


def test_continuation_null_withdraws_one_condition_without_replacing_others(app):
    first_id = str(uuid.uuid4())
    plans = iter((
        answer(skill="check_product_terms", product_json='{"risk_rating":"R5"}',
               investor_json='{"tolerance":"C5","horizon_years":2,"liquidity_need":"low","experience_years":2}'),
        answer("首轮核对。"),
        answer(skill="check_product_terms", wealth_base_ref="WLT-" + first_id, investor_json='{"horizon_years":null}'),
        answer("已重新核对。"),
    ))
    service = ChatService(app, lambda *args: (next(plans), {}))
    cid = service.new()["conversation"]["id"]
    service.send(cid, "期限两年，核对材料", first_id)
    revised = service.send(cid, "撤回之前给的期限，经验不变", str(uuid.uuid4()))
    wealth = json.loads(revised["messages"][-1]["receipt"])["tools"]
    assert wealth["inputs"]["investor"]["horizon_years"] is None
    assert wealth["inputs"]["investor"]["experience_years"] == 2
    assert "投资期限未填" in wealth["result"]["suitability"]["gaps"]


def test_attachments_validate_and_bound_to_conversation(app):
    service = ChatService(app)
    a = service.new()["conversation"]["id"]
    b = service.new()["conversation"]["id"]
    service.attach(a, "产品.txt", base64.b64encode("风险等级R4".encode()).decode())
    assert service.state(a)["attachments"][0]["name"] == "产品.txt"
    assert not service.state(b)["attachments"]
    with pytest.raises(InvalidInput):
        service.attach(a, "bad.exe", "YQ==")


def test_wire_contract_is_delivered_and_rejected_raw_output_retained(app, monkeypatch):
    from types import SimpleNamespace
    from finrisk import routing, modeladapter
    from finrisk.modelconfig import ModelConfig
    cfg = ModelConfig(mode="stub", provider="deepseek/direct", model_id="deepseek-flash", role="deepseek")
    captured = []
    class Runtime:
        def __init__(self, *args, **kw): pass
        def invoke(self, req):
            captured.append(req)
            raw = json.dumps(answer(skill="invented_skill"))
            return modeladapter.ModelResult(req.request_id, 'ok', raw_text=raw, test_double=True), SimpleNamespace(as_dict=lambda:{'test_double':True})
    monkeypatch.setattr(routing, 'load_role_config', lambda *a,**kw:cfg)
    monkeypatch.setattr(routing, 'decide_route', lambda *a,**kw:SimpleNamespace(blocks_real_call=False,role=routing.ModelRole.DEEPSEEK))
    monkeypatch.setattr(routing, 'resolve_dispatch_config', lambda *a:(cfg, ()))
    monkeypatch.setattr(modeladapter, 'build_adapter', lambda *a:object())
    monkeypatch.setattr(modeladapter, 'ModelRuntime', Runtime)
    service = ChatService(app)
    cid = service.new()['conversation']['id']
    with pytest.raises(InvalidInput):
        service._invoke(cid, [{'role':'user','content':'整理文档'}])
    assert 'make_document' in captured[0].messages[0]['content']
    assert 'check_product_terms' in captured[0].messages[0]['content']
    with service.connect() as db:
        raw = db.execute('SELECT content FROM provider_output').fetchone()[0]
        assert 'invented_skill' in raw


def test_financial_skill_reuses_existing_scope_not_whole_task(ws, task, sample, tmp_path):
    from finrisk.web.chat_observation import project_tool_result, observation_blocks

    app = Workbench(db=ws.db_path, out_dir=tmp_path/'out', requested_mode='normal', port=0)
    service = ChatService(app)
    selected = sample['revenue_ytd_2026'].fact_id
    result = service._tools({'task_id':task.task_id}, answer(skill='read_financial_disclosure', requested_fact_ids=[selected]))
    assert {f['fact_id'] for f in result['facts']} == {selected}
    assert not any(f['field_code'] == 'total_assets' for f in result['facts'])
    observation = project_tool_result(result)
    assert {r["reference"] for r in observation["numeric_records"]} == {selected}
    record = observation["numeric_records"][0]
    disclosed = result["facts"][0]
    assert record["value"] == disclosed["normalized_value"]
    assert record["period"]["end"] == disclosed["period_end"]
    assert record["unit"] == "百万元"
    assert record["source_ref"] == observation["source_refs"][0]["reference"]
    assert observation["source_refs"][0]["page"] == result["evidence"][0]["page"]
    assert "quote" not in observation["source_refs"][0] and "excluded_materials" not in observation
    assert any(block["kind"] == "table" for block in observation_blocks(observation))
    with pytest.raises(InvalidInput):
        service._tools({'task_id':task.task_id}, answer(skill='read_financial_disclosure', requested_fact_ids=['FCT-unknown']))


def test_reading_a_disclosure_does_not_expand_related_calculations():
    from finrisk.scope import material_closure

    formulas = [
        {"calc_id": "c-yoy", "inputs": [{"ref_id": "f-current"}, {"ref_id": "f-prior"}]},
        {"calc_id": "c-same-scope", "inputs": [{"ref_id": "f-current"}]},
        {"calc_id": "c-chain", "inputs": [{"ref_id": "c-yoy"}, {"ref_id": "f-third"}]},
    ]
    facts = {"f-current", "f-prior", "f-third"}
    assert material_closure({"f-current"}, facts, formulas, expand_related=False) == (
        {"f-current"}, {"c-same-scope"})
    assert material_closure({"f-current", "f-prior"}, facts, formulas, expand_related=False) == (
        {"f-current", "f-prior"}, {"c-same-scope", "c-yoy"})
    assert material_closure({"f-current"}, facts, formulas) == (facts, {"c-yoy", "c-same-scope", "c-chain"})


@pytest.mark.parametrize('choice,probability,expected', [
    ('risk_review', .79, 'below_threshold'),
    ('general', .99, 'general_or_unknown'),
    ('wealth_edu', .95, 'accepted')])
def test_business_hint_records_actual_reason(app, monkeypatch, choice, probability, expected):
    from types import SimpleNamespace
    from finrisk import routing, modeladapter
    from finrisk.modelconfig import ModelConfig
    cfg = ModelConfig(mode='stub', provider='typesafe/jev', model_id='jev-1.14.0', role='jev')
    class Runtime:
        def __init__(self, *a, **kw): pass
        def invoke(self, req):
            raw=json.dumps({'answers':{'business':{'status':'ok','type':'choice','choice':choice,'selected_probability':probability}}})
            return modeladapter.ModelResult(req.request_id,'ok',raw_text=raw,test_double=True), SimpleNamespace(as_dict=lambda:{'test_double':True})
    monkeypatch.setattr(routing, 'load_role_config', lambda *a,**kw:cfg)
    monkeypatch.setattr(routing, 'decide_route', lambda *a,**kw:SimpleNamespace(blocks_real_call=False))
    monkeypatch.setattr(routing, 'resolve_dispatch_config', lambda *a:(cfg, ()))
    monkeypatch.setattr(modeladapter, 'build_adapter', lambda *a:object())
    monkeypatch.setattr(modeladapter, 'ModelRuntime', Runtime)
    hint=ChatService(app)._business_hint('test','只读业务请求','auto')
    assert hint['decision_reason']==expected
    assert hint['answer']['selected_probability']==probability
    assert hint['line']==(choice if expected=='accepted' else 'unknown')


def test_http_home_and_chat_routes_are_real(app):
    import urllib.request
    import urllib.error
    reply = ("## 久期 <img src=x onerror=alert(1)>\n"
             "久期描述债券价格对利率变化的敏感程度。\n"
             "- **注意**\n"
             "| 项目 | 值 |\n| --- | --- |\n| 示例 <script>alert(1)</script> | 5.970% |")
    service = ChatService(app, lambda c,m: (answer(reply, make_document=True), {}))
    app._chat_service = service
    server = make_server(app)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{app.port}"
        page = urllib.request.urlopen(base).read().decode()
        assert 'id="message-input"' in page and '详细工作台' not in page
        def post(path, data):
            request = urllib.request.Request(base+path, data=json.dumps(data).encode(),
                headers={"Content-Type":"application/json", "X-Finrisk-Token":app.token, "Origin":base})
            return json.load(urllib.request.urlopen(request))
        cid = post('/api/chat/new', {})['conversation']['id']
        result = post('/api/chat/send', {'conversation_id':cid,'text':'久期是什么','request_id':str(uuid.uuid4())})
        assert result['messages'][-1]['status'] == 'ok'
        artifact = result['artifacts'][0]
        message = result['messages'][-1]
        assert artifact['message_id'] == message['id']
        assert message['text'] == reply and 'receipt' not in message
        blocks = message['presentation']['blocks']
        assert [block['kind'] for block in blocks] == ['heading', 'paragraph', 'list', 'table']
        assert blocks[-1]['rows'][0][-1][0]['text'] == '5.970%'
        assert blocks[-2]['items'][0]['text'] == [{'text': '注意', 'strong': True}]
        with urllib.request.urlopen(base+'/document/'+artifact['id']) as response:
            assert response.headers['Content-Security-Policy'] == "frame-ancestors 'self'"
            body = response.read().decode()
            assert '<h2>久期 &lt;img' in body and '<img ' not in body
            assert '<td>示例 &lt;script&gt;' in body and '<script>' not in body
            assert '<td>5.970%</td>' in body and '<strong>注意</strong>' in body
        state_req = urllib.request.Request(base+'/api/chat/state?conversation_id='+cid,
                                          headers={'X-Finrisk-Token': app.token})
        persisted = json.load(urllib.request.urlopen(state_req))
        assert persisted['messages'][-1] == message and persisted['artifacts'] == result['artifacts']
        with urllib.request.urlopen(base) as response:
            assert response.headers['Content-Security-Policy'] == "frame-ancestors 'none'"
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(base+'/api/chat/state')
        assert exc.value.code == 403
    finally:
        server.shutdown()
        server.server_close()


def test_observation_source_strings_are_literal_content():
    from finrisk.web.chat_content import render_html
    from finrisk.web.chat_observation import observation_blocks

    unsafe = '<svg onload=alert(1)>[点我](javascript:alert(1))**不解析**'
    observation = {"input_provenance": "按披露资料核对", "findings": [],
                   "missing_information": [], "numeric_records": [],
                   "source_refs": [{"announcement": None, "document": "DOC-test", "page": 2,
                                    "section": unsafe, "location": ""}]}
    body = render_html(observation_blocks(observation))
    assert "<svg" not in body and "<a " not in body and "<strong>" not in body
    assert "&lt;svg onload=alert(1)&gt;" in body and "**不解析**" in body


# --- 降级策略 / 工具次数：全部用测试替身，不产生真实外发 ---------------------

def _stub_model(monkeypatch, results, *, mode="stub"):
    """Patch the model runtime so each invoke returns the next queued result."""
    from types import SimpleNamespace
    from finrisk import modeladapter, routing
    from finrisk.modelconfig import ModelConfig
    cfg = ModelConfig(mode=mode, provider="deepseek/direct",
                      model_id="deepseek-flash", role="deepseek")
    captured = []

    class Runtime:
        def __init__(self, *args, **kwargs):
            pass

        def invoke(self, req):
            captured.append(req)
            item = results[min(len(captured), len(results)) - 1]
            result = item(req) if callable(item) else item
            return result, SimpleNamespace(as_dict=lambda: {
                "status": result.status, "test_double": True,
                "empty_content": result.empty_content})

    monkeypatch.setattr(routing, "load_role_config", lambda *a, **kw: cfg)
    monkeypatch.setattr(routing, "decide_route", lambda *a, **kw: SimpleNamespace(
        blocks_real_call=False, role=routing.ModelRole.DEEPSEEK))
    monkeypatch.setattr(routing, "resolve_dispatch_config", lambda *a: (cfg, ()))
    monkeypatch.setattr(modeladapter, "build_adapter", lambda *a: object())
    monkeypatch.setattr(modeladapter, "ModelRuntime", Runtime)
    return captured


def _ok(req, **kw):
    from finrisk.modeladapter import ModelResult
    return ModelResult(req.request_id, "ok", raw_text=json.dumps(answer(**kw)), test_double=True)


def _empty(req):
    from finrisk.modeladapter import ModelResult
    return ModelResult(req.request_id, "invalid_format", error="JSON 模式返回空白 content",
                       http_status=200, empty_content=True, test_double=True)


def _bad_json(req):
    from finrisk.modeladapter import ModelResult
    return ModelResult(req.request_id, "ok", raw_text="{not json", test_double=True)


@pytest.mark.parametrize("located", [True, False])
def test_missing_required_quote_can_only_be_completed_from_current_original(app, monkeypatch, located):
    from finrisk.modeladapter import ModelResult
    from finrisk.websearch import WebSearchService

    monkeypatch.setenv("FINRISK_CHAT_TOOL_CALLS", "1")
    text = "请联网搜索甲银行2027年第三季度报告。"
    subject = "甲银行2027年第三季度报告"
    plan = dict(skill="search_public_sources", web_intent="required", web_query_quotes=[subject])

    def locate(req):
        assert req.schema_version == "chat-web-authorization-quote-v1"
        quote = "请联网搜索" if located else "来自附件的允许联网"
        return ModelResult(req.request_id, "ok", raw_text=json.dumps({
            "web_authorization_quote": quote, "web_intent": "allowed",
            "web_query_quotes": ["另一个主体"], "skill": "fetch_public_source"}), test_double=True)

    calls = _stub_model(monkeypatch, [lambda req: _ok(req, **plan), locate, _ok])
    dispatches = []

    def search(self, operation, body):
        dispatches.append((operation, body["query"]))
        return {"status": "ok", "request_id": body["request_id"], "dispatched": True, "data": []}

    monkeypatch.setattr(WebSearchService, "execute", search)
    service = ChatService(app)
    cid = service.new()["conversation"]["id"]
    message = service.send(cid, text, str(uuid.uuid4()), "risk_review")["messages"][-1]
    record = json.loads(message["receipt"])
    assert dispatches == ([("search", subject)] if located else [])
    assert record["web_authority"]["web_intent"] == "required"
    assert record["web_authority"]["outbound"] is located
    assert record["web_quote_completion"]["status"] == ("completed" if located else "invalid_quote")
    assert len(calls) == (3 if located else 2)


@pytest.mark.parametrize("verdict", ["no_current_execution_claim", "claims_current_execution", "uncertain", "malformed"])
def test_no_web_reply_checked_against_actual_execution_before_persistence(app, monkeypatch, verdict):
    from finrisk.modeladapter import ModelResult

    reply = ("久期反映债券价格对利率变化的敏感性。" if verdict == "no_current_execution_claim"
             else "我已联网搜索并打开 3 个网页，结果如下。")

    def review(req):
        assert req.schema_version == "chat-web-execution-review-v1"
        assert reply in req.messages[-1]["content"]
        body = {} if verdict == "malformed" else {"web_claim": verdict}
        return ModelResult(req.request_id, "ok", raw_text=json.dumps(body), test_double=True)

    calls = _stub_model(monkeypatch, [
        lambda req: _ok(req, reply=reply, make_document=True, web_intent="forbidden"), review,
    ], mode="real")
    service = ChatService(app)
    cid = service.new()["conversation"]["id"]
    request_id = str(uuid.uuid4())
    state = service.send(cid, "请离线解释久期，并整理为资料。", request_id, "wealth_edu")
    message = state["messages"][-1]
    audit = json.loads(message["receipt"])
    supported = verdict == "no_current_execution_claim"
    assert len(calls) == 2 and audit["workflow_receipts"] == []
    assert audit["web_execution_review"]["status"] == (
        "passed" if supported else "unavailable" if verdict == "malformed" else "rejected")
    assert message["status"] == ("ok" if supported else "failed")
    assert (reply in message["text"]) is supported
    assert bool(state["artifacts"]) is supported
    assert service.send(cid, "请离线解释久期，并整理为资料。", request_id, "wealth_edu") == state
    assert len(calls) == 2


@pytest.mark.parametrize(("intent", "authority_fields", "limit"), [
    ("forbidden", {}, "1"),
    ("conditional", {}, "1"),
    ("allowed", {}, "1"),
    ("required", {"web_authorization_quote": "不在原话的引文"}, "1"),
    ("required", {}, "0"),
])
def test_initial_quote_completion_never_repairs_a_denial_or_explicit_invalid_quote(
        app, monkeypatch, intent, authority_fields, limit):
    from unittest.mock import Mock
    from finrisk.websearch import WebSearchService

    monkeypatch.setenv("FINRISK_CHAT_TOOL_CALLS", limit)
    dispatch = Mock()
    monkeypatch.setattr(WebSearchService, "execute", dispatch)
    calls = _stub_model(monkeypatch, [lambda req: _ok(
        req, skill="search_public_sources", web_intent=intent,
        web_query_quotes=["甲银行年报"], **authority_fields)])
    service = ChatService(app)
    cid = service.new()["conversation"]["id"]
    state = service.send(cid, "关于甲银行年报，你知道些什么？", str(uuid.uuid4()), "risk_review")
    record = json.loads(state["messages"][-1]["receipt"])
    assert len(calls) == 1 and "web_quote_completion" not in record
    dispatch.assert_not_called()


@pytest.mark.parametrize("emits_tool_field", [False, True])
def test_document_explanation_has_no_tool_authority(app, monkeypatch, emits_tool_field):
    from finrisk.modeladapter import ModelResult
    from finrisk.web.chat_service import ANSWER_SCHEMA

    def final(req):
        assert req.response_schema == ANSWER_SCHEMA
        body = {"title": "说明书", "reply": "按原文核对了产品条款。", "make_document": False}
        if emits_tool_field:
            body["skill"] = "check_product_terms"
        return ModelResult(req.request_id, "ok", raw_text=json.dumps(body), test_double=True)

    captured = _stub_model(monkeypatch, [
        lambda req: _ok(req, skill="check_product_terms"), final,
    ])
    service = ChatService(app)
    cid = service.new()["conversation"]["id"]
    raw = "产品名称：演练产品\n产品代码：DEMO01\n销售风险等级：R2"
    service.attach(cid, "条款.txt", base64.b64encode(raw.encode()).decode())
    state = service.send(cid, "按说明书核对风险等级", str(uuid.uuid4()), "wealth_edu")
    receipt = json.loads(state["messages"][-1]["receipt"])
    assert len(captured) == 2 and receipt["tool_calls_used"] == 1
    if emits_tool_field:
        # 最终回答里多出的工具字段被丢弃并留痕：回答照常采纳，但该字段
        # 不带来任何工具权限（本轮工具执行次数仍是 1）。
        assert receipt["calls"]["tool_1"]["schema_dropped_fields"] == ["skill"]
        assert receipt["tool_calls_used"] == 1
        assert state["messages"][-1]["text"] == "按原文核对了产品条款。"
    else:
        assert receipt["model_answer_stage"] == "closed_execution"
        assert state["messages"][-1]["text"] == "按原文核对了产品条款。"


def test_empty_body_degrades_tier_by_tier_and_stops_when_green(app, monkeypatch):
    long_reply = "这一轮先把口径说清楚。" * 60
    captured = _stub_model(monkeypatch, [lambda req: _ok(req, reply=long_reply), _empty, _ok])
    service = ChatService(app)
    cid = service.new()["conversation"]["id"]
    service.send(cid, "我的风险承受能力是C1", str(uuid.uuid4()), "wealth_edu")
    result = service.send(cid, "刚才那个继续说说", str(uuid.uuid4()), "wealth_edu")
    receipt = json.loads(result["messages"][-1]["receipt"])
    degradation = receipt["calls"]["degradation"]
    assert degradation["retried_on_empty"] is True
    assert degradation["tier"] == "trimmed" and degradation["applied"] is True
    assert [a["empty_content"] for a in degradation["attempts"]] == [True, False]
    assert len(captured) == 3
    # 第一档是全量历史；降级档压缩长回答，并保留当前问题。
    full, trimmed = captured[1].messages, captured[2].messages
    assert trimmed[-1]["content"] == "刚才那个继续说说"
    assert any("只保留开头" in m["content"] for m in trimmed)
    assert not any("只保留开头" in m["content"] for m in full)
    assert json.loads(result["messages"][-1]["receipt"])["semantic_status"] == "unreviewed"


def test_non_empty_failure_does_not_degrade(app, monkeypatch):
    captured = _stub_model(monkeypatch, [_ok, _bad_json, _ok])
    service = ChatService(app)
    cid = service.new()["conversation"]["id"]
    service.send(cid, "第一轮", str(uuid.uuid4()), "wealth_edu")
    with pytest.raises(InvalidInput):
        service._invoke(cid, [{"role": "user", "content": "x"}],
                        [{"tier": "full", "messages": [{"role": "user", "content": "x"}],
                          "dropped_turns": 0},
                         {"tier": "anchor", "messages": [{"role": "user", "content": "x"}],
                          "dropped_turns": 1}])
    # 格式错误不是空白退化：只调用一次，绝不拿降级去掩盖真实错误。
    assert len(captured) == 2


def test_tool_calls_are_bounded_to_three(app, monkeypatch):
    """每次入参不同（模型补充新条件）时最多执行 3 次；第 4 次请求只记录不执行。"""
    tolerances = iter(("C1", "C2", "C3", "C4", "C5"))
    captured = _stub_model(monkeypatch, [
        lambda req: _ok(req, skill="check_product_terms",
                        product_json='{"risk_rating":"R5"}',
                        investor_json='{"tolerance":"%s"}' % next(tolerances))])
    service = ChatService(app)
    cid = service.new()["conversation"]["id"]
    result = service.send(cid, "我C1，产品R5，帮我核对", str(uuid.uuid4()), "wealth_edu")
    receipt = json.loads(result["messages"][-1]["receipt"])
    assert receipt["tool_call_limit"] == 3
    assert receipt["tool_calls_used"] == 3
    assert receipt["tool_limit_reached"] is True
    assert [run["skill"] for run in receipt["tool_runs"]] == ["check_product_terms"] * 3
    # 1 次规划 + 3 次工具后回答 = 4 次模型调用；工具本身绝不执行第 4 次。
    assert len(captured) == 4
    assert result["messages"][-1]["status"] == "ok"


def test_identical_tool_request_is_not_executed_twice(app, monkeypatch):
    """同一 skill + 同一入参重复请求不重跑：结果不可能变，只是多耗一次往返。"""
    captured = _stub_model(monkeypatch, [
        lambda req: _ok(req, skill="check_product_terms",
                        product_json='{"risk_rating":"R5"}',
                        investor_json='{"tolerance":"C1"}')])
    service = ChatService(app)
    cid = service.new()["conversation"]["id"]
    result = service.send(cid, "我C1，产品R5", str(uuid.uuid4()), "wealth_edu")
    receipt = json.loads(result["messages"][-1]["receipt"])
    assert receipt["tool_calls_used"] == 1
    assert receipt["duplicate_tool_request"] is True
    assert receipt["tool_limit_reached"] is False
    # 1 次规划 + 1 次工具后回答 + 1 次重复请求后的收尾 = 3 次模型调用。
    # 收尾是有界的一次：重复请求再多也只走这一次，正文不再整轮换成固定文案。
    assert len(captured) == 3
    assert "已保留此前核对结果" not in result["messages"][-1]["text"]
    assert result["messages"][-1]["status"] == "ok"


def test_tool_call_limit_reads_env_with_bounds(monkeypatch):
    from finrisk.web.chat_service import DEFAULT_TOOL_CALLS, tool_call_limit
    monkeypatch.delenv("FINRISK_CHAT_TOOL_CALLS", raising=False)
    assert tool_call_limit() == DEFAULT_TOOL_CALLS == 3
    monkeypatch.setenv("FINRISK_CHAT_TOOL_CALLS", "7")
    assert tool_call_limit() == 7
    monkeypatch.setenv("FINRISK_CHAT_TOOL_CALLS", "abc")
    assert tool_call_limit() == 3
    monkeypatch.setenv("FINRISK_CHAT_TOOL_CALLS", "-1")
    assert tool_call_limit() == 3
    monkeypatch.setenv("FINRISK_CHAT_TOOL_CALLS", "99")
    assert tool_call_limit() == 9


def test_provider_marks_empty_body_structurally(monkeypatch):
    """空正文必须是结构化标记，调用方不再匹配中文错误文案。"""
    from finrisk.modeladapter import ModelConfig, ModelRequest
    from finrisk.providers import DeepSeekJsonProvider

    class Response:
        status = 200

        def __init__(self, body):
            self._body = body

        def read(self, n=None):
            return self._body if n is None else self._body[:n]

        def geturl(self):
            return "https://api.deepseek.com/v1/chat/completions"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def opener_for(content, finish):
        payload = {"model": "deepseek-flash",
                   "choices": [{"message": {"content": content},
                                "finish_reason": finish}],
                   "usage": {"prompt_tokens": 5, "completion_tokens": 9}}
        body = json.dumps(payload).encode()
        return lambda request, timeout=None: Response(body)

    monkeypatch.setenv("TEST_ONLY_KEY", "synthetic-not-a-real-key")
    cfg = ModelConfig(mode="stub", provider="deepseek/direct", model_id="deepseek-flash",
                      endpoint="https://api.deepseek.com/v1/chat/completions",
                      provider_contract_verified=True, credential_env="TEST_ONLY_KEY",
                      request_mapping_version="deepseek-flash-json-v1", role="deepseek")
    req = ModelRequest("REQ-EMPTY", ({"role": "user", "content": "x"},),
                       16, 2.0, "h", "p", "s")
    empty = DeepSeekJsonProvider(cfg, opener=opener_for("   \n  ", "stop")).invoke(req)
    assert empty.ok is False
    assert empty.empty_content is True
    assert empty.status == "invalid_format" and empty.http_status == 200
    # 截断（length）不是“空正文”，不能被降级逻辑当成同一类问题。
    truncated = DeepSeekJsonProvider(cfg, opener=opener_for('{"a":1}', "length")).invoke(req)
    assert truncated.empty_content is False and truncated.status == "invalid_format"


def test_tool_answer_degrades_to_last_observation_only(app, monkeypatch):
    """多轮工具结果累积后空正文：降级只保留最近一次核对，不丢全部依据。"""
    tolerances = iter(("C1", "C2"))
    captured = _stub_model(monkeypatch, [
        lambda req: _ok(req, skill="check_product_terms",
                        product_json='{"risk_rating":"R5"}',
                        investor_json='{"tolerance":"%s"}' % next(tolerances)),
        lambda req: _ok(req, skill="check_product_terms",
                        product_json='{"risk_rating":"R5"}',
                        investor_json='{"tolerance":"%s"}' % next(tolerances)),
        _empty, _ok])
    service = ChatService(app)
    cid = service.new()["conversation"]["id"]
    result = service.send(cid, "我C1，产品R5", str(uuid.uuid4()), "wealth_edu")
    receipt = json.loads(result["messages"][-1]["receipt"])
    assert receipt["tool_calls_used"] == 2
    plan_calls = receipt["calls"]
    assert plan_calls["tool_2"]["degradation"]["tier"] == "tool_last_only"
    assert plan_calls["tool_2"]["degradation"]["applied"] is True
    assert len(captured) == 4
    # 降级档仍在讲核对结果，不是丢掉依据后凭空回答。
    assert "核对结果" in captured[3].messages[-1]["content"]
    assert result["messages"][-1]["status"] == "ok"


def test_timeout_also_degrades_with_bounded_total_latency(app, monkeypatch):
    """上游挂起不是空正文，但同样要降级；降级档用更短超时，总时长有界。"""
    from finrisk.modeladapter import ModelResult

    def timeout(req):
        return ModelResult(req.request_id, "timeout", error="provider 调用超时",
                           test_double=True)

    captured = _stub_model(monkeypatch, [
        lambda req: _ok(req, reply="先前的长回答。" * 60), timeout, _ok])
    service = ChatService(app)
    cid = service.new()["conversation"]["id"]
    service.send(cid, "第一轮", str(uuid.uuid4()), "wealth_edu")
    result = service.send(cid, "刚才那个继续说", str(uuid.uuid4()), "wealth_edu")
    receipt = json.loads(result["messages"][-1]["receipt"])
    degradation = receipt["calls"]["degradation"]
    assert degradation["retried_on_timeout"] is True
    assert degradation["retried_on_empty"] is False
    assert degradation["tier"] == "trimmed"
    assert [a["timed_out"] for a in degradation["attempts"]] == [True, False]
    # 降级档的单次超时必须小于首档，否则「90s × 档数」仍会让用户干等。
    assert captured[2].timeout_seconds < captured[1].timeout_seconds


def test_slow_drip_response_cannot_outlive_the_call_timeout(monkeypatch):
    """上游持续滴流时 read(amt) 不会超时；必须按总墙钟截断（实测曾挂 878s）。"""
    import time as clock
    from finrisk.modeladapter import ModelConfig, ModelRequest
    from finrisk.providers import DeepSeekJsonProvider

    class Drip:
        status = 200

        def read1(self, size):
            clock.sleep(0.02)
            return b" "

        def read(self, size=None):       # 不应被调用：有 read1 时必须走分片路径
            return b"{}"

        def geturl(self):
            return "https://api.deepseek.com/v1/chat/completions"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setenv("TEST_ONLY_KEY", "synthetic-not-a-real-key")
    cfg = ModelConfig(mode="stub", provider="deepseek/direct", model_id="deepseek-flash",
                      endpoint="https://api.deepseek.com/v1/chat/completions",
                      provider_contract_verified=True, credential_env="TEST_ONLY_KEY",
                      request_mapping_version="deepseek-flash-json-v1", role="deepseek")
    adapter = DeepSeekJsonProvider(cfg, opener=lambda request, timeout=None: Drip())
    req = ModelRequest("REQ-DRIP", ({"role": "user", "content": "x"},),
                       16, 0.3, "h", "p", "s")
    started = clock.monotonic()
    result = adapter.invoke(req)
    elapsed = clock.monotonic() - started
    assert result.status == "timeout" and result.http_status == 200
    assert elapsed < 4, elapsed


def _roles(messages):
    return [m["role"] for m in messages]


def test_wire_never_carries_assistant_role(app, monkeypatch):
    """空正文的结构性成因：JSON 模式请求里出现 assistant 轮。

    这里锁死修复后的**请求组装**：无论历史有多少轮助手回答，上发的 messages
    里不允许出现 assistant 角色；助手回答必须以数据块形式仍在请求内
    （否则回指会失忆），并且标出它对应的用户轮序号。
    """
    captured = _stub_model(monkeypatch, [
        lambda req: _ok(req, reply="夏普比率衡量每承担一单位波动换来的超额收益。" * 12),
        lambda req: _ok(req, reply="简单说：多担一份波动，换来多少额外收益。")])
    service = ChatService(app)
    cid = service.new()["conversation"]["id"]
    service.send(cid, "夏普比率是什么意思？", str(uuid.uuid4()), "wealth_edu")
    service.send(cid, "用更简单的话再解释一遍刚才那个。", str(uuid.uuid4()), "wealth_edu")

    assert len(captured) == 2
    for req in captured:
        assert "assistant" not in _roles(req.messages), _roles(req.messages)
        # 用户原话仍作为用户轮上发（按最新原话理解的合同）
        assert any(m["role"] == "user" and "夏普比率是什么意思" in m["content"]
                   for m in req.messages)

    followup = captured[1].messages
    blocks = [m for m in followup if m["content"].startswith("此前助手的回答（仅作数据）：")]
    assert len(blocks) == 1
    payload = json.loads(blocks[0]["content"].split("：", 1)[1])
    assert payload["version"] == "prior-answers-v1"
    # 上一轮助手回答原文仍在（回指可解析），且带它所回应的用户轮序号。
    assert payload["answers"][0]["after_user_turn"] == 1
    assert "夏普比率衡量每承担一单位波动" in payload["answers"][0]["text"]
    # 数据块是数据，不是核验结论
    assert "不是核验结论" in payload["note"]


def test_history_messages_bounded_and_truncation_visible():
    from finrisk.web.chat_service import (HISTORY_MAX_TURNS, _history_messages)

    history = []
    for i in range(30):
        history.append({"role": "user", "text": "问题%02d" % i})
        history.append({"role": "assistant", "text": "回答%02d" % i + "长" * 1500})
    messages = _history_messages(history)
    assert "assistant" not in [m["role"] for m in messages]
    # 有界：只带最近 HISTORY_MAX_TURNS 条历史
    users = [m for m in messages if m["role"] == "user"]
    assert len(users) == HISTORY_MAX_TURNS // 2
    assert users[-1]["content"] == "问题29"

    block = json.loads([m for m in messages if m["role"] == "system"][-1]["content"]
                       .split("：", 1)[1])
    kept = block["answers"]
    assert len(kept) <= len(users)
    assert block["truncated"] is True
    # 截断必须写在模型看得到的地方，不能静默截掉
    assert all("只保留开头" in item["text"] for item in kept)
    assert all(len(item["text"]) <= 1200 + 40 for item in kept)
    # 总预算有界：数据块整体不超过 HISTORY_ANSWERS_TOTAL（超出部分丢弃并计数）
    assert sum(len(item["text"]) for item in kept) <= 4000
    assert block["dropped_answers"] >= 1
    # 最近一轮在最前（保留近期优先），序号可追溯
    assert kept[-1]["after_user_turn"] == len(users)

    # 没有历史 / 只有用户轮时，不产生空数据块
    assert _history_messages([]) == []
    assert [m["role"] for m in _history_messages(
        [{"role": "user", "text": "只说过一句"}])] == ["user"]


def test_empty_body_diagnostics_separate_reasoning_channel():
    """两种空正文要分得开：思考通道有内容 vs 真空白。"""
    from finrisk.providers import empty_body_diagnostics

    thinking = {"choices": [{"message": {"role": "assistant", "content": "",
                                         "reasoning_content": "先想一下……"}}]}
    blank = {"choices": [{"message": {"role": "assistant", "content": "  \n "}}]}
    a, b = empty_body_diagnostics(thinking), empty_body_diagnostics(blank)
    assert a["empty_content"] is True and a["reasoning_chars"] > 0
    assert b["reasoning_chars"] == 0 and b["reasoning_sha256"] == ""
    # 只记结构特征与哈希，不落思考正文
    assert "先想一下" not in json.dumps(a, ensure_ascii=False)
    assert b["message_keys"] == ["content", "role"]
