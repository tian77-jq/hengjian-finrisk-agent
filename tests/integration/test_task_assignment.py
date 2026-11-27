"""Offline wire fixtures: real coordination/runtime/adapters, no real API/keys.

The fixed narrative below is a test double, never a product answer or model proof.
Assertions cover model identity, dispatch counts and complete business snapshots.
"""
import json
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path

import pytest

from finrisk import actions, assistance, explain, providers
from finrisk.routing import ModelRole, Purpose, RouteContext, RoutePolicy, Strategy, decide_route
from finrisk.web.server import Workbench, make_server


def configure(monkeypatch):
    monkeypatch.setenv("FINRISK_ROUTE_STRATEGY", "task_quality")
    monkeypatch.setenv("FINRISK_ROUTE_ALLOW_REAL", "true")
    monkeypatch.setenv("FINRISK_ROUTE_HY4_ENABLED", "true")
    monkeypatch.setenv("TASK_ASSIGNMENT_FAKE_KEY", "synthetic-offline-only")
    for role, provider, model, endpoint in [
        ("JEV", "typesafe/jev", "jev-1.14.0", "https://api.typesafe.ai/v1/systemone"),
        ("DEEPSEEK", "deepseek/direct", "deepseek-flash", "https://api.deepseek.com/chat/completions"),
        ("HY4", "hy4/tokenhub", "hy4", "https://tokenhub.tencentmaas.com/v1/chat/completions")]:
        for k, v in dict(MODE="real", PROVIDER=provider, MODEL_ID=model, ENDPOINT=endpoint,
            CREDENTIAL_ENV="TASK_ASSIGNMENT_FAKE_KEY", CREDENTIAL_SOURCE="env",
            CONTRACT_VERIFIED="true", COST_POLICY="observe", COST_BUDGET="0",
            MAX_CALLS_TOTAL="20", MAX_CALLS_PER_TASK="20").items():
            monkeypatch.setenv("FINRISK_ROLE_" + role + "_" + k, v)


def business(ws):
    return {table: [tuple(r) for r in ws.store.conn.execute("SELECT * FROM " + table)]
        for table in ("task", "document", "evidence", "fact", "fact_revision",
                      "calculation", "claim", "review", "report_snapshot")}


class Wire:
    """离线 wire 替身（永久标注，不冒充真实模型响应）。

    Phase 4H T1：新增目标范围问题的**结构化**受控答案。默认 `target_scope=all`
    保持既有整任务用例语义；新用例按 ordinal 指定 picks/drops，模拟受限判断。
    """
    def __init__(self, *, intent="explain", depth="daily", probability=.98, clarify=.01,
                 after_intent=None, fail_generation=False, bad_outputs=0,
                 target_scope="all", target_picks=(), target_drops=(),
                 target_answer_unresolved=False):
        self.intent, self.depth, self.probability, self.clarify = intent, depth, probability, clarify
        self.after_intent, self.fail_generation = after_intent, fail_generation
        self.models = []
        self.bodies = []
        self.bad_outputs = bad_outputs
        self.states = []
        self.target_scope = target_scope
        self.target_picks = tuple(target_picks)
        self.target_drops = tuple(target_drops)
        self.target_answer_unresolved = target_answer_unresolved

    def __call__(self, req, timeout=None):
        body = json.loads(req.data)
        self.models.append(body["model"])
        self.bodies.append(body)
        if "questions" in body:
            self.states.append(body["state"])
            answers = {}
            for key, q in body["questions"].items():
                if q["type"] == "choice":
                    if key.startswith("q_target_scope::"):
                        choice = self.target_scope
                    elif key == "q_intent":
                        choice = self.intent
                    else:
                        choice = self.depth
                    others = max(len(q["criteria"]) - 1, 1)
                    probs = {k: self.probability if k == choice else (1-self.probability)/others for k in q["criteria"]}
                    answers[key] = dict(type="choice", choice=choice, probabilities=probs, confidence=.7)
                elif key.startswith("q_target_pick::") or key.startswith("q_target_drop::"):
                    ordinal = int(key.rsplit("::", 1)[1])
                    selected = (ordinal in self.target_picks
                                if key.startswith("q_target_pick::")
                                else ordinal in self.target_drops)
                    answers[key] = dict(type="noul", noul=.95 if selected else .03)
                else:
                    answers[key] = dict(type="noul", noul=self.clarify if key == "q_needs_clarification" else .99)
            if self.target_answer_unresolved:
                for key in [k for k in answers if k.startswith("q_target_")]:
                    answers.pop(key)
            payload = dict(model=body["model"], answers=answers, usage=dict(input_tokens=100, output_tokens=20))
            if self.after_intent: self.after_intent()
        else:
            if self.fail_generation: raise TimeoutError("synthetic timeout")
            raw = body["messages"][1]["content"]
            inp, _ = json.JSONDecoder().raw_decode(raw[raw.index("{"):])
            f = inp["facts"][0]
            item = dict(item_id="TEST-ITEM", phenomenon="本项披露记录需结合所引原文理解。",
                kind="disclosure_fact", fact_refs=[f["fact_id"]], calc_refs=[],
                evidence_refs=[f["evidence_id"]], candidate_refs=[], support_extent="仅支持所引披露记录",
                possible_causes=[], hypotheses=[], insufficient=["缺少原因材料"], cannot_conclude=["不能认定具体成因"],
                entity_id=f["entity_id"], period=f["period_start"]+"~"+f["period_end"], unit_code=f["unit_code"], value_ref=None)
            out = dict(schema_version="n5-explain-schema-v1", task_id=inp["task"]["task_id"],
                explanation_items=[item], global_gaps=[], global_cannot_conclude=[])
            if self.bad_outputs:
                self.bad_outputs -= 1
                out["explanation_items"][0]["cannot_conclude"] = "synthetic wrong type"
            payload = dict(model=body["model"], choices=[dict(message={"content":json.dumps(out)}, finish_reason="stop")],
                usage=dict(prompt_tokens=100, completion_tokens=100, total_tokens=200))
        data = json.dumps(payload).encode()
        class Response:
            def read(self, size): return data[:size]
            def __enter__(self): return self
            def __exit__(self, *args): pass
        return Response()


@pytest.mark.parametrize("mode,depth,models,role", [
    ("daily", "daily", ["deepseek-flash"], "deepseek"),
    ("deep", "deep", ["hy4"], "hy4"),
    ("auto", "daily", ["jev-1.14.0", "deepseek-flash"], "deepseek"),
    ("auto", "deep", ["jev-1.14.0", "hy4"], "hy4")])
def test_real_service_wire_routes_to_one_generation_role(ws, task, sample, monkeypatch, mode, depth, models, role):
    configure(monkeypatch)
    wire = Wire(depth=depth)
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    before = business(ws)
    out = assistance.run(ws, task_id=task.task_id, mode=mode, utterance="解释本任务披露指标并保留证据缺口")
    assert out["status"] == "generated", out
    assert out["selected_role"] == role and wire.models == models
    assert out["draft"]["assignment"]["role"] == role
    assert out["draft"]["checks"]["human_decision"]["status"] == "pending"
    assert business(ws) == before


@pytest.mark.parametrize("intent", ["correct", "review", "export_formal", "assume", "record", "recalc"])
def test_semantic_write_requests_never_execute_or_call_generation(ws, task, sample, monkeypatch, intent):
    configure(monkeypatch); wire = Wire(intent=intent)
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    before = business(ws)
    out = assistance.run(ws, task_id=task.task_id, utterance="用户操作请求")
    assert out["status"] == "human_action_required"
    assert not out["business_actions_executed"] and wire.models == ["jev-1.14.0"]
    assert business(ws) == before


@pytest.mark.parametrize("options", [dict(intent="mixed"), dict(intent="unknown"),
    dict(clarify=.95), dict(probability=.55), dict(depth="unknown")])
def test_uncertain_semantics_do_not_route_by_keywords(ws, task, sample, monkeypatch, options):
    configure(monkeypatch); wire = Wire(**options)
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    out = assistance.run(ws, task_id=task.task_id, utterance="深入分析并帮我通过复核")
    assert out["status"] == "needs_clarification" and out["draft"] is None
    assert wire.models == ["jev-1.14.0"]


def test_read_uses_jev_only_and_returns_current_facts(ws, task, sample, monkeypatch):
    configure(monkeypatch); wire = Wire(intent="read")
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    out = assistance.run(ws, task_id=task.task_id, utterance="只看数据不要生成")
    assert out["status"] == "read" and len(out["data"]["facts"]) == len(sample)
    assert wire.models == ["jev-1.14.0"]
    state = wire.states[0]
    assert state["referable"] and state["task"]["task_id"] == task.task_id
    serialized = json.dumps(state)
    assert "74262" not in serialized and "normalized_value" not in serialized


def test_hy4_disabled_does_not_silently_use_deepseek(ws, task, sample, monkeypatch):
    configure(monkeypatch); monkeypatch.setenv("FINRISK_ROUTE_HY4_ENABLED", "false")
    wire = Wire(); monkeypatch.setattr(providers, "_default_urlopen", wire)
    out = assistance.run(ws, task_id=task.task_id, mode="deep")
    assert out["status"] == "failed" and not wire.models
    assert out["draft"]["failure"]["status"] == "routing_blocked"


def test_generation_failure_is_not_promoted_to_other_model(ws, task, sample, monkeypatch):
    configure(monkeypatch); wire = Wire(fail_generation=True)
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    out = assistance.run(ws, task_id=task.task_id, mode="daily")
    assert out["status"] == "failed" and wire.models == ["deepseek-flash"]


@pytest.mark.parametrize("bad_outputs,expected", [(1, "generated"), (3, "failed")])
def test_one_same_model_contract_correction_preserves_original_failure(ws, task, sample, monkeypatch, bad_outputs, expected):
    configure(monkeypatch); wire = Wire(bad_outputs=bad_outputs)
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    before = business(ws)
    out = assistance.run(ws, task_id=task.task_id, mode="daily")
    assert out["status"] == expected and out["correction_attempted"]
    assert wire.models == ["deepseek-flash", "deepseek-flash"]
    original = explain.load_draft(ws, out["prior_attempt"]["draft_id"])
    assert original["status"] == "failed"
    assert "synthetic wrong type" in original["rejected_output"]["text"]
    assert "rejected_output" not in out["draft"]
    assert business(ws) == before


def test_no_evidence_never_escalates_to_hy4(ws, task, monkeypatch):
    configure(monkeypatch); wire = Wire(); monkeypatch.setattr(providers, "_default_urlopen", wire)
    out = assistance.run(ws, task_id=task.task_id, mode="deep")
    assert out["status"] == "failed" and not wire.models
    assert out["draft"]["failure"]["status"] == "evidence_rework"


def test_basis_change_while_jev_waits_stops_generation(ws, task, sample, monkeypatch):
    configure(monkeypatch)
    rev = next(iter(sample.values()))
    wire = Wire(after_intent=lambda: ws.store.conn.execute(
        "UPDATE fact_revision SET raw_text=raw_text || ' changed' WHERE revision_id=?", (rev.revision_id,)))
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    out = assistance.run(ws, task_id=task.task_id, utterance="解释指标")
    assert out["status"] == "stale" and wire.models == ["jev-1.14.0"]


def test_long_truncated_semantics_require_clarification(ws, task, sample, monkeypatch):
    configure(monkeypatch); wire = Wire(); monkeypatch.setattr(providers, "_default_urlopen", wire)
    out = assistance.run(ws, task_id=task.task_id, utterance="解释本任务。" * 150)
    assert out["status"] == "needs_clarification" and wire.models == ["jev-1.14.0"]


@pytest.mark.parametrize("change,expected", [("cancel", "cancelled"), ("basis", "stale")])
def test_late_generation_obeys_existing_cancel_and_basis_gates(ws, task, sample, monkeypatch, change, expected):
    configure(monkeypatch); wire = Wire(); monkeypatch.setattr(providers, "_default_urlopen", wire)
    prepared, envelope = assistance.prepare_response(ws, task_id=task.task_id, mode="daily")
    assert prepared is not None
    if change == "cancel":
        explain.cancel_request(ws, prepared.request_id, reason="operator cancelled")
    else:
        rev = next(iter(sample.values()))
        ws.store.conn.execute("UPDATE fact_revision SET raw_text=raw_text || ' changed' WHERE revision_id=?", (rev.revision_id,))
    result, call = explain.invoke_prepared(prepared)
    out = assistance.complete_response(ws, prepared, result, call, envelope)
    assert out["status"] == expected and not out["draft"]["items"]
    assert ws.store.conn.execute("SELECT count(*) FROM review").fetchone()[0] == 0


@pytest.mark.parametrize("mode", ["daily", "deep"])
def test_cli_off_path_is_honest_and_does_not_request_key(ws, task, sample, monkeypatch, mode):
    for key in list(__import__('os').environ):
        if key.startswith("FINRISK_"): monkeypatch.delenv(key)
    root = Path(__file__).resolve().parents[2]
    proc = subprocess.run([sys.executable,"-m","finrisk.cli","assistant-run","--task",task.task_id,
        "--mode",mode,"--db",str(ws.db_path),"--json"], cwd=root, capture_output=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["status"] == "failed" and out["draft"]["call"]["status"] == "disabled"


def test_http_path_uses_same_role_assignment(ws, task, sample, monkeypatch):
    configure(monkeypatch); wire = Wire(); monkeypatch.setattr(providers, "_default_urlopen", wire)
    app = Workbench(db=ws.db_path, port=0)
    server = make_server(app); thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        url = "http://127.0.0.1:" + str(app.port)
        request = urllib.request.Request(url+"/api/assistant/run",
            data=json.dumps(dict(task_id=task.task_id,mode="daily",utterance="解释披露指标")).encode(),
            headers={"Content-Type":"application/json","Origin":url,"X-Finrisk-Token":app.token})
        with urllib.request.urlopen(request, timeout=15) as response: out=json.load(response)
        assert out["status"] == "generated" and out["selected_role"] == "deepseek"
        assert wire.models == ["deepseek-flash"]
    finally: server.shutdown(); server.server_close(); thread.join(5)


def test_http_generation_wait_does_not_hold_global_lock(ws, task, sample, monkeypatch):
    configure(monkeypatch)
    entered, release = threading.Event(), threading.Event()
    wire = Wire()
    def waiting(req, timeout=None):
        entered.set()
        assert release.wait(5), "test release missing"
        return wire(req, timeout)
    monkeypatch.setattr(providers, "_default_urlopen", waiting)
    app = Workbench(db=ws.db_path, port=0)
    server = make_server(app); serving = threading.Thread(target=server.serve_forever, daemon=True); serving.start()
    outcome = {}
    def post():
        url = "http://127.0.0.1:"+str(app.port)
        req = urllib.request.Request(url+"/api/assistant/run",
            data=json.dumps(dict(task_id=task.task_id,mode="daily")).encode(),
            headers={"Content-Type":"application/json","Origin":url,"X-Finrisk-Token":app.token})
        try:
            with urllib.request.urlopen(req,timeout=10) as response: outcome.update(json.load(response))
        except Exception as exc: outcome["error"]=type(exc).__name__
    caller = threading.Thread(target=post, daemon=True); caller.start()
    try:
        assert entered.wait(5)
        acquired = app._lock.acquire(timeout=.5)  # distinct thread, meaningful even for RLock
        assert acquired, "model wait holds the workbench global lock"
        app._lock.release()
    finally:
        release.set(); caller.join(8)
        server.shutdown(); server.server_close(); serving.join(5)
    assert outcome.get("status") == "generated", outcome


# --------------------------------------------------------------------------- #
# 深入分析（HY4）真实链路回归：2026-11-07 本项目当前配置下两次样本中，
# 显式思考模式把输出预算全部计入 reasoning_tokens（6,000/6,000 与
# 16,000/16,000）、正文 content 为空。这是当前策略的实测依据，不是厂商
# 协议永远不支持或必然失败的结论。
# --------------------------------------------------------------------------- #
def test_hy4_thinking_enabled_is_rejected_before_network(ws, task, sample, monkeypatch):
    """发送前 fail-closed：不得产生本项目已实测为空正文的耗时付费调用。"""
    configure(monkeypatch)
    monkeypatch.setenv("FINRISK_ROLE_HY4_THINKING_MODE", "enabled")
    wire = Wire()
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    before = business(ws)
    out = assistance.run(ws, task_id=task.task_id, mode="deep")
    assert out["status"] == "failed", out
    assert out["selected_role"] == "hy4"
    failure = out["draft"]["failure"]
    assert failure["status"] == "invalid_format"
    assert "思考模式" in (failure.get("error") or "")
    assert wire.models == [], "保护必须发生在网络发送之前"
    assert out["draft"]["checks"]["structure"]["status"] == "not_run"
    assert business(ws) == before


def test_explicit_deep_generates_valid_draft_without_thinking(ws, task, sample, monkeypatch):
    """工作台「深入分析」：单一 HY4 派发、请求体不携带 thinking、草稿通过契约校验。"""
    configure(monkeypatch)
    monkeypatch.setenv("FINRISK_ROLE_HY4_THINKING_MODE", "disabled")
    wire = Wire()
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    before = business(ws)
    out = assistance.run(ws, task_id=task.task_id, mode="deep")
    assert out["status"] == "generated", out
    assert out["selected_role"] == "hy4" and wire.models == ["hy4"]
    hy4_body = next(b for b in wire.bodies if b["model"] == "hy4")
    assert hy4_body.get("thinking") == {"type": "disabled"}
    assert hy4_body["response_format"]["type"] == "json_schema"
    assert out["draft"]["checks"]["structure"]["status"] == "passed"
    assert out["draft"]["checks"]["numeric"]["status"] == "passed"
    assert out["draft"]["checks"]["human_decision"]["status"] == "pending"
    assert out["draft"]["assignment"]["role"] == "hy4"
    assert ws.store.conn.execute("SELECT count(*) FROM review").fetchone()[0] == 0
    assert business(ws) == before


def test_http_deep_path_dispatches_hy4_without_thinking(ws, task, sample, monkeypatch):
    """HTTP 工作台入口与 CLI/服务层共用同一分派，不静默降级为 DeepSeek。"""
    configure(monkeypatch)
    monkeypatch.setenv("FINRISK_ROLE_HY4_THINKING_MODE", "disabled")
    wire = Wire()
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    app = Workbench(db=ws.db_path, port=0)
    server = make_server(app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = "http://127.0.0.1:" + str(app.port)
        request = urllib.request.Request(url + "/api/assistant/run",
            data=json.dumps(dict(task_id=task.task_id, mode="deep",
                                 utterance="深入分析本任务披露指标")).encode(),
            headers={"Content-Type": "application/json", "Origin": url,
                     "X-Finrisk-Token": app.token})
        with urllib.request.urlopen(request, timeout=15) as response:
            out = json.load(response)
        assert out["status"] == "generated" and out["selected_role"] == "hy4"
        assert wire.models == ["hy4"]
        assert next(b for b in wire.bodies if b["model"] == "hy4").get("thinking") == {"type": "disabled"}
    finally:
        server.shutdown(); server.server_close(); thread.join(5)
