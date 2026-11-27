"""Offline wire fixtures through service, HTTP and in-process CLI entry.

The CLI here is explicitly NOT a child-process model test. Provider responses
are permanent test doubles; this covers routing/identity/audit, not live Jev quality.
"""
import contextlib
import importlib.util
import io
import json
import sqlite3
import threading
import urllib.request
from pathlib import Path

import pytest

from finrisk import actions, assistance, cli, providers
from finrisk.web.server import Workbench, make_server

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "phase4j_offline_wire", ROOT / "tests/integration/test_task_assignment.py")
fixtures = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixtures)


@pytest.mark.parametrize("entry", ["service", "http", "cli_inprocess"])
@pytest.mark.parametrize("choice", ["scoped_only", "unknown"])
def test_scoped_read_and_unknown_are_distinct_in_every_entry(
        ws, task, sample, monkeypatch, entry, choice):
    fixtures.configure(monkeypatch)
    monkeypatch.setenv("FINRISK_ROLE_DEEPSEEK_MODE", "off")
    monkeypatch.setenv("FINRISK_ROLE_HY4_MODE", "off")
    monkeypatch.setattr(providers.JevStateProvider, "is_test_double", True)
    wire = fixtures.Wire(intent=choice, target_scope="refs", target_picks=(2,))
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    before = fixtures.business(ws)
    expected = actions.referable_registry(ws, task.task_id)[1].ref_id
    body = dict(task_id=task.task_id, mode="auto", utterance="只看第二项")
    if entry == "service":
        out = assistance.run(ws, **body)
    elif entry == "cli_inprocess":
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = cli.main(["assistant-run", "--db", str(ws.db_path),
                             "--task", task.task_id, "--mode", "auto",
                             "--utterance", body["utterance"], "--json"])
        assert code == 0
        out = json.loads(stdout.getvalue())
    else:
        app = Workbench(db=ws.db_path, port=0)
        server = make_server(app)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{app.port}"
            req = urllib.request.Request(
                base + "/api/assistant/run", data=json.dumps(body).encode(),
                headers={"Content-Type": "application/json", "Origin": base,
                         "X-Finrisk-Token": app.token})
            with urllib.request.urlopen(req, timeout=15) as response:
                out = json.load(response)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(5)
    if choice == "scoped_only":
        assert out["status"] == "read", out
        assert [f["fact_id"] for f in out["data"]["facts"]] == [expected]
    else:
        assert out["status"] == "needs_clarification", out
        assert out.get("data") is None
    assert out["draft"] is None
    assert out["business_actions_executed"] is False
    assert out["triage_diagnostic"]["test_double"] is True
    assert fixtures.business(ws) == before
    assert wire.models == ["jev-1.14.0"]
    assert "scoped_only" in wire.bodies[0]["questions"]["q_intent"]["criteria"]
    # Independent connection, not the returned view: the raw choice must survive.
    with sqlite3.connect(ws.db_path.as_uri() + "?mode=ro", uri=True) as conn:
        rows = conn.execute(
            "SELECT payload FROM audit WHERE kind='intent_decision_recorded'").fetchall()
    assert len(rows) == 1
    payload = json.loads(rows[0][0])
    decision = payload["decision"]
    assert decision["answer_view"]["q_intent"]["choice"] == choice
    assert decision["answer_view"]["q_intent"]["selected_probability"] == .98
    assert decision["target_scope"]["picks"][0]["ref_id"] == expected
    assert payload["model"]["config_version"] == "intent-cfg-3"
    if choice == "scoped_only":
        assert decision["candidates"][0]["kind"] == "read"
    else:
        assert decision["candidates"] == []
