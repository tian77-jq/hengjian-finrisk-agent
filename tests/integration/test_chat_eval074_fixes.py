"""EVAL-074 失败清单的代码级修复回归（全部走 ChatService.send 的产品路径）。

每个用例对应一条已登记的失败项：
  F1 检索结果被固定文案覆盖 / F2 指标名不被识别 / F3 格式失败不可定位 /
  F4 门禁拒答状态语义 / F5 幂等复用未记账 / F6 显式 @业务线 被忽略 /
  F7 投研线没有 evidence_id 引用。
"""
import json
import uuid
from types import SimpleNamespace

import pytest

from finrisk.web.chat_service import ChatService
from finrisk.web.server import Workbench


def answer(reply="已核对，见下方依据。", **kw):
    return {"reply": reply, "title": "核对结果",
            "skill": "none", "make_document": False,
            "requested_fact_ids": [],
            "product_json": "{}", "investor_json": "{}", **kw}


@pytest.fixture
def app(tmp_path):
    return Workbench(db=tmp_path / "product.db", out_dir=tmp_path / "out",
                     requested_mode="normal", port=0)


# ---------------------------------------------------------------- F6 显式 @业务线

def test_mention_in_text_is_an_explicit_choice(app):
    service = ChatService(app, lambda *a: (answer("投研口径的初步看法。", line="invest_research"), {}))
    cid = service.new()["conversation"]["id"]
    view = service.send(cid, "@投研 交通银行的增长质量如何", str(uuid.uuid4()))
    message = view["messages"][-1]
    receipt = json.loads(message["receipt"])

    assert receipt["explicit_mention"] == {"mention": "投研", "line": "invest_research",
                                           "resolved_by": "text_mention"}
    assert receipt["intent"]["status"] == "explicit"
    assert receipt["route"]["signals"]["explicit"] == "invest_research"
    assert receipt["route"]["node"] == "invest_research"
    assert receipt["route"]["source"] == "explicit_user"
    assert message["status"] == "ok"


def test_mention_confers_no_authority_beyond_the_named_line(app):
    """文本 @ 只定业务线，不发放工具权限：另一条线的工具照旧被门禁拦住。"""
    service = ChatService(app, lambda *a: (answer(
        "先确认方向。", skill="analyze_financial_risk", line="risk_review",
        risk_groups=["M-RISK-CASH-PROFIT"]), {}))
    cid = service.new()["conversation"]["id"]
    view = service.send(cid, "@理财 帮我看看现金流风险", str(uuid.uuid4()))
    message = view["messages"][-1]
    receipt = json.loads(message["receipt"])

    assert receipt["route"]["business_line"] == "wealth_edu"
    assert receipt["route"]["clarification"]["status"] == "needed"
    assert receipt["guard_denial"]["code"] == "clarification_pending"
    assert message["status"] == "refused"
    assert receipt.get("tool_calls_used", 0) == 0


def test_explicit_parameter_wins_and_conflict_is_recorded(app):
    service = ChatService(app, lambda *a: (answer("按投教口径说明。", line="wealth_edu"), {}))
    cid = service.new()["conversation"]["id"]
    view = service.send(cid, "@投研 这个产品怎么看", str(uuid.uuid4()), expert="wealth_edu")
    receipt = json.loads(view["messages"][-1]["receipt"])

    assert receipt["explicit_mention"]["resolved_by"] == "explicit_parameter"
    assert receipt["explicit_mention"]["conflict_with"] == "wealth_edu"
    assert receipt["route"]["business_line"] == "wealth_edu"


# ---------------------------------------------------------------- F2 指标名归一

def test_registered_metric_label_is_accepted_as_scope(tmp_path, ws, task, sample):
    """清单里唯一的已登记标签可以直接用，不必逼模型背对象 ID。"""
    selected = sample["ocf_ytd_2026"].fact_id
    workbench = Workbench(db=ws.db_path, out_dir=tmp_path / "out",
                          requested_mode="normal", port=0)
    turns = iter([answer(skill="read_financial_disclosure", requested_fact_ids=["经营活动现金流量净额"]),
                  answer("经营现金流已按清单取数。")])
    service = ChatService(workbench, lambda *a: (next(turns), {}))
    cid = service.new()["conversation"]["id"]
    with service.connect() as db:
        db.execute("UPDATE conversation SET task_id=? WHERE id=?", (task.task_id, cid))
    message = service.send(cid, "只看经营活动现金流量净额", str(uuid.uuid4()))["messages"][-1]
    receipt = json.loads(message["receipt"])

    assert message["status"] == "ok", message["text"]
    assert [step["status"] for step in receipt["workflow_receipts"]] == ["completed"]
    assert [row["fact_id"] for row in receipt["tools"]["facts"]] == [selected]


@pytest.mark.parametrize("name", ["净利润率", "营业收入"])
def test_unknown_or_ambiguous_metric_name_fails_closed(tmp_path, ws, task, sample, name):
    """未登记的名字不猜；同一标签对应多条（累计/同期/单季）时也不猜。"""
    workbench = Workbench(db=ws.db_path, out_dir=tmp_path / "out",
                          requested_mode="normal", port=0)
    turns = iter([answer(skill="read_financial_disclosure", requested_fact_ids=[name]),
                  answer("指标无法识别，已说明缺口。")])
    service = ChatService(workbench, lambda *a: (next(turns), {}))
    cid = service.new()["conversation"]["id"]
    with service.connect() as db:
        db.execute("UPDATE conversation SET task_id=? WHERE id=?", (task.task_id, cid))
    receipt = json.loads(service.send(cid, f"只看{name}", str(uuid.uuid4()))["messages"][-1]["receipt"])

    assert [step["status"] for step in receipt["workflow_receipts"]] == ["failed"]
    error = receipt["tool_failures"][0]["error"]
    assert "无法识别" in error
    # 提示必须给出真实可用的对象 ID，否则模型只能再猜一次。
    assert "FCT-" in error


# ---------------------------------------------------------------- F5 幂等复用

def test_replayed_request_is_counted_without_new_message(app):
    service = ChatService(app, lambda *a: (answer("已回复。"), {}))
    cid = service.new()["conversation"]["id"]
    rid = str(uuid.uuid4())
    service.send(cid, "看一下理财材料", rid)
    before = len(service.state(cid)["messages"])
    service.send(cid, "看一下理财材料", rid)
    state = service.state(cid)

    assert len(state["messages"]) == before
    receipt = json.loads(state["messages"][-1]["receipt"])
    assert receipt["request_replays"] == 1


# ---------------------------------------------------------------- F3 格式失败定位

def _stub_runtime(monkeypatch, raw_text):
    from finrisk import modeladapter, routing
    from finrisk.modelconfig import ModelConfig
    cfg = ModelConfig(mode="stub", provider="deepseek/direct",
                      model_id="deepseek-flash", role="deepseek")

    class Runtime:
        def __init__(self, *args, **kwargs):
            pass

        def invoke(self, req):
            result = modeladapter.ModelResult(req.request_id, "ok", raw_text=raw_text, test_double=True)
            return result, SimpleNamespace(as_dict=lambda: {"status": "ok", "test_double": True,
                                                            "empty_content": False})

    monkeypatch.setattr(routing, "load_role_config", lambda *a, **kw: cfg)
    monkeypatch.setattr(routing, "decide_route", lambda *a, **kw: SimpleNamespace(
        blocks_real_call=False, role=routing.ModelRole.DEEPSEEK))
    monkeypatch.setattr(routing, "resolve_dispatch_config", lambda *a: (cfg, ()))
    monkeypatch.setattr(modeladapter, "build_adapter", lambda *a: object())
    monkeypatch.setattr(modeladapter, "ModelRuntime", Runtime)


def test_format_failure_records_stage_and_offending_keys(app, monkeypatch):
    _stub_runtime(monkeypatch, json.dumps({"title": "只有标题"}))
    service = ChatService(app)
    cid = service.new()["conversation"]["id"]
    message = service.send(cid, "看一下这份财报", str(uuid.uuid4()))["messages"][-1]
    receipt = json.loads(message["receipt"])

    assert message["status"] == "failed"
    assert receipt["output_reject"]["stage"] == "contract"
    assert receipt["output_reject"]["raw_chars"] > 0
    assert "title" in receipt["output_reject"]["keys"]


# ---------------------------------------------------------------- F7 投研证据闭环

def test_comparison_observation_carries_evidence_references():
    from finrisk.web.chat_observation import observation_blocks, project_tool_result

    tools = {"skill": "两期投研",
             "comparison_records": [{
                 "label": "本期累计营业收入", "value": "215653", "unit": "百万元",
                 "period": ["2026-01-01", "2026-09-30"], "page": 12, "table": "合并利润表",
                 "row": "营业收入", "column": "本期", "reference": "FCT-1",
                 "evidence_id": "EV-1", "attachment_id": "ATT-1",
                 "file": "2026三季报.pdf", "sha256": "ab" * 32}],
             "comparison_calculation": None, "comparison_calculations": [],
             "comparison_gaps": []}
    observation = project_tool_result(tools)

    assert [item["reference"] for item in observation["source_refs"]] == ["EV-1"]
    assert observation["source_refs"][0]["document_sha256"] == "ab" * 32
    assert [item["source_ref"] for item in observation["numeric_records"]] == ["EV-1"]
    text = json.dumps(observation_blocks(observation), ensure_ascii=False)
    # 正文表格与依据段落指向同一组编号；原值只出现一次，不重复出表。
    assert "来源 1" in text and "第 12 页" in text
    assert text.count("215653") == 1


# ---------------------------------------------------------------- F1 候选不被吞

def _web_stub(monkeypatch, observed):
    from finrisk.websearch import WebSearchService

    def execute(self, verb, body):
        observed.append(verb)
        return {"status": "ok", "request_id": body["request_id"],
                "payload": {"url": "https://example.test/report"},
                "data": [{"candidate_id": "WEB-one", "title": "公开候选",
                          "url": "https://example.test/report"}]}

    monkeypatch.setattr(WebSearchService, "execute", execute)


def test_search_draft_with_candidates_is_kept(app, monkeypatch):
    observed = []
    _web_stub(monkeypatch, observed)
    text = "请联网查找：交通银行 年报"
    plan = dict(skill="search_public_sources", web_intent="required",
                web_authorization_span={"start": 0, "end": text.index("：")},
                web_query_spans=[{"start": text.index("交通银行"), "end": len(text)}])

    def invoke(cid, messages):
        if not observed:
            return answer(**plan), {}
        # 已看过结果，又请求同一次检索；草稿里已经写上了候选地址。
        return answer("已按检索结果列出：公开候选 — https://example.test/report", **plan), {}

    service = ChatService(app, invoke)
    cid = service.new()["conversation"]["id"]
    message = service.send(cid, text, str(uuid.uuid4()))["messages"][-1]
    receipt = json.loads(message["receipt"])

    assert observed == ["search"]
    assert receipt["duplicate_tool_request"] is True
    assert receipt["duplicate_reply"] == "model_draft_with_evidence"
    assert "https://example.test/report" in message["text"]
    assert message["status"] == "ok"


def test_duplicate_request_without_draft_closes_on_existing_result(app, monkeypatch):
    observed = []
    _web_stub(monkeypatch, observed)
    text = "请联网查找：交通银行 年报"
    plan = dict(skill="search_public_sources", web_intent="required",
                web_authorization_span={"start": 0, "end": text.index("：")},
                web_query_spans=[{"start": text.index("交通银行"), "end": len(text)}])
    calls = []

    def invoke(cid, messages):
        calls.append(messages)
        if len(calls) == 1:
            return answer(**plan), {}
        if len(calls) == 2:
            return answer("我再检索一次。", **plan), {}
        return answer("已取得候选；同一检索未重复执行。"), {}

    service = ChatService(app, invoke)
    cid = service.new()["conversation"]["id"]
    message = service.send(cid, text, str(uuid.uuid4()))["messages"][-1]
    receipt = json.loads(message["receipt"])

    assert observed == ["search"]
    assert len(calls) == 3
    assert receipt["duplicate_tool_request"] is True
    assert "closure_duplicate" in receipt["calls"]
    assert "已取得候选" in message["text"]
    assert "已保留此前核对结果" not in message["text"]
    assert message["status"] == "ok"
