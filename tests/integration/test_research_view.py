import json
import os
import sqlite3
import subprocess
import sys
import threading
import urllib.request
import urllib.error
from dataclasses import replace

import pytest
from finrisk import api
from finrisk.errors import InvalidInput
from finrisk.research import ResearchContext
from finrisk.service import Workspace
from finrisk.web.server import Workbench, make_server


def setup_research(path):
    with Workspace(path, requested_mode="drill") as ws:
        task = ws.new_task(task_type="invest_research")
        ctx = ResearchContext(task.task_id, 1, "Compare revenue", task.issuer_id,
                              (), ("revenue_ytd",), task.data_asof)
        ws.store.research.save_context(ctx)
        return task, ctx


def dump(path):
    with sqlite3.connect(path) as conn:
        return list(conn.iterdump())


def test_context_rejects_unsupported_scope_and_wrong_subject(tmp_path):
    path = tmp_path / "ws.db"
    task, ctx = setup_research(path)
    with Workspace(path) as ws:
        with pytest.raises(InvalidInput):
            ws.store.research.save_context(replace(ctx, version=2, selected_metric_codes=("total_assets",)))
        with pytest.raises(InvalidInput):
            ws.store.research.save_context(replace(ctx, version=2, issuer_id="wrong"))
        assert ws.store.research.latest_context(task.task_id) == ctx


def test_cli_view_is_same_readonly_service(tmp_path):
    path = tmp_path / "ws.db"
    task, _ = setup_research(path)
    with Workspace(path) as ws:
        expected = api.research_view(ws, task)
    before = dump(path)
    result = subprocess.run([sys.executable, "-m", "finrisk.cli", "research-view",
                             "--db", str(path), "--task", task.task_id, "--json"],
                            capture_output=True, text=True, encoding="utf-8",
                            env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == expected
    assert dump(path) == before


def test_http_view_requires_token_and_is_readonly(tmp_path):
    path = tmp_path / "ws.db"
    task, _ = setup_research(path)
    app = Workbench(db=path, out_dir=tmp_path / "reports", samples=(),
                    allow_files=(), requested_mode="drill", port=0)
    server = make_server(app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    before = dump(path)
    url = f"http://127.0.0.1:{app.port}/api/research/view?task_id={task.task_id}"
    local_open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
    try:
        with pytest.raises(urllib.error.HTTPError) as err:
            local_open(url, timeout=10)
        assert err.value.code == 403
        request = urllib.request.Request(url, headers={"X-Finrisk-Token": app.token})
        with local_open(request, timeout=10) as response:
            got = json.load(response)
        assert got["task_id"] == task.task_id
        assert got["comparisons"][0]["comparability"] == "incomparable"
        assert dump(path) == before
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
