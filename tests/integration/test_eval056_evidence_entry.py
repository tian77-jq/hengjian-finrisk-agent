"""EVAL-056 真实入口：`finrisk evidence` 与 `/evidence` 页面、`/api/evidence` 接口。

全部走真子进程与真 HTTP。**外网通道在测试里一律不勾**——用例不该替人花钱，
真实外发另有一次带回执的实测记录（见 EVAL-056 报告）。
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
DEV_INDEX = ROOT / "var" / "kb-dev-index" / "chunks.json"


def _run_cli(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("FINRISK_ROLE_JEV_PROXY", None)
    return subprocess.run([sys.executable, "-m", "finrisk", *args],
                          cwd=str(ROOT), env=env, capture_output=True, text=True,
                          encoding="utf-8", timeout=180)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def test_cli_evidence_hits_local_index():
    if not DEV_INDEX.is_file():
        pytest.skip("开发索引不存在")
    proc = _run_cli("evidence", "--query", "营业收入", "--k", "2", "--json")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    payload = json.loads(proc.stdout[proc.stdout.index("{"):])
    assert payload["status"] == "ok"
    assert [s["name"] for s in payload["sources"]] == ["local"]
    local = payload["sources"][0]
    assert local["status"] == "ok"
    assert local["count"] >= 1
    assert local["hits"][0]["evidence_status"] == "candidate"
    assert local["detail"]["elapsed_ms"] >= 0


def test_cli_evidence_missing_index_reports_unavailable(tmp_path):
    proc = _run_cli("evidence", "--query", "营业收入",
                    "--index", str(tmp_path / "nope.json"),
                    "--script", str(tmp_path / "nope.py"))
    # 通道不可用是领域失败，不是"查无结果"
    assert proc.returncode == 3, proc.stdout + proc.stderr
    assert "unavailable" in proc.stdout
    assert "不可用" in proc.stdout or "不存在" in proc.stdout


def test_cli_evidence_rejects_blank_query():
    proc = _run_cli("evidence", "--query", "   ")
    assert proc.returncode == 2                     # EXIT_USAGE
    assert "检索词不能为空" in proc.stderr


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
@pytest.fixture()
def server(tmp_path):
    from finrisk.web.server import Workbench, make_server, reset_evidence_registry

    app = Workbench(db=tmp_path / "ui.db", out_dir=tmp_path / "out",
                    port=0, token="eval056-token")
    httpd = make_server(app)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    reset_evidence_registry()
    try:
        yield app
    finally:
        httpd.shutdown()
        httpd.server_close()
        reset_evidence_registry()


def _call(app, path: str, body: dict | None = None, *, token: str | None = "eval056-token") -> dict:
    url = f"http://127.0.0.1:{app.port}{path}"
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="POST" if body else "GET")
    if token:
        request.add_header("X-Finrisk-Token", token)
    if body is not None:
        request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.loads(response.read().decode("utf-8"))


def _raw(app, path: str) -> str:
    request = urllib.request.Request(f"http://127.0.0.1:{app.port}{path}")
    request.add_header("X-Finrisk-Token", "eval056-token")
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read().decode("utf-8")


def test_evidence_page_served_with_two_channel_copy(server):
    html = _raw(server, "/evidence")
    assert 'id="e-query"' in html
    assert 'id="e-web"' in html
    # 出网必须默认不勾：这是"要不要花钱"的意思表示，不能替用户勾上
    assert 'id="e-web" checked' not in html
    assert "候选" in html
    assert "__FINRISK_TOKEN__" not in html


def test_evidence_config_reports_channels_without_dispatch(server):
    payload = _call(server, "/api/evidence/config")
    assert payload["local"]["available"] is True
    assert payload["local"]["chunk_count"] and payload["local"]["index_sha256"]
    assert payload["web_enabled_by_default"] is False
    assert "credential_available_any" in payload["web"]


def test_api_evidence_local_only(server):
    payload = _call(server, "/api/evidence", {"query": "营业收入", "limit": 2})
    assert payload["status"] == "ok"
    assert [s["name"] for s in payload["sources"]] == ["local"]
    assert payload["candidate_count"] >= 1
    assert payload["evidence_status"] == "candidate"
    assert payload["semantic_support"] == "unreviewed"


def test_api_evidence_rejects_bad_limit(server):
    with pytest.raises(urllib.error.HTTPError) as exc:
        _call(server, "/api/evidence", {"query": "x", "limit": 99})
    assert exc.value.code == 400
    body = json.loads(exc.value.read().decode("utf-8"))
    assert "1–20" in body["message"]


def test_api_evidence_requires_token(server):
    with pytest.raises(urllib.error.HTTPError) as exc:
        _call(server, "/api/evidence", {"query": "x"}, token=None)
    assert exc.value.code == 403
