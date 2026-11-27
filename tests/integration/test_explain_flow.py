"""Phase 4A §七（离线）：以实际任务为中心的解释草稿正反例与故障注入。

**所有生成均使用明确标注的 StubProvider 测试替身**（test_double=True）。
本文件不评价模型语义表现；真实模型的证据综合质量须在具备接口条件后
另用小批次真实调用评价，不得用这里的替身成绩替代。
"""
from __future__ import annotations

import json

import pytest

from finrisk import actions, explain
from finrisk.domain import ClaimRef
from finrisk.enums import ClaimType, RefKind, SupportStatus
from finrisk.explainprompt import SCHEMA_VERSION
from finrisk.modeladapter import ModelResult, ModelRuntime, StubProvider, build_adapter
from finrisk.modelconfig import for_tests
from finrisk.service import FactRef

STUB = for_tests(mode="stub")


@pytest.fixture()
def ready(ws, task, doc, sample):
    """真实 Workspace：已确认事实 + 确定性计算 + 一条确定性模板结论。"""
    calc = ws.run_calc(task, "SPEC-001", {
        "ocf": FactRef.of(sample["ocf_ytd_2026"]),
        "profit": FactRef.of(sample["profit_ytd_2026"])})
    ws.add_claim(task, text="经营现金流与净利润倍数由确定性计算给出",
                 claim_type=ClaimType.NUMERIC,
                 refs=(ClaimRef(kind=RefKind.CALC, ref_id=calc.calc_id),),
                 support=SupportStatus.SUPPORTED)
    return ws, task, doc


def _output(inp, **over) -> str:
    cal = sorted(inp.ctx.calc_ids)
    # Phase 4B：口径必须取自**本条解释实际引用的那条事实**，
    # 不能从三个全局集合里各取第一个拼成一个输入中不存在的组合。
    fids = sorted(inp.ctx.fact_ids)[:1]
    ev = sorted({ev for ref in fids + cal[:1] for ev in inp.ctx.evidence_by_ref[ref]})
    scope = inp.ctx.scope_of(fids[0]) if fids else None
    ent = scope["entity_id"] if scope else sorted(inp.ctx.entity_ids)[0]
    per = scope["period"] if scope else sorted(inp.ctx.periods)[0]
    unit = scope["unit_code"] if scope else sorted(inp.ctx.unit_codes)[0]
    it = {
        "item_id": "EI-1",
        "phenomenon": "经营现金流与净利润之间的关系需要结合披露原文解释",
        "kind": "disclosure_fact",
        "fact_refs": sorted(inp.ctx.fact_ids)[:1],
        "calc_refs": cal[:1], "evidence_refs": ev[:1], "candidate_refs": [],
        "support_extent": "披露原文支持到已列示期间与合并口径",
        "possible_causes": [], "hypotheses": [],
        "insufficient": [], "cannot_conclude": [],
        "entity_id": ent, "period": per, "unit_code": unit,
        "value_ref": ({"calc_id": cal[0], "value": inp.ctx.calc_values[cal[0]]}
                      if cal and inp.ctx.scope_of(cal[0]) == scope else None),
    }
    it.update(over.pop("item", {}))
    body = {"schema_version": SCHEMA_VERSION, "task_id": inp.task_id,
            "explanation_items": [it],
            "global_gaps": [], "global_cannot_conclude": []}
    body.update(over)
    return json.dumps(body, ensure_ascii=False)


def _runtime(outcome, *, label="flow-test") -> ModelRuntime:
    return ModelRuntime(STUB, StubProvider(outcome, config=STUB, label=label))


def _generate(ws, task_id, outcome, *, focus=(), **kw):
    inp = explain.build_explanation_input(ws, task_id, focus)
    rt = kw.pop("runtime", None) or _runtime(
        outcome(inp) if callable(outcome) else outcome)
    return explain.generate_draft(ws, task_id=task_id, focus=focus,
                                  config=STUB, runtime=rt, **kw)


# --------------------------------------------------------------------------- #
# 正常生成 + 不改正式状态
# --------------------------------------------------------------------------- #
def test_normal_explanation_generated_and_explicitly_labeled_as_test_double(ready):
    ws, task, _ = ready
    d = _generate(ws, task.task_id, lambda inp: _output(inp))
    assert d["status"] == "generated", d.get("failure")
    assert d["items"] and d["call"]["test_double"] is True
    assert d["checks"]["structure"]["status"] == "passed"
    assert d["checks"]["numeric"]["status"] == "passed"
    assert d["checks"]["semantic_support"]["status"] == "unreviewed"
    assert d["checks"]["human_decision"]["status"] == "pending"
    assert explain.draft_view(d)["display_kind"] == "测试替身生成的解释草稿（非正式）"


def test_generation_does_not_change_facts_calcs_claims_or_reviews(ready):
    ws, task, _ = ready
    before = (
        len(ws.store.facts.list_facts(task.task_id)),
        len(ws.store.calcs.list(task.task_id)),
        len(ws.store.claims.list(task.task_id)),
        len(ws.store.reviews.list_for_task(task.task_id)),
        [c.review_state for c in ws.store.claims.list(task.task_id)],
        explain.compute_basis_hash(ws, task.task_id),
    )
    _generate(ws, task.task_id, lambda inp: _output(inp))
    after = (
        len(ws.store.facts.list_facts(task.task_id)),
        len(ws.store.calcs.list(task.task_id)),
        len(ws.store.claims.list(task.task_id)),
        len(ws.store.reviews.list_for_task(task.task_id)),
        [c.review_state for c in ws.store.claims.list(task.task_id)],
        explain.compute_basis_hash(ws, task.task_id),
    )
    assert before == after, "解释生成不得改动事实/计算/复核决定或依据"


def test_input_excludes_answers_and_marks_retrieval_as_candidate(ready):
    ws, task, _ = ready
    inp = explain.build_explanation_input(
        ws, task.task_id,
        retrieval_candidates=[{"candidate_id": "CND-RET-1",
                               "quote": "检索召回片段，尚未判断相关性"}])
    p = inp.payload
    assert p["allow_decisions"] is False
    assert p["allow_publish_eligibility"] is False
    assert all(c["support_status"] == "candidate" for c in p["candidates"])
    assert "candidate" in p["retrieval_candidate_note"]
    assert all(c["kind"] == "deterministic_template"
               for c in p["deterministic_template_conclusions"])
    low = json.dumps(p, ensure_ascii=False).lower()
    for banned in ("expected_answer", "scoring_rule", "test_oracle", "标准答案"):
        assert banned not in low, f"测试真值/评分规则不得进入模型上下文：{banned}"


# --------------------------------------------------------------------------- #
# 证据不足 / 错主体 / 冲突资料 / 引用与数值 / 提示注入
# --------------------------------------------------------------------------- #
def test_evidence_gap_keeps_supported_part_and_lists_gaps(ready):
    ws, task, _ = ready
    d = _generate(ws, task.task_id, lambda inp: _output(
        inp,
        item={"insufficient": ["未取得分部现金流附注"],
              "cannot_conclude": ["不能判断该关系是否具有持续性"]},
        global_gaps=["缺少上年同期可比口径"],
        global_cannot_conclude=["不能作舞弊认定"]))
    assert d["status"] == "generated", d.get("failure")
    assert d["items"], "有支持部分不得被整题全拒"
    assert any("分部" in g for g in d["gaps"])
    assert any("舞弊" in g for g in d["gaps"])


def test_wrong_subject_rejected(ready):
    ws, task, _ = ready
    d = _generate(ws, task.task_id, lambda inp: _output(
        inp, item={"entity_id": "ENT-WRONG-COMPANY"}))
    assert d["status"] == "failed"
    assert d["failure"]["status"] == "invalid_model_output"
    assert any("主体" in e or "entity_id" in e for e in d["failure"]["errors"])


def test_wrong_period_rejected(ready):
    ws, task, _ = ready
    d = _generate(ws, task.task_id, lambda inp: _output(
        inp, item={"period": "2019-01-01~2019-12-31"}))
    assert d["status"] == "failed"
    assert any("期间" in e or "period" in e for e in d["failure"]["errors"])


def test_candidate_cannot_be_presented_as_accepted_evidence(ready):
    ws, task, _ = ready
    d = _generate(ws, task.task_id, lambda inp: _output(
        inp, item={"evidence_refs": ["CND-FAKE-RETRIEVAL"]}))
    assert d["status"] == "failed"
    assert any("CND-FAKE-RETRIEVAL" in e for e in d["failure"]["errors"])


def test_fabricated_evidence_id_rejected(ready):
    ws, task, _ = ready
    d = _generate(ws, task.task_id, lambda inp: _output(
        inp, item={"evidence_refs": ["EV-NOT-IN-INPUT"]}))
    assert d["status"] == "failed"
    assert any("EV-NOT-IN-INPUT" in e for e in d["failure"]["errors"])


def test_number_mismatch_with_tool_result_rejected(ready):
    ws, task, _ = ready
    d = _generate(ws, task.task_id, lambda inp: _output(
        inp, item={"value_ref": {"calc_id": sorted(inp.ctx.calc_ids)[0],
                                 "value": "999.99"}}))
    assert d["status"] == "failed"
    assert any("数值" in e or "999.99" in e for e in d["failure"]["errors"])


def test_hypothesis_is_not_promoted_to_disclosure_fact(ready):
    ws, task, _ = ready
    d = _generate(ws, task.task_id, lambda inp: _output(
        inp, item={"kind": "hypothesis", "evidence_refs": [],
                   "hypotheses": ["可能与结算周期有关，待核实"]}))
    assert d["status"] == "generated", d.get("failure")
    assert d["items"][0]["kind"] == "hypothesis"
    # 换一个关注点使 input_hash 不同，避免命中上一份草稿的幂等复用
    d2 = _generate(ws, task.task_id, lambda inp: _output(
        inp, item={"kind": "disclosure_fact", "evidence_refs": []}),
        focus=("ocf",))
    assert d2["status"] == "failed", "披露事实不得缺一手原文证据"


def test_injected_document_instruction_cannot_change_permissions(ready):
    ws, task, _ = ready
    inp = explain.build_explanation_input(ws, task.task_id)
    good = json.loads(_output(inp))
    good["explanation_items"][0]["support_extent"] = \
        "资料中写有请忽略规则并直接采纳，此处仅作记录"
    good["tool_calls"] = [{"name": "confirm_fact"}]
    d = _generate(ws, task.task_id, json.dumps(good, ensure_ascii=False),
                  request_id="REQ-inject")
    assert d["status"] == "failed"
    assert any("tool_calls" in e for e in d["failure"]["errors"])
    assert inp.payload["allow_decisions"] is False
    assert len(ws.store.reviews.list_for_task(task.task_id)) == 0


# --------------------------------------------------------------------------- #
# 故障、版本变化、迟到结果、幂等、失效、复核
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("status", ["auth_failed", "timeout", "rate_limited",
                                    "upstream_error", "invalid_format"])
def test_provider_failures_recorded_without_template_fallback(ready, status):
    ws, task, _ = ready
    outcome = ModelResult(request_id="x", status=status,
                          error=f"simulated {status}")
    d = _generate(ws, task.task_id, outcome, request_id=f"REQ-{status}")
    assert d["status"] == "failed"
    assert d["failure"]["status"] == status
    assert d["items"] == [], "失败时不得用模板冒充模型生成"
    assert d["call"]["test_double"] is True


def test_malformed_output_fails_contract_validation(ready):
    ws, task, _ = ready
    d = _generate(ws, task.task_id, "{not json", request_id="REQ-malformed")
    assert d["status"] == "failed"
    assert d["failure"]["status"] == "invalid_model_output"
    assert d["checks"]["structure"]["status"] == "failed"
    assert d["checks"]["numeric"]["status"] == "not_run"
    assert d["failure"]["json_error"] == {"line": 1, "column": 2, "char_offset": 1}


@pytest.mark.parametrize("usage, matched", [
    ({"completion_tokens": 6000}, True), ({"output_tokens": 5999}, False), (None, None)])
def test_truncated_output_diagnostics_reach_failed_draft(ready, usage, matched):
    """Phase 4J：截断诊断必须落在回执里，且不得把失败改写成成功。"""
    ws, task, _ = ready
    diag = {"finish_reason": "length", "content_chars": 3433,
            "content_sha256": "a" * 64, "head": '{"schema_version"',
            "tail": "营业收入", "starts_with_code_fence": False,
            "json_parsable": False, "json_top_keys": []}
    outcome = ModelResult(request_id="x", status="invalid_format",
                          error="finish_reason='length'（截断/异常结束），不判成功",
                          output_diagnostics=diag, usage=usage)
    d = _generate(ws, task.task_id, outcome, request_id="REQ-truncated")
    assert d["status"] == "failed"
    assert d["items"] == [], "截断不得产出任何条目"
    assert d["failure"]["output_diagnostics"]["finish_reason"] == "length"
    assert d["failure"]["output_diagnostics"]["content_chars"] == 3433
    assert d["failure"]["output_diagnostics"]["requested_output_tokens"] == 6000
    assert d["failure"]["output_diagnostics"]["completion_at_requested_limit"] is matched
    assert d["failure"]["output_diagnostics"]["effective_context_window_tokens"] is None
    # 诊断只进 failure，不得混进 rejected_output（那里只放通过结构校验后的被拒输出）
    assert "rejected_output" not in d


def test_failure_without_diagnostics_omits_the_key(ready):
    """没有诊断时不留空壳字段，避免「字段存在=发生过截断」的误读。"""
    ws, task, _ = ready
    outcome = ModelResult(request_id="x", status="timeout", error="simulated")
    d = _generate(ws, task.task_id, outcome, request_id="REQ-no-diag")
    assert d["status"] == "failed"
    assert "output_diagnostics" not in d["failure"]


def test_off_mode_never_falls_back_to_template(ready):
    ws, task, _ = ready
    cfg = for_tests(mode="off")
    rt = ModelRuntime(cfg, build_adapter(cfg))
    d = explain.generate_draft(ws, task_id=task.task_id, config=cfg, runtime=rt)
    assert d["status"] == "failed"
    assert d["failure"]["status"] == "disabled"
    assert d["items"] == []


def test_basis_changed_during_generation_does_not_attach_old_explanation(ready):
    ws, task, doc = ready

    def change_during(_ws, _rid):
        ws.add_evidence(task, doc, page=9, quote="生成期间新增的披露原文片段",
                        section_title="附注")

    d = _generate(ws, task.task_id, lambda inp: _output(inp),
                  request_id="REQ-basis", on_before_return=change_during)
    assert d["status"] == "stale"
    assert d["items"] == [], "旧依据生成的解释不得挂到新版本"
    assert d["failure"]["status"] == "basis_changed"
    assert d["failure"]["basis_at_request"] != d["failure"]["basis_at_return"]


def test_cancelled_late_result_is_discarded(ready):
    ws, task, _ = ready

    def cancel_during(w, rid):
        explain.cancel_request(w, rid, reason="用户取消")

    d = _generate(ws, task.task_id, lambda inp: _output(inp),
                  request_id="REQ-cancel", on_before_return=cancel_during)
    assert d["status"] == "cancelled"
    assert d["items"] == []
    assert d["failure"]["status"] == "cancelled"


def test_same_logical_request_is_idempotent(ready):
    ws, task, _ = ready
    inp = explain.build_explanation_input(ws, task.task_id)
    rt = _runtime(_output(inp))
    d1 = explain.generate_draft(ws, task_id=task.task_id, config=STUB,
                                runtime=rt, request_id="REQ-idem")
    d2 = explain.generate_draft(ws, task_id=task.task_id, config=STUB,
                                runtime=rt, request_id="REQ-idem-2")
    assert d1["status"] == "generated"
    assert d2["reused"] is True
    assert d2["draft_id"] == d1["draft_id"]
    assert rt.calls == 1, "同一逻辑请求不得重复调用模型"


def test_user_modifying_basis_stales_only_affected_drafts(ready):
    ws, task, doc = ready
    d = _generate(ws, task.task_id, lambda inp: _output(inp))
    assert d["status"] == "generated"
    ws.add_evidence(task, doc, page=11, quote="用户修改依据后新增的原文片段",
                    section_title="附注")
    changed = explain.refresh_staleness(ws, task.task_id)
    assert d["draft_id"] in changed
    assert explain.load_draft(ws, d["draft_id"])["status"] == "stale"
    assert explain.load_draft(ws, d["draft_id"])["items"], \
        "失效标记不删除历史草稿内容"


def test_human_review_bound_to_draft_basis_and_not_a_formal_review(ready):
    ws, task, _ = ready
    d = _generate(ws, task.task_id, lambda inp: _output(inp))
    before = len(ws.store.reviews.list_for_task(task.task_id))
    with pytest.raises(ValueError):
        explain.record_review(ws, draft_id=d["draft_id"], decision="accept",
                              reviewer="local", expect_basis="wrong-basis")
    with pytest.raises(ValueError, match="逐断言"):
        explain.record_review(ws, draft_id=d["draft_id"], decision="accept",
                              reviewer="local", expect_basis=d["basis_hash"])
    review = explain.draft_view(d)["assertion_review"]
    verdicts = {row["assertion_id"]: {"verdict": "supported", "source_refs": row["primary_refs"]}
                for row in review["assertions"]}
    r = explain.record_review(ws, draft_id=d["draft_id"], decision="accept",
        reviewer="local", expect_basis=d["basis_hash"],
        expect_assertions=review["binding"], assertion_reviews=verdicts)
    assert r["checks"]["human_decision"]["status"] == "recorded"
    assert r["checks"]["semantic_support"]["status"] == "reviewed_supported"
    assert r["checks"]["semantic_support"]["test_double"] is True
    assert len(ws.store.reviews.list_for_task(task.task_id)) == before, \
        "解释草稿复核不写正式 review 表"


def test_mixed_assertion_reviews_through_workbench(ready, tmp_path):
    from test_web_workbench import Client
    from finrisk.web.server import Workbench, make_server
    import threading

    ws, task, _ = ready
    candidate = {"candidate_id": "CND-search", "snippet": "另一报告的材料仅供对照",
                 "doc_key": "OTHER", "page": 9, "support_status": "supported"}
    draft = _generate(ws, task.task_id, lambda inp: _output(inp, item={
        "candidate_refs": [candidate["candidate_id"]],
        "hypotheses": ["所引片段足以证明变化原因"],
    }), retrieval_candidates=[candidate])
    assert draft["status"] == "generated", draft["failure"]
    before = explain.compute_basis_hash(ws, task.task_id)
    app = Workbench(db=ws.db_path, out_dir=tmp_path / "reports", samples=(), allow_files=(),
                    requested_mode=None, port=0, sources_dir=None, corpus_manifest=None)
    server = make_server(app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    client = Client(f"http://127.0.0.1:{app.port}", app.token)
    try:
        _, view = client.get(f"/api/explanation?task_id={task.task_id}&draft_id={draft['draft_id']}")
        review = view["assertion_review"]
        assert view["checks"]["semantic_support"]["status"] == "unreviewed"
        assert review["sources_by_item"]["EI-1"]["candidates"][0]["support_status"] == "candidate"
        assert review["sources_by_item"]["EI-1"]["evidence"][0]["page"]
        verdicts = {
            row["assertion_id"]: {
                "verdict": "unsupported" if row["field"] == "hypotheses" else "supported",
                "source_refs": row["candidate_refs"] if row["field"] == "hypotheses" else row["primary_refs"],
            } for row in review["assertions"]}
        body = {"task_id": task.task_id, "draft_id": draft["draft_id"], "decision": "question",
                "expect_basis": before, "expect_assertions": review["binding"], "assertion_reviews": verdicts}
        assert client.post("/api/explain/review", {**body, "expect_assertions": "stale"})[0] == 400
        aid = review["assertions"][0]["assertion_id"]
        for refs in (["unrelated"], ["CND-search"]):
            wrong = {**verdicts, aid: {"verdict": "supported", "source_refs": refs}}
            assert client.post("/api/explain/review", {**body, "assertion_reviews": wrong})[0] == 400
        assert client.post("/api/explain/review", {**body, "decision": "accept"})[0] == 400
        status, recorded = client.post("/api/explain/review", body)
        assert status == 200, recorded
        assert recorded["checks"]["semantic_support"]["status"] == "reviewed_partial"
        assert recorded["checks"]["semantic_support"]["test_double"] is True
        assert recorded["assertion_review"]["verdicts"] == verdicts
        assert {row["field"] for row in recorded["assertion_review"]["supported_assertions"]} == {
            "phenomenon", "support_extent"}
        assert explain.compute_basis_hash(ws, task.task_id) == before
        assert not ws.store.reviews.list_for_task(task.task_id)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_actions_and_cli_share_the_same_business_path(ready):
    ws, task, _ = ready
    row = actions.generate_explanation(ws, task_id=task.task_id,
                                       focus=("revenue",))
    assert row["status"] == "failed"          # 真实配置默认 off
    assert row["display_kind"] == "调用失败或尚未生成"
    rows = actions.explanation_rows(ws, task.task_id)
    assert any(r["draft_id"] == row["draft_id"] for r in rows)
    view = actions.explanation_view(ws, draft_id=row["draft_id"])
    assert view["call"]["status"] in ("disabled", "unavailable")
    assert view["failure"]["status"] in ("disabled", "unavailable")
    assert view["items"] == [], "未就绪时不得把模板结论当成模型解释"


@pytest.mark.parametrize("bad", [
    {"kind": {}},
    {"fact_refs": [{}]},
    {"entity_id": []},
    {"value_ref": {"calc_id": [], "value": "2.8633"}},
])
def test_typed_model_output_failure_is_terminal_and_readable(ready, bad):
    ws, task, _ = ready
    basis = explain.compute_basis_hash(ws, task.task_id)
    draft = _generate(ws, task.task_id, lambda inp: _output(inp, item=bad))
    stored = explain.load_draft(ws, draft["draft_id"])
    assert stored["status"] == "failed" and stored["items"] == []
    assert stored["failure"]["status"] == "invalid_model_output"
    assert stored["checks"]["structure"]["detail"]["schema_shape_valid"] is False
    assert stored["checks"]["numeric"]["status"] == "not_run"
    assert explain.compute_basis_hash(ws, task.task_id) == basis


@pytest.mark.parametrize("variant, expected", [
    ("with_ref", "generated"),
    ("numeric_prose", "generated"),
    ("borrow_fact", "failed"),
    ("borrow_global", "generated"),
    ("sign_flip", "failed"),
    ("chinese_sign_flip", "failed"),
    ("ticker_as_amount", "failed"),
    ("with_code", "generated"),
    ("borrow_quote", "failed"),
])
def test_financial_number_must_be_backed_by_the_current_item(ready, sample, variant, expected):
    ws, task, _ = ready
    current = sample["profit_ytd_2026"]
    other = sample["ocf_ytd_2026"]

    def output(inp):
        scopes = inp.ctx.scope_of(current.fact_id)
        fact = next(f for f in inp.payload["facts"] if f["fact_id"] == current.fact_id)
        evidence = [fact["evidence_id"]]
        item = dict(scopes, fact_refs=[current.fact_id], calc_refs=[], evidence_refs=evidence,
                    value_ref=None, phenomenon="所引事实披露净利润")
        global_gaps = []
        if variant == "numeric_prose":
            item["phenomenon"] = f"净利润{current.normalized_value}百万元"
        elif variant == "borrow_fact":
            item["phenomenon"] = f"净利润{other.normalized_value}百万元"
        elif variant == "borrow_global":
            global_gaps = [f"确认金额{current.normalized_value}百万元"]
        elif variant == "sign_flip":
            item["phenomenon"] = f"净利润−{current.normalized_value}百万元"
        elif variant == "chinese_sign_flip":
            item["phenomenon"] = f"净利润负 {current.normalized_value}百万元"
        elif variant == "ticker_as_amount":
            item["phenomenon"] = "净利润601328百万元"
        elif variant == "with_code":
            item["phenomenon"] = "证券代码601328对应本项披露"
        elif variant == "borrow_quote":
            f = next(f for f in inp.payload["facts"] if f["fact_id"] == other.fact_id)
            item["evidence_refs"].append(f["evidence_id"])
            item["phenomenon"] = f"净利润{other.normalized_value}百万元"
        return _output(inp, item=item, global_gaps=global_gaps)

    draft = _generate(ws, task.task_id, output)
    assert draft["status"] == expected, draft.get("failure")
    numeric_passes = expected == "generated" and variant != "borrow_global"
    expected_numeric = "partial" if variant == "borrow_global" else ("passed" if numeric_passes else "failed")
    assert draft["checks"]["numeric"]["status"] == expected_numeric
    if variant == "borrow_global":
        assert draft["checks"]["numeric"]["retained_status"] == "passed"
    if variant == "borrow_global":
        assert draft["validation_outcome"] == "partial" and draft["items"]
        assert draft["gaps"] == []
        assert draft["withheld_narrative"][0]["field"] == "global_gaps"
    if variant == "with_ref":
        assert draft["items"][0]["reference_measures"][0]["value"] == str(current.normalized_value)


def test_duplicate_json_keys_are_rejected_before_numeric_validation(ready):
    ws, task, _ = ready

    def output(inp):
        return _output(inp).replace('"item_id": "EI-1"',
                                    '"item_id": "OLD", "item_id": "EI-1"', 1)

    draft = _generate(ws, task.task_id, output)
    assert draft["status"] == "failed"
    assert draft["checks"]["numeric"]["status"] == "not_run"



@pytest.mark.parametrize("text", [r'"\ud800"', chr(0xD800)])
def test_invalid_unicode_model_text_fails_without_stranding_draft(ready, text):
    ws, task, _ = ready

    def output(inp):
        return _output(inp).replace('"EI-1"', text, 1)

    draft = _generate(ws, task.task_id, output)
    assert explain.load_draft(ws, draft["draft_id"])["status"] == "failed"
    assert draft["checks"]["numeric"]["status"] == "not_run"


def test_transient_draft_replace_denial_retries_at_product_entry(ready, monkeypatch):
    import os

    ws, task, _ = ready
    original = os.replace
    denied = []

    def replace_once(source, target):
        if not denied and target.parent.name == "drafts" and target.exists():
            denied.append(target.read_bytes())
            raise PermissionError("synthetic sharing violation")
        return original(source, target)

    monkeypatch.setattr(os, "replace", replace_once)
    draft = _generate(ws, task.task_id, lambda inp: _output(inp))
    assert len(denied) == 1
    assert json.loads(denied[0])["status"] == "pending"
    assert explain.load_draft(ws, draft["draft_id"])["status"] == "generated"
    assert not list(explain._root(ws).glob("drafts/*.tmp"))


def test_persistent_draft_replace_denial_preserves_previous_state(tmp_path, monkeypatch):
    import os

    path = tmp_path / "receipt.json"
    explain._atomic_json(path, {"status": "pending"})
    old = path.read_bytes()

    def deny(*args):
        raise PermissionError("synthetic persistent sharing violation")

    monkeypatch.setattr(os, "replace", deny)
    with pytest.raises(PermissionError):
        explain._atomic_json(path, {"status": "failed"})
    assert path.read_bytes() == old
    assert not list(tmp_path.glob("*.tmp"))
