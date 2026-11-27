"""Routing contracts.

The business node is decided by **structured model output** (tool choice, or an
independent intent model's choice), never by keywords. Code only applies a fixed
precedence and records disagreement — these tests lock that precedence down.
"""
from finrisk.web.chat_router import NODE_LABEL, decide, node_for_skill, node_skills


def hint(line, probability=None, status="ok", decision="accepted"):
    return {"status": status, "line": line, "decision_reason": decision,
            "answer": {"type": "choice", "status": "ok", "choice": line,
                       "selected_probability": probability}}


def test_explicit_expert_choice_conflict_requires_clarification():
    from finrisk.web.chat_router import authorize

    decision = decide(explicit="wealth_edu", plan_skill="analyze_financial_risk",
                      hint=hint("risk_review", 0.99), line="risk_review")
    assert decision["node"] == "wealth_edu"
    assert decision["label"] == "理财与投教"
    assert decision["source"] == "explicit_user"
    # 显式 @专家 与模型所选工具的业务线冲突：不再换标签照跑，先澄清。
    assert decision["executable"] is False
    assert decision["clarification"]["status"] == "needed"
    assert decision["clarification"]["reason_code"] == "explicit_line_conflicts_with_plan_tool"
    assert "analyze_financial_risk" not in decision["allowed_operations"]
    denial = authorize(decision, "analyze_financial_risk")
    assert denial is not None
    assert denial["code"] == "clarification_pending"

def test_model_tool_choice_decides_node_and_records_disagreement():
    decision = decide(plan_skill="compare_financial_reports",
                      hint=hint("risk_review", 0.97), line="risk_review")
    assert decision["node"] == "invest_research"
    assert decision["source"] == "model_plan"
    assert decision["conflict"] == {"plan_node": "invest_research",
                                    "hint_node": "risk_review",
                                    "hint_probability": 0.97,
                                    "resolved_by": "model_plan"}


def test_intent_model_alone_selects_node_but_cannot_execute_a_tool():
    decision = decide(plan_skill="none", hint=hint("wealth_edu", 0.91), line="auto")
    assert decision["node"] == "wealth_edu"
    assert decision["source"] == "model_hint"
    # 只有节点、没有带参数的工具：路由到位，但不谎称执行过工具。
    assert decision["executable"] is False


def test_intent_model_below_threshold_falls_back_to_general():
    decision = decide(plan_skill="none", hint=hint("risk_review", 0.55), line="auto")
    assert decision["node"] == "general"
    assert decision["source"] == "hint_below_threshold"
    assert decision["executable"] is False


def test_conversation_line_is_kept_when_no_other_signal():
    decision = decide(plan_skill="none", hint={"status": "disabled"}, line="wealth_edu")
    assert decision["node"] == "wealth_edu"
    assert decision["source"] == "conversation_line"


def test_shared_retrieval_does_not_change_business_line():
    assert node_for_skill("search_public_sources") is None
    assert node_for_skill("fetch_public_source") is None
    assert node_for_skill("read_financial_disclosure") == "risk_review"
    assert node_for_skill("analyze_financial_risk") == "risk_review"
    assert node_for_skill("compare_financial_reports") == "invest_research"
    assert node_for_skill("check_product_terms") == "wealth_edu"
    assert node_for_skill("none") is None


def test_every_product_node_exposes_its_skills():
    assert node_skills("invest_research") == ["compare_financial_reports"]
    assert "check_product_terms" in node_skills("wealth_edu")
    assert set(node_skills("risk_review")) == {"read_financial_disclosure",
                                               "analyze_financial_risk"}
    assert set(NODE_LABEL) == {"risk_review", "invest_research", "wealth_edu", "general", "shared"}
