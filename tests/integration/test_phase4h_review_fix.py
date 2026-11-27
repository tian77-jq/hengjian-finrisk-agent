"""Phase 4H：三项独立审查发现的正/反例成对回归（离线 wire 替身）。

明确声明：本文件所有模型响应都是**离线 wire 测试替身**，永久不作为真实模型
质量、真实语义或真实人工复核的证据。断言比较实际返回的 ref 集合、派发次数、
最终草稿文件回读和完整业务快照，不只断言 status / HTTP 200。
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path
from unittest.mock import patch

import pytest

from finrisk import actions, api, assistance, explain, explainprompt, providers, scope
from finrisk.web.server import Workbench, make_server

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "phase4h_wire_fixture", ROOT / "tests/integration/test_task_assignment.py")
_fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_fx)
configure, Wire, business = _fx.configure, _fx.Wire, _fx.business

OFFLINE_NOTE = "OFFLINE WIRE TEST DOUBLE"


def _registry(ws, task):
    return actions.referable_registry(ws, task.task_id)


def _parent(ws, task, sample):
    """归母净利润这一项的真实 fact_id 与本次呈现清单里的序号。"""
    fid = sample["profit_ytd_2026"].fact_id
    ordinal = next(r.ordinal for r in _registry(ws, task) if r.ref_id == fid)
    return fid, ordinal


def _live(ws, task):
    return {r.ref_id: {"kind": r.kind, "revision_no": r.revision_no,
                       "short": r.short} for r in _registry(ws, task)}


def _refs(out):
    return {f["fact_id"] for f in (out.get("data") or {}).get("facts", [])}


def app_http_get(port, path, token):
    req = urllib.request.Request("http://127.0.0.1:" + str(port) + path,
                                 headers={"X-Finrisk-Token": token})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, json.load(resp)


def _user_payload(wire, index=-1):
    """从实际模型请求正文里取回服务端构造的输入（证明资产真的被消费）。"""
    content = wire.bodies[index]["messages"][1]["content"]
    return json.JSONDecoder().raw_decode(content[content.index("{"):])[0]


# --------------------------------------------------------------------------- #
# T1：查看/解释的对象范围接到实际入口
# --------------------------------------------------------------------------- #
def test_t1_read_all_returns_exactly_all_current_refs(ws, task, sample, monkeypatch):
    configure(monkeypatch)
    wire = Wire(intent="read", target_scope="all")
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    before = business(ws)
    out = assistance.run(ws, task_id=task.task_id, utterance="查看本任务全部事实")
    expected = {r.ref_id for r in _registry(ws, task)}
    assert out["status"] == "read" and _refs(out) == expected, out
    assert out["resolved_scope"]["kind"] == "all"
    assert out["resolved_scope"]["task_version"] == ws.store.tasks.version(task.task_id)
    assert wire.models == ["jev-1.14.0"] and business(ws) == before


def test_t1_only_one_metric_returns_only_that_ref(ws, task, sample, monkeypatch):
    """独立审查首错①：'只显示归母净利润这一项' 修前返回 14 条，修后必须恰好 1 条。"""
    configure(monkeypatch)
    fid, ordinal = _parent(ws, task, sample)
    other = [r.ordinal for r in _registry(ws, task) if r.ordinal != ordinal]
    wire = Wire(intent="read", target_scope="refs", target_picks=(ordinal,),
                target_drops=tuple(other))
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    before = business(ws)
    out = assistance.run(ws, task_id=task.task_id,
                         utterance="只显示归母净利润这一项，其他指标不要展示。")
    assert out["status"] == "read" and _refs(out) == {fid}, out
    rs = out["resolved_scope"]
    assert rs["kind"] == "refs" and rs["requested_refs"] == [fid]
    assert len(rs["excluded_refs"]) == len(other)
    assert rs["ref_details"][0]["ref_id"] == fid
    assert wire.models == ["jev-1.14.0"] and business(ws) == before


def test_t1_ordinal_maps_to_presented_list_not_first_item(ws, task, sample, monkeypatch):
    configure(monkeypatch)
    reg = _registry(ws, task)
    wire = Wire(intent="read", target_scope="refs", target_picks=(2,))
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    out = assistance.run(ws, task_id=task.task_id, utterance="只看第二项")
    assert out["status"] == "read"
    assert _refs(out) == {reg[1].ref_id} and reg[0].ref_id not in _refs(out)
    assert out["resolved_scope"]["ordinal_basis"] == scope.registry_fingerprint(
        task.task_id, ws.store.tasks.version(task.task_id), reg)


def test_t1_two_explicit_targets_return_exactly_two(ws, task, sample, monkeypatch):
    configure(monkeypatch)
    reg = _registry(ws, task)
    wire = Wire(intent="read", target_scope="refs",
                target_picks=(1, 3))
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    out = assistance.run(ws, task_id=task.task_id, utterance="只看第一项和第三项")
    assert out["status"] == "read"
    assert _refs(out) == {reg[0].ref_id, reg[2].ref_id}
    assert set(out["resolved_scope"]["requested_refs"]) == _refs(out)


def test_t1_local_explain_registers_requested_and_dependency_separately(
        ws, task, sample, monkeypatch):
    configure(monkeypatch)
    fid, ordinal = _parent(ws, task, sample)
    wire = Wire(intent="explain", depth="daily", target_scope="refs",
                target_picks=(ordinal,))
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    before = business(ws)
    out = assistance.run(ws, task_id=task.task_id,
                         utterance="只解释归母净利润这一项")
    assert out["status"] == "generated", out
    payload = _user_payload(wire)
    assert payload["scope"]["requested_refs"] == [fid]
    assert payload["scope"]["dependency_refs"] != payload["scope"]["requested_refs"]
    assert {f["fact_id"] for f in payload["facts"]} <= (
        {fid} | set(payload["scope"]["dependency_refs"]))
    assert len(payload["facts"]) < len(_registry(ws, task))
    assert out["draft"]["resolved_scope"]["requested_refs"] == [fid]
    assert out["draft"]["checks"]["human_decision"]["status"] == "pending"
    assert business(ws) == before


def test_t1_explicit_local_explain_scope_and_focus_are_authoritative(
        ws, task, sample, monkeypatch):
    """真实联调回补（见 .git-local/.../real-scope-first-run-diagnosis.txt）。

    修前：响应/草稿的 dependency_refs 为空、excluded_refs 仍列着被依赖补入的
    对象；CLI 未填 utterance 时把整任务 focus（指向范围外指标）带进生成输入。
    修后：响应 / 草稿 / 模型输入三处范围同源，焦点收窄到范围内对象。
    """
    configure(monkeypatch)
    fid, _ = _parent(ws, task, sample)
    wire = Wire()
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    before = business(ws)
    out = assistance.run(ws, task_id=task.task_id, mode="daily",
                         scope=f"refs:{fid}")
    assert out["status"] == "generated", out
    payload = _user_payload(wire)
    ps = payload["scope"]
    for view in (out["resolved_scope"], out["draft"]["resolved_scope"]):
        assert view["requested_refs"] == ps["requested_refs"] == [fid]
        assert view["dependency_refs"] == ps["dependency_refs"]
        assert view["excluded_refs"] == ps["excluded_refs"]
    assert not (set(ps["dependency_refs"]) & set(ps["excluded_refs"]))
    visible = {f["fact_id"] for f in payload["facts"]}
    assert visible <= {fid} | set(ps["dependency_refs"])
    codes = {f["field_code"] for f in payload["facts"]}
    assert set(payload["focus"]) <= codes, payload["focus"]
    assert wire.models and business(ws) == before


@pytest.mark.parametrize("options", [
    {"target_answer_unresolved": True},           # 未答 / 缺目标
    {"target_scope": "unknown"},                  # 指向不明
    {"target_scope": "refs", "target_picks": ()},  # refs 却没有任何对象
])
def test_t1_unresolved_target_never_returns_all_facts(
        ws, task, sample, monkeypatch, options):
    configure(monkeypatch)
    wire = Wire(intent="read", **options)
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    before = business(ws)
    out = assistance.run(ws, task_id=task.task_id, utterance="这一项不对，帮我看看")
    assert out["status"] == "needs_clarification", out
    assert out.get("data") is None and out["draft"] is None
    assert out["resolved_scope"]["kind"] == "unresolved"
    assert "对象范围" in out["message"] and business(ws) == before


def test_t1_exclusion_is_never_treated_as_selection(ws, task, sample, monkeypatch):
    configure(monkeypatch)
    reg = _registry(ws, task)
    # 只说排除，不说要看哪一个：不随机选第一项，也不返回全量
    wire = Wire(intent="read", target_scope="refs", target_drops=(2,))
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    out = assistance.run(ws, task_id=task.task_id, utterance="不要看这一项")
    assert out["status"] == "needs_clarification" and out.get("data") is None
    assert out["resolved_scope"]["kind"] == "unresolved"
    # 既选中又排除 → 冲突澄清，不把排除项塞进结果
    wire2 = Wire(intent="read", target_scope="refs",
                 target_picks=(2,), target_drops=(2,))
    monkeypatch.setattr(providers, "_default_urlopen", wire2)
    out2 = assistance.run(ws, task_id=task.task_id, utterance="看第二项但不要第二项")
    assert out2["status"] == "needs_clarification"
    assert reg[1].ref_id not in _refs(out2)


def test_t1_do_not_modify_value_only_read_is_not_an_edit(ws, task, sample, monkeypatch):
    configure(monkeypatch)
    fid, ordinal = _parent(ws, task, sample)
    wire = Wire(intent="read", target_scope="refs", target_picks=(ordinal,))
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    before = business(ws)
    out = assistance.run(ws, task_id=task.task_id,
                         utterance="不要改值，只看归母净利润")
    assert out["status"] == "read" and _refs(out) == {fid}
    assert out["business_actions_executed"] is False
    assert business(ws) == before


def test_t1_unknown_ref_cross_task_ref_and_stale_ordinal_are_rejected(
        ws, task, sample):
    reg = _registry(ws, task)
    fp = scope.registry_fingerprint(task.task_id,
                                    ws.store.tasks.version(task.task_id), reg)
    live = _live(ws, task)

    def resolve(answer):
        return scope.resolve_scope(task_id=task.task_id,
            task_version=ws.store.tasks.version(task.task_id), refs=reg,
            answer=answer, live_refs=live)

    # 未知 ref：不在注册表里 → 不猜第一项
    ghost = scope.ScopeRef(ordinal=99, kind="fact", ref_id="FACT-NOT-IN-TASK")
    ans = scope.TargetAnswer(scope="refs", picks=(ghost,), registry_hash=fp)
    assert not resolve(ans).usable
    # 跨任务 ref：用另一个任务的真实 fact_id 冒充当前清单对象
    other_task = ws.new_task(seed="phase4h-other")
    other_fid = ws.store.facts.list_facts(other_task.task_id)
    other = scope.ScopeRef(ordinal=1, kind="fact",
                           ref_id=other_fid[0] if other_fid else "FACT-OTHER")
    ans2 = scope.TargetAnswer(scope="refs", picks=(other,), registry_hash=fp)
    assert not resolve(ans2).usable
    # 过期序号清单：指纹变了，旧序号答案失效
    ans3 = scope.TargetAnswer(scope="refs", picks=(reg[1],),
                              registry_hash="stale-fingerprint")
    stale = resolve(ans3)
    assert not stale.usable and stale.resolution == "stale_registry"
    # 修订号变化
    rev = sample["profit_ytd_2026"]
    changed = {**live, rev.fact_id: {**live[rev.fact_id],
                                     "revision_no": live[rev.fact_id]["revision_no"] + 1}}
    st = scope.ScopeRef(ordinal=next(r.ordinal for r in reg if r.ref_id == rev.fact_id),
                        kind="fact", ref_id=rev.fact_id,
                        revision_no=live[rev.fact_id]["revision_no"] - 1)
    assert not scope.resolve_scope(task_id=task.task_id,
        task_version=ws.store.tasks.version(task.task_id), refs=reg,
        answer=scope.TargetAnswer(scope="refs", picks=(st,), registry_hash=fp),
        live_refs=changed).usable


def test_t1_cli_subprocess_scope_refs_and_unknown_ref(ws, task, sample, monkeypatch):
    """CLI subprocess：真实进程入口，结构化范围与未知引用分别核对 ref 集合。"""
    for key in [k for k in __import__("os").environ if k.startswith("FINRISK_")]:
        monkeypatch.delenv(key)
    fid = sample["profit_ytd_2026"].fact_id
    before = business(ws)

    def cli(extra):
        proc = subprocess.run(
            [sys.executable, "-m", "finrisk.cli", "assistant-run", "--task",
             task.task_id, "--mode", "daily", "--db", str(ws.db_path),
             "--json", *extra],
            cwd=ROOT, capture_output=True, encoding="utf-8")
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout)

    ok = cli(["--scope", f"refs:{fid}"])
    assert set(ok["resolved_scope"]["requested_refs"]) == {fid}, ok
    assert ok["resolved_scope"]["kind"] == "refs"
    bad = cli(["--scope", "refs:FACT-NOT-IN-TASK"])
    assert bad["status"] == "needs_clarification" and bad["draft"] is None
    assert bad["resolved_scope"]["kind"] == "unresolved"
    assert business(ws) == before


def test_t1_http_scope_refs_does_not_send_other_metrics(ws, task, sample, monkeypatch):
    """真实 HTTP 入口：范围进入服务端视图与实际模型请求，不只是前端隐藏。"""
    configure(monkeypatch)
    fid, _ = _parent(ws, task, sample)
    wire = Wire()
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    app = Workbench(db=ws.db_path, port=0)
    server = make_server(app)
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        url = "http://127.0.0.1:" + str(app.port)
        def post(payload):
            req = urllib.request.Request(url + "/api/assistant/run",
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json", "Origin": url,
                         "X-Finrisk-Token": app.token})
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.load(resp)
        before = business(ws)
        out = post({"task_id": task.task_id, "mode": "daily",
                    "scope": {"kind": "refs", "refs": [fid]}})
        assert out["status"] == "generated", out
        assert out["resolved_scope"]["requested_refs"] == [fid]
        payload = _user_payload(wire)
        assert {f["fact_id"] for f in payload["facts"]} == {fid}
        assert payload["scope"]["requested_refs"] == [fid]
        bad = post({"task_id": task.task_id, "mode": "daily",
                    "scope": {"kind": "refs", "refs": ["FACT-NOT-IN-TASK"]}})
        assert bad["status"] == "needs_clarification" and bad["draft"] is None
        assert business(ws) == before
    finally:
        server.shutdown(); server.server_close(); th.join(5)


def test_t1_frontend_shows_scope_without_expanding_all_facts():
    js = (ROOT / "src/finrisk/web/static/app.js").read_text(encoding="utf-8")
    assert "resolved_scope" in js and "requested_refs" in js
    assert "可到事实页查看" not in js, "页面不得把局部请求导回全量事实视图"
    assert "本次返回事实" in js, "页面必须显示本次实际返回条数而非全任务条数"


# --------------------------------------------------------------------------- #
# T2：缓存复用绑定实际提示词与校验策略
# --------------------------------------------------------------------------- #
def test_t2_identical_assets_reuse_with_zero_extra_dispatch(
        ws, task, sample, monkeypatch):
    configure(monkeypatch)
    wire = Wire()
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    first = assistance.run(ws, task_id=task.task_id, mode="daily")
    second = assistance.run(ws, task_id=task.task_id, mode="daily")
    assert first["status"] == "generated" and second["status"] == "generated"
    assert second["draft"]["reused"] is True
    assert second["draft"]["draft_id"] == first["draft"]["draft_id"]
    assert wire.models == ["deepseek-flash"], "完全不变的请求必须外发 0 次复用"


def test_t2_changed_system_text_without_version_bump_blocks_reuse(
        ws, task, sample, monkeypatch):
    """独立审查首错②：只改 SYSTEM_PROMPT 文本、不改版本标签，修后不复用。"""
    configure(monkeypatch)
    wire = Wire()
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    original_hash = explainprompt.prompt_contract_hash()
    first = assistance.run(ws, task_id=task.task_id, mode="daily")
    marker = "\n审查用合成提示词变化（不落盘）"
    with patch.object(explainprompt, "SYSTEM_PROMPT",
                      explainprompt.SYSTEM_PROMPT + marker):
        assert explainprompt.prompt_contract_hash() != original_hash
        second = assistance.run(ws, task_id=task.task_id, mode="daily")
    assert second["draft"]["reused"] is not True
    assert second["draft"]["draft_id"] != first["draft"]["draft_id"]
    assert wire.models == ["deepseek-flash", "deepseek-flash"]
    assert marker in wire.bodies[-1]["messages"][0]["content"], \
        "必须证明实际模型请求消费了新的 SYSTEM 资产，而不只是 hash 变了"
    assert second["draft"]["call_identity"]["prompt_contract_hash"] != \
        first["draft"]["call_identity"]["prompt_contract_hash"]


def test_t2_changed_schema_and_validation_rule_block_reuse(
        ws, task, sample, monkeypatch):
    configure(monkeypatch)
    wire = Wire()
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    first = assistance.run(ws, task_id=task.task_id, mode="daily")
    changed_schema = dict(explainprompt.OUTPUT_SCHEMA)
    changed_schema["title"] = "N5 解释草稿输出（合成变更）"
    with patch.object(explainprompt, "OUTPUT_SCHEMA", changed_schema):
        second = assistance.run(ws, task_id=task.task_id, mode="daily")
    assert second["draft"]["reused"] is not True
    assert changed_schema["title"] in wire.bodies[-1]["messages"][0]["content"]
    # 只改校验策略（不改提示词/版本标签）也必须不沿用旧 passed
    with patch.object(explainprompt, "_NARRATIVE_FIELDS",
                      tuple(explainprompt._NARRATIVE_FIELDS[:-1])):
        third = assistance.run(ws, task_id=task.task_id, mode="daily")
    assert third["draft"]["reused"] is not True
    assert third["draft"]["call_identity"]["validation_policy_version"] != \
        first["draft"]["call_identity"]["validation_policy_version"]
    assert wire.models == ["deepseek-flash"] * 3


def test_t2_changed_thinking_mode_blocks_reuse(ws, task, sample, monkeypatch):
    configure(monkeypatch)
    wire = Wire()
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    first = assistance.run(ws, task_id=task.task_id, mode="daily")
    assert first["draft"]["call_identity"]["thinking_mode"] == "disabled"
    monkeypatch.setenv("FINRISK_ROLE_DEEPSEEK_THINKING_MODE", "enabled")
    second = assistance.run(ws, task_id=task.task_id, mode="daily")
    assert second["draft"]["reused"] is not True
    assert second["draft"]["call_identity"]["thinking_mode"] == "enabled"


def test_t2_legacy_identity_missing_fields_is_history_not_cache(
        ws, task, sample, monkeypatch):
    configure(monkeypatch)
    wire = Wire()
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    first = assistance.run(ws, task_id=task.task_id, mode="daily")
    draft_id = first["draft"]["draft_id"]
    old = explain.load_draft(ws, draft_id)
    assert old is not None and old["status"] == "generated"
    legacy = dict(old)
    legacy["call_identity"] = {k: v for k, v in old["call_identity"].items()
                               if k not in ("prompt_contract_hash",
                                            "validation_policy_version",
                                            "correction_policy_version")}
    explain.save_draft(ws, legacy)
    second = assistance.run(ws, task_id=task.task_id, mode="daily")
    assert second["draft"]["reused"] is not True
    assert wire.models == ["deepseek-flash", "deepseek-flash"]
    kept = explain.load_draft(ws, draft_id)
    assert kept["status"] == "generated" and "prompt_contract_hash" not in kept["call_identity"], \
        "历史草稿必须原样保留，不删除、不回填"


def test_t2_correction_attempts_share_logical_id_but_not_attempt_identity(
        ws, task, sample, monkeypatch):
    configure(monkeypatch)
    wire = Wire(bad_outputs=1)
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    out = assistance.run(ws, task_id=task.task_id, mode="daily")
    assert out["status"] == "generated" and out["correction_attempted"]
    first = explain.load_draft(ws, out["prior_attempt"]["draft_id"])
    final = explain.load_draft(ws, out["draft"]["draft_id"])
    assert first["status"] == "failed" and first["failure"]["status"] == "invalid_model_output"
    assert first["logical_generation_id"] == final["logical_generation_id"]
    assert first["attempt_identity"] != final["attempt_identity"]
    assert first["request_summary"]["message_digests"] != \
        final["request_summary"]["message_digests"]
    assert final["parent_request_id"] == first["request_id"]
    assert final["logical_request_id"] == first["logical_request_id"]
    assert final["request_summary"]["prompt_contract_hash"] == \
        final["call_identity"]["prompt_contract_hash"]
    assert wire.models == ["deepseek-flash", "deepseek-flash"]


def test_t2_real_request_consumes_output_schema(ws, task, sample, monkeypatch):
    configure(monkeypatch)
    monkeypatch.setenv("FINRISK_ROLE_HY4_THINKING_MODE", "disabled")
    wire = Wire()
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    out = assistance.run(ws, task_id=task.task_id, mode="deep")
    assert out["status"] == "generated"
    body = wire.bodies[-1]
    assert body["response_format"]["json_schema"]["schema"] == explainprompt.OUTPUT_SCHEMA
    assert json.dumps(explainprompt.OUTPUT_SCHEMA, ensure_ascii=False, indent=2) \
        in body["messages"][0]["content"]


# --------------------------------------------------------------------------- #
# F-01（2026-11-08 独立复验发现）：复用显示与持久化轨迹
# 离线 wire 替身，只证明责任层/视图行为，不冒充真实模型质量。
# --------------------------------------------------------------------------- #
def test_f01_reuse_response_shows_reuse_not_first_generation(
        ws, task, sample, monkeypatch):
    """正例：完全相同请求的响应层必须显示「复用历史产物」，且外发 0 次。"""
    configure(monkeypatch)
    wire = Wire()
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    first = assistance.run(ws, task_id=task.task_id, mode="daily")
    second = assistance.run(ws, task_id=task.task_id, mode="daily")
    assert first["status"] == "generated" and second["status"] == "generated"
    assert first["draft"]["reused"] is not True
    assert "生成的解释草稿" in first["message"]
    assert "复用历史产物" not in first["message"]
    assert second["draft"]["reused"] is True
    assert "复用历史产物" in second["draft"]["display_kind"]
    assert "复用历史产物" in second["message"]
    assert second["draft"]["draft_id"] == first["draft"]["draft_id"]
    assert wire.models == ["deepseek-flash"], "复用不得再次外发"


def test_f01_reuse_trail_persisted_without_rewriting_first_generation(
        ws, task, sample, monkeypatch):
    """组合：复用轨迹可回读，但首版草稿仍是「模型生成」，连续复用不叠加外发。"""
    configure(monkeypatch)
    wire = Wire()
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    first = assistance.run(ws, task_id=task.task_id, mode="daily")
    draft_id = first["draft"]["draft_id"]
    initial_items = list(first["draft"]["items"])
    second = assistance.run(ws, task_id=task.task_id, mode="daily")
    third = assistance.run(ws, task_id=task.task_id, mode="daily")
    persisted = explain.load_draft(ws, draft_id)
    assert persisted["status"] == "generated"
    assert persisted["reused"] is False, "首版草稿必须保留「由模型生成」的事实"
    assert persisted["items"] == initial_items, "复用不得覆盖首版解释内容"
    assert persisted["reuse_count"] == 2
    assert persisted["last_reused_at"]
    assert len([e for e in persisted["events"]
                if e.get("event") == "idempotent_reuse"]) == 2
    assert wire.models == ["deepseek-flash"], "连续复用仍只外发 1 次"
    row = next(r for r in actions.explanation_rows(ws, task.task_id)
               if r["draft_id"] == draft_id)
    assert row["reuse_count"] == 2 and row["reused"] is False
    assert "复用历史产物" not in row["display_kind"], \
        "历史列表不能把首次生成误标成复用产物"
    assert second["draft"]["reused"] is True and third["draft"]["reused"] is True


def test_f01_draft_view_reuse_branch_pairs():
    """成对：真实/替身/首次生成/失败草稿的复用显示互不相同。"""
    base = {"draft_id": "EXD-F01", "status": explain.DRAFT_GENERATED,
            "presentation_contract": explain.REFERENCE_MEASURES_CONTRACT,
            "items": [{"phenomenon": "待复核的解释"}], "call": {"test_double": False}}
    real = explain.draft_view(dict(base, reused=True))
    assert "复用历史产物" in real["display_kind"]
    assert "真实模型生成的解释草稿" not in real["display_kind"]
    stub = explain.draft_view({**base, "reused": True,
                               "call": {"test_double": True}})
    assert "复用历史产物" in stub["display_kind"]
    assert "测试替身" in stub["display_kind"] and "非正式" in stub["display_kind"]
    assert explain.draft_view(dict(base, reused=False))["display_kind"] == \
        "真实模型生成的解释草稿"
    failed = explain.draft_view({"status": explain.DRAFT_FAILED, "reused": True,
                                 "failure": {"status": "unavailable"}})
    assert "复用历史产物" not in failed["display_kind"], \
        "失败草稿不得被误标成复用产物"


def test_f01_changed_prompt_does_not_display_reuse_or_add_trail(
        ws, task, sample, monkeypatch):
    """反例：调用身份变化时不复用，也不得往首版草稿追加复用轨迹。"""
    configure(monkeypatch)
    wire = Wire()
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    first = assistance.run(ws, task_id=task.task_id, mode="daily")
    draft_id = first["draft"]["draft_id"]
    with patch.object(explainprompt, "SYSTEM_PROMPT",
                      explainprompt.SYSTEM_PROMPT + "\n合成提示词变化（不落盘）"):
        second = assistance.run(ws, task_id=task.task_id, mode="daily")
    assert second["draft"]["reused"] is not True
    assert "复用历史产物" not in second["message"]
    persisted = explain.load_draft(ws, draft_id)
    assert persisted.get("reuse_count", 0) == 0
    assert not [e for e in persisted["events"]
                if e.get("event") == "idempotent_reuse"]
    assert wire.models == ["deepseek-flash", "deepseek-flash"]


def test_f01_frontend_exposes_reuse_trail():
    js = (ROOT / "src/finrisk/web/static/app.js").read_text(encoding="utf-8")
    assert "reuse_count" in js and "历史复用" in js, \
        "历史列表必须展示复用次数，而不是只显示首版生成状态"


# --------------------------------------------------------------------------- #
# T3：取消覆盖整条同模型纠正链
# --------------------------------------------------------------------------- #
def _prepare(ws, task, monkeypatch, wire):
    configure(monkeypatch)
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    return assistance.prepare_response(ws, task_id=task.task_id, mode="daily")


def test_t3_cancel_before_dispatch_sends_nothing(ws, task, sample, monkeypatch):
    wire = Wire()
    prepared, envelope = _prepare(ws, task, monkeypatch, wire)
    assert prepared is not None
    explain.cancel_request(ws, prepared.logical_request_id, reason="用户取消")
    result, call = explain.invoke_prepared(prepared)
    out = assistance.complete_response(ws, prepared, result, call, envelope)
    assert out["status"] == "cancelled" and not out["draft"]["items"]
    assert wire.models == [], "派发前已取消不得发出上游调用"
    assert out["draft"]["failure"]["root_request_id"] == prepared.logical_request_id


def test_t3_cancel_during_original_wait_discards_late_result(
        ws, task, sample, monkeypatch):
    wire = Wire()
    box = {}

    def waiting(req, timeout=None):
        explain.cancel_request(ws, box["root"], reason="等待中取消")
        return wire(req, timeout)

    configure(monkeypatch)
    monkeypatch.setattr(providers, "_default_urlopen", waiting)
    prepared, envelope = assistance.prepare_response(
        ws, task_id=task.task_id, mode="daily")
    box["root"] = prepared.logical_request_id
    result, call = explain.invoke_prepared(prepared)
    out = assistance.complete_response(ws, prepared, result, call, envelope)
    assert out["status"] == "cancelled" and not out["draft"]["items"]
    assert wire.models == ["deepseek-flash"], "在途调用已发出，如实保留"


def test_t3_independent_review_path_cancel_root_after_correction_prepared(
        ws, task, sample, monkeypatch):
    """独立审查首错③：prepare_correction 后取消原 request_id，纠正迟到仍 generated。
    修后必须 cancelled、无可用 items、首错草稿原样保留。"""
    configure(monkeypatch)
    wire = Wire(bad_outputs=1)
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    before = business(ws)
    prepared, envelope = assistance.prepare_response(
        ws, task_id=task.task_id, mode="daily")
    result, call = explain.invoke_prepared(prepared)
    response = assistance.complete_response(ws, prepared, result, call, envelope)
    assert response["status"] == "failed"
    first_draft_id = response["draft"]["draft_id"]
    followup, next_envelope = assistance.prepare_correction(
        ws, prepared, result, response)
    assert followup is not None
    assert followup.logical_request_id == prepared.logical_request_id
    assert followup.parent_request_id == prepared.request_id
    assert followup.request_id != prepared.request_id
    explain.cancel_request(ws, prepared.request_id,
                           reason="取消原逻辑请求（审查路径）")
    assert explain.is_cancelled(ws, prepared.request_id)
    result2, call2 = explain.invoke_prepared(followup)
    final = assistance.complete_response(ws, followup, result2, call2, next_envelope)
    assert final["status"] == "cancelled" and not final["draft"]["items"], final
    assert final["draft"]["failure"]["cancelled_by"] == prepared.request_id
    kept = explain.load_draft(ws, first_draft_id)
    assert kept["status"] == "failed" and "synthetic wrong type" in kept["rejected_output"]["text"]
    cancel_file = explain._cancel_path(ws, prepared.request_id)
    assert cancel_file.is_file(), "取消事件必须保留"
    assert business(ws) == before


def test_t3_cancel_before_correction_prepared_does_not_create_attempt(
        ws, task, sample, monkeypatch):
    configure(monkeypatch)
    wire = Wire(bad_outputs=1)
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    prepared, envelope = assistance.prepare_response(
        ws, task_id=task.task_id, mode="daily")
    result, call = explain.invoke_prepared(prepared)
    response = assistance.complete_response(ws, prepared, result, call, envelope)
    explain.cancel_request(ws, prepared.logical_request_id, reason="首错后取消")
    followup, out = assistance.prepare_correction(ws, prepared, result, response)
    assert followup is None and out["status"] == "cancelled"
    assert wire.models == ["deepseek-flash"], "未派发的纠正不得发出"


def test_t3_second_invalid_output_stops_and_other_root_unaffected(
        ws, task, sample, monkeypatch):
    configure(monkeypatch)
    wire = Wire(bad_outputs=3)
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    out = assistance.run(ws, task_id=task.task_id, mode="daily")
    assert out["status"] == "failed" and out["correction_attempted"]
    assert wire.models == ["deepseek-flash", "deepseek-flash"]
    # 另一个逻辑根请求不因前一条被取消而受影响
    wire2 = Wire()
    monkeypatch.setattr(providers, "_default_urlopen", wire2)
    other = assistance.run(ws, task_id=task.task_id, mode="daily")
    assert other["status"] == "generated"
    assert other["logical_request_id"] != out["logical_request_id"]


def test_t3_http_cancel_reachable_while_assistant_waits(
        ws, task, sample, monkeypatch):
    """HTTP 并发：等待期间取消与读取仍可达；迟到结果不采纳。"""
    configure(monkeypatch)
    entered, release = threading.Event(), threading.Event()
    wire = Wire()
    captured = {}

    def hook(prepared):
        captured["root"] = prepared.logical_request_id
        entered.set()
        assert release.wait(10), "测试未释放"
        return prepared

    def waiting(req, timeout=None):
        return wire(req, timeout)

    monkeypatch.setattr(providers, "_default_urlopen", waiting)
    app = Workbench(db=ws.db_path, port=0, runtime_hook=hook)
    server = make_server(app)
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    outcome = {}

    def post(path, payload):
        url = "http://127.0.0.1:" + str(app.port)
        req = urllib.request.Request(url + path, data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "Origin": url,
                     "X-Finrisk-Token": app.token})
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.load(resp)

    def caller():
        try:
            outcome["result"] = post("/api/assistant/run",
                                     {"task_id": task.task_id, "mode": "daily",
                                      "request_id": "REQ-WEB-" + "a" * 32})
        except Exception as exc:                       # noqa: BLE001
            outcome["error"] = repr(exc)

    th = threading.Thread(target=caller, daemon=True)
    th.start()
    try:
        assert entered.wait(10), "未进入无锁等待"
        assert app._lock.acquire(timeout=.5), "模型等待不得持有全局锁"
        app._lock.release()
        assert captured["root"] == "REQ-WEB-" + "a" * 32
        with pytest.raises(urllib.error.HTTPError) as exc:
            post("/api/explain/cancel", {"task_id": "TSK-other", "request_id": captured["root"]})
        assert exc.value.code == 400
        cancelled = post("/api/explain/cancel", {"task_id": task.task_id,
                         "request_id": captured["root"], "reason": "并发取消"})
        assert cancelled["request_id"] == captured["root"]
        # 等待期间读接口仍可达（不排队等全局锁）
        status, _ = app_http_get(app.port, "/api/bootstrap", app.token)
        assert status == 200
    finally:
        release.set(); th.join(15)
        server.shutdown(); server.server_close(); serving.join(5)
    assert outcome.get("result", {}).get("status") == "cancelled", outcome
    assert not outcome["result"]["draft"]["items"]


def test_t3_basis_change_still_marks_stale(ws, task, sample, monkeypatch):
    configure(monkeypatch)
    wire = Wire()
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    prepared, envelope = assistance.prepare_response(
        ws, task_id=task.task_id, mode="daily")
    rev = next(iter(sample.values()))
    ws.store.conn.execute(
        "UPDATE fact_revision SET raw_text=raw_text || ' changed' WHERE revision_id=?",
        (rev.revision_id,))
    result, call = explain.invoke_prepared(prepared)
    out = assistance.complete_response(ws, prepared, result, call, envelope)
    assert out["status"] == "stale" and not out["draft"]["items"]
