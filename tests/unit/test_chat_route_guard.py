"""P1 checkpoint 1: the route decision constrains real dispatch in ``execute``.

Business tools are recording doubles. No model, network or real workspace call;
this file proves code-path behaviour only, not live entry acceptance.
"""
import json
import uuid

import pytest

from finrisk.web.chat_router import (ROUTE_VERSION, allowed_operations_for, authorize,
                                     decide)
from finrisk.web.chat_workflow import execute

CONV = {"id": "CHAT-route-guard", "task_id": None}
SHARED = ["search_public_sources", "fetch_public_source"]


def hint(line, probability, decision="accepted"):
    """Shape of ``ChatService._business_hint``: below threshold the line is unknown."""
    return {"status": "ok", "line": line if decision == "accepted" else "unknown",
            "decision_reason": decision,
            "answer": {"type": "choice", "status": "ok", "choice": line,
                       "selected_probability": probability}}


class RecordingService:
    def __init__(self):
        self.calls = []

    def _tools(self, conversation, plan):
        self.calls.append(plan["skill"])
        return {"skill": "财报风险线索", "risk_claims": [{"text": "synthetic"}],
                "risk_gaps": {}}


def dispatch(route, skill, *, step=1, service=None):
    plan = {"skill": skill, "requested_fact_ids": [], "risk_groups": ["M-RISK-CASH-PROFIT"]}
    return execute(service, CONV, plan, question="q", request_id=str(uuid.uuid4()),
                   step=step, route=route)


def conflicting_route():
    return decide(explicit="wealth_edu", plan_skill="analyze_financial_risk",
                  plan_line="risk_review", hint={"status": "explicit", "line": "wealth_edu"},
                  line="wealth_edu")


def test_explicit_line_conflicting_with_plan_tool_needs_clarification():
    route = conflicting_route()
    assert route["version"] == ROUTE_VERSION
    assert route["node"] == "wealth_edu" and route["business_line"] == "wealth_edu"
    assert route["executable"] is False
    assert route["clarification"]["status"] == "needed"
    assert route["clarification"]["reason_code"] == "explicit_line_conflicts_with_plan_tool"
    assert route["allowed_operations"] == ["check_product_terms", *SHARED]
    assert route["conflict"]["resolved_by"] == "clarification"


@pytest.mark.parametrize("step", [1, 2, 3])
def test_conflicting_tool_never_reaches_business_code(step):
    """step 1 = first dispatch, 2 = retry after failure, 3 = replan after fetch."""
    service = RecordingService()
    route = conflicting_route()
    # chat_service rewrites node/source/executable after a tool runs; that must not widen rights.
    rewritten = {**route, "node": "risk_review", "source": "tool_execution", "executable": True}
    for candidate in (route, rewritten):
        outcome, receipt, error, activity = dispatch(candidate, "analyze_financial_risk",
                                                     step=step, service=service)
        assert outcome is None
        assert "请确认" in error
        assert receipt["status"] == "blocked"
        assert [s["execution_status"] for s in receipt["steps"]] == ["succeeded", "not_run"]
        assert activity["status"] == "blocked" and activity["seq"] == step
        assert activity["guard"]["code"] == "clarification_pending"
        json.dumps(receipt, ensure_ascii=False)
    assert service.calls == []


def test_explicit_legal_request_runs_even_when_jev_is_low():
    route = decide(explicit="risk_review", plan_skill="analyze_financial_risk",
                   hint=hint("risk_review", 0.31, decision="below_threshold"), line="auto")
    assert route["executable"] is True and route["clarification"]["status"] == "none"
    service = RecordingService()
    outcome, receipt, error, activity = dispatch(route, "analyze_financial_risk", service=service)
    assert error is None
    assert service.calls == ["analyze_financial_risk"]
    assert receipt["status"] == "completed"
    assert [s["skill_id"] for s in receipt["steps"]] == ["chat.route", "chat.analyze_financial_risk"]
    assert receipt["outputs"]["chat.route"]["guard"]["code"] == "allowed"
    assert activity["status"] == "ok" and activity["node"] == "risk_review"


def test_low_jev_does_not_block_a_legal_model_tool_choice():
    route = decide(plan_skill="check_product_terms", plan_line="wealth_edu",
                   hint=hint("wealth_edu", 0.49, decision="below_threshold"), line="auto")
    assert route["node"] == "wealth_edu" and route["source"] == "model_plan"
    assert route["executable"] is True
    assert authorize(route, "check_product_terms") is None


def test_shared_retrieval_stays_inside_the_explicit_line():
    route = decide(explicit="wealth_edu", plan_skill="search_public_sources",
                   hint={"status": "explicit", "line": "wealth_edu"}, line="wealth_edu")
    assert route["node"] == "wealth_edu" and route["business_line"] == "wealth_edu"
    assert route["executable"] is True
    assert authorize(route, "search_public_sources") is None
    assert authorize(route, "fetch_public_source") is None
    assert authorize(route, "analyze_financial_risk")["code"] == "operation_not_allowed"


def test_shared_node_keeps_the_conversation_line_for_permissions():
    route = decide(plan_skill="search_public_sources", line="risk_review")
    assert route["node"] == "shared" and route["label"] == "公开资料检索"
    assert route["business_line"] == "risk_review"
    assert route["business_line_source"] == "conversation_line"
    assert authorize(route, "analyze_financial_risk") is None
    assert authorize(route, "check_product_terms")["code"] == "operation_not_allowed"


def test_tool_replan_after_fetch_cannot_switch_line():
    service = RecordingService()
    route = decide(plan_skill="fetch_public_source", line="wealth_edu")
    outcome, receipt, error, activity = dispatch(route, "compare_financial_reports",
                                                 step=3, service=service)
    assert outcome is None and activity["guard"]["code"] == "operation_not_allowed"
    assert "投研比较" in error
    assert service.calls == []


def test_allowed_operations_follow_the_registered_mapping():
    assert allowed_operations_for("general") == SHARED
    assert allowed_operations_for("invest_research") == ["compare_financial_reports", *SHARED]
    assert allowed_operations_for("risk_review") == [
        "read_financial_disclosure", "analyze_financial_risk", *SHARED]


def test_permission_fields_cannot_be_rewritten_by_callers():
    route = decide(explicit="wealth_edu", plan_skill="check_product_terms",
                   hint={"status": "explicit", "line": "wealth_edu"}, line="wealth_edu")
    widened = {**route, "allowed_operations": route["allowed_operations"] + ["analyze_financial_risk"]}
    switched = {**route, "business_line": "risk_review",
                "allowed_operations": allowed_operations_for("risk_review")}
    cleared = {**conflicting_route(),
               "clarification": {"status": "none", "reason_code": None, "message": None}}
    legacy = {"version": "chat-route-v1", "node": "risk_review", "source": "operation",
              "executable": True}
    for tampered in (widened, switched, cleared, legacy):
        assert authorize(tampered, "analyze_financial_risk")["code"] == "route_invalid"


def test_missing_route_is_blocked_instead_of_defaulted():
    service = RecordingService()
    outcome, receipt, error, activity = dispatch(None, "analyze_financial_risk", service=service)
    assert outcome is None and activity["guard"]["code"] == "route_missing"
    assert receipt["outputs"]["chat.route"]["route"] is None
    assert service.calls == []


def test_unknown_operation_fails_precisely_without_key_error():
    service = RecordingService()
    route = decide(explicit="risk_review", plan_skill="analyze_financial_risk")
    outcome, receipt, error, activity = dispatch(route, "delete_everything", service=service)
    assert activity["guard"]["code"] == "unknown_operation" and "delete_everything" in error
    assert receipt["wf_id"] == "wf.chat.unknown" and activity["operation"] is None
    _, _, missing, _ = execute(service, CONV, {}, question="q", request_id=str(uuid.uuid4()),
                               step=1, route=route)
    assert "未提供" in missing
    assert service.calls == []


def answer(**kw):
    base = {"reply": "已处理。", "title": "核对", "skill": "none", "make_document": False,
            "requested_fact_ids": [], "product_json": "{}", "investor_json": "{}"}
    base.update(kw)
    return base


@pytest.fixture
def chat_service_factory(tmp_path, monkeypatch):
    monkeypatch.delenv("FINRISK_CHAT_TOOL_CALLS", raising=False)
    from finrisk.web.chat_service import ChatService
    from finrisk.web.server import Workbench
    app = Workbench(db=tmp_path / "product.db", out_dir=tmp_path / "out",
                    requested_mode="normal", port=0)

    def build(plans):
        turns = iter(plans)
        service = ChatService(app, lambda *args: (next(turns), {}))
        calls = []

        def record(conversation, plan):
            calls.append(plan["skill"])
            return None

        service._tools = record
        return service, calls

    return build


def test_service_entry_blocks_wrong_line_tool_on_first_dispatch(chat_service_factory):
    # 首次选线冲突会先按显式线重规划一次（有界）；这里让模型两次都不听话，
    # 门禁仍然在派发前拦住，工具一次都不执行。
    service, calls = chat_service_factory([
        answer(skill="analyze_financial_risk", line="risk_review",
               risk_groups=["M-RISK-CASH-PROFIT"]),
        answer(skill="analyze_financial_risk", line="risk_review",
               risk_groups=["M-RISK-CASH-PROFIT"])])
    cid = service.new()["conversation"]["id"]
    view = service.send(cid, "看看这份财报的现金流风险", str(uuid.uuid4()), expert="wealth_edu")
    message = view["messages"][-1]
    receipt = json.loads(message["receipt"])
    assert calls == []
    assert receipt["explicit_replan"]["outcome"] == "still_conflicts"
    # 门禁拒答按设计拒绝：状态标 refused，与「跑挂了」的 failed 区分开。
    assert message["status"] == "refused" and "请确认" in message["text"]
    assert receipt["route"]["executable"] is False
    assert receipt["route"]["clarification"]["status"] == "needed"
    assert [step["status"] for step in receipt["activity"]] == ["blocked"]
    assert receipt["activity"][0]["guard"]["code"] == "clarification_pending"
    assert receipt["workflow_receipts"][0]["status"] == "blocked"
    assert receipt.get("tool_calls_used", 0) == 0


def test_service_entry_blocks_wrong_line_tool_on_retry(chat_service_factory):
    service, calls = chat_service_factory([
        answer(skill="compare_financial_reports", report_attachment_ids=[]),
        answer(skill="analyze_financial_risk", risk_groups=["M-RISK-CASH-PROFIT"])])
    cid = service.new()["conversation"]["id"]
    view = service.send(cid, "比较两期营业收入", str(uuid.uuid4()), expert="invest_research")
    receipt = json.loads(view["messages"][-1]["receipt"])
    assert calls == []
    assert receipt["self_heal"][0]["next_skill"] == "analyze_financial_risk"
    assert [step["status"] for step in receipt["activity"]] == ["failed", "blocked"]
    assert receipt["activity"][1]["guard"]["code"] == "operation_not_allowed"
    assert view["messages"][-1]["status"] == "refused"
    assert receipt["guard_denial"]["code"] == "operation_not_allowed"
