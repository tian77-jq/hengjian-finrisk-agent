"""EVAL-043 / 开发经 4：Jev HTTP 451「上游地域封锁」在**真实产品入口**生效。

背景（Phase4H Codex 独立复验 + EVAL-020 两次真实回执 + RFC 7725）：
TypeSafe/Jev 对中国大陆出口返回 451「因法律原因不可用」，与凭据、额度、
本地网络无关；这是非瞬态的法律/地域封锁，不能重试碰运气，也不能写成
「模型判断错误」或笼统「网络不通」。

本文件不 import 其它测试模块，独立构造隔离库、合成凭据与传输替身：
- 唯一替换点 = opener；适配器、路由、账本、诊断、审计都是产品代码；
- 覆盖服务业务入口 actions.decide_intent 与真实 HTTP /api/intent/decide；
- 正例 / 非 451 反例 / 不重试 / 业务表不变全部为真断言；
- 全程零真实 provider 外发，替身永久标记 is_test_double。
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import pytest

from finrisk import actions, providers, triage
from finrisk.web.server import Workbench, make_server

ROOT = Path(__file__).resolve().parents[2]
TABLES = ("task", "document", "evidence", "fact", "fact_revision",
          "calculation", "claim", "review", "report_snapshot")


def _business(ws) -> dict:
    return {t: [tuple(r) for r in ws.store.conn.execute("SELECT * FROM " + t)]
            for t in TABLES}


class _Refusal:
    """永久离线替身：只抛指定 HTTP 状态，绝不发网络请求。"""

    is_test_double = True

    def __init__(self, code: int):
        self.code = code
        self.calls = 0

    def __call__(self, request, **kw):
        self.calls += 1
        raise urllib.error.HTTPError(
            request.full_url, self.code,
            f"synthetic HTTP {self.code}; no real request", {}, None)


def _configure(monkeypatch, refusal: _Refusal) -> None:
    """合成哨兵凭据 + 只替换传输层；角色配置仍由服务端 load_role_config 决定。"""
    monkeypatch.delenv("FINRISK_ROLE_JEV_PROXY", raising=False)
    monkeypatch.setenv("FINRISK_ROUTE_STRATEGY", "task_quality")
    monkeypatch.setenv("FINRISK_ROUTE_ALLOW_REAL", "true")
    monkeypatch.setenv("EVAL043_SYNTH_KEY", "SYNTH-" + uuid.uuid4().hex)
    cfg = {
        "MODE": "real", "PROVIDER": "typesafe/jev",
        "MODEL_ID": "jev-1.14.0",
        "ENDPOINT": "https://api.typesafe.ai/v1/systemone",
        "CREDENTIAL_ENV": "EVAL043_SYNTH_KEY", "CREDENTIAL_SOURCE": "env",
        "CONTRACT_VERIFIED": "true", "COST_POLICY": "observe",
        "COST_BUDGET": "0", "MAX_CALLS_TOTAL": "20",
        "MAX_CALLS_PER_TASK": "20",
    }
    for key, value in cfg.items():
        monkeypatch.setenv("FINRISK_ROLE_JEV_" + key, value)
    monkeypatch.setattr(providers, "_default_urlopen", refusal)


def _assert_region(out: dict, refusal: _Refusal) -> None:
    d = out["triage_diagnostic"]
    assert d["source"] == "provider", d
    assert d["http_status"] == 451, d
    assert d["reason_code"] == "upstream_region_unavailable", d
    assert "地域" in d["safe_message"] and "不重试" in d["safe_message"], d
    assert "与凭据、额度及本地网络无关" in d["safe_message"], d
    assert out["status"] in ("unknown", "needs_clarification"), out["status"]
    assert out["advisory"] is True
    # 451 是法律/地域封锁：一次调用后必须停，不重试碰运气。
    assert refusal.calls == 1, ("retry happened", refusal.calls)
    budget = out.get("budget") or {}
    if "total_calls" in budget:
        assert budget["total_calls"] == 1, budget


def test_451_region_reason_reaches_service_product_entry(ws, task, monkeypatch):
    """正例：actions.decide_intent 真实业务入口给出结构化地域原因码。"""
    refusal = _Refusal(451)
    _configure(monkeypatch, refusal)
    before = _business(ws)
    out = actions.decide_intent(ws, task_id=task.task_id, utterance="只看第一项")
    _assert_region(out, refusal)
    assert _business(ws) == before, "只读建议不得改动任何业务表"
    assert out["decision"]["unknown"] is True or out["status"] == "needs_clarification"


def test_451_region_reason_reaches_http_product_entry(ws, task, monkeypatch):
    """正例：真实本地 HTTP 服务 /api/intent/decide 给出同一份诊断。"""
    refusal = _Refusal(451)
    _configure(monkeypatch, refusal)
    app = Workbench(db=ws.db_path, port=0)
    server = make_server(app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = "http://127.0.0.1:" + str(app.port)
        body = json.dumps({"task_id": task.task_id, "utterance": "只看第一项"}).encode()
        req = urllib.request.Request(
            url + "/api/intent/decide", data=body,
            headers={"Content-Type": "application/json", "Origin": url,
                     "X-Finrisk-Token": app.token})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=15) as resp:
            assert resp.status == 200
            out = json.load(resp)
        _assert_region(out, refusal)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_other_provider_failures_do_not_get_region_reason(ws, task, monkeypatch):
    """反例：429 / 401 不得被套上地域封锁原因码（原因码必须是确定性的）。"""
    for code in (429, 401):
        refusal = _Refusal(code)
        _configure(monkeypatch, refusal)
        out = actions.decide_intent(
            ws, task_id=task.task_id, utterance="只看第一项")
        d = out["triage_diagnostic"]
        assert d["http_status"] == code, d
        assert "reason_code" not in d, d
        assert d["safe_message"] == triage.SAFE_MESSAGES["provider"], d
        assert "地域" not in d["safe_message"], d
        assert refusal.calls == 1


def test_region_reason_is_derived_from_status_not_prose(monkeypatch):
    """反例：只改中文 error 文案、不改真实 status，绝不产生地域原因码。"""
    from finrisk import triage
    from finrisk.modeladapter import ModelResult
    r = ModelResult(request_id="REQ-prose", status="upstream_error",
                    http_status=500, error="HTTP 451：上游地域不可用",
                    test_double=True)
    d = triage.from_result(r)
    assert "reason_code" not in d, d
    assert d["http_status"] == 500, d
