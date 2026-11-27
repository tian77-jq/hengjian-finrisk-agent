"""任务 C / E：受限 AI 语义建议的离线合同、门禁与入口测试。

所有模型产物均为 StubProvider（永久 test_double=true，0 真实外发）。
`tests/fixtures/assertion_review_truth.json` 是冻结真值，供真实小样判分；
本文件用脚本化答案只校验打包、结构、绑定与状态隔离，**不评价模型语义能力**，
也**不是真人逐断言复核**。
"""
from __future__ import annotations

import json
import threading
from copy import deepcopy
from pathlib import Path

import pytest

from finrisk import actions, assertion_advisory, explain
from finrisk.errors import InvalidInput
from finrisk.modeladapter import ModelRuntime, StubProvider
from finrisk.modelconfig import for_tests
from finrisk.routing import (ModelRole, Purpose, RouteContext, RoutePolicy,
                             Strategy, decide_route)
from finrisk.web.server import Workbench, make_server
from test_explain_flow import _generate, _output, ready  # noqa: F401
from test_web_workbench import Client

TRUTH = json.loads((Path(__file__).resolve().parents[1] / "fixtures"
                    / "assertion_review_truth.json").read_text(encoding="utf-8"))


def jev_cfg(mode="stub"):
    return for_tests(mode=mode, provider="typesafe/jev", model_id="jev-1.14.0",
                     role="jev", request_mapping_version="jev-state-v1",
                     response_mapping_version="jev-state-v1",
                     credential_env="TYPESAFE_API_KEY", currency="USD")


def answers(req, *, choices=None, extra=None, drop=None):
    """脚本化的 Jev 归一化 answers（不是模型判断）。"""
    choices = choices or {}
    out = {}
    for qid in req.jev_questions:
        if drop and qid in drop:
            continue
        choice = choices.get(qid, "supported")
        probs = {"supported": 0.8, "unsupported": 0.1, "uncertain": 0.1}
        if choice == "unsupported":
            probs = {"supported": 0.1, "unsupported": 0.8, "uncertain": 0.1}
        elif choice == "uncertain":
            probs = {"supported": 0.1, "unsupported": 0.1, "uncertain": 0.8}
        out[qid] = {"question_id": qid, "type": "choice", "choice": choice,
                    "probabilities": probs, "selected_probability": probs[choice],
                    "status": "ok"}
    for qid in (extra or ()):
        out[qid] = {"question_id": qid, "type": "choice", "status": "ok"}
    return json.dumps({"model": jev_cfg().model_id, "answers": out,
                       "parse_problems": []}, ensure_ascii=False)


def runtime(outcome, *, log=None):
    cfg = jev_cfg()
    return ModelRuntime(cfg, StubProvider(outcome, config=cfg,
                                          label="advisory-offline-test-double"),
                        log_path=log)


def fresh_draft(ws, task):
    return _generate(ws, task.task_id, _output)


def draft_path(ws, d):
    return explain._root(ws) / "drafts" / (d["draft_id"] + ".json")


def binding_of(d):
    return explain.draft_view(d)["assertion_review"]["binding"]


def request(ws, d, **kw):
    return actions.request_assertion_advice(
        ws, draft_id=d["draft_id"], task_id=d["task_id"],
        expect_assertions=binding_of(d), **kw)


# --------------------------------------------------------------------------- #
# 冻结真值本身
# --------------------------------------------------------------------------- #
def test_frozen_truth_table_is_complete_and_not_a_code_verdict():
    cases = TRUTH["cases"]
    assert len(cases) == 10
    assert len({c["case_id"] for c in cases}) == 10
    assert {c["expected_choice"] for c in cases} <= set(TRUTH["legend"])
    assert all(c["source"]["kind"] in {"primary", "candidate"} for c in cases)
    assert "不是代码可以自行得出的语义结论" in TRUTH["scope"]


# --------------------------------------------------------------------------- #
# 路由 / 零外发边界
# --------------------------------------------------------------------------- #
def test_assertion_review_purpose_is_jev_only_and_packed():
    d = decide_route(RouteContext(mode="stub", purpose=Purpose.ASSERTION_REVIEW))
    assert d.role is ModelRole.JEV and d.allowed and d.jev_questions_packed
    assert Purpose.ASSERTION_REVIEW.value == "assertion_review"
    from finrisk.routing import NON_PRODUCTION_PURPOSES
    assert Purpose.ASSERTION_REVIEW not in NON_PRODUCTION_PURPOSES


def test_real_nonproduction_strategy_blocks_without_silent_fallback():
    pol = RoutePolicy(strategy=Strategy.DEVELOPMENT, allow_real_calls=True)
    d = decide_route(RouteContext(mode="real", purpose=Purpose.ASSERTION_REVIEW,
                                  strategy=Strategy.DEVELOPMENT), pol)
    assert d.blocks_real_call and d.role is ModelRole.NONE
    assert "HY4" not in d.reason and "deepseek" not in d.reason.lower()


def test_plain_view_and_refresh_dispatch_zero(ready, tmp_path):
    ws, task, _ = ready
    d = fresh_draft(ws, task)
    log = explain._root(ws) / "assertion-advice-calls.jsonl"
    for _ in range(3):
        v = actions.explanation_view(ws, draft_id=d["draft_id"], task_id=task.task_id)
        assert v["ai_assertion_advice"] is None
        assert v["assertion_review_status"] == "available"
    assert not log.exists()                      # 无任何派发记录
    assert not (explain._root(ws) / "assertion-advice").exists()


def test_packet_code_checks_are_finite_and_source_bound(ready):
    ws, task, _ = ready
    d = fresh_draft(ws, task)
    review = explain._semantic_review_view(d)
    state, questions, checks = assertion_advisory.build_packet(ws, d, review)
    assert state["binding"] == review["binding"]
    assert state["task_id"] == d["task_id"] and state["workspace_id"] == d["workspace_id"]
    assert set(questions) == {r["assertion_id"] for r in review["assertions"]}
    assert checks["packet_bytes"] <= assertion_advisory.MAX_STATE_BYTES
    assert checks["semantic_judgement_by"] == "model_advisory_only"
    for key in ("workspace_task_ownership", "asr_set_complete", "source_membership",
                "object_period_unit_binding", "source_locator", "structure",
                "request_identity", "version_status"):
        assert checks[key] is True
    for a in state["assertions"]:
        assert a["source_binding"] and a["binding"]["reference_measures"]
        assert all(s["text"] and s["locator"] for s in a["sources"])
    from finrisk.providers import validate_jev_questions
    assert validate_jev_questions(questions) is None


# --------------------------------------------------------------------------- #
# 显式动作 / 独立保存 / 状态不互相升级
# --------------------------------------------------------------------------- #
def test_explicit_advice_is_independent_of_human_decision(ready, tmp_path):
    ws, task, _ = ready
    d = fresh_draft(ws, task)
    path = draft_path(ws, d)
    before = path.read_bytes()
    advice = request(ws, d, config=jev_cfg(), runtime=runtime(answers))
    assert advice["status"] == "available" and advice["role"] == "jev"
    assert advice["purpose"] == "assertion_review"
    assert advice["call"]["test_double"] is True
    assert set(advice["items"]) == {r["assertion_id"]
                                    for r in explain.draft_view(d)["assertion_review"]["assertions"]}
    assert all(v["status"] == "supported_candidate" for v in advice["items"].values())
    assert path.read_bytes() == before        # 草稿字节不变
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["checks"]["human_decision"] == d["checks"]["human_decision"]
    assert on_disk["checks"]["semantic_support"] == d["checks"]["semantic_support"]
    assert "ai_assertion_advice" not in on_disk
    assert (explain._root(ws) / "assertion-advice" / (d["draft_id"] + ".json")).exists()
    v = actions.explanation_view(ws, draft_id=d["draft_id"], task_id=task.task_id)
    assert v["ai_assertion_advice"]["status"] == "available"
    assert v["assertion_review"]["verdicts"] == {}      # 人工判定仍为空


def test_partial_supported_does_not_leak_unsupported_into_supported(ready):
    ws, task, _ = ready
    d = fresh_draft(ws, task)
    ids = [r["assertion_id"] for r in explain.draft_view(d)["assertion_review"]["assertions"]]
    assert len(ids) >= 2
    choices = {ids[0]: "supported"}
    for i, aid in enumerate(ids[1:]):
        choices[aid] = "unsupported" if i % 2 == 0 else "uncertain"
    advice = request(ws, d, config=jev_cfg(), runtime=runtime(
        lambda req: answers(req, choices=choices)))
    statuses = {k: v["status"] for k, v in advice["items"].items()}
    assert statuses[ids[0]] == "supported_candidate"
    assert statuses[ids[1]] == "unsupported_candidate"
    assert len({v for k, v in statuses.items() if k != ids[0]}) >= 1
    assert "unsupported_candidate" in statuses.values() or "uncertain" in statuses.values()
    assert not any(s.startswith("reviewed_") for s in statuses.values())
    assert explain.draft_view(d)["assertion_review"]["supported_assertions"] == []


def test_frozen_truth_choices_map_to_distinct_advice_statuses():
    """脚本化答案只验证映射与不互相升级；不是模型语义能力证据。"""
    from finrisk.assertion_advisory import _parse_answers, CHOICE_TO_ADVICE
    for case in TRUTH["cases"]:
        qid = "ASR-" + case["case_id"]
        body = json.dumps({"answers": {qid: {
            "type": "choice", "status": "ok", "choice": case["expected_choice"],
            "probabilities": {"supported": 0.5, "unsupported": 0.2, "uncertain": 0.3},
            "selected_probability": 0.5}}}, ensure_ascii=False)
        parsed = _parse_answers(body, {qid})
        assert parsed[qid]["status"] == CHOICE_TO_ADVICE[case["expected_choice"]]
    assert CHOICE_TO_ADVICE["supported"] == "supported_candidate"
    assert "supported" not in CHOICE_TO_ADVICE.values()


def test_candidate_only_source_cannot_keep_supported_candidate(ready):
    ws, task, _ = ready
    d = fresh_draft(ws, task)
    d = deepcopy(d)
    iid = d["items"][0]["item_id"]
    cid = "CAND-eval036-only"
    d["items"][0]["candidate_refs"] = [cid]
    d["items"][0]["evidence_refs"] = []
    d["assertion_sources"][iid] = {
        "evidence": [],
        "candidates": [{"candidate_id": cid, "snippet": "外部检索候选片段",
                        "page": 9, "section": "抓取", "locator_hint": "候选",
                        "source_file": "candidate.txt"}],
    }
    explain.save_draft(ws, d)
    advice = request(ws, d, config=jev_cfg(), runtime=runtime(answers))
    assert advice["status"] == "available"
    assert all(v["status"] == "uncertain" for v in advice["items"].values())
    assert all("仅检索候选" in v["reason"] for v in advice["items"].values())


# --------------------------------------------------------------------------- #
# 故障 / 拒绝：都不改派，也不写人审
# --------------------------------------------------------------------------- #
def test_off_config_has_zero_dispatch_and_manual_hint(ready):
    ws, task, _ = ready
    d = fresh_draft(ws, task)
    path = draft_path(ws, d)
    before = path.read_bytes()
    advice = request(ws, d, config=jev_cfg("off"))
    assert advice["status"] == "unavailable" and advice["code"] == "model_off"
    assert "手动核对原文" in advice["note"]
    assert advice["call"] == {}
    assert path.read_bytes() == before
    assert not (explain._root(ws) / "assertion-advice-calls.jsonl").exists()


def test_gate_blocked_never_falls_back_to_other_roles(ready):
    from finrisk.routing import load_policy
    ws, task, _ = ready
    d = fresh_draft(ws, task)
    cfg = jev_cfg("real")
    pol = RoutePolicy(strategy=Strategy.ECONOMY, allow_real_calls=False)
    advice = actions.request_assertion_advice(
        ws, draft_id=d["draft_id"], task_id=d["task_id"],
        expect_assertions=binding_of(d), config=cfg, policy=pol)
    assert advice["status"] == "unavailable" and advice["code"] == "route_blocked"
    assert advice["role"] == "jev"
    assert advice["diagnostic"]["decided_role"] == "none"
    assert not (explain._root(ws) / "assertion-advice-calls.jsonl").exists()


def test_call_failure_is_reported_and_previous_advice_kept(ready):
    ws, task, _ = ready
    d = fresh_draft(ws, task)
    first = request(ws, d, config=jev_cfg(), runtime=runtime(answers))
    fail = request(ws, d, config=jev_cfg(),
                   runtime=runtime(lambda req: TimeoutError("simulated jev outage")))
    assert fail["status"] == "unavailable" and fail["code"] == "call_failed"
    assert fail["role"] == "jev" and "手动核对原文" in fail["note"]
    assert fail["previous_available"]["advisory_id"] == first["advisory_id"]
    v = actions.explanation_view(ws, draft_id=d["draft_id"], task_id=task.task_id)
    assert v["ai_assertion_advice"]["status"] == "unavailable"
    assert v["ai_assertion_advice"]["previous_available"]["items"]


def test_invalid_answer_set_is_fail_closed(ready):
    ws, task, _ = ready
    d = fresh_draft(ws, task)
    path = draft_path(ws, d)
    before = path.read_bytes()
    advice = request(ws, d, config=jev_cfg(), runtime=runtime(
        lambda req: answers(req, extra=("ASR-extra",))))
    assert advice["status"] == "invalid" and advice["code"] == "invalid_response"
    assert advice["items"] == {}
    assert path.read_bytes() == before


def test_stale_binding_foreign_task_and_bad_material_are_rejected(ready):
    ws, task, _ = ready
    d = fresh_draft(ws, task)
    with pytest.raises(InvalidInput):
        actions.request_assertion_advice(
            ws, draft_id=d["draft_id"], task_id=d["task_id"],
            expect_assertions="STALE", config=jev_cfg(), runtime=runtime(answers))
    with pytest.raises(InvalidInput):
        actions.request_assertion_advice(
            ws, draft_id=d["draft_id"], task_id="TSK-other",
            expect_assertions=binding_of(d), config=jev_cfg(), runtime=runtime(answers))
    bad = deepcopy(d)
    iid = bad["items"][0]["item_id"]
    evidence_id = bad["assertion_sources"][iid]["evidence"][0]["evidence_id"]
    # 保留合法 ID 但抹掉可回读文本与定位：代码侧必须拒绝派发。
    bad["assertion_sources"][iid]["evidence"] = [{"evidence_id": evidence_id}]
    bad_review = explain._semantic_review_view(bad)
    assert bad_review is not None
    with pytest.raises(InvalidInput):
        assertion_advisory.build_packet(ws, bad, bad_review)
    broken = deepcopy(d)
    broken["assertion_sources"] = None
    explain.save_draft(ws, broken)
    from finrisk.errors import AssertionReviewUnavailable
    with pytest.raises(AssertionReviewUnavailable):
        actions.request_assertion_advice(
            ws, draft_id=broken["draft_id"], task_id=broken["task_id"],
            expect_assertions=binding_of(d), config=jev_cfg(), runtime=runtime(answers))


# --------------------------------------------------------------------------- #
# CLI / HTTP / 页面入口
# --------------------------------------------------------------------------- #
def test_cli_command_is_explicit_and_model_check_stays_readonly():
    from finrisk.cli import build_parser
    p = build_parser()
    a = p.parse_args(["explain-assertion-advice", "--draft", "EXD-x",
                      "--expect-assertions", "BIND"])
    assert a.cmd == "explain-assertion-advice" and a.func is not None
    b = p.parse_args(["model-check", "--role", "jev"])
    assert b.cmd == "model-check"
    src = (Path(assertion_advisory.__file__).parent / "cli.py").read_text(encoding="utf-8")
    check_body = src.split("def _model_check(args)")[1].split("def _model_probe(args)")[0]
    assert "request_assertion_advice" in src
    assert "request_assertion_advice" not in check_body
    assert "actions.model_check" in check_body


@pytest.fixture
def bench(ready, tmp_path):
    ws, task, _ = ready
    app = Workbench(db=ws.db_path, out_dir=tmp_path / "reports", port=0)
    server = make_server(app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield ws, task, Client(f"http://127.0.0.1:{app.port}", app.token)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_http_rejects_client_model_identity_and_view_stays_readonly(bench):
    ws, task, client = bench
    d = fresh_draft(ws, task)
    st, err = client.post("/api/explain/assertion-advice", {
        "task_id": task.task_id, "draft_id": d["draft_id"],
        "expect_assertions": binding_of(d), "provider": "hy4/tokenhub",
        "model_id": "hy4", "endpoint": "https://example.invalid"})
    assert st == 400 and "provider" in err["message"]
    st, v = client.get(f"/api/explanation?task_id={task.task_id}&draft_id={d['draft_id']}")
    assert st == 200 and v["ai_assertion_advice"] is None
    assert v["assertion_review_status"] == "available"
    assert not (explain._root(ws) / "assertion-advice-calls.jsonl").exists()


def test_page_exposes_four_layers_and_explicit_button(bench):
    ws, task, client = bench
    st, page = client.get_text("/static/app.js")
    assert st == 200
    for marker in ("① 原文", "② 定位", "③ AI 建议", "④ 人工选择",
                   "请求 AI 语义建议（显式动作）", "/api/explain/assertion-advice",
                   "可继续手动核对原文"):
        assert marker in page
    assert "ai_assertion_advice" in page
