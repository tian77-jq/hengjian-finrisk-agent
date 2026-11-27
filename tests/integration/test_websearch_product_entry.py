"""产品正式入口回归：首建库修复必须在 /api/websearch/* 生效。

依据《Agent开发经》项目过失「候选修复未在真实入口生效、曾经成功冒充当前健康」
与 DEVELOPMENT_ACCEPTANCE_RULES.md 的 R15（源码修复 / 候选验证 / 正式入口生效
是三个结论）、R17（正例、反例、组合）、R24（锁定回归）：服务层单测通过不等于
正式入口生效。本用例**不预先构造 WebSearchService**，让 HTTP 路由在全新工作区
上自行首次建库，并用同一 request_id 并发首请 + 独立 SQLite 回读 + 回放 +
无 token 反例，把修复钉在真实入口上。

全程显式 transport double（opener + key_loader），零真实 provider 外发。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import sqlite3
import threading
import urllib.error
import urllib.request
import uuid

import pytest

import finrisk.web.websearch_routes as routes
from finrisk.web.server import Workbench, make_server
from finrisk.websearch import DeepSeekSearchClient, SearchConfig, WebSearchService

KEY = 'synthetic-product-entry-credential-not-real'


class _Response(io.BytesIO):
    status = 200


class _Wire:
    """显式 transport double；只记录派发次数，不接触任何真实网络。"""

    def __init__(self):
        self.requests: list = []
        self._lock = threading.Lock()

    def __call__(self, request, timeout=None):
        with self._lock:
            self.requests.append(request)
        payload = {"results": [{
            "title": "公告候选", "url": "https://www.bankcomm.com/report.pdf",
            "snippet": "待核对摘要", "summary": "尚未证明财务断言", "content": "",
            "date": None, "site_name": "公司披露网站", "site_icon": None,
            "authority": 3, "rerank_score": 2.2}]}
        return _Response(json.dumps(payload).encode("utf-8"))


def _client(wire: _Wire) -> DeepSeekSearchClient:
    return DeepSeekSearchClient(SearchConfig(enabled=True), opener=wire,
                                key_loader=lambda config: KEY)


def test_product_http_entry_first_create_dispatches_once(tmp_path: Path, monkeypatch):
    wire = _Wire()
    db = tmp_path / "workspace.db"
    # 关键：路由每次请求自行构造服务；测试侧不预先建库、不预先建服务实例。
    monkeypatch.setattr(
        routes, "WebSearchService",
        lambda workspace_db: WebSearchService(workspace_db, client=_client(wire)))
    app = Workbench(db=db, requested_mode="drill", port=0)
    server = make_server(app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    base = f"http://127.0.0.1:{app.port}"
    headers = {"X-Finrisk-Token": app.token, "Content-Type": "application/json",
               "Origin": base}
    request_id = str(uuid.uuid4())
    payload = {"request_id": request_id, "query": "交通银行 第三季度报告", "count": 3}
    workers = 4
    barrier = threading.Barrier(workers)

    def post():
        req = urllib.request.Request(base + "/api/websearch/search",
                                     data=json.dumps(payload).encode("utf-8"),
                                     headers=headers, method="POST")
        barrier.wait(timeout=15)
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.load(r)

    def get(path, token=True):
        hdr = {"X-Finrisk-Token": app.token} if token else {}
        return urllib.request.urlopen(
            urllib.request.Request(base + path, headers=hdr), timeout=15)

    try:
        # 正例 + 组合：同一 request_id 在全新库上并发首请，不得出现只读/锁错误。
        with ThreadPoolExecutor(workers) as pool:
            results = list(pool.map(lambda _: post(), range(workers)))
        assert [code for code, _ in results] == [200] * workers
        views = [body for _, body in results]
        assert all(v.get("replayed") in (True, False) for v in views)
        winners = [v for v in views if v.get("replayed") is False]
        assert len(winners) == 1, views
        assert winners[0]["status"] == "ok" and winners[0]["test_double"] is True
        assert winners[0]["evidence_status"] == "candidate"
        assert winners[0]["semantic_support"] == "unreviewed"
        assert winners[0]["publish_eligible"] is False
        for v in views:
            if v.get("replayed") is True:
                assert v.get("status") in ("ok", "in_progress_or_unknown")
        assert len(wire.requests) == 1, "同一 request_id 只能派发一次"

        # 独立回读：绕开服务与 HTTP，直接读落盘账本。
        ledger = db.with_name(db.name + ".websearch") / "requests.db"
        assert ledger.is_file()
        with sqlite3.connect(ledger) as c:
            rows = c.execute("SELECT id, response FROM request").fetchall()
        assert len(rows) == 1 and rows[0][0] == request_id
        assert rows[0][1] is not None

        # 组合：回放不得二次派发，history 只读入口看到同一条。
        with urllib.request.urlopen(urllib.request.Request(
                base + "/api/websearch/search",
                data=json.dumps(payload).encode("utf-8"),
                headers=headers, method="POST"), timeout=15) as r:
            replay = json.load(r)
        assert replay["replayed"] is True and replay["status"] == "ok"
        assert len(wire.requests) == 1
        with get("/api/websearch/history") as r:
            history = json.load(r)["records"]
        assert len(history) == 1 and history[0]["request_id"] == request_id

        # 反例：正式入口无 token 必须拒绝，不能因修复放宽身份门禁。
        with pytest.raises(urllib.error.HTTPError) as exc:
            get("/api/websearch/status", token=False)
        assert exc.value.code == 403
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
