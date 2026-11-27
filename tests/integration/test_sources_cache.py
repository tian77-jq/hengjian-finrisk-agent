"""N2 来源缓存回归（Phase 3B §二）。

全部用本地 HTTP 服务驱动，不依赖外网；真实公网样例的字节比对见
`docs/phase3b_source_probe.txt`（工具脚本一次跑、留原始输出）。

覆盖：正常下载、无效内容、超时、重复请求回读、同 URL 内容变化（版本化）、
元数据缺失如实标注、协议与大小限制、未验证记录不能登记为任务文档。
"""
from __future__ import annotations

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from finrisk.actions import register_cached_source
from finrisk.errors import InvalidInput
from finrisk.service import Workspace
from finrisk.sources import VERIFY_OK, SourceCache, SourceFetchError, SourceRecord

PDF = Path(r"D:\Financial Agent\ECV2026-财报核验风险线索Agent\data\601328_2026Q3.pdf")


class _Handler(BaseHTTPRequestHandler):
    paths: dict[str, bytes] = {}          # path → body（类级，由 fixture 注入）
    delays: dict[str, float] = {}

    def do_GET(self):                     # noqa: N802 - http.server 命名
        delay = self.delays.get(self.path, 0.0)
        if delay:
            time.sleep(delay)
        body = self.paths.get(self.path)
        if body is None:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/pdf")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):            # 静默
        pass


@pytest.fixture()
def server():
    _Handler.paths = {"/report.pdf": PDF.read_bytes(),
                      "/not-pdf.html": b"<html><body>hello</body></html>"}
    _Handler.delays = {}
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture()
def cache(tmp_path):
    return SourceCache(tmp_path / "sources")


META = {"publisher": "上交所", "title": "交通银行2026年第三季度报告",
        "announcement_id": "1225650048", "disclosure_date": "2026-10-31",
        "subject": "交通银行", "period": "2026Q3"}


def test_fetch_validates_real_pdf_content(server, cache):
    r = cache.fetch(f"{server}/report.pdf", metadata=META)
    assert r.record.verified and r.record.verify_status == VERIFY_OK
    assert r.record.page_count == 24
    assert r.record.file_size == PDF.stat().st_size
    assert r.file_path.read_bytes() == PDF.read_bytes()
    assert r.record.version == 1 and r.record.previous_sha256 is None
    # 元数据分层：字段齐全 ≠ 已验证；必须保留"调用方声明，未经独立核实"的状态
    assert any("调用方声明" in n and "未经" in n for n in r.record.notes)
    assert not any("未提供" in n for n in r.record.notes)


def test_fetch_retry_reads_back_cached_result(server, cache):
    u = f"{server}/report.pdf"
    first = cache.fetch(u, metadata=META)
    second = cache.fetch(u, metadata=META)
    assert second.cached is True
    assert second.record.sha256 == first.record.sha256
    assert second.record.version == 1, "重试不产生新版本"


def test_fetch_same_url_changed_content_new_version_keeps_old_bytes(server, cache, tmp_path):
    u = f"{server}/report.pdf"
    first = cache.fetch(u, metadata={"title": "v1"})
    old_path = first.file_path

    _Handler.paths[u.replace(server, "")] = PDF.read_bytes() + b"\n% updated\n"
    second = cache.fetch(u, force=True, metadata={"title": "v2"})

    assert second.record.version == 2
    assert second.record.previous_sha256 == first.record.sha256
    assert second.record.sha256 != first.record.sha256
    assert old_path.exists(), "旧字节必须保留，历史依据不许被覆盖"
    assert cache.history(u)[0].sha256 == first.record.sha256


def test_fetch_rejects_non_pdf_content(server, cache):
    r = cache.fetch(f"{server}/not-pdf.html", metadata={"title": "网页"})
    assert not r.record.verified
    assert r.record.verify_status.startswith("failed:content-magic")
    assert any("内容未验证通过" in n for n in r.record.notes)


def test_fetch_timeout_is_reported(server, cache):
    _Handler.delays["/report.pdf"] = 2.0
    with pytest.raises(SourceFetchError, match="超时"):
        cache.fetch(f"{server}/report.pdf", timeout=0.3)


def test_fetch_rejects_disallowed_scheme(cache):
    with pytest.raises(SourceFetchError, match="协议"):
        cache.fetch("ftp://example.com/x.pdf")


def test_fetch_rejects_oversized_body(server, cache):
    _Handler.paths["/report.pdf"] = b"%PDF-1.4 " + b"x" * 100
    with pytest.raises(SourceFetchError, match="大小上限"):
        cache.fetch(f"{server}/report.pdf", max_bytes=50)


def test_missing_metadata_is_marked_unverified_not_guessed(server, cache):
    r = cache.fetch(f"{server}/report.pdf", metadata={"title": "只有标题"})
    assert r.record.publisher is None and r.record.announcement_id is None
    assert any("发布主体未提供" in n for n in r.record.notes)
    assert any("公告 ID未提供" in n for n in r.record.notes)


def test_register_requires_verified_record(tmp_path, server, cache):
    """未验证（甚至不存在）的来源不能登记为任务文档。"""
    db = tmp_path / "w.db"
    ws = Workspace(db, requested_mode="drill")
    try:
        task = ws.new_task(seed="src")
        with pytest.raises(InvalidInput, match="没有.*记录"):
            register_cached_source(ws, task_id=task.task_id,
                                   url=f"{server}/never-fetched.pdf",
                                   cache_dir=cache.root)
        cache.fetch(f"{server}/not-pdf.html")
        with pytest.raises(InvalidInput, match="未通过 PDF 验证"):
            register_cached_source(ws, task_id=task.task_id,
                                   url=f"{server}/not-pdf.html",
                                   cache_dir=cache.root)

        cache.fetch(f"{server}/report.pdf", metadata=META)
        out = register_cached_source(ws, task_id=task.task_id,
                                     url=f"{server}/report.pdf",
                                     cache_dir=cache.root)
        assert out["verify_status"] == VERIFY_OK
        assert out["sha256"] and out["reused"] is False
        again = register_cached_source(ws, task_id=task.task_id,
                                       url=f"{server}/report.pdf",
                                       cache_dir=cache.root)
        assert again["reused"] is True, "同任务同字节去重复用，不重复登记"
    finally:
        ws.close()


def test_force_refetch_same_content_keeps_version(server, cache):
    """force 重取但字节没变：不算新版本（版本跟内容走，不跟次数走）。"""
    u = f"{server}/report.pdf"
    first = cache.fetch(u, metadata={"title": "v1"})
    again = cache.fetch(u, force=True, metadata={"title": "v1"})
    assert again.record.version == first.record.version
    assert again.record.previous_sha256 is None
    assert again.cached is False, "force 是真的重新下载"
    assert any("字节一致" in n for n in again.record.notes)


# --------------------------------------------------------------------------- #
# Phase 3B.1 修复一：缓存可信性落实到实际字节（三个入口共用一条校验路径）
# --------------------------------------------------------------------------- #
def _tamper_same_length(path: Path, data: bytes) -> None:
    """同长度替换：保留文件大小，改掉中间一段字节。"""
    tampered = bytearray(data)
    mid = len(data) // 2
    tampered[mid:mid + 16] = b"TAMPEREDTAMPERED"
    path.write_bytes(bytes(tampered))


def test_verify_file_reports_each_integrity_layer(cache, tmp_path):
    import hashlib
    data = b"some bytes"
    sha = hashlib.sha256(data).hexdigest()
    cache._atomic_write_bytes(cache.file_path(sha), data)
    rec = SourceRecord(url_key="u", original_url="u", download_url="u",
                       sha256=sha, file_size=len(data), fetched_at="t",
                       verify_status=VERIFY_OK, version=1)
    fv = cache.verify_file(rec)
    assert fv.ok and fv.actual_size == 10

    rec_bad_size = SourceRecord(**{**rec.__dict__, "file_size": 999,
                                   "notes": ()})
    fv2 = cache.verify_file(rec_bad_size)
    assert fv2.status == "size_mismatch" and not fv2.ok

    cache.file_path("b" * 64).unlink(missing_ok=True)
    fv3 = cache.verify_file(SourceRecord(**{**rec.__dict__, "sha256": "b" * 64}))
    assert fv3.status == "missing"


def test_fetch_detects_same_length_tampering_and_refetches_with_trace(
        server, cache):
    """文件被同长度替换：回读不得当有效；重取留痕，不是无痕修复。"""
    u = f"{server}/report.pdf"
    first = cache.fetch(u, metadata=META)
    _tamper_same_length(first.file_path, PDF.read_bytes())

    again = cache.fetch(u, metadata=META)
    assert again.cached is False, "坏缓存不能当有效回读"
    assert again.record.sha256 == first.record.sha256, "服务器内容没变，版本号不变"
    assert again.record.version == first.record.version
    assert any("回读完整性校验失败" in n for n in again.record.notes), \
        f"异常必须留痕：{again.record.notes}"
    assert any("重取不是无痕修复" in n for n in again.record.notes)
    assert cache.verify_file(again.record).ok, "重取后文件恢复完整"


def test_fetch_detects_deleted_cache_file(server, cache):
    u = f"{server}/report.pdf"
    first = cache.fetch(u)
    first.file_path.unlink()
    again = cache.fetch(u)
    assert again.cached is False
    assert any("missing" in n for n in again.record.notes)


def test_manifest_resolves_old_content_version_after_url_updated(server, cache,
                                                                 tmp_path):
    """URL 出现新版本后：旧清单仍能定位到保留且完整的旧字节。"""
    import hashlib
    import json as jsonlib

    from finrisk.corpus import load_manifest

    u = f"{server}/report.pdf"
    v1 = cache.fetch(u, metadata={"title": "v1"})
    sha_v1 = v1.record.sha256

    _Handler.paths["/report.pdf"] = PDF.read_bytes() + b"\n% updated\n"
    cache.fetch(u, force=True, metadata={"title": "v2"})

    old_manifest = {"corpus_id": "c", "version": "0.0.1", "purpose": "public_dev",
                    "documents": [{"doc_key": "ann-1", "url": u,
                                   "sha256": sha_v1, "role": "target_report"}]}
    p = tmp_path / "old_manifest.json"
    p.write_text(jsonlib.dumps(old_manifest, ensure_ascii=False), encoding="utf-8")
    m = load_manifest(p, cache=cache)
    assert m.documents[0].sha256 == sha_v1, "旧清单按内容版本解析，不跟最新记录走"

    # 新清单（绑定 v2 的 sha）也各自解析，互不干扰
    v2 = cache.record(u)
    new_manifest = dict(old_manifest, version="0.0.2",
                        documents=[{"doc_key": "ann-1", "url": u,
                                    "sha256": v2.sha256, "role": "target_report"}])
    p2 = tmp_path / "new_manifest.json"
    p2.write_text(jsonlib.dumps(new_manifest, ensure_ascii=False), encoding="utf-8")
    assert load_manifest(p2, cache=cache).documents[0].sha256 == v2.sha256


def test_load_manifest_rejects_tampered_cache_bytes(server, cache, tmp_path):
    """清单与记录的元数据一致，但文件被改：必须拒绝，不能只比两份元数据。"""
    import json as jsonlib

    from finrisk.corpus import load_manifest

    u = f"{server}/report.pdf"
    first = cache.fetch(u)
    manifest = {"corpus_id": "c", "version": "0", "purpose": "public_dev",
                "documents": [{"doc_key": "ann-1", "url": u,
                               "sha256": first.record.sha256,
                               "role": "target_report"}]}
    p = tmp_path / "m.json"
    p.write_text(jsonlib.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    assert load_manifest(p, cache=cache)          # 字节完好时通过

    _tamper_same_length(first.file_path, PDF.read_bytes())
    with pytest.raises(InvalidInput, match="字节完整性"):
        load_manifest(p, cache=cache)

    first.file_path.unlink()
    with pytest.raises(InvalidInput, match="字节完整性"):
        load_manifest(p, cache=cache)


def test_register_rejects_tampered_cache_and_reports_layers(tmp_path, server,
                                                            cache):
    """来源登记必须验证实际字节；成功时分层报告，不合成一个 verified。"""
    db = tmp_path / "w.db"
    ws = Workspace(db, requested_mode="drill")
    try:
        task = ws.new_task(seed="p3b1")
        u = f"{server}/report.pdf"
        first = cache.fetch(u, metadata=META)
        out = register_cached_source(ws, task_id=task.task_id, url=u,
                                     cache_dir=cache.root)
        layers = out["verification"]
        assert layers["byte_integrity"] == "intact"
        assert layers["content_check"] == VERIFY_OK
        assert layers["metadata"] == "declared_by_caller_unverified"
        assert "parse" in layers and layers["business"] in ("registered",
                                                            "reused_existing_doc")

        _tamper_same_length(first.file_path, PDF.read_bytes())
        task2 = ws.new_task(seed="p3b1-b")
        with pytest.raises(InvalidInput, match="字节完整性校验失败"):
            register_cached_source(ws, task_id=task2.task_id, url=u,
                                   cache_dir=cache.root)
    finally:
        ws.close()
