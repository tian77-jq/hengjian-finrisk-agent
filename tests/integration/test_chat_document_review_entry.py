"""Product service, persisted working notes, and actual workflow with model doubles."""
import base64
import hashlib
import json
import uuid

from finrisk.web.chat_content import render_html
from finrisk.web.chat_service import ChatService, customer_state
from finrisk.web.server import Workbench


def answer(**override):
    return {"reply": "以下为待核查的工作资料。", "title": "文档核对",
            "skill": "none", "make_document": True, "requested_fact_ids": [],
            "product_json": "{}", "investor_json": "{}", **override}


def note_basis(service, cid, text, name="review.txt"):
    raw = text.encode("utf-8")
    attachment = service.attach(cid, name, base64.b64encode(raw).decode())["attachments"][-1]
    digest = hashlib.sha256(raw).hexdigest()
    return {"document_attachment_id": attachment["id"],
            "document_sha256": digest, "document_text_sha256": digest}


def spans(text):
    offset = 0
    for line in text.splitlines():
        yield {"start": offset, "end": offset + len(line)}
        offset += len(line) + 1


def test_memo_review_retains_independent_results_and_same_note_after_reopen(ws, task, sample, tmp_path):
    workbench = Workbench(db=ws.db_path, out_dir=tmp_path / "out", requested_mode="normal", port=0)
    generated = []
    queue = iter([])

    def invoke(cid, messages):
        generated.append(messages)
        return next(queue), {"status": "ok"}

    service = ChatService(workbench, invoke)
    cid = service.new()["conversation"]["id"]
    memo = "本期营收215653百万元\n上年数填成215653百万元\n<b>还有一项缺少出处</b>\n本期营收1215653百万元"
    basis = note_basis(service, cid, memo)
    with service.connect() as db:
        db.execute("UPDATE conversation SET task_id=? WHERE id=?", (task.task_id, cid))
    fact = sample["revenue_ytd_2026"].fact_id
    prior = sample["revenue_ytd_2025"].fact_id
    entity_id = next(row["entity_id"] for row in service._tools(
        {"task_id": task.task_id}, answer(skill="read_financial_disclosure",
                                       requested_fact_ids=[fact]))["facts"])
    common = {"entity": entity_id, "field_code": "revenue", "basis": "consolidated",
              "currency": "CNY", "unit_code": "CNY_MM", "value": "215653"}
    items = []
    for i, (reference, year, location) in enumerate(zip((fact, prior, "FCT-missing", fact),
                                                        (2026, 2025, 2026, 2026), spans(memo)), 1):
        period = {"start": f"{year}-01-01", "end": f"{year}-09-30", "type": "duration_ytd"}
        local_literal = memo.find("215653", location["start"], location["end"])
        items.append({"id": str(i), "span": location, "assertion_type": "numeric",
                      "bindings": [{**common, "reference": reference, "period": period,
                                    "value_span": {"start": local_literal, "end": local_literal + 6}}]})
    proposal = {**basis, "kind": "memo_review", "items": items}
    queue = iter([answer(skill="read_financial_disclosure", line="risk_review",
                          requested_fact_ids=[fact, prior], document_review=proposal),
                  answer(document_review={**proposal, "items": []})])
    rid = str(uuid.uuid4())
    state = service.send(cid, "请按上传的纪要逐条核验。", rid, expert="risk_review")
    message = state["messages"][-1]
    assert message["status"] == "ok", message["text"]
    receipt = json.loads(message["receipt"])
    assert len(generated) == 2
    assert any(basis["document_text_sha256"] in m["content"] for m in generated[0])
    assert [item["status"] for item in receipt["document_review"]["items"]] == [
        "matched_candidate", "mismatch", "insufficient_evidence", "insufficient_evidence"]
    assert receipt["document_review"]["items"][-1]["errors"] == ["value_span_splits_number:1"]
    graph = receipt["workflow_receipts"][0]
    assert [row["skill_id"] for row in graph["steps"]] == ["chat.route", "chat.read_financial_disclosure"]
    assert all(row["execution_status"] == "succeeded" for row in graph["steps"])
    assert receipt["document_review"]["human_review_status"] == "not_reviewed"
    assert len(state["artifacts"]) == 1
    artifact = state["artifacts"][0]
    assert artifact["qualification"] == "working_note"
    reopened = ChatService(workbench)
    assert json.loads(reopened.state(cid)["messages"][-1]["receipt"])["document_review"] == receipt["document_review"]
    view = customer_state(reopened.state(cid))["messages"][-1]["presentation"]
    body = render_html(view["blocks"])
    assert "纪要逐条核对" in body and "&lt;b&gt;还有一项缺少出处&lt;/b&gt;" in body
    assert body in reopened.artifact(artifact["id"])


def test_plan_review_preserves_order_and_rejects_claim_of_execution(tmp_path):
    app = Workbench(db=tmp_path / "p.db", out_dir=tmp_path / "out", requested_mode="normal", port=0)
    plan = "先核对期限\n再登记限制\n已执行备注"
    service = ChatService(app)
    cid = service.new()["conversation"]["id"]
    basis = note_basis(service, cid, plan)
    items = [{"id": str(i), "span": location, "order": i,
              "depends_on": [] if i == 1 else [str(i-1)], "checks": ["资料版本"],
              "pending_constraints": ["须确认"], "status": "completed" if i == 3 else "planned"}
             for i, location in enumerate(spans(plan), 1)]
    proposal = {**basis, "kind": "plan_review", "items": items}
    service.invoke_override = lambda *args: (answer(line="wealth_edu", document_review=proposal), {})
    state = service.send(cid, "查看计划顺序和执行前还需确认的材料。", str(uuid.uuid4()))
    receipt = json.loads(state["messages"][-1]["receipt"])
    assert [item["status"] for item in receipt["document_review"]["items"]] == [
        "planned", "planned", "invalid_plan"]
    assert receipt["tool_calls_used"] == 0 and not receipt["workflow_receipts"]
    blocks = customer_state(service.state(cid))["messages"][-1]["presentation"]["blocks"]
    body = render_html(blocks)
    assert body.index("先核对期限") < body.index("再登记限制")
    assert "计划中（未执行）" in body and "计划结构被拒绝" in body


def test_document_review_rejects_cross_conversation_before_business_tool(tmp_path, monkeypatch):
    app = Workbench(db=tmp_path / "p.db", out_dir=tmp_path / "out", requested_mode="normal", port=0)
    service = ChatService(app)
    a, b = (service.new()["conversation"]["id"] for _ in range(2))
    basis = note_basis(service, a, "用户纪要")
    proposal = {**basis, "kind": "memo_review",
                "items": [{"id": "1", "span": {"start": 0, "end": 4},
                           "assertion_type": "semantic"}]}
    service.invoke_override = lambda *args: (answer(
        skill="read_financial_disclosure", line="risk_review", document_review=proposal), {})
    attempted = []
    monkeypatch.setattr(service, "_tools", lambda *args: attempted.append(args))
    result = service.send(b, "核对上传纪要。", str(uuid.uuid4()), expert="risk_review")
    assert attempted == []
    assert result["messages"][-1]["status"] == "failed"
    assert "document_not_in_session" in result["messages"][-1]["text"]
