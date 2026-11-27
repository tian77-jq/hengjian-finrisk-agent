"""Local workbench request recovery across process exit. Providers are test doubles."""
import base64
from contextlib import closing
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

import pytest

from finrisk.errors import InvalidInput
from finrisk.web.chat_service import ChatService
from finrisk.web.server import Workbench, make_server


def _answer(*_):
    return {"reply": "本轮只作解释。", "title": "解释", "skill": "none", "make_document": False,
            "requested_fact_ids": [], "product_json": "{}", "investor_json": "{}"}, {}


def _http(app, path, body=None):
    request = Request(f"http://127.0.0.1:{app.port}{path}",
                      None if body is None else json.dumps(body).encode("utf-8"),
                      headers={"X-Finrisk-Token": app.token, "Content-Type": "application/json"})
    with build_opener(ProxyHandler({})).open(request, timeout=8) as response:
        return json.load(response)


def test_busy_worker_then_process_loss_recovers_through_http_without_replay(tmp_path):
    app = Workbench(db=tmp_path / "product.db", port=0, token="offline-recovery-test")
    model_calls = []

    def invoke(*args):
        model_calls.append(args[0])
        return _answer()

    service = ChatService(app, invoke)
    app._chat_service = service
    cid = service.new()["conversation"]["id"]
    other = service.new()["conversation"]["id"]
    rid = str(uuid4())
    payload = {"conversation_id": cid, "text": "请联网搜索北辰银行 2027 年年报。", "request_id": rid}
    code = """
import os, sys, time
from pathlib import Path
from finrisk.websearch import WebSearchService
from finrisk.web.chat_service import ChatService
from finrisk.web.server import Workbench

def search(self, operation, payload):
    with Path(sys.argv[7]).open('a', encoding='utf-8') as log:
        log.write(operation + '\\n')
    return {'status': 'ok', 'request_id': payload['request_id'], 'dispatched': True,
            'data': [{'candidate_id': 'fixture', 'title': '年报候选', 'url': 'https://example.com/filing'}]}

WebSearchService.execute = search
os.environ['FINRISK_CHAT_TOOL_CALLS'] = '1'
calls = 0
def interrupt(*args):
    global calls
    calls += 1
    if calls == 1:
        return {'reply': '准备搜索', 'title': '查询', 'skill': 'search_public_sources',
                'make_document': True, 'requested_fact_ids': [], 'product_json': '{}', 'investor_json': '{}',
                'web_intent': 'required', 'web_authorization_quote': '请联网搜索',
                'web_query_quotes': ['北辰银行 2027 年年报']}, {}
    Path(sys.argv[5]).touch()
    for _ in range(200):
        if Path(sys.argv[6]).exists():
            os._exit(25)
        time.sleep(0.05)
    os._exit(26)

ChatService(Workbench(db=Path(sys.argv[1])), interrupt).send(sys.argv[2], sys.argv[3], sys.argv[4])
"""
    ready, stop, dispatch_log = (tmp_path / name for name in ("worker-entered", "worker-stop", "ops.log"))
    worker = subprocess.Popen([sys.executable, "-c", code, str(app.db), cid, payload["text"], rid,
                               str(ready), str(stop), str(dispatch_log)], cwd=Path(__file__).resolve().parents[2])
    httpd = make_server(app)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 8
        while not ready.exists() and worker.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        assert ready.exists() and worker.poll() is None
        new_request = {**payload, "text": "继续核对单季与累计。", "request_id": str(uuid4())}
        with pytest.raises(HTTPError) as busy:
            _http(app, "/api/chat/send", new_request)
        assert busy.value.code == 400 and "正在处理" in json.load(busy.value)["message"]
        with pytest.raises(HTTPError) as deletion:
            _http(app, "/api/chat/conversation/delete", {"conversation_id": cid})
        assert deletion.value.code == 400
        _http(app, "/api/chat/send", {**new_request, "conversation_id": other, "request_id": str(uuid4())})
        assert model_calls == [other]
        stop.touch()
        assert worker.wait(timeout=5) == 25

        restored = _http(app, "/api/chat/send", payload)
        assert [(m["role"], m["status"]) for m in restored["messages"]] == [("user", "ok"), ("assistant", "failed")]
        assert "中断" in restored["messages"][-1]["text"] and not restored["artifacts"]
        steps = restored["messages"][-1]["presentation"]["activity"]
        assert len(steps) == 1 and steps[0]["operation"] == "search_public_sources"
        assert model_calls == [other]
        result = _http(app, "/api/chat/send", new_request)
        assert model_calls == [other, cid]
        assert [m["status"] for m in result["messages"]] == ["ok", "failed", "ok", "ok"]
        _http(app, "/api/chat/send", payload)
        assert model_calls == [other, cid]
        assert dispatch_log.read_text(encoding="utf-8").splitlines() == ["search"]

        with closing(service.connect()) as db:
            records = dict(db.execute("SELECT id,status FROM request WHERE conversation_id=?", (cid,)))
        assert records == {rid: "interrupted", new_request["request_id"]: "done"}
        saved = service.state(cid)["messages"]
        interrupted, current = json.loads(saved[1]["receipt"]), json.loads(saved[3]["receipt"])
        assert interrupted["request_id"] == rid and interrupted["request_recovery"] == {
            "status": "interrupted", "execution_outcome": "unknown", "recorded_tool_steps": 1}
        assert interrupted["request_replays"] == 2
        assert current["request_id"] == new_request["request_id"] and "request_replays" not in current
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait(timeout=5)
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_upload_recovers_the_running_record_from_a_legacy_database(tmp_path):
    app = Workbench(db=tmp_path / "product.db", port=0)
    service = ChatService(app, _answer)
    cid = service.new()["conversation"]["id"]
    rid = str(uuid4())
    with closing(service.connect()) as db, db:
        db.execute("INSERT INTO request(id,conversation_id,payload_hash,status) VALUES(?,?,?,'running')",
                   (rid, cid, "legacy"))
        db.execute("INSERT INTO message(conversation_id,role,text,status) VALUES(?,'user','原来问题','ok')", (cid,))
    text = base64.b64encode("待核对的资料".encode()).decode()
    view = service.attach(cid, "资料.txt", text)
    assert view["attachments"][0]["name"] == "资料.txt"
    assert "中断" in view["messages"][-1]["text"]
    with closing(service.connect()) as db:
        assert db.execute("SELECT status FROM request WHERE id=?", (rid,)).fetchone()[0] == "interrupted"
    with pytest.raises(InvalidInput, match="不同内容"):
        service.send(cid, "换一条问题", rid)


def test_replay_increments_its_own_receipt_even_after_a_new_turn(tmp_path):
    app = Workbench(db=tmp_path / "product.db", port=0)
    service = ChatService(app, _answer)
    cid = service.new()["conversation"]["id"]
    first, second = str(uuid4()), str(uuid4())
    service.send(cid, "解释第一个概念。", first)
    service.send(cid, "解释第二个概念。", second)
    view = service.state(cid)
    assert service.send(cid, "解释第一个概念。", first) == view
    messages = service.state(cid)["messages"]
    assert len(messages) == 4
    assert json.loads(messages[1]["receipt"])["request_replays"] == 1
    assert "request_replays" not in json.loads(messages[3]["receipt"])
