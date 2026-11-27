"""EVAL-057 真实入口：`finrisk answer / deliver / dialogue-quality` 与三个 HTTP 接口。

全部走真子进程与真 HTTP，检索只查本地索引（**不替人出网花钱**）。
真外网那一次单独留在报告里，有用量与回执，不在用例里重复。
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
TOKEN = "eval057-token"

REVIEW = {
    "verdict": "passed", "headline": "要素自洽", "human_reviewed": False,
    "findings": [], "elements": {"checked": ["fees"]},
    "suitability": {"verdict": "matched", "reasons": [], "gaps": []},
    "boundary": ["只判断要素是否自洽；不是合规审查"],
}
SIGN = {"reviewer": "王审核", "decision": "approve", "signed_at": "2026-11-16T20:00:00"}


def _run_cli(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("FINRISK_ROLE_JEV_PROXY", None)
    return subprocess.run([sys.executable, "-m", "finrisk", *args],
                          cwd=str(ROOT), env=env, capture_output=True, text=True,
                          encoding="utf-8", timeout=240)


@pytest.fixture()
def server(tmp_path):
    from finrisk.web.server import (Workbench, make_server, reset_dialogue_sessions,
                                    reset_evidence_registry)

    reset_evidence_registry()
    reset_dialogue_sessions()
    app = Workbench(db=tmp_path / "ui.db", out_dir=tmp_path / "out", port=0, token=TOKEN)
    httpd = make_server(app)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield app
    finally:
        httpd.shutdown()
        httpd.server_close()
        reset_evidence_registry()
        reset_dialogue_sessions()


def _call(app, path: str, body: dict | None = None, *, token: str | None = TOKEN):
    request = urllib.request.Request(
        f"http://127.0.0.1:{app.port}{path}",
        data=None if body is None else json.dumps(body).encode("utf-8"),
        method="POST" if body else "GET")
    if token:
        request.add_header("X-Finrisk-Token", token)
    if body is not None:
        request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=180) as response:
        return json.loads(response.read().decode("utf-8"))


def _raw(app, path: str) -> str:
    request = urllib.request.Request(f"http://127.0.0.1:{app.port}{path}")
    request.add_header("X-Finrisk-Token", TOKEN)
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read().decode("utf-8")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def test_cli_answer_reports_status_and_audit():
    if not DEV_INDEX.is_file():
        pytest.skip("开发索引不存在")
    proc = _run_cli("answer", "--question", "交通银行 2026 年半年度营业收入",
                    "--entity", "交通银行", "--k", "2", "--json")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    payload = json.loads(proc.stdout[proc.stdout.index("{"):])
    assert payload["status"] in ("answered", "partial")
    assert payload["audit"]["ok"] is True
    assert payload["citations"] and payload["semantic_support"] == "unreviewed"
    assert payload["human_reviewed"] is False and payload["publish_eligible"] is False
    assert payload["boundary"]


def test_cli_answer_refuses_wrong_entity():
    if not DEV_INDEX.is_file():
        pytest.skip("开发索引不存在")
    proc = _run_cli("answer", "--question", "工商银行营业收入", "--entity", "工商银行",
                    "--json")
    assert proc.returncode == 3, proc.stdout + proc.stderr   # 领域失败，不是"查无结果"
    payload = json.loads(proc.stdout[proc.stdout.index("{"):])
    assert payload["status"] == "refused"
    assert any("工商银行" in gap for gap in payload["gaps"])


def test_cli_answer_rejects_blank_question():
    proc = _run_cli("answer", "--question", "  ")
    assert proc.returncode == 2
    assert "问题不能为空" in proc.stderr


def test_cli_deliver_preview_then_write(tmp_path):
    review = tmp_path / "review.json"
    review.write_text(json.dumps(REVIEW, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "out"
    preview = _run_cli("deliver", "--review", str(review), "--out", str(out),
                       "--reviewer", "王审核", "--signed-at", "2026-11-16T20:00:00")
    assert preview.returncode == 0, preview.stdout + preview.stderr
    assert "预览（未落盘）" in preview.stdout
    assert not out.exists() or not list(out.glob("*.md"))

    written = _run_cli("deliver", "--review", str(review), "--out", str(out),
                       "--reviewer", "王审核", "--signed-at", "2026-11-16T20:00:00",
                       "--confirm", "--json")
    assert written.returncode == 0, written.stdout + written.stderr
    payload = json.loads(written.stdout[written.stdout.index("{"):])
    assert payload["written"] is True
    files = list(out.glob("*.md"))
    assert files and "未经人工逐条复核" in files[0].read_text(encoding="utf-8")


def test_cli_deliver_formal_is_refused_without_human_review(tmp_path):
    review = tmp_path / "review.json"
    review.write_text(json.dumps(REVIEW, ensure_ascii=False), encoding="utf-8")
    proc = _run_cli("deliver", "--review", str(review), "--out", str(tmp_path / "o"),
                    "--reviewer", "王审核", "--signed-at", "2026-11-16T20:00:00",
                    "--kind", "formal", "--confirm")
    assert proc.returncode == 3
    assert "human_reviewed" in proc.stderr
    assert not (tmp_path / "o").exists()


def test_cli_deliver_refuses_placeholder_signer(tmp_path):
    review = tmp_path / "review.json"
    review.write_text(json.dumps(REVIEW, ensure_ascii=False), encoding="utf-8")
    proc = _run_cli("deliver", "--review", str(review), "--out", str(tmp_path / "o"),
                    "--reviewer", "TODO", "--signed-at", "2026-11-16T20:00:00", "--confirm")
    assert proc.returncode == 3
    assert "占位词" in proc.stderr


def test_cli_dialogue_quality_runs_all_scenarios():
    if not DEV_INDEX.is_file():
        pytest.skip("开发索引不存在")
    proc = _run_cli("dialogue-quality", "--scenario", "all", "--json")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    payload = json.loads(proc.stdout[proc.stdout.index("{"):])
    assert payload["summary"]["scenarios"] == 6
    assert payload["summary"]["turns"] >= 10
    assert payload["summary"]["verdicts"]["bad"] == 0


def test_cli_dialogue_quality_rejects_unknown_scenario():
    proc = _run_cli("dialogue-quality", "--scenario", "D9-不存在")
    assert proc.returncode == 2
    assert "未登记的场景" in proc.stderr


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
def test_answer_endpoint_returns_claims_with_citations(server):
    payload = _call(server, "/api/answer", {"question": "交通银行 2026 年半年度营业收入",
                                            "entity": "交通银行", "limit": 2})
    assert payload["status"] in ("answered", "partial")
    assert payload["claims"] and payload["citations"]
    assert payload["audit"]["ok"] is True
    assert payload["text"].endswith(payload["boundary"])
    assert "不构成结论" in payload["boundary"]


def test_answer_endpoint_refuses_entity_mismatch(server):
    payload = _call(server, "/api/answer", {"question": "工商银行营业收入",
                                            "entity": "工商银行"})
    assert payload["status"] == "refused"
    assert payload["claims"] == []
    assert any("工商银行" in gap for gap in payload["gaps"])


def test_answer_endpoint_rejects_bad_limit(server):
    with pytest.raises(urllib.error.HTTPError) as exc:
        _call(server, "/api/answer", {"question": "x", "limit": 99})
    assert exc.value.code == 400


def test_evidence_page_has_ask_and_quality_sections(server):
    html = _raw(server, "/evidence")
    assert 'id="e-question"' in html and 'id="e-ask"' in html
    assert 'id="e-quality"' in html
    assert "原文照录" in html or "未拆" in html
    assert "__FINRISK_TOKEN__" not in html


def test_deliver_endpoint_preview_writes_nothing_then_confirm_writes(server):
    preview = _call(server, "/api/deliver", {"review": REVIEW, "signoff": SIGN,
                                             "kind": "draft", "confirm": False})
    assert preview["written"] is False and preview["status"] == "ready"
    assert "未经人工逐条复核" in preview["preview"]
    assert not (server.out_dir / "deliverables").exists()

    written = _call(server, "/api/deliver", {"review": REVIEW, "signoff": SIGN,
                                             "kind": "draft", "confirm": True})
    assert written["written"] is True and written["names"]
    assert all((server.out_dir / "deliverables" / name).is_file()
               for name in written["names"])


def test_deliver_endpoint_formal_refused(server):
    with pytest.raises(urllib.error.HTTPError) as exc:
        _call(server, "/api/deliver", {"review": REVIEW, "signoff": SIGN,
                                       "kind": "formal", "confirm": True})
    assert exc.value.code == 400
    body = exc.value.read().decode("utf-8")
    assert "human_reviewed" in body


def test_deliver_endpoint_rejects_blocked_review(server):
    with pytest.raises(urllib.error.HTTPError) as exc:
        _call(server, "/api/deliver", {"review": {**REVIEW, "verdict": "blocked"},
                                       "signoff": SIGN, "confirm": False})
    assert exc.value.code == 400
    assert "被拦下" in exc.value.read().decode("utf-8")


def test_quality_endpoint_runs_one_scenario(server):
    payload = _call(server, "/api/dialogue/quality", {"scenario": "D3-该澄清不该猜"})
    assert payload["turns"] == 2
    assert payload["verdicts"]["bad"] == 0
    assert payload["transcript"][1]["action"] == "clarify"


def test_skills_endpoint_lists_new_workflow_and_implemented_delivery(server):
    payload = _call(server, "/api/skills")
    ids = [wf["wf_id"] for wf in payload["workflows"]]
    assert "wf.answer.grounded" in ids
    deliver = [s for s in payload["catalog"] if s["skill_id"] == "deliver.report"][0]
    assert deliver["implemented"] is True
    assert deliver["requires_confirmation"] is True
    assert payload["skills"]["implemented"] >= 8
