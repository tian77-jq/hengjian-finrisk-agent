import json
import threading
import urllib.request
import urllib.error

from finrisk.web.server import Workbench, make_server
from finrisk.service import Workspace
from test_research_workflow import request, import_body


def test_http_create_import_compare_review_preview_export(tmp_path):
    app = Workbench(db=tmp_path / "http.db", out_dir=tmp_path / "out", samples=(),
                    allow_files=(), requested_mode="drill", port=0)
    server = make_server(app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(path, body=None):
        req = urllib.request.Request(f"http://127.0.0.1:{app.port}" + path,
              data=None if body is None else json.dumps(body).encode(),
              headers={"X-Finrisk-Token": app.token, "Content-Type": "application/json",
                       "Origin": f"http://127.0.0.1:{app.port}"})
        with opener.open(req, timeout=30) as response:
            raw = response.read().decode()
            return json.loads(raw) if "json" in response.headers.get("Content-Type", "") else raw
    try:
        assert "投研资料工作台" in call("/research")
        tid = call('/api/research/create', request())["task_id"]
        for year in (2025, 2026):
            with app.workspace() as ws:
                body = import_body(ws, tid, year)
            view = call('/api/research/import', body)
        calculated = call('/api/research/calculate', {"task_id": tid, "expect_version": view["task_version"]})
        assert calculated["result"] == "8.0182"
        task_view = call('/api/task-view?task_id=' + tid)
        claim = task_view["claims"][0]
        preview = call('/api/export/preview?kind=formal&task_id=' + tid)
        assert not preview["included"]
        call('/api/claim/review', {"task_id": tid, "claim_id": claim["claim_id"],
             "decision": "accept", "expect_version": view["task_version"],
             "expect_basis": claim["basis"], "reviewer": "http-drill", "idem_key": "http-review"})
        preview = call('/api/export/preview?kind=formal&task_id=' + tid)
        assert len(preview["included"]) == 1
        exported = call('/api/export', {"task_id": tid, "kind": "formal",
                       "expect_digest": preview["digest"], "expect_version": preview["task_version"]})
        assert exported["qualification"] == "drill"
        with app.workspace() as ws:
            assert ws.store.table_count("review") == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
