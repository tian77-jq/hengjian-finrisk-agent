"""P2B 失败投影测试：失败消息可见路由/活动/有效候选，不泄露内部回执。

模型、HTTP、工具均为替身：本文件只测 customer_state 的纯投影逻辑，
不调用任何真实服务。测试覆盖 P2B-REVIEW-FIX.txt 的 5 条修正意见。
"""
import json

from finrisk.web.chat_service import customer_state


def _message(status, receipt, text="出错了"):
    return {"role": "assistant", "status": status, "text": text,
            "receipt": json.dumps(receipt, ensure_ascii=False)}


def _state(*messages):
    return {"messages": list(messages)}


def test_failed_message_shows_route_and_activity():
    receipt = {"route": {"node": "risk_review", "label": "财报核验", "source": "plan",
                         "executable": True, "authority_digest": "SECRET_AUTHORITY",
                         "allowed_operations": ["analyze_financial_risk"],
                         "signals": {"internal_path": "PRIVATE_INTERNAL_PATH"}},
               "activity": {"seq": 1, "operation": "analyze_financial_risk",
                            "skill": "财报风险分析", "node": "risk_review", "ms": 12,
                            "status": "failed", "items": [], "summary": "未完成"}}
    state = customer_state(_state(_message("failed", receipt)))
    message = state["messages"][0]
    assert message["status"] == "failed"
    presentation = message["presentation"]
    assert presentation["version"] == "chat-content-v1"
    assert presentation["route"]["node"] == "risk_review"
    assert presentation["route"]["executable"] is True
    assert "authority_digest" not in presentation["route"]
    assert "allowed_operations" not in presentation["route"]
    assert "signals" not in presentation["route"]
    # 旧版把 list 当 dict，轨迹会在这一步丢失；现在始终是列表。
    assert isinstance(presentation["activity"], list)
    assert presentation["activity"][0]["status"] == "failed"
    assert presentation["blocks"][0]["text"][0]["text"] == "出错了"
    rendered = json.dumps(presentation, ensure_ascii=False)
    assert "SECRET_AUTHORITY" not in rendered and "PRIVATE_INTERNAL_PATH" not in rendered


def test_failed_activity_is_always_a_list_of_steps():
    """审查意见 1：实际回执是 list[dict]，逐元素投影，不整体当单个对象。"""
    receipt = {"activity": [
        {"seq": 1, "operation": "search_public_sources", "skill": "搜索公开资料",
         "node": "shared", "ms": 1, "status": "partial", "summary": "检索到 1 条候选",
         "items": [{"title": "候选A", "url": "https://example.cn/a",
                    "snippet": "内部摘要不应外发", "candidate_id": "WEB-1"}]},
        {"seq": 2, "operation": "fetch_public_source", "skill": "读取已选公开资料",
         "node": "shared", "ms": 1, "status": "failed", "summary": "读取未完成",
         "items": []},
    ]}
    presentation = customer_state(_state(_message("failed", receipt)))["messages"][0]["presentation"]
    activity = presentation["activity"]
    assert isinstance(activity, list) and len(activity) == 2
    assert [step["seq"] for step in activity] == [1, 2]
    assert activity[0]["status"] == "partial" and activity[1]["status"] == "failed"
    assert activity[0]["items"][0]["url"] == "https://example.cn/a"
    assert "snippet" not in activity[0]["items"][0]
    assert "candidate_id" not in activity[0]["items"][0]
    rendered = json.dumps(presentation, ensure_ascii=False)
    assert "内部摘要不应外发" not in rendered


def test_failed_legacy_single_activity_is_wrapped():
    receipt = {"activity": {"seq": 3, "status": "failed", "summary": "旧格式单条"}}
    presentation = customer_state(_state(_message("failed", receipt)))["messages"][0]["presentation"]
    assert isinstance(presentation["activity"], list)
    assert len(presentation["activity"]) == 1
    assert presentation["activity"][0]["seq"] == 3


def test_failed_without_evidence_is_honest():
    state = customer_state(_state(_message("failed", {})))
    presentation = state["messages"][0]["presentation"]
    assert presentation["version"] == "chat-content-v1"
    assert len(presentation["blocks"]) == 1
    assert "route" not in presentation and "activity" not in presentation


def test_failed_with_web_candidates_shows_them_unverified():
    observation = {"version": "chat-observation-v1", "kind": "search_public_sources",
                   "input_provenance": "公开网页是待核对资料。",
                   "findings": [], "missing_information": [],
                   "numeric_records": [], "source_refs": [],
                   "web_candidates": [{"title": "交通银行2026年三季报", "url": "https://example.cn/a",
                                       "candidate_id": "c1", "snippet": "…"}]}
    receipt = {"observations": [observation]}
    rendered = json.dumps(customer_state(_state(_message("failed", receipt)))["messages"][0]["presentation"],
                          ensure_ascii=False)
    assert "交通银行2026年三季报" in rendered
    assert "已核实" not in rendered and "verified" not in rendered.lower()


def test_failed_does_not_leak_calls_or_secret():
    receipt = {"calls": [{"prompt": "SECRET-SENTINEL", "provider_output": "SECRET-SENTINEL"}],
               "route": {"node": "wealth_edu"},
               "activity": {"seq": 2, "status": "failed", "summary": "x", "prompt": "SECRET-SENTINEL"}}
    state = customer_state(_state(_message("failed", receipt)))
    rendered = json.dumps(state["messages"][0], ensure_ascii=False)
    assert "SECRET-SENTINEL" not in rendered
    assert "prompt" not in rendered
    assert "provider_output" not in rendered
    assert "prompt" not in state["messages"][0]["presentation"]["activity"][0]


def test_ok_projection_unchanged():
    """审查意见 2：JSON 往返后对象身份不可能保留，按值与业务字段一致性断言。"""
    presentation = {"version": "chat-content-v1", "blocks": answer_blocks_style(), "sources": []}
    receipt = {"presentation": presentation}
    state = customer_state(_state(_message("ok", receipt, "已完成核对")))
    projected = state["messages"][0]["presentation"]
    assert projected == presentation
    assert projected["version"] == presentation["version"]
    assert projected["blocks"] == presentation["blocks"]
    assert projected["sources"] == presentation["sources"]


def answer_blocks_style():
    return [{"kind": "paragraph", "text": [{"text": "已完成核对", "strong": False}]}]


def test_partial_bad_observation_does_not_sink_valid_one():
    good = {"version": "chat-observation-v1", "kind": "search_public_sources",
            "input_provenance": "公开网页是待核对资料。",
            "findings": [], "missing_information": [], "numeric_records": [],
            "source_refs": [], "web_candidates": [{"title": "候选A", "url": "https://example.cn/a"}]}
    bad = {"version": "chat-observation-v1", "input_provenance": None}  # 缺字段
    receipt = {"observations": [good, bad]}
    rendered = json.dumps(customer_state(_state(_message("failed", receipt)))["messages"][0]["presentation"],
                          ensure_ascii=False)
    assert "候选A" in rendered
    assert rendered.count("候选A") == 1
    assert "缺损" in rendered  # 缺损被记录，而不是静默吞掉


def test_unexpected_exception_is_not_swallowed():
    """审查意见 4：不捕获 Exception；程序性错误必须抛出。"""
    from finrisk.web.chat_service import _safe_observation_blocks
    class Broken:
        def __getitem__(self, key):
            raise RuntimeError("programming error")
    try:
        _safe_observation_blocks(Broken())
    except RuntimeError:
        return
    raise AssertionError("RuntimeError was swallowed")


def test_failed_with_existing_presentation_reuses_by_value_and_filters_secrets():
    """审查意见 3：复用已有 presentation 也要过滤 route/activity 内部字段。"""
    presentation = {"version": "chat-content-v1",
                    "blocks": [{"kind": "paragraph", "text": [{"text": "收尾前的结果", "strong": False}]}],
                    "sources": [], "tool_calls": 2,
                    "route": {"node": "risk_review", "label": "财报核验",
                              "authority_digest": "SECRET_AUTHORITY",
                              "user_message_hash": "SECRET_MESSAGE_HASH",
                              "signals": {"internal_path": "PRIVATE_INTERNAL_PATH"},
                              "clarification": {"status": "needed", "reason_code": "x",
                                                "message": "请澄清", "internal": "SECRET"}},
                    "activity": [{"seq": 1, "status": "failed", "summary": "x",
                                  "prompt": "SECRET-SENTINEL"}]}
    receipt = {"presentation": presentation}
    projected = customer_state(_state(_message("failed", receipt)))["messages"][0]["presentation"]
    # 按值与业务字段一致性断言，不用 is（JSON 往返后身份不可能相同）
    assert projected["version"] == presentation["version"]
    assert projected["blocks"] == presentation["blocks"]
    assert projected["tool_calls"] == 2
    assert projected["route"]["node"] == "risk_review"
    assert projected["route"]["clarification"]["status"] == "needed"
    assert "internal" not in projected["route"]["clarification"]
    assert isinstance(projected["activity"], list)
    rendered = json.dumps(projected, ensure_ascii=False)
    for sentinel in ("SECRET_AUTHORITY", "SECRET_MESSAGE_HASH", "PRIVATE_INTERNAL_PATH",
                     "SECRET-SENTINEL", "\"internal\""):
        assert sentinel not in rendered
