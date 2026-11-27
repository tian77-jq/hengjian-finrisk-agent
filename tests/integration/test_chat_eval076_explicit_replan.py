"""显式业务线与模型选线冲突时的「按显式线重规划一次」回归（走 ChatService.send）。

EVAL-074 的 F6 修好之后，``@投研`` 能进路由，但一旦模型选了别的线的工具，
本轮就只剩澄清拒答。这里锁定新的有界行为：先按显式线重规划一次，仍然不行才拒答。

边界是断言的重点：只调用两次（有界）、不扩大允许集合、不放行别的线的工具、
重规划失败也要回到澄清拒答而不是假装成功。
"""
import json
import uuid

import pytest

from finrisk.errors import InvalidInput
from finrisk.web.chat_service import ChatService
from finrisk.web.server import Workbench

RISK_TOOL = dict(skill="analyze_financial_risk", line="risk_review",
                 risk_groups=["M-RISK-CASH-PROFIT"])


def answer(reply="已核对，见下方依据。", **kw):
    return {"reply": reply, "title": "核对结果",
            "skill": "none", "make_document": False,
            "requested_fact_ids": [],
            "product_json": "{}", "investor_json": "{}", **kw}


@pytest.fixture
def app(tmp_path):
    return Workbench(db=tmp_path / "product.db", out_dir=tmp_path / "out",
                     requested_mode="normal", port=0)


def _directive(messages):
    """重规划指令是最后一条 system 消息，由代码生成，不是模型写的。"""
    return next(m["content"] for m in reversed(messages) if m["role"] == "system")


def test_replan_runs_inside_the_explicit_line(app):
    """模型第二次遵守显式线：本轮按投研回答，而不是把问题退回给用户。"""
    calls = []

    def invoke(cid, messages):
        calls.append(messages)
        if len(calls) == 1:
            return answer("先看现金流。", **RISK_TOOL), {}
        # 只有真收到「只允许投研线操作」的指令才改口，模拟模型的正常反应。
        text = _directive(messages)
        if "compare_financial_reports" in text and "投研比较" in text:
            return answer("按投研口径：本会话缺少两期财报，未做比较。",
                          line="invest_research"), {}
        return answer("先看现金流。", **RISK_TOOL), {}

    service = ChatService(app, invoke)
    cid = service.new()["conversation"]["id"]
    message = service.send(cid, "@投研 帮我看看现金流风险", str(uuid.uuid4()))["messages"][-1]
    receipt = json.loads(message["receipt"])

    assert message["status"] == "ok", message["text"]
    assert len(calls) == 2
    assert receipt["explicit_replan"] == {
        "attempt": 1, "trigger": "explicit_line_conflicts_with_plan_tool",
        "explicit": "invest_research", "first_skill": "analyze_financial_risk",
        "second_skill": "none", "second_node": "invest_research",
        "outcome": "aligned", "executable": False}
    assert receipt["route"]["node"] == "invest_research"
    assert receipt["route"]["source"] == "explicit_user"
    assert receipt["route"]["clarification"]["status"] == "none"
    assert receipt["route"]["allowed_operations"] == ["compare_financial_reports",
                                                      "search_public_sources",
                                                      "fetch_public_source"]
    assert "replan_explicit" in receipt["calls"]
    assert receipt.get("tool_calls_used", 0) == 0
    # 另一条线的工具没有被执行，也没有被写进本轮轨迹。
    assert "analyze_financial_risk" not in receipt["route"]["allowed_operations"]


def test_replan_that_still_crosses_lines_is_refused_and_not_retried(app):
    """模型不听话时仍然拒答；且只重规划一次，不循环试探。"""
    calls = []

    def invoke(cid, messages):
        calls.append(messages)
        return answer("先看现金流。", **RISK_TOOL), {}

    service = ChatService(app, invoke)
    cid = service.new()["conversation"]["id"]
    message = service.send(cid, "@投研 帮我看看现金流风险", str(uuid.uuid4()))["messages"][-1]
    receipt = json.loads(message["receipt"])

    assert message["status"] == "refused"
    assert len(calls) == 2
    assert receipt["explicit_replan"]["outcome"] == "still_conflicts"
    assert receipt["explicit_replan"]["reason_code"] == "explicit_line_conflicts_with_plan_tool"
    assert receipt["guard_denial"]["code"] == "clarification_pending"
    assert receipt.get("tool_calls_used", 0) == 0
    # 唯一的轨迹是路由门禁阻断：业务节点被 skipped，没有任何工具真的跑过。
    receipts = receipt.get("workflow_receipts") or []
    assert [row["status"] for row in receipts] == ["blocked"]
    assert receipts[0]["contract"] == "chat-route-guard-v1"
    assert [row["status"] for row in receipts[0]["steps"]] == ["blocked", "skipped"]


def test_replan_failure_falls_back_to_clarification(app):
    """重规划这次调用本身失败：不猜、不顶替，回到澄清拒答。"""
    calls = []

    def invoke(cid, messages):
        calls.append(messages)
        if len(calls) == 1:
            return answer("先看现金流。", **RISK_TOOL), {}
        raise InvalidInput("本次回答格式不合法，未作为结果采纳")

    service = ChatService(app, invoke)
    cid = service.new()["conversation"]["id"]
    message = service.send(cid, "@投研 帮我看看现金流风险", str(uuid.uuid4()))["messages"][-1]
    receipt = json.loads(message["receipt"])

    assert message["status"] == "refused"
    assert receipt["explicit_replan"]["outcome"] == "replan_failed"
    assert receipt["guard_denial"]["code"] == "clarification_pending"
    # 重规划自己的格式失败不能冒充本轮最终状态的原因。
    assert "output_reject" not in receipt
    assert receipt["explicit_replan"].get("reject") is None


def test_replan_cannot_swap_the_review_kind(app):
    """文档核验类型由业务线决定：重规划顺手换成别的线，按仍然冲突处理。"""
    review = dict(skill="none", line="risk_review",
                  document_review={"kind": "memo_review", "attachment_id": "ATT-1"})

    def invoke(cid, messages):
        if _directive(messages).startswith("代码已记录"):
            return answer("已核对纪要。", **review), {}
        return answer("先看现金流。", **RISK_TOOL), {}

    service = ChatService(app, invoke)
    cid = service.new()["conversation"]["id"]
    message = service.send(cid, "@理财 帮我看看现金流风险", str(uuid.uuid4()))["messages"][-1]
    receipt = json.loads(message["receipt"])

    assert message["status"] == "refused"
    assert receipt["explicit_replan"]["outcome"] == "still_conflicts"
    assert receipt["explicit_replan"]["reason_code"] == "review_kind_conflicts_with_explicit"
    assert receipt["route"]["business_line"] == "wealth_edu"


def test_tools_disabled_skips_the_replan(app, monkeypatch):
    """工具关闭时不做重规划：这轮本来就不允许执行工具，多打一次模型只是白花钱。"""
    monkeypatch.setenv("FINRISK_CHAT_TOOL_CALLS", "0")
    calls = []

    def invoke(cid, messages):
        calls.append(messages)
        return answer("先看现金流。", **RISK_TOOL), {}

    service = ChatService(app, invoke)
    cid = service.new()["conversation"]["id"]
    message = service.send(cid, "@投研 帮我看看现金流风险", str(uuid.uuid4()))["messages"][-1]
    receipt = json.loads(message["receipt"])

    assert message["status"] == "failed"
    assert len(calls) == 1
    assert "explicit_replan" not in receipt


def test_line_mention_without_conflict_does_not_burn_a_replan(app):
    """没有冲突就不要多打一次模型：重规划只在冲突分支出现。"""
    calls = []

    def invoke(cid, messages):
        calls.append(messages)
        return answer("投研口径的初步看法。", line="invest_research"), {}

    service = ChatService(app, invoke)
    cid = service.new()["conversation"]["id"]
    message = service.send(cid, "@投研 交通银行的增长质量如何", str(uuid.uuid4()))["messages"][-1]
    receipt = json.loads(message["receipt"])

    assert message["status"] == "ok"
    assert len(calls) == 1
    assert "explicit_replan" not in receipt
