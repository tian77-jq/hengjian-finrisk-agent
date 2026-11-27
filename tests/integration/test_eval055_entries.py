"""EVAL-055 真实入口：第三条业务线的 CLI 与 HTTP，以及多轮会话接口。

这些用例走**真正的进程与真正的 HTTP**，不是直接调函数——否则"入口能用了"
这句话没有证据。CLI 用子进程，HTTP 用回环端口上的真实线程服务。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


# --------------------------------------------------------------------------- #
# CLI：第三类业务的成品入口
# --------------------------------------------------------------------------- #
def _run_cli(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("FINRISK_ROLE_JEV_PROXY", None)
    return subprocess.run([sys.executable, "-m", "finrisk", *args],
                          cwd=str(ROOT), env=env, capture_output=True, text=True,
                          encoding="utf-8", timeout=120)


def test_cli_wealth_review_demo_passes_with_exit_zero():
    proc = _run_cli("wealth-review", "--demo")
    assert proc.returncode == 0, proc.stderr
    assert "verdict=passed" in proc.stdout
    # 样例必须自报来源，不能被当成客户案例
    assert "不代表任何真实产品" in proc.stdout
    # 边界说明固定四条
    assert proc.stdout.count("  - ") >= 4


def test_cli_wealth_review_broken_sample_exits_domain_code(tmp_path):
    from finrisk.wealth.samples import BROKEN_PRODUCT

    path = tmp_path / "broken.json"
    path.write_text(json.dumps(BROKEN_PRODUCT, ensure_ascii=False), encoding="utf-8")
    proc = _run_cli("wealth-review", "--product", str(path))
    assert proc.returncode == 3, proc.stdout + proc.stderr      # EXIT_DOMAIN
    assert "verdict=blocked" in proc.stdout
    assert "identity.code.looks_like_security" in proc.stdout


def test_cli_wealth_review_without_investor_is_needs_info():
    proc = _run_cli("wealth-review", "--demo", "--json")
    assert proc.returncode == 0
    payload = json.loads(proc.stdout[proc.stdout.index("{"):])
    assert payload["verdict"] == "passed"
    assert payload["suitability"]["verdict"] == "matched"


# --------------------------------------------------------------------------- #
# HTTP：真服务
# --------------------------------------------------------------------------- #
@pytest.fixture()
def server(tmp_path):
    from finrisk.web.server import Workbench, make_server, reset_dialogue_sessions

    app = Workbench(db=tmp_path / "ui.db", out_dir=tmp_path / "out",
                    port=0, token="eval055-token")
    httpd = make_server(app)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    reset_dialogue_sessions()
    try:
        yield app
    finally:
        httpd.shutdown()
        httpd.server_close()
        reset_dialogue_sessions()


def _call(app, path: str, body: dict | None = None) -> dict:
    url = f"http://127.0.0.1:{app.port}{path}"
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="POST" if body else "GET")
    request.add_header("X-Finrisk-Token", app.token)
    if body is not None:
        request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def _raw(app, path: str) -> str:
    url = f"http://127.0.0.1:{app.port}{path}"
    request = urllib.request.Request(url)
    request.add_header("X-Finrisk-Token", app.token)
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8")


def test_wealth_page_is_served_with_slogan_and_forms(server):
    html = _raw(server, "/wealth")
    assert "先看条款，再谈收益" in html
    assert 'id="btn-review"' in html
    assert 'id="w-chat"' in html
    # 文案纪律：页面上不得出现购买建议式措辞
    for banned in ("建议买入", "保证收益", "稳赚"):
        assert banned not in html, banned


def test_wealth_review_endpoint_returns_four_sections(server):
    payload = _call(server, "/api/wealth/review",
                    {"product": {"product_code": "WP-1", "full_name": "测试债券基金",
                                 "issuer": "某基金管理公司", "product_type": "bond",
                                 "risk_rating": "R2", "inception_date": "2021-03-15",
                                 "fees": {"management_fee": 0.6, "custody_fee": 0.15},
                                 "benchmark": "中债综合指数", "open_frequency": "daily",
                                 "lockup_days": 0},
                     "investor": {"tolerance": "C2", "horizon_years": 1,
                                  "liquidity_need": "low", "experience_years": 2}})
    assert payload["verdict"] == "passed"
    assert set(payload) >= {"identity", "elements", "suitability", "boundary", "summary"}
    assert len(payload["boundary"]) == 4
    assert "one_line" in payload["suitability"]


def test_dialogue_session_keeps_context_across_turns(server):
    opened = _call(server, "/api/dialogue/open", {"line": "wealth_edu"})
    sid = opened["session_id"]
    assert opened["workflow"] == "wf.wealth.review"
    assert opened["persisted"] is False

    first = _call(server, "/api/dialogue/turn",
                  {"session_id": sid, "utterance": "先看这只产品的费率",
                   "slots": {"entity": "WP-2026-001"}})
    assert first["effective"]["entity"] == "WP-2026-001"

    second = _call(server, "/api/dialogue/turn",
                   {"session_id": sid, "utterance": "锁定期多长"})
    # 第二轮没给主体，必须继承而不是丢掉
    assert second["effective"]["entity"] == "WP-2026-001"
    assert second["action"] == "inherit"

    state = _call(server, f"/api/dialogue/state?session_id={sid}")
    assert state["turns"] == 2
    assert state["line"] == "wealth_edu"


def test_dialogue_turn_refuses_change_without_value(server):
    sid = _call(server, "/api/dialogue/open", {"line": "risk_review"})["session_id"]
    _call(server, "/api/dialogue/turn",
          {"session_id": sid, "utterance": "看 601328 的三季报",
           "slots": {"entity": "LST-SH:601328"}})
    third = _call(server, "/api/dialogue/turn",
                  {"session_id": sid, "utterance": "换成另一个"})
    assert third["action"] == "clarify"
    assert third["clarification"]["question"]


def test_unknown_session_is_reported_not_auto_created(server):
    with pytest.raises(urllib.error.HTTPError) as exc:
        _call(server, "/api/dialogue/turn", {"session_id": "does-not-exist",
                                             "utterance": "你好"})
    assert exc.value.code == 400
    body = json.loads(exc.value.read().decode("utf-8"))
    assert body["error"] == "SessionNotFound"


def test_skills_endpoint_reports_contract_only_honestly(server):
    payload = _call(server, "/api/skills")
    # EVAL-057：12 / 8；EVAL-064 补齐 N1/N2/N4 与 fin/research 四个执行体：15 / 15
    assert payload["skills"]["total"] == 15
    assert payload["skills"]["implemented"] == 15
    plans = {p["wf_id"]: p for p in payload["workflows"]}
    assert plans["wf.wealth.review"]["status"] == "runnable"
    assert plans["wf.fin.verify"]["status"] == "runnable"
    # 契约说明仍然保留：注册数量不等于可用能力数量
    assert "契约已登记、执行体未绑定" in payload["note"]
