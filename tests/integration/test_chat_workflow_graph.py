"""Workflow graph, tool trace and workspace contracts. Providers are test doubles."""
import base64
import json
import uuid

import pytest

from finrisk.errors import InvalidInput
from finrisk.web.chat_service import ChatService, customer_state
from finrisk.web.server import Workbench


def answer(**kw):
    base = {"reply": "已核对。", "title": "财报核验", "skill": "none",
            "make_document": False, "requested_fact_ids": [],
            "product_json": "{}", "investor_json": "{}"}
    base.update(kw)
    return base


@pytest.fixture
def app(tmp_path):
    return Workbench(db=tmp_path / "product.db", out_dir=tmp_path / "out",
                     requested_mode="normal", port=0)


@pytest.fixture
def workbench(ws, tmp_path):
    """指向样例任务所在库的工作台：财报节点要能读到 ws 里已登记的事实。"""
    return Workbench(db=ws.db_path, out_dir=tmp_path / "out",
                     requested_mode="normal", port=0)


def test_receipt_shows_route_node_then_business_node(workbench, task, sample):
    selected = sample["revenue_ytd_2026"].fact_id
    turns = iter([answer(skill="read_financial_disclosure", requested_fact_ids=[selected]),
                  answer(reply="本期营业收入已核对。")])
    service = ChatService(workbench, lambda *args: (next(turns), {}))
    cid = service.new()["conversation"]["id"]
    with service.connect() as db:
        db.execute("UPDATE conversation SET task_id=? WHERE id=?", (task.task_id, cid))

    view = service.send(cid, "核对本期营业收入", str(uuid.uuid4()))
    receipt = json.loads(view["messages"][-1]["receipt"])
    graph = receipt["workflow_receipts"][0]

    assert graph["wf_id"] == "wf.chat.read_financial_disclosure"
    assert [step["skill_id"] for step in graph["steps"]] == [
        "chat.route", "chat.read_financial_disclosure"]
    assert graph["steps"][0]["execution_status"] == "succeeded"
    assert graph["steps"][1]["execution_status"] == "succeeded", graph["steps"][1]["reasons"]
    # 路由来自模型的结构化工具选择；实际执行后回执改成实际节点。
    assert receipt["route"]["node"] == "risk_review"
    assert receipt["route"]["executable"] is True
    assert receipt["route"]["source"] == "tool_execution"


def test_tool_trace_is_code_generated_and_visible_to_customer(workbench, task, sample):
    selected = sample["revenue_ytd_2026"].fact_id
    turns = iter([answer(skill="read_financial_disclosure", requested_fact_ids=[selected]),
                  answer(reply="本期营业收入已核对。")])
    service = ChatService(workbench, lambda *args: (next(turns), {}))
    cid = service.new()["conversation"]["id"]
    with service.connect() as db:
        db.execute("UPDATE conversation SET task_id=? WHERE id=?", (task.task_id, cid))

    view = customer_state(service.send(cid, "核对本期营业收入", str(uuid.uuid4())))
    presentation = view["messages"][-1]["presentation"]
    activity = presentation["activity"]

    assert len(activity) == 1
    step = activity[0]
    assert step["seq"] == 1 and step["node"] == "risk_review"
    assert step["skill"] == "财报披露核对" and step["status"] == "ok"
    assert step["ms"] >= 0
    assert "条披露值" in step["summary"]
    assert presentation["tool_calls"] == 1
    assert presentation["route"]["label"] == "财报风险研判"


def test_answer_style_is_injected_into_the_request(app):
    seen = []

    def invoke(cid, messages):
        seen.append(messages)
        return answer(), {}

    service = ChatService(app, invoke)
    cid = service.new()["conversation"]["id"]
    service.save_settings("concise")
    service.send(cid, "解释一下夏普比率", str(uuid.uuid4()))

    contents = [message["content"] for message in seen[0]]
    assert any("回答风格" in text and "只给结论" in text for text in contents)
    # 风格只是表达方式，不替代原有系统约束。
    assert any("衡鉴金融助手" in text for text in contents)


def test_unknown_style_is_rejected(app):
    service = ChatService(app, None)
    with pytest.raises(InvalidInput):
        service.save_settings("verbose-ish")
    assert service.settings()["answer_style"] == "professional"


def test_conversation_rename_and_delete(app):
    service = ChatService(app, None)
    cid = service.new()["conversation"]["id"]

    assert service.rename(cid, "交行 2026 三季报")["conversation"]["title"] == "交行 2026 三季报"
    service.delete(cid)
    assert all(row["id"] != cid for row in service.state()["conversations"])
    with pytest.raises(InvalidInput):
        service.rename(cid, "已删除的会话")


def test_detach_removes_only_that_attachment(app):
    service = ChatService(app, None)
    cid = service.new()["conversation"]["id"]
    encoded = base64.b64encode("产品名称：示例理财\n风险等级：R2\n".encode()).decode()
    view = service.attach(cid, "note.txt", encoded)
    attachment_id = view["attachments"][0]["id"]

    after = service.detach(cid, attachment_id)
    assert after["attachments"] == []
    with pytest.raises(InvalidInput):
        service.detach(cid, attachment_id)


def test_executed_tool_result_is_reused_for_the_same_request(app):
    """同一次请求、同一工具入参的结果落库可复用，不重复执行。"""
    service = ChatService(app, None)
    service._remember_tool("K1", "CHAT-x", "sig", {"facts": [1]}, {"wf_id": "wf"}, {"seq": 1})
    cached = service._cached_tool("K1")
    assert cached["tools"] == {"facts": [1]}
    assert cached["workflow"] == {"wf_id": "wf"}
    assert service._cached_tool("K-never-written") is None


def test_attachment_sections_index_documents_apart_from_reports():
    from finrisk.web.chat_service import _attachment_sections

    sections = _attachment_sections([
        {"id": "A1", "name": "研判.txt", "text": "第一行\n第二行"},
        {"id": "A2", "name": "report.pdf",
         "identity": {"company": "交通银行", "period_end": "2026-09-30"}},
        {"id": "A3", "name": "boc.pdf", "product_terms": {"clauses": []}},
    ])
    assert sections["documents"] == [{"id": "A1", "name": "研判.txt", "chars": 7,
                                      "first_line": "第一行",
                                      "note": "全文在该附件的 text 字段；这是用户提供的文本，不是已核实结论"}]
    assert sections["financial_reports"][0]["company"] == "交通银行"
    assert sections["product_terms"][0]["name"] == "boc.pdf"


def test_tool_failure_is_fed_back_and_the_model_repairs_its_own_arguments(workbench, task, sample):
    """信息不足（未给风险范围）允许自愈；模型补齐范围后正常完成。"""
    turns = iter([
        answer(skill="analyze_financial_risk", risk_groups=[]),
        answer(skill="analyze_financial_risk", risk_groups=["M-RISK-CASH-PROFIT"]),
        answer(reply="现金流与利润的关系已核对。"),
    ])
    service = ChatService(workbench, lambda *args: (next(turns), {}))
    cid = service.new()["conversation"]["id"]
    with service.connect() as db:
        db.execute("UPDATE conversation SET task_id=? WHERE id=?", (task.task_id, cid))

    view = service.send(cid, "帮我看看现金流和利润的风险", str(uuid.uuid4()))
    receipt = json.loads(view["messages"][-1]["receipt"])

    assert view["messages"][-1]["status"] == "ok"
    assert receipt["tool_failures"][0]["skill"] == "analyze_financial_risk"
    assert receipt["self_heal"][0]["next_skill"] == "analyze_financial_risk"
    assert receipt["tool_calls_used"] == 1
    # 失败那一步仍然留在轨迹里，不能被"后来成功了"抹掉。第二次确实执行了；
    # 该样例任务没有对应的风险线索，所以结果是 needs_info（如实，不是 ok）。
    assert [step["status"] for step in receipt["activity"]] == ["failed", "needs_info"]


def test_unrecoverable_tool_failure_is_not_retried(workbench, task):
    """越权/口径类错误不重试：一次失败就如实失败，不消耗额外调用。"""
    turns = iter([answer(skill="read_financial_disclosure", requested_fact_ids=[f"BAD-{index}"])
                  for index in range(6)])
    service = ChatService(workbench, lambda *args: (next(turns), {}))
    cid = service.new()["conversation"]["id"]
    with service.connect() as db:
        db.execute("UPDATE conversation SET task_id=? WHERE id=?", (task.task_id, cid))

    view = service.send(cid, "核对本期营业收入", str(uuid.uuid4()))
    receipt = json.loads(view["messages"][-1]["receipt"])
    assert view["messages"][-1]["status"] == "failed", receipt.get("tool_failures")
    assert len(receipt["tool_failures"]) == 1        # 未知指标不在自愈白名单内
    assert receipt.get("tool_calls_used", 0) == 0


def test_unknown_output_field_is_dropped_but_missing_field_is_rejected():
    from finrisk.web.chat_service import ANSWER_SCHEMA, _accept_output

    accepted, extra = _accept_output(
        {"type": "json_object", "reply": "已核对。", "title": "核对", "make_document": False},
        ANSWER_SCHEMA)
    assert extra == ["type"] and "type" not in accepted
    with pytest.raises(InvalidInput):
        _accept_output({"reply": "已核对。"}, ANSWER_SCHEMA)


def test_user_document_is_inlined_into_the_question():
    from finrisk.web.chat_service import _inline_documents

    text = _inline_documents([
        {"id": "A1", "name": "研判.txt", "text": "结论一\n结论二"},
        {"id": "A2", "name": "r.pdf", "text": "财报全文",
         "document_evidence": {"identity": {"company": "交通银行"}}},
        {"id": "A3", "name": "boc.pdf", "text": "说明书全文",
         "document_evidence": {"product_terms": {"clauses": []}}},
    ])
    assert "研判.txt" in text and "结论二" in text
    assert "财报全文" not in text and "说明书全文" not in text


def test_long_document_is_truncated_with_a_visible_marker():
    from finrisk.web.chat_service import _inline_documents

    text = _inline_documents([{"id": "A1", "name": "long.txt", "text": "字" * 9000}])
    assert "其余未发送" in text
    assert len(text) < 9000


def test_send_context_carries_the_uploaded_text_document(app):
    seen = []

    def invoke(cid, messages):
        seen.append(messages)
        return answer(), {}

    service = ChatService(app, invoke)
    cid = service.new()["conversation"]["id"]
    encoded = base64.b64encode("我的投资计划\n第二步".encode()).decode()
    service.attach(cid, "plan.txt", encoded)
    service.send(cid, "看看这份计划怎么执行", str(uuid.uuid4()))

    snapshot = next(text for text in (m["content"] for m in seen[0])
                    if "会话资料快照" in text)
    assert '"documents"' in snapshot and "plan.txt" in snapshot
    # 文档全文不只出现在 JSON 快照里，还拼在用户问题本身。
    assert any("【用户上传的文档：plan.txt" in m["content"] and "我的投资计划" in m["content"]
               for m in seen[0] if m["role"] == "user")
