"""N4 execution evidence from the actual CLI and loopback HTTP entries."""
import json
import os
import sqlite3
import subprocess
import sys
import threading
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from finrisk.api import ingest_report
from finrisk.extract import extract_report
from finrisk.web.server import Workbench, make_server


@pytest.fixture
def imported_facts(ws, task):
    pdf = (Path(__file__).resolve().parents[2] / "var/sources/files/44"
           / "442abf9f2b92f22a66b645ee40661b6f356dfe5ec82ff227f7f4177ae29c0d1f.pdf")
    report = extract_report(pdf.read_bytes(), file_name="601328_2026Q3.pdf",
                            start=task.period_start, end=task.period_end)
    ingest_report(ws, task, report)


def execution_rows(db):
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
        con.row_factory = sqlite3.Row
        return [dict(row) for row in con.execute(
            "SELECT e.*, r.task_id AS run_task, r.status AS run_status, "
            "r.ended_at AS run_end FROM tool_execution e JOIN run r USING(run_id) "
            "ORDER BY e.rowid")]


def test_cli_recalc_records_each_run_and_keeps_results(ws, task, imported_facts):
    db = ws.db_path
    assert execution_rows(db) == []
    results = []
    for _ in range(2):
        proc = subprocess.run([sys.executable, "-m", "finrisk.cli", "recalc", "--db",
                               str(db), "--task", task.task_id, "--json"],
                              env={**os.environ, "PYTHONUTF8": "1"},
                              encoding="utf-8", capture_output=True, timeout=25)
        assert proc.returncode == 0, proc.stderr
        results.append(json.loads(proc.stdout))
    assert results[0] == results[1]
    assert all(calc["status"] == "applied" for calc in results[0]["calculations"])
    rows = execution_rows(db)
    assert len(rows) == 2
    assert len({row["run_id"] for row in rows}) == len({row["exec_id"] for row in rows}) == 2
    for row in rows:
        assert row["task_id"] == row["run_task"] == task.task_id
        assert (row["node"], row["tool_id"], row["status"]) == ("N4", "T3", "applied")
        assert row["started_at"] <= row["ended_at"] == row["run_end"]
        assert row["run_status"] == "committed"
        assert json.loads(row["params_redacted"]) == {"operation": "recalc"}
        assert row["error_class"] is row["retry_of"] is row["result_ref"] is None


def test_http_recalc_distinguishes_rejection_block_and_execution_error(ws, task, monkeypatch):
    app = Workbench(db=ws.db_path, out_dir=ws.db_path.parent / "reports", port=0)
    with make_server(app) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{app.port}"

        def post(task_id):
            req = Request(base + "/api/recalc", json.dumps({"task_id": task_id}).encode(),
                          {"Content-Type": "application/json", "Origin": base,
                           "X-Finrisk-Token": app.token})
            try:
                with urlopen(req, timeout=10) as response:
                    return response.status, json.load(response)
            except HTTPError as response:
                return response.code, json.load(response)

        try:
            assert post("TSK-not-found")[0] == 400
            assert execution_rows(ws.db_path) == []
            status, blocked = post(task.task_id)
            assert status == 200
            assert all(calc["status"] == "blocked" for calc in blocked["calculations"])

            def fail_plan(*args):
                raise RuntimeError("fixture payload must stay out of execution records")

            monkeypatch.setattr("finrisk.extract.verify.run_plan", fail_plan)
            assert post(task.task_id)[0] == 500
        finally:
            server.shutdown()
            thread.join(timeout=5)

    blocked, errored = execution_rows(ws.db_path)
    assert (blocked["status"], blocked["error_class"], blocked["run_status"]) == (
        "blocked", None, "committed")
    assert (errored["status"], errored["error_class"], errored["run_status"]) == (
        "error", "RuntimeError", "failed")
    assert blocked["run_id"] != errored["run_id"]
    assert all(row["run_task"] == task.task_id and row["ended_at"] == row["run_end"]
               for row in (blocked, errored))
    assert "fixture payload" not in repr(errored)


def test_recalc_preserves_business_result_when_execution_record_cannot_be_written(
        ws, task, imported_facts, caplog):
    from finrisk.actions import recalc

    with ws.store.tx() as con:
        con.execute("CREATE TRIGGER fail_execution BEFORE INSERT ON tool_execution "
                    "BEGIN SELECT RAISE(ABORT, 'fixture'); END")
    result = recalc(ws, task_id=task.task_id)
    assert all(calc["status"] == "applied" for calc in result["calculations"])
    assert execution_rows(ws.db_path) == []
    rows = ws.store.conn.execute("SELECT status, ended_at FROM run").fetchall()
    assert [tuple(row) for row in rows] == [("running", None)]
    assert "N4 execution evidence could not be saved" in caplog.text
