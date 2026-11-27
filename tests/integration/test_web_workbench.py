"""T6 工作台的服务端回归（HTTP 级）。

**这不能替代真实浏览器交互验收**：它只证明接口在服务端做的事是对的
（同一套 actions、版本/依据/预览绑定、来源由模式决定、路径不可注入）。
页面上的可达性、渲染与点击顺序，仍需人工在浏览器里看（见 `docs/Phase3A.md`）。
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlencode

import pytest

from finrisk.web.server import Sample, Workbench, make_server

PDF = Path(r"D:\Financial Agent\ECV2026-财报核验风险线索Agent\data\601328_2026Q3.pdf")
CACHED_PDFS = Path(__file__).resolve().parents[2] / "var/sources/files"
CURRENT_Q3 = CACHED_PDFS / "44/442abf9f2b92f22a66b645ee40661b6f356dfe5ec82ff227f7f4177ae29c0d1f.pdf"
PRIOR_Q3 = CACHED_PDFS / "4a/4aeaa726e4fd24f041b61f1eed7d303d3eb144c1f53a51d8437164802b0aec95.pdf"


class Client:
    def __init__(self, base: str, token: str):
        self.base = base
        self.token = token
        self.origin = base.rstrip("/")

    def get(self, path: str):
        request = urllib.request.Request(self.base + path, headers={"X-Finrisk-Token": self.token})
        with urllib.request.urlopen(request, timeout=30) as r:
            text = r.read().decode("utf-8")
            if "application/json" in (r.headers.get("Content-Type") or ""):
                return r.status, json.loads(text)
            return r.status, text

    def get_text(self, path: str) -> tuple[int, str]:
        with urllib.request.urlopen(self.base + path, timeout=30) as r:
            return r.status, r.read().decode("utf-8")

    def post(self, path: str, body: dict, *, token: str | None = None,
             origin: str | None = None, ctype: str = "application/json"):
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method="POST")
        req.add_header("Content-Type", ctype)
        if token is not False:
            req.add_header("X-Finrisk-Token", token or self.token)
        if origin is not False:
            req.add_header("Origin", origin or self.origin)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8") or "{}")


@contextmanager
def _running_bench(root, samples):
    app = Workbench(db=root / "wb.db", out_dir=root / "reports",
                    samples=samples, allow_files=tuple(s.path for s in samples),
                    requested_mode="drill", port=0,
                    sources_dir=root / "sources",
                    corpus_manifest=root / "corpus_manifest.json")
    httpd = make_server(app)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    client = Client(f"http://127.0.0.1:{app.port}", app.token)
    try:
        yield {"app": app, "client": client, "root": root}
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.fixture(scope="module")
def bench(tmp_path_factory):
    samples = (Sample(PDF, "2026-01-01", "2026-09-30", "样例季报"),)
    with _running_bench(tmp_path_factory.mktemp("p3a-web"), samples) as running:
        yield running


@pytest.fixture
def period_bench(tmp_path):
    samples = (Sample(CURRENT_Q3, "2026-01-01", "2026-09-30", "样例季报"),
               Sample(PRIOR_Q3, "2025-01-01", "2025-09-30", "上年同期季报"),
               Sample(PRIOR_Q3, "2024-01-01", "2024-09-30", "冲突期间夹具"))
    with _running_bench(tmp_path, samples) as running:
        yield running


@pytest.fixture(scope="module")
def imported(bench):
    c = bench["client"]
    status, data = c.post("/api/import", {"sample": 0})
    assert status == 200, data
    return data


# --------------------------------------------------------------------------- #
# 入口与请求保护
# --------------------------------------------------------------------------- #
def test_page_is_served_with_a_session_token(bench):
    status, html = bench["client"].get_text("/")
    assert status == 200
    assert "finrisk-token" in html
    assert bench["app"].token in html
    assert "/static/chat.js" in html
    assert 'id="message-input"' in html
    assert "详细工作台" not in html


def test_write_without_token_is_refused(bench, imported):
    status, data = bench["client"].post("/api/recalc", {"task_id": imported["task_id"]},
                                        token=False)
    assert status == 403, data
    assert "令牌" in data["message"]


def test_write_from_foreign_origin_is_refused(bench, imported):
    status, data = bench["client"].post("/api/recalc", {"task_id": imported["task_id"]},
                                        origin="http://evil.example")
    assert status == 403
    assert "来源" in data["message"]


def test_write_requires_json_content_type(bench, imported):
    status, data = bench["client"].post("/api/recalc", {"task_id": imported["task_id"]},
                                        ctype="application/x-www-form-urlencoded")
    assert status == 403
    assert "application/json" in data["message"]


# --------------------------------------------------------------------------- #
# 导入：只产草稿，不写复核
# --------------------------------------------------------------------------- #
def test_import_creates_task_without_review_events(imported, bench):
    assert imported["review_events_created"] == 0
    status, boot = bench["client"].get("/api/bootstrap")
    assert status == 200
    task = boot["tasks"][0]
    assert task["reviews"]["total"] == 0
    assert task["claims"]["publishable"] == 0
    assert boot["workspace"]["mode"] == "drill"
    assert boot["capability"]["model"]["enabled"] is False


def test_import_is_idempotent_for_the_same_file(bench, imported):
    status, again = bench["client"].post("/api/import", {"sample": 0})
    assert status == 200
    assert again["task_id"] == imported["task_id"]
    assert again["task_reused"] is True
    assert again["persisted"]["created"] == 0


def test_import_keeps_registered_sample_periods_and_refuses_conflicting_reuse(period_bench):
    c = period_bench["client"]
    status, imported = c.post("/api/import", {"sample": 0})
    assert status == 200, imported
    status, prior = c.post("/api/import", {"sample": 1})
    assert status == 200, prior
    assert prior["task_id"] != imported["task_id"]
    assert prior["document"]["sha256"] == PRIOR_Q3.stem
    current_q = "?task_id=" + imported["task_id"]
    prior_q = "?task_id=" + prior["task_id"]
    def business_view(query):
        _, view = c.get("/api/task-view" + query)
        del view["loaded_at"]  # 每次 HTTP 回读的观察时间，不是业务状态。
        return view

    current_view, prior_view = business_view(current_q), business_view(prior_q)
    assert current_view["task"]["period"] == "2026-01-01~2026-09-30"
    assert prior_view["task"]["period"] == "2025-01-01~2025-09-30"
    status, same = c.post("/api/import", {"sample": 1})
    assert status == 200 and same["task_reused"] and same["task_id"] == prior["task_id"]

    prior_before = business_view(prior_q)
    status, conflict = c.post("/api/import", {"sample": 2})
    assert status == 400 and "期间" in conflict["message"]
    assert business_view(prior_q) == prior_before
    assert business_view(current_q) == current_view


def test_unknown_sample_index_is_rejected(bench):
    status, data = bench["client"].post("/api/import", {"sample": 9})
    assert status == 400
    assert "样例" in data["message"]


# --------------------------------------------------------------------------- #
# 读接口：不改状态
# --------------------------------------------------------------------------- #
def test_reading_does_not_change_version_or_review(imported, bench):
    c = bench["client"]
    q = "?task_id=" + imported["task_id"]
    _, before = c.get("/api/task" + q)
    facts = c.get("/api/facts" + q)[1]
    fid = facts[0]["fact_id"]
    for path in ("/api/facts", "/api/claims", "/api/reports",
                 "/api/fact" + q + "&fact_id=" + fid,
                 "/api/export/preview" + q + "&kind=formal"):
        assert c.get(path)[0] == 200, path
    _, after = c.get("/api/task" + q)
    assert after["version"] == before["version"]
    assert after["reviews"]["total"] == before["reviews"]["total"]


@pytest.mark.parametrize("bad_field", ["task_version", "registry_hash", "basis_hash"])
def test_task_view_binding_rejects_stale_before_intent(imported, bench, monkeypatch, bad_field):
    """页面所见对象清单过期时，入口须在意图模型之前拒绝。"""
    from finrisk import actions

    c = bench["client"]
    tid = imported["task_id"]
    status, view = c.get("/api/task-view?task_id=" + tid)
    assert status == 200
    assert [r["ref_id"] for r in view["referables"]] == [f["fact_id"] for f in view["facts"]]
    assert [r["ordinal"] for r in view["referables"]] == list(range(1, len(view["facts"]) + 1))
    called = []

    def forbidden(*args, **kwargs):
        called.append(True)
        raise AssertionError("过期的页面清单不应触发意图判断")

    monkeypatch.setattr(actions, "decide_intent", forbidden)
    binding = {"task_version": view["task"]["version"],
               "registry_hash": view["registry_hash"], "basis_hash": view["basis_hash"]}
    binding[bad_field] = binding[bad_field] + 1 if bad_field == "task_version" else "0" * len(binding[bad_field])
    body = {"task_id": tid, "mode": "auto", "utterance": "只看第二项", "view_binding": binding}
    status, result = c.post("/api/assistant/run", body)
    assert status == 409, result
    assert called == []


def test_task_view_binding_valid_reaches_offline_intent(imported, bench, monkeypatch):
    from finrisk import actions

    c = bench["client"]
    tid = imported["task_id"]
    _, view = c.get("/api/task-view?task_id=" + tid)
    seen = []
    def offline_intent(*args, **kwargs):
        seen.append(kwargs["registry"])
        return {"status": "unknown"}
    monkeypatch.setattr(actions, "decide_intent", offline_intent)
    status, result = c.post("/api/assistant/run", {
        "task_id": tid, "mode": "auto", "utterance": "只看第二项",
        "view_binding": {"task_version": view["task"]["version"],
                         "registry_hash": view["registry_hash"], "basis_hash": view["basis_hash"]}})
    assert status == 200, result
    assert result["status"] == "needs_clarification"
    assert seen[0][1].ref_id == view["referables"][1]["ref_id"]


def test_null_view_binding_is_not_treated_as_legacy(imported, bench):
    status, _ = bench["client"].post("/api/assistant/run", {
        "task_id": imported["task_id"], "mode": "auto", "utterance": "只看第二项", "view_binding": None})
    assert status == 400


def test_view_has_all_calculations_and_review_identity(imported, bench, monkeypatch):
    c = bench["client"]
    tid = imported["task_id"]
    _, before = c.get("/api/task-view?task_id=" + tid)
    ws = bench["app"].workspace()
    try:
        expected = {x.calc_id for x in ws.store.calcs.list(tid)}
    finally:
        ws.close()
    assert {x["calc_id"] for x in before["calculations"]} == expected
    assert len(before["view_digest"]) == 64
    claim = before["claims"][0]
    status, result = c.post("/api/claim/review", {
        "task_id": tid, "claim_id": claim["claim_id"], "decision": "question",
        "expect_version": before["task"]["version"], "expect_basis": claim["basis"]})
    assert status == 200, result
    _, after = c.get("/api/task-view?task_id=" + tid)
    assert after["task"]["version"] == before["task"]["version"]
    assert after["view_digest"] != before["view_digest"]
    assert after["basis_hash"] == before["basis_hash"]
    from finrisk import actions
    def forbidden(*args, **kwargs):
        pytest.fail("复核状态变化后旧视图不得调用意图模型")
    monkeypatch.setattr(actions, "decide_intent", forbidden)
    status, result = c.post("/api/assistant/run", {
        "task_id": tid, "mode": "auto", "utterance": "只看第二项",
        "view_binding": {"task_version": before["task"]["version"],
                         "registry_hash": before["registry_hash"],
                         "basis_hash": before["basis_hash"], "view_digest": before["view_digest"]}})
    assert status == 409, result


def test_actual_fact_change_invalidates_presented_registry(imported, bench, monkeypatch):
    from finrisk import actions

    c = bench["client"]
    tid = imported["task_id"]
    _, view = c.get("/api/task-view?task_id=" + tid)
    fact = next(f for f in view["facts"] if f["current_revision"] is not None)
    status, result = c.post("/api/fact/revise", {
        "task_id": tid, "fact_id": fact["fact_id"],
        "revision_no": fact["current_revision"], "expect_version": view["task"]["version"],
        "value": "1.234567", "kind": "correction", "reason": "隔离测试用修订"})
    assert status == 200, result
    _, updated = c.get("/api/task-view?task_id=" + tid)
    assert updated["registry_hash"] != view["registry_hash"]
    def forbidden(*args, **kwargs):
        pytest.fail("旧清单不应触发意图模型")
    monkeypatch.setattr(actions, "decide_intent", forbidden)
    status, result = c.post("/api/assistant/run", {
        "task_id": tid, "mode": "auto", "utterance": "只看第二项",
        "view_binding": {"task_version": view["task"]["version"],
                         "registry_hash": view["registry_hash"], "basis_hash": view["basis_hash"]}})
    assert status == 409, result


def test_document_file_is_only_served_for_registered_paths(imported, bench):
    c = bench["client"]
    _, task = c.get("/api/task?task_id=" + imported["task_id"])
    doc_id = task["documents"][0]["doc_id"]
    request = urllib.request.Request(f"{c.base}/api/document/{doc_id}/file"
                                    f"?task_id={imported['task_id']}",
                                    headers={"X-Finrisk-Token": c.token})
    with urllib.request.urlopen(request, timeout=30) as r:
        assert r.headers["Content-Type"] == "application/pdf"
        assert r.read(4) == b"%PDF"

    try:
        c.get(f"/api/document/DOC-doesnotexist/file?task_id={imported['task_id']}")
        raise AssertionError("未登记的文档不应被读出")
    except urllib.error.HTTPError as exc:
        assert exc.code == 403
        assert "不按请求路径读盘" in json.loads(exc.read().decode("utf-8"))["message"]


# --------------------------------------------------------------------------- #
# 写接口：版本/依据/预览绑定
# --------------------------------------------------------------------------- #
def test_fact_confirm_in_drill_is_rule_not_human(imported, bench):
    c = bench["client"]
    q = "?task_id=" + imported["task_id"]
    facts = c.get("/api/facts" + q)[1]
    target = next(f for f in facts if f["current_revision"] is not None)
    _, task = c.get("/api/task" + q)
    status, data = c.post("/api/fact/confirm", {
        "task_id": imported["task_id"], "fact_id": target["fact_id"],
        "revision_no": target["current_revision"],
        "expect_version": task["version"]})
    assert status == 200, data
    assert data["confirmation"] == "confirmed_rule", "演练库里按钮不能被记成人工确认"


def test_stale_version_is_refused(imported, bench):
    c = bench["client"]
    q = "?task_id=" + imported["task_id"]
    facts = c.get("/api/facts" + q)[1]
    target = next(f for f in facts if f["current_revision"] is not None)
    status, data = c.post("/api/fact/confirm", {
        "task_id": imported["task_id"], "fact_id": target["fact_id"],
        "revision_no": target["current_revision"], "expect_version": 999})
    assert status == 409, data
    assert data["conflict"] is True


def test_review_requires_the_basis_the_page_showed(imported, bench):
    c = bench["client"]
    q = "?task_id=" + imported["task_id"]
    claims = c.get("/api/claims" + q)[1]
    claim = claims[0]
    _, task = c.get("/api/task" + q)

    status, data = c.post("/api/claim/review", {
        "task_id": imported["task_id"], "claim_id": claim["claim_id"],
        "decision": "accept", "expect_version": task["version"],
        "expect_basis": "0" * 64})
    assert status == 409, data
    assert "依据" in data["message"]

    status, data = c.post("/api/claim/review", {
        "task_id": imported["task_id"], "claim_id": claim["claim_id"],
        "decision": "accept", "expect_version": task["version"],
        "expect_basis": claim["basis"]})
    assert status == 200, data
    assert data["source"] == "test"       # 演练库：页面来源由模式决定
    assert data["review_state"] == "accepted"


def test_review_without_basis_is_a_bad_request(imported, bench):
    c = bench["client"]
    claims = c.get("/api/claims?task_id=" + imported["task_id"])[1]
    _, task = c.get("/api/task?task_id=" + imported["task_id"])
    status, data = c.post("/api/claim/review", {
        "task_id": imported["task_id"], "claim_id": claims[0]["claim_id"],
        "decision": "accept", "expect_version": task["version"], "expect_basis": ""})
    assert status == 400
    assert "依据" in data["message"]


def test_export_preview_digest_binds_the_export(imported, bench):
    c = bench["client"]
    q = "?task_id=" + imported["task_id"]
    _, preview = c.get("/api/export/preview" + q + "&kind=formal")

    # 先按旧预览导出（应成功）
    status, first = c.post("/api/export", {
        "task_id": imported["task_id"], "kind": "formal",
        "expect_digest": preview["digest"], "expect_version": preview["task_version"]})
    assert status == 200, first
    assert first["qualification"] == "drill"      # 演练库产物只能是演练样例
    md = Path(first["markdown"]).read_text(encoding="utf-8")
    assert "演练" in md.split("## 一、")[0]
    assert "模型解释草稿不自动纳入" in md
    assert "未接模型，结论均为" not in md

    # 预览之后有人对该结论作出了复核 → 纳入范围变了
    claims = c.get("/api/claims" + q)[1]
    _, task = c.get("/api/task" + q)
    claim = next(x for x in claims if x["publish_reasons"])
    assert c.post("/api/claim/review", {
        "task_id": imported["task_id"], "claim_id": claim["claim_id"],
        "decision": "question", "expect_version": task["version"],
        "expect_basis": claim["basis"]})[0] == 200

    # 再拿旧预览的摘要导出：必须被拒，且不能生成冒称当前版本的产物
    status, second = c.post("/api/export", {
        "task_id": imported["task_id"], "kind": "formal",
        "expect_digest": preview["digest"], "expect_version": preview["task_version"]})
    assert status == 409, second
    assert second["conflict"] is True
    assert "摘要" in second["message"] or "版本" in second["message"]


def test_write_to_unknown_endpoint_is_404(bench, imported):
    status, data = bench["client"].post("/api/whatever", {"task_id": imported["task_id"]})
    assert status == 404


# --------------------------------------------------------------------------- #
# Phase 3B：来源与语料只读区
# --------------------------------------------------------------------------- #
def test_sources_endpoint_reports_empty_state(bench):
    """未配置缓存/清单时如实说明，不假造来源。"""
    status, data = bench["client"].get("/api/sources")
    assert status == 200
    assert data["records"] == []
    assert data["corpus"] is None          # 清单文件不存在 → corpus_error
    assert data["corpus_error"]


def test_sources_endpoint_lists_verified_records(bench, tmp_path):
    from finrisk.sources import SourceCache
    root = bench["root"]
    cache = SourceCache(root / "sources")
    meta = {"publisher": "上交所", "title": "样例季报（测试登记）",
            "announcement_id": "1225650048", "subject": "交通银行",
            "period": "2026Q3", "disclosure_date": "2026-10-31"}
    # 不依赖网络：直接落一条真实验证记录
    import hashlib
    from finrisk.sources import SourceRecord
    data = PDF.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    cache._atomic_write_bytes(cache.file_path(sha), data)
    cache._save_record(SourceRecord(
        url_key="https://static.cninfo.com.cn/finalpage/2026-10-31/1225650048.PDF",
        original_url="https://static.cninfo.com.cn/finalpage/2026-10-31/1225650048.PDF",
        download_url="https://static.cninfo.com.cn/finalpage/2026-10-31/1225650048.PDF",
        sha256=sha, file_size=len(data), fetched_at="2026-11-06T00:00:00+00:00",
        verify_status="verified_pdf", version=1, page_count=24, **meta))
    manifest = {
        "corpus_id": "finrisk-public-dev", "version": "0.1.0",
        "purpose": "public_dev",
        "documents": [{"doc_key": "ann-1225650048",
                       "url": "https://static.cninfo.com.cn/finalpage/2026-10-31/1225650048.PDF",
                       "sha256": sha, "role": "target_report",
                       "title": "交通银行2026年第三季度报告", "subject": "交通银行",
                       "period": "2026Q3", "announcement_id": "1225650048",
                       "disclosure_date": "2026-10-31"}]}
    (root / "corpus_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    status, data = bench["client"].get("/api/sources")
    assert status == 200
    assert len(data["records"]) == 1
    r = data["records"][0]
    assert r["verify_status"] == "verified_pdf" and r["page_count"] == 24
    assert data["corpus"]["documents"] == 1
    assert data["corpus"]["purpose"] == "public_dev"
    assert data["retrieval"]["status"] == "not_connected"
    assert "本地候选检索" in data["retrieval"]["reason"]
    assert "产品级检索接口尚未接入" in data["retrieval"]["reason"]


# --------------------------------------------------------------------------- #
# Phase 3B 边界一：预览绑定强制执行（缺失/空白/格式不合法一律 400，不留产物）
# --------------------------------------------------------------------------- #
def _report_count(bench) -> int:
    out = bench["root"] / "reports"
    return len(list(out.glob("*.md"))) if out.exists() else 0


def test_export_without_preview_fields_is_400(imported, bench):
    before = _report_count(bench)
    status, data = bench["client"].post("/api/export", {
        "task_id": imported["task_id"], "kind": "formal"})
    assert status == 400, data
    assert "预览" in data["message"]
    assert _report_count(bench) == before, "失败不得新增产物"


def test_export_with_blank_digest_is_400(imported, bench):
    status, data = bench["client"].post("/api/export", {
        "task_id": imported["task_id"], "kind": "formal",
        "expect_digest": "   ", "expect_version": 1})
    assert status == 400, data
    assert "预览摘要" in data["message"]


def test_export_with_malformed_digest_is_400(imported, bench):
    before = _report_count(bench)
    status, data = bench["client"].post("/api/export", {
        "task_id": imported["task_id"], "kind": "formal",
        "expect_digest": "abc123", "expect_version": 1})
    assert status == 400, data
    assert "64 位十六进制" in data["message"]
    assert _report_count(bench) == before, "失败不得新增产物"


def test_export_with_missing_version_is_400(imported, bench):
    before = _report_count(bench)
    status, data = bench["client"].post("/api/export", {
        "task_id": imported["task_id"], "kind": "formal",
        "expect_digest": "0" * 64})
    assert status == 400, data
    assert "预览版本" in data["message"]
    assert _report_count(bench) == before, "失败不得新增产物"


def test_import_status_is_read_only_and_checks_registered_period(period_bench):
    c = period_bench["client"]
    assert c.get("/api/import-status?sample=1") == (200, {"registered": False})
    assert c.get("/api/bootstrap")[1]["tasks"] == []
    status, imported = c.post("/api/import", {"sample": 1})
    assert status == 200
    before = c.get("/api/bootstrap")[1]["tasks"]
    assert c.get("/api/import-status?sample=1") == (200, {
        "registered": True, "task_id": imported["task_id"],
        "doc_id": imported["document"]["doc_id"], "sha256": PRIOR_Q3.stem,
    })
    assert c.get("/api/import-status?sample=2") == (200, {"registered": False})
    assert c.get("/api/bootstrap")[1]["tasks"] == before
    with pytest.raises(urllib.error.HTTPError) as exc:
        c.get("/api/import-status?sample=../sample")
    assert exc.value.code == 400


def test_report_file_uses_snapshot_identity_and_resolves_independent_names(period_bench):
    c = period_bench["client"]
    status, a = c.post("/api/import", {"sample": 0})
    assert status == 200
    status, b = c.post("/api/import", {"sample": 1})
    assert status == 200
    tid = a["task_id"]
    status, preview = c.get("/api/export/preview?" + urlencode({"task_id": tid, "kind": "formal"}))
    assert status == 200
    payload = {"task_id": tid, "kind": "formal",
               "expect_digest": preview["digest"], "expect_version": preview["task_version"]}
    status, prepared = c.post("/api/export", {**payload, "prepare_only": True})
    assert status == 200

    def url(sid, fmt, task_id=tid):
        return "/api/report-file?" + urlencode({
            "task_id": task_id, "snapshot_id": sid, "format": fmt,
        })

    with pytest.raises(urllib.error.HTTPError) as exc:
        c.get(url(prepared["snapshot_id"], "json"))
    assert exc.value.code == 404

    out = period_bench["app"].out_dir
    out.mkdir(exist_ok=True)
    stem = f"formal-{tid}-v{preview['task_version']}-{preview['digest'][:8]}-drill"
    # 文件名冲突只发生于 JSON。下载仍应精确取回后缀不同的快照产物。
    (out / f"{stem}.json").write_text('{"snapshot_id":"other"}', encoding="utf-8")
    status, exported = c.post("/api/export", payload)
    assert status == 200
    sid = exported["snapshot_id"]
    assert Path(exported["markdown"]).stem != Path(exported["json"]).stem
    assert c.get(url(sid, "md")) == (200, Path(exported["markdown"]).read_bytes().decode("utf-8"))
    assert c.get(url(sid, "json")) == (200, json.loads(Path(exported["json"]).read_bytes()))
    with pytest.raises(urllib.error.HTTPError) as exc:
        c.get(url(sid, "json", b["task_id"]))
    assert exc.value.code == 404
    with pytest.raises(urllib.error.HTTPError) as exc:
        c.get(url(sid, "../wb.db"))
    assert exc.value.code == 400


def test_read_guard_requires_token_and_rejects_foreign_host(bench):
    client = bench["client"]
    for path, headers in [
        ("/api/bootstrap", {}),
        ("/api/sources", {"X-Finrisk-Token": "invalid"}),
        ("/api/bootstrap", {"X-Finrisk-Token": client.token, "Origin": "http://foreign.invalid"}),
        ("/", {"Host": "rebound.invalid"}),
    ]:
        req = urllib.request.Request(client.base + path, headers=headers)
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req, timeout=10)
        assert exc.value.code == 403
    assert client.get("/api/bootstrap")[0] == 200
    assert client.get_text("/")[0] == 200
    assert client.post("/api/explain/cancel", {"request_id": "../drafts/traversal"})[0] == 400
