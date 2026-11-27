"""Phase 4I I1/I2：失败归因与手选范围的成对回归（离线 wire 替身）。

本文件所有网络响应均为**永久标注的离线合成替身**，不是真实模型质量、
真实调用、语义支持或人工验收证据。合成凭据运行时随机生成，不写入响应、
异常、日志、截图或 Git。断言只覆盖服务责任层与真实入口结构。
"""
from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import pytest

from finrisk import assistance, providers
from finrisk.web.server import Workbench, make_server

ROOT = Path(__file__).resolve().parents[2]
TABLES = ("task", "document", "evidence", "fact", "fact_revision",
          "calculation", "claim", "review", "report_snapshot")


def business(ws):
    return {t: [tuple(r) for r in ws.store.conn.execute("SELECT * FROM " + t)]
            for t in TABLES}


def configure(monkeypatch, *, jev_off=False, missing_key=False):
    """随机合成哨兵 + 仅替换传输层；产品适配器代码本身不改动。"""
    sentinel = "SYNTH-" + uuid.uuid4().hex
    monkeypatch.setenv("FINRISK_ROUTE_STRATEGY", "task_quality")
    monkeypatch.setenv("FINRISK_ROUTE_ALLOW_REAL", "true")
    monkeypatch.setenv("FINRISK_ROUTE_HY4_ENABLED", "true")
    if not missing_key:
        monkeypatch.setenv("PHASE4I_SYNTH_KEY", sentinel)
    for role, provider, model, endpoint in [
            ("JEV", "typesafe/jev", "jev-1.14.0",
             "https://api.typesafe.ai/v1/systemone"),
            ("DEEPSEEK", "deepseek/direct", "deepseek-flash",
             "https://api.deepseek.com/chat/completions"),
            ("HY4", "hy4/tokenhub", "hy4",
             "https://tokenhub.tencentmaas.com/v1/chat/completions")]:
        values = dict(MODE=("off" if role == "JEV" and jev_off else "real"),
                      PROVIDER=provider, MODEL_ID=model, ENDPOINT=endpoint,
                      CREDENTIAL_ENV="PHASE4I_SYNTH_KEY", CREDENTIAL_SOURCE="env",
                      CONTRACT_VERIFIED="true", COST_POLICY="observe",
                      COST_BUDGET="0", MAX_CALLS_TOTAL="20",
                      MAX_CALLS_PER_TASK="20")
        for key, value in values.items():
            monkeypatch.setenv("FINRISK_ROLE_" + role + "_" + key, value)
    return sentinel


class _Resp:
    def __init__(self, data: bytes, status: int = 200):
        self.data, self.status = data, status

    def read(self, size):
        return self.data[:size]

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


class FaultWire:
    """只注入 Jev 传输响应；一旦生成模型被派发立即失败。"""

    def __init__(self, kind: str):
        self.kind, self.models, self.bodies = kind, [], []

    def __call__(self, req, timeout=None):
        body = json.loads(req.data)
        self.models.append(body.get("model"))
        self.bodies.append(body)
        assert "questions" in body, "故障/澄清路径不得派发生成模型"
        if self.kind.startswith("http_"):
            code = int(self.kind.rsplit("_", 1)[1])
            raise urllib.error.HTTPError(req.full_url, code, "synthetic fault",
                                         {}, io.BytesIO(b""))
        if self.kind == "timeout":
            raise socket.timeout("synthetic timeout")
        if self.kind == "non_json":
            return _Resp(b"<not-json/>")
        unknown = self.kind == "semantic_unknown"
        answers = {}
        for key, q in body["questions"].items():
            if q["type"] == "choice":
                if key.startswith("q_target_scope::"):
                    choice = "unknown" if unknown else "refs"
                elif key == "q_intent":
                    choice = "unknown" if unknown else "read"
                else:
                    choice = "unknown" if unknown else "daily"
                others = max(len(q["criteria"]) - 1, 1)
                answers[key] = dict(
                    type="choice", choice=choice, confidence=.99,
                    probabilities={k: (.99 if k == choice else .01 / others)
                                   for k in q["criteria"]})
            else:
                if key == "q_needs_clarification":
                    val = .99 if unknown else .01
                elif key.startswith("q_target_pick::"):
                    val = .99 if key.endswith("::2") else .01
                elif key.startswith("q_target_drop::"):
                    val = .01
                else:
                    val = .99
                answers[key] = dict(type="noul", noul=val)
        payload = dict(model=body["model"], answers=answers,
                       usage=dict(input_tokens=10, output_tokens=10))
        return _Resp(json.dumps(payload).encode())


def _no_usable_draft(envelope):
    """EVAL-051：语义能力缺失时按**声明式默认**继续，但不得产出可用草稿。

    旧契约要求 `draft is None`；新契约允许返回一个明确的不可用/失败草稿，
    用来区分「能力缺失」与「语义判断失败」，同时仍禁止把没做的判断写成成功。
    """
    draft = envelope.get("draft")
    if draft is None:
        return True
    return draft.get("status") in ("disabled", "failed", "stale")


EXPECTED = {
    "http_451": ("provider", "upstream_error", 451),
    "http_401": ("provider", "auth_failed", 401),
    "http_429": ("provider", "rate_limited", 429),
    "timeout": ("provider", "timeout", None),
    "non_json": ("provider", "invalid_format", 200),
    "off": ("config", "disabled", None),
    "missing_key": ("config", None, None),
    "semantic_unknown": ("semantic", "unknown", 200),
    "valid_read": ("ok", "ok", 200),
}


def _run_auto(ws, task, monkeypatch, kind):
    # 同一 monkeypatch 实例在参数化/组合用例间会累积 setenv；先清空本类
    # 相关变量，否则「缺配置」会沿用上一例的合成哨兵，变成假反例。
    for key in [k for k in os.environ
                if k.startswith("FINRISK_") or k == "PHASE4I_SYNTH_KEY"]:
        monkeypatch.delenv(key, raising=False)
    sentinel = configure(monkeypatch, jev_off=(kind == "off"),
                         missing_key=(kind == "missing_key"))
    if kind not in ("off", "missing_key"):
        wire = FaultWire(kind)
        monkeypatch.setattr(providers, "_default_urlopen", wire)
        monkeypatch.setattr(providers.JevStateProvider, "is_test_double", True,
                            raising=False)
    else:
        wire = None

        def _forbid(req, timeout=None):
            raise AssertionError("off / 缺配置路径不得发起任何传输")

        monkeypatch.setattr(providers, "_default_urlopen", _forbid)
    before = business(ws)
    prepared, envelope = assistance.prepare_response(
        ws, task_id=task.task_id, mode="auto", utterance="只看第二项")
    # 只有「能力缺失」才允许声明式默认；provider/semantic 失败必须如实澄清
    if kind in ("off", "missing_key"):
        assert (envelope.get("intent_fallback") or {}).get("applied") is True
        assert envelope["status"] == "pending", envelope["status"]
        assert envelope["draft"] is None
    else:
        assert prepared is None
        assert _no_usable_draft(envelope), envelope.get("draft")
        assert envelope["status"] != "generated"
        assert not (envelope.get("intent_fallback") or {}).get("applied")
    assert envelope["business_actions_executed"] is False
    assert business(ws) == before
    assert sentinel not in json.dumps(envelope, ensure_ascii=False)
    if wire is not None:
        assert wire.models == ["jev-1.14.0"], wire.models
    return envelope


@pytest.mark.parametrize("kind", sorted(EXPECTED))
def test_i1_triage_source_status_and_http_status_are_per_call(
        ws, task, sample, monkeypatch, kind):
    """9 类输入：诊断来自本次调用，provider/config/semantic/ok 明确分源。"""
    envelope = _run_auto(ws, task, monkeypatch, kind)
    diag = envelope["triage_diagnostic"]
    source, status, http_status = EXPECTED[kind]
    assert diag["source"] == source, (kind, diag)
    assert diag["http_status"] == http_status, (kind, diag)
    if status is not None:
        assert diag["status"] == status, (kind, diag)
    assert "safe_message" in diag
    assert (diag["safe_message"] == "" if source == "ok"
            else bool(diag["safe_message"])), (kind, diag)
    assert "request_id" in diag and "test_double" in diag
    assert "model_identity" in diag
    # 同一个诊断贯通服务返回视图与决策层，不允许页面另造一套。
    nested = (envelope["intent"] or {}).get("decision", {}).get("triage_diagnostic")
    assert nested == diag, (kind, nested, diag)
    if kind in ("http_451", "http_401", "http_429", "timeout", "non_json",
                "semantic_unknown", "valid_read"):
        assert diag["test_double"] is True, (kind, diag)
    else:
        assert diag["test_double"] is False, (kind, diag)
    if kind == "valid_read":
        assert envelope["status"] == "read"
        assert len(envelope["data"]["facts"]) == 1
    elif kind in ("off", "missing_key"):
        # 能力缺失：声明式默认继续，但不得声称做过语义判定或产出可用结果
        assert envelope["status"] != "generated"
        assert _no_usable_draft(envelope)
        assert (envelope.get("intent_fallback") or {}).get("applied") is True
    else:
        assert envelope["status"] == "needs_clarification"
        assert not (envelope.get("intent_fallback") or {}).get("applied")


def test_i1_provider_config_and_semantic_messages_are_distinct(
        ws, task, sample, monkeypatch):
    """A/B/D：451、off、有效响应但语义 unknown 三类文案与来源都不相同。"""
    out = {}
    for kind in ("http_451", "off", "semantic_unknown", "missing_key"):
        out[kind] = _run_auto(ws, task, monkeypatch, kind)
    def _why(env):
        """能力缺失时没有最终 message（已准备生成），以诊断文案为准。"""
        return env.get("message") or env["triage_diagnostic"]["safe_message"]

    assert "自动理解服务本次不可用" in out["http_451"]["message"]
    assert "本地自动理解配置不可用" in _why(out["off"])
    assert "当前表述不足以可靠判断目标" in out["semantic_unknown"]["message"]
    assert len({_why(out[k]) for k in
                ("http_451", "off", "semantic_unknown")}) == 3
    assert out["missing_key"]["triage_diagnostic"]["source"] == "config"
    assert _why(out["missing_key"]) != out["http_451"]["message"]


def test_i1_diagnostic_reaches_cli_and_http_without_real_calls(
        ws, task, sample, monkeypatch):
    """CLI 子进程与 HTTP 入口都带同一诊断；off 模式外发 0。"""
    for key in [k for k in os.environ if k.startswith("FINRISK_")]:
        monkeypatch.delenv(key)
    before = business(ws)
    proc = subprocess.run(
        [sys.executable, "-m", "finrisk.cli", "assistant-run", "--task",
         task.task_id, "--mode", "auto", "--utterance", "只看第二项",
         "--db", str(ws.db_path), "--json"],
        cwd=ROOT, capture_output=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    cli = json.loads(proc.stdout)
    assert cli["triage_diagnostic"]["source"] == "config", cli
    assert _no_usable_draft(cli), cli.get("draft")
    assert cli["status"] != "generated"
    assert (cli.get("intent_fallback") or {}).get("applied") is True

    app = Workbench(db=ws.db_path, port=0)
    server = make_server(app)
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()
    try:
        base = f"http://127.0.0.1:{app.port}"
        req = urllib.request.Request(
            base + "/api/assistant/run",
            data=json.dumps(dict(task_id=task.task_id, mode="auto",
                                 utterance="只看第二项")).encode(),
            headers={"Content-Type": "application/json", "Origin": base,
                     "X-Finrisk-Token": app.token})
        with urllib.request.urlopen(req, timeout=15) as resp:
            http = json.load(resp)
        assert http["triage_diagnostic"]["source"] == "config", http
        assert http["triage_diagnostic"] == cli["triage_diagnostic"]
        assert _no_usable_draft(http), http.get("draft")
        assert http["status"] != "generated"
    finally:
        server.shutdown()
        server.server_close()
        th.join(5)
    assert business(ws) == before


def test_i2_explicit_refs_scope_is_scoped_and_dependency_split(
        ws, task, sample, monkeypatch):
    """E：手选一项，请求/依赖/排除分列；范围外对象不进入模型输入。"""
    for key in [k for k in os.environ if k.startswith("FINRISK_")]:
        monkeypatch.delenv(key)
    from finrisk import actions
    fid = actions.referable_registry(ws, task.task_id)[1].ref_id
    before = business(ws)
    prepared, envelope = assistance.prepare_response(
        ws, task_id=task.task_id, mode="daily",
        scope={"kind": "refs", "refs": [fid]})
    scope_view = envelope["resolved_scope"]
    assert scope_view["kind"] == "refs", scope_view
    assert scope_view["requested_refs"] == [fid], scope_view
    assert isinstance(scope_view["dependency_refs"], (list, tuple))
    assert isinstance(scope_view["excluded_refs"], (list, tuple))
    assert fid not in scope_view["excluded_refs"]
    assert envelope["triage_diagnostic"]["source"] == "ok"
    assert business(ws) == before
    if prepared is not None:
        visible = {f["fact_id"] for f in prepared.inp.payload["facts"]}
        assert visible <= set(scope_view["requested_refs"]) | set(
            scope_view["dependency_refs"])


@pytest.mark.parametrize("mode", ["daily", "deep"])
def test_generation_off_has_separate_diagnostic(ws, task, sample, monkeypatch, mode):
    for key in [k for k in os.environ if k.startswith("FINRISK_")]:
        monkeypatch.delenv(key)
    monkeypatch.setenv("FINRISK_ROLE_DEEPSEEK_MODE", "off")
    monkeypatch.setenv("FINRISK_ROLE_HY4_MODE", "off")
    from finrisk import actions
    fid = actions.referable_registry(ws, task.task_id)[1].ref_id
    before = business(ws)
    result = assistance.run(ws, task_id=task.task_id, mode=mode,
        scope={"kind": "refs", "refs": [fid]})
    assert result["triage_diagnostic"]["status"] == "explicit_mode"
    assert result["generation_diagnostic"]["status"] == "disabled"
    assert result["generation_diagnostic"]["source"] == "config"
    assert result["generation_diagnostic"]["http_status"] is None
    assert result["resolved_scope"]["requested_refs"] == [fid]
    assert business(ws) == before


@pytest.mark.parametrize("failure,source", [("auth_failed", "provider"),
    ("rate_limited", "provider"), ("timeout", "provider"),
    ("invalid_format", "output"), ("invalid_model_output", "output"),
    ("budget_exceeded", "policy")])
def test_generation_diagnostic_does_not_expose_provider_error(failure, source):
    view = {"status": "failed", "failure": {"status": failure,
            "error": "SYNTH-SECRET-DO-NOT-RETURN"},
            "call": {"status": failure, "test_double": True}}
    diag = assistance.generation_diagnostic(view)
    assert diag["source"] == source
    assert diag["status"] == failure
    assert diag["http_status"] is None
    assert diag["test_double"] is True
    assert "SYNTH-SECRET-DO-NOT-RETURN" not in json.dumps(diag)


@pytest.mark.parametrize("refs", [(), ("FACT-NOT-IN-TASK",)])
def test_i2_empty_or_unknown_refs_never_become_all(
        ws, task, sample, monkeypatch, refs):
    """G：空选与未知引用必须拒绝，不能静默改成整任务范围。"""
    for key in [k for k in os.environ if k.startswith("FINRISK_")]:
        monkeypatch.delenv(key)
    before = business(ws)
    out = assistance.run(ws, task_id=task.task_id, mode="daily",
                         scope={"kind": "refs", "refs": list(refs)})
    assert out["status"] == "needs_clarification", out
    assert out["resolved_scope"]["kind"] == "unresolved", out
    assert out["resolved_scope"]["kind"] != "all"
    assert out["triage_diagnostic"]["source"] == "semantic"
    assert out["triage_diagnostic"]["status"] == "scope_unresolved"
    assert out["draft"] is None
    assert business(ws) == before


def test_i2_conversation_scope_is_resolved_by_backend_not_manual_home_controls():
    """控件移出首页；范围仍走原有裁定，未知引用仍由相邻入口测试拒绝。"""
    home = (ROOT / "src/finrisk/web/static/index.html").read_text(encoding="utf-8")
    js = (ROOT / "src/finrisk/web/static/chat.js").read_text(encoding="utf-8")
    service = (ROOT / "src/finrisk/web/chat_service.py").read_text(encoding="utf-8")
    assert 'id="message-input"' in home and 'id="send-button"' in home
    assert 'id="assistant-scope-all"' not in home
    assert "'/api/chat/send'" in js
    assert "assistance.explicit_scope_for(ws, task, arg)" in service
    assert "scope=resolved" in service and 'arg = "refs:"' in service
