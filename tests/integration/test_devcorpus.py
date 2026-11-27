"""金融开发语料：构建契约 / 健康配置 / 版本化发布 / 真实候选检索（Phase 3C.1 §一–§四）。

所有测试只用本地缓存的真实 PDF（var/sources）与本项目内代码，**不联网、不写外部共享库**。
真实检索脚本 search_docs.py 取自外部只读副本并在 §六 存为候选副本。

Phase 4A §一（2026-11-07）：测试写入已与演示数据隔离。
- 统一证据对象改在**本次测试会话的临时目录**内构造（session 级 `canonical_index`），
  同一次测试链路仍引用同一份输入与版本；
- 索引、活动指针、构建清单、检索回执与 retrieval-run 全部落在临时目录；
- 演示用公开 PDF 与冻结快照只读使用；`demo_index_guard` 在会话前后比对演示目录，
  **不再把「测试后人工回滚演示数据」当作正常测试步骤**。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from finrisk.corpus import CorpusDocument, CorpusManifest, load_manifest
from finrisk.devcorpus import (DEFAULT_SPLIT_TARGET, KNOWLEDGE_DOMAIN,
                               DOCUMENT_TYPE, SCHEMA_VERSION, build_and_publish,
                               build_chunks, check_health, adapter_command,
                               resolve_index_path, verify_index,
                               _write_json_atomic, retrieval_receipt_path,
                               IndexVerifyReport)
from finrisk import devretrieval as dr
from finrisk.errors import InvalidInput
from finrisk.sources import SourceCache, SourceRecord

ROOT = Path(__file__).resolve().parents[2]
MANIFEST_PATH = ROOT / "docs" / "corpus_manifest.json"
CANDIDATE_SEARCH = ROOT / "var" / "candidate" / "search_docs.py"

# 演示用冻结快照：**只读基线**，任何测试不得写入或改动其活动状态。
DEMO_INDEX = ROOT / "var" / "candidate" / "isolated-index" / "chunks.json"
DEMO_DIR = DEMO_INDEX.parent
DEMO_WATCH_FILES = (
    DEMO_INDEX,                                   # chunks.json（规范索引）
    DEMO_INDEX.with_suffix(".manifest.json"),     # chunks.manifest.json
    DEMO_DIR / "chunks.active.json",              # 活动指针
    retrieval_receipt_path(DEMO_INDEX),           # 既有检索回执
    DEMO_DIR / "retrieval-run.json",              # 既有检索证据
    DEMO_DIR / "chunks.json.last-retrieval",
)
DEMO_VERSIONS_DIR = DEMO_DIR / ".versions"


def _snapshot_demo() -> dict[str, str | None]:
    """演示目录的字节级基线：文件哈希 + 历史版本目录清单。"""
    out: dict[str, str | None] = {}
    for p in DEMO_WATCH_FILES:
        rel = str(p.relative_to(ROOT)).replace("\\", "/")
        out[rel] = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
    if DEMO_VERSIONS_DIR.is_dir():
        for p in sorted(DEMO_VERSIONS_DIR.rglob("*")):
            if p.is_file():
                rel = str(p.relative_to(ROOT)).replace("\\", "/")
                out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    out["_versions_dir_exists"] = str(DEMO_VERSIONS_DIR.is_dir())
    return out


@pytest.fixture(scope="session", autouse=True)
def demo_index_guard(tmp_path_factory):
    """会话前后核对演示索引/活动指针/回执/版本目录完全不变（Phase 4A §一）。

    teardown 断言失败会以 ERROR 暴露，不会被测试通过数掩盖；同时落一份可回查记录。
    """
    before = _snapshot_demo()
    yield before
    after = _snapshot_demo()
    changed = {k: (before.get(k), after.get(k))
               for k in sorted(set(before) | set(after)) if before.get(k) != after.get(k)}
    record = {
        "purpose": "Phase 4A §一：测试与演示数据写入隔离验证",
        "watched_files": [str(p.relative_to(ROOT)).replace("\\", "/")
                          for p in DEMO_WATCH_FILES],
        "versions_dir": str(DEMO_VERSIONS_DIR),
        "before_sha256": before,
        "after_sha256": after,
        "changed": changed,
        "unchanged": not changed,
    }
    # 证据落在工程 var/ 下的新文件（不触碰演示目录本身）
    evidence_dir = tmp_path_factory.getbasetemp()
    evidence_dir.mkdir(parents=True, exist_ok=True)
    (evidence_dir / "demo-index-guard.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    assert not changed, f"测试污染了演示数据，差异：{changed}"


# --------------------------------------------------------------------------- #
# 本地真实来源缓存（复用 var/sources 里已核验的 PDF，仅复制到临时缓存）
# --------------------------------------------------------------------------- #
def _real_pdf_source(sha: str) -> Path:
    return ROOT / "var" / "sources" / "files" / sha[:2] / f"{sha}.pdf"


def _build_real_cache(tmp_path: Path) -> SourceCache:
    cache = SourceCache(tmp_path / "sources")
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    for doc in manifest["documents"]:
        sha = doc["sha256"]
        data = _real_pdf_source(sha).read_bytes()
        assert hashlib.sha256(data).hexdigest() == sha, f"源文件哈希不符 {sha[:12]}"
        cache._atomic_write_bytes(cache.file_path(sha), data)
        cache._save_record(SourceRecord(
            url_key=doc["url"], original_url=doc["url"], download_url=doc["url"],
            sha256=sha, file_size=len(data), fetched_at="t",
            verify_status="verified_pdf", version=1,
            title=doc.get("title"), announcement_id=doc.get("announcement_id"),
            disclosure_date=doc.get("disclosure_date"),
            subject=doc.get("subject"), period=doc.get("period")))
    return cache


def _real_manifest() -> CorpusManifest:
    return load_manifest(MANIFEST_PATH, cache=None)


@pytest.fixture(scope="session")
def real_cache(tmp_path_factory):
    return _build_real_cache(tmp_path_factory.mktemp("src"))


@pytest.fixture(scope="session")
def canonical_index(real_cache, tmp_path_factory):
    """在**本次测试会话的临时目录**内构造统一证据对象（Phase 4A §一）。

    同一次测试链路仍共用这一份输入与版本，但不再与演示数据共用可写路径。
    """
    test_root = tmp_path_factory.mktemp("isolated-index")
    test_index = test_root / "chunks.json"
    manifest = _real_manifest()
    out, bm, version_dir = build_and_publish(
        manifest, real_cache, test_index, require_within_root=test_root)
    bm_obj = json.loads(Path(bm).read_text(encoding="utf-8"))
    assert bm_obj["index_path"] == str(test_index), "构建清单 index_path 必须指向本次测试索引"
    assert Path(version_dir).exists(), "版本目录应保留（可回滚）"
    assert out == test_index
    assert test_index.resolve().is_relative_to(test_root.resolve()), \
        "测试索引必须落在临时目录内"
    assert not test_index.resolve().is_relative_to(DEMO_DIR.resolve()), \
        "测试索引不得指向演示用冻结快照目录"
    return out


# --------------------------------------------------------------------------- #
# §二 构建契约：对齐真实 search_docs.py 字段
# --------------------------------------------------------------------------- #
def test_build_chunks_uses_real_search_docs_contract_fields(tmp_path):
    cache = _build_real_cache(tmp_path)
    manifest = _real_manifest()
    chunks, inputs = build_chunks(manifest, cache)
    assert chunks, "应构建出分片"
    need = {"分片正文", "原文件名", "文档标题", "文档日期", "段落编号", "chunk_id",
            "prev_chunk_id", "next_chunk_id", "章节标题", "metadata"}
    for c in chunks[:5] + chunks[-5:]:
        assert need <= set(c.keys()), f"缺契约字段：{need - set(c.keys())}"
    m0 = chunks[0]["metadata"]
    for k in ("knowledge_domain", "document_type", "corpus_id", "corpus_version",
              "doc_id", "doc_sha256", "disclosure_date", "built_at",
              "page_start", "page_end", "chunks_in_document", "split_config_hash",
              "source_url"):
        assert k in m0, f"metadata 缺 {k}"


def test_knowledge_domain_and_document_type_match_contract(tmp_path):
    cache = _build_real_cache(tmp_path)
    chunks, _ = build_chunks(_real_manifest(), cache)
    for c in chunks:
        assert c["metadata"]["knowledge_domain"] == KNOWLEDGE_DOMAIN
        assert c["metadata"]["document_type"] == DOCUMENT_TYPE


def test_disclosure_date_and_build_time_separated(tmp_path):
    """披露日期（文档日期）来自清单披露日；构建时间单独存 built_at，不得冒充文档日期。"""
    cache = _build_real_cache(tmp_path)
    chunks, _ = build_chunks(_real_manifest(), cache)
    for c in chunks:
        assert c["文档日期"] == c["metadata"]["disclosure_date"]
        assert c["文档日期"] in ("2026-10-31", "2026-08-29", "2025-10-31")
        built = c["metadata"]["built_at"]
        assert built != c["文档日期"], "构建时间不得冒充文档日期"
        assert "T" in built, "built_at 应为 ISO 时间戳"


def test_per_document_adjacency_counts_and_stable_chunk_id(tmp_path):
    """邻接 / 块序号 / 每文档分片数按文档计算，绝不跨文档串联。"""
    cache = _build_real_cache(tmp_path)
    chunks, _ = build_chunks(_real_manifest(), cache)
    by_doc: dict[str, list[dict]] = {}
    for c in chunks:
        by_doc.setdefault(c["metadata"]["doc_id"], []).append(c)
    for doc_id, rows in by_doc.items():
        rows_sorted = sorted(rows, key=lambda r: r["段落编号"])
        assert [r["段落编号"] for r in rows_sorted] == list(range(1, len(rows_sorted) + 1))
        assert rows_sorted[0]["prev_chunk_id"] is None
        assert rows_sorted[-1]["next_chunk_id"] is None
        for i, r in enumerate(rows_sorted):
            if i > 0:
                assert r["prev_chunk_id"] == rows_sorted[i - 1]["chunk_id"]
            if i < len(rows_sorted) - 1:
                assert r["next_chunk_id"] == rows_sorted[i + 1]["chunk_id"]
        assert all(r["metadata"]["chunks_in_document"] == len(rows) for r in rows)


def test_chunk_id_stable_across_rebuild_and_extra_doc(tmp_path):
    """同文档版本+切分配置下 chunk_id 稳定；新增另一份文件不改变已有 chunk_id。"""
    cache = _build_real_cache(tmp_path)
    manifest = _real_manifest()
    ids1 = [c["chunk_id"] for c in build_chunks(manifest, cache)[0]]
    ids2 = [c["chunk_id"] for c in build_chunks(manifest, cache)[0]]
    assert ids1 == ids2, "同配置重建 chunk_id 必须一致"

    extra = CorpusDocument(
        doc_key="ann-extra", url="https://x/extra.pdf",
        sha256=manifest.documents[0].sha256, role="comparison",
        source_file="extra-copy.pdf", title="额外副本")
    extra_size = len(_real_pdf_source(manifest.documents[0].sha256).read_bytes())
    cache._save_record(SourceRecord(
        url_key=extra.url, original_url=extra.url, download_url=extra.url,
        sha256=extra.sha256, file_size=extra_size, fetched_at="t",
        verify_status="verified_pdf", version=1))
    manifest2 = CorpusManifest(
        corpus_id=manifest.corpus_id, version=manifest.version,
        purpose=manifest.purpose, documents=(*manifest.documents, extra))
    ids3 = [c["chunk_id"] for c in build_chunks(manifest2, cache)[0]]
    assert ids3[:len(ids1)] == ids1, "新增文件不应改变已有 chunk_id"
    assert any(c["metadata"]["doc_id"] == "ann-extra"
               for c in build_chunks(manifest2, cache)[0])


# --------------------------------------------------------------------------- #
# §二 索引验证：明确"计算哈希"与"与预期一致"，覆盖/页码/身份/缺页
# --------------------------------------------------------------------------- #
def _build_index_bytes(tmp_path) -> tuple[Path, CorpusManifest, str]:
    cache = _build_real_cache(tmp_path)
    manifest = _real_manifest()
    out = tmp_path / "chunks.json"
    build_and_publish(manifest, cache, out, require_within_root=tmp_path)
    sha = hashlib.sha256(out.read_bytes()).hexdigest()
    return out, manifest, sha


def test_verify_reports_expected_hash_mismatch(tmp_path):
    out, manifest, sha = _build_index_bytes(tmp_path)
    # 与正确预期一致
    rep = verify_index(out, manifest, expected_index_sha256=sha,
                       expected_chunk_count=len(json.loads(out.read_text(encoding="utf-8"))),
                       expected_corpus=manifest)
    assert rep.checks["hash_matches_expected"] is True
    assert rep.checks["chunk_count_matches_expected"] is True
    assert rep.passed
    # 与错误预期不一致 → 显式标出，不假装已核实
    rep2 = verify_index(out, manifest, expected_index_sha256="0" * 64)
    assert rep2.checks["hash_matches_expected"] is False
    assert rep2.passed is False
    assert any("哈希" in e for e in rep2.errors)


def test_verify_coverage_page_range_doc_id(tmp_path):
    out, manifest, sha = _build_index_bytes(tmp_path)
    rep = verify_index(out, manifest, expected_index_sha256=sha,
                       expected_chunk_count=len(json.loads(out.read_text(encoding="utf-8"))),
                       expected_corpus=manifest)
    assert rep.checks["coverage"] is True, "每份清单文档都应有分片"
    assert rep.checks["page_range_valid"] is True, "页码范围必须合法"
    assert rep.checks["doc_id_correspondence"] is True, "doc_id 必须对应清单 doc_key"
    assert rep.checks["chunk_id_unique"] is True, "chunk_id 必须唯一"


def test_verify_missing_document_rejected(tmp_path):
    """清单里某文档在索引中无分片 → 覆盖失败。"""
    out, manifest, _ = _build_index_bytes(tmp_path)
    # 用一个多文档清单去校验只含单文档的索引
    single = CorpusManifest(
        corpus_id="c", version="0.1.0", purpose="public_dev",
        documents=(CorpusDocument(doc_key="x", url="https://x/a.pdf",
                                 sha256="a" * 64, role="target_report"),))
    rep = verify_index(out, single)
    assert rep.checks["coverage"] is False
    assert any("缺覆盖" in e or "无对应分片" in e for e in rep.errors)


def test_verify_duplicate_chunk_id_rejected(tmp_path):
    out, manifest, _ = _build_index_bytes(tmp_path)
    rows = json.loads(out.read_text(encoding="utf-8"))
    rows[1]["chunk_id"] = rows[0]["chunk_id"]
    out.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    rep = verify_index(out, manifest)
    assert rep.checks["chunk_id_unique"] is False
    assert any("重复" in e for e in rep.errors)


def test_verify_wrong_page_rejected(tmp_path):
    out, manifest, _ = _build_index_bytes(tmp_path)
    rows = json.loads(out.read_text(encoding="utf-8"))
    rows[0]["metadata"]["page_start"] = 0   # 非法页码
    rows[0]["metadata"]["page_end"] = 0
    out.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    rep = verify_index(out, manifest)
    assert rep.checks["page_range_valid"] is False
    assert any("页码" in e for e in rep.errors)


def test_verify_wrong_doc_id_rejected(tmp_path):
    out, manifest, _ = _build_index_bytes(tmp_path)
    rows = json.loads(out.read_text(encoding="utf-8"))
    rows[0]["metadata"]["doc_id"] = "ann-someone-else"
    out.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    rep = verify_index(out, manifest)
    assert rep.checks["doc_id_correspondence"] is False
    assert any("同名不同内容" in e for e in rep.errors)


def test_verify_detects_index_tampering(tmp_path):
    """索引内容被改（哈希变化）→ 与构建记录预期哈希不一致。"""
    out, manifest, sha = _build_index_bytes(tmp_path)
    rows = json.loads(out.read_text(encoding="utf-8"))
    rows[0]["分片正文"] = rows[0]["分片正文"] + "（被篡改）"
    out.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    rep = verify_index(out, manifest, expected_index_sha256=sha,
                       expected_corpus=manifest)
    assert rep.checks["hash_matches_expected"] is False
    assert rep.passed is False


def test_build_rejects_extraction_failure_by_default(monkeypatch, tmp_path):
    """默认不允许带未处置抽取失败的索引（单页解析异常不得静默变空白页）。"""
    import finrisk.devcorpus as dc
    cache = _build_real_cache(tmp_path)
    manifest = _real_manifest()
    monkeypatch.setattr(
        dc, "_extract_doc_pages",
        lambda data: [("正文", dc.EXTRACTION_OK), ("", dc.EXTRACTION_PARSE_ERROR)])
    with pytest.raises(InvalidInput, match="抽取失败"):
        build_chunks(manifest, cache)


def test_build_allows_partial_with_explicit_flag(monkeypatch, tmp_path):
    """显式 allow_partial=True：允许带缺页，但构建清单必须显式标 any_incomplete。"""
    import finrisk.devcorpus as dc
    cache = _build_real_cache(tmp_path)
    manifest = _real_manifest()
    monkeypatch.setattr(
        dc, "_extract_doc_pages",
        lambda data: [("正文", dc.EXTRACTION_OK), ("", dc.EXTRACTION_PARSE_ERROR)])
    chunks, inputs = build_chunks(manifest, cache, allow_partial=True)
    assert chunks, "部分索引仍应有内容"
    assert any(i.extraction_incomplete for i in inputs)
    assert inputs[0].page_status.get(2) == dc.EXTRACTION_PARSE_ERROR


# --------------------------------------------------------------------------- #
# §三 版本化发布：不可变版本目录 + 单一活动指针
# --------------------------------------------------------------------------- #
def test_build_and_publish_creates_version_dir_and_pointer(tmp_path):
    cache = _build_real_cache(tmp_path)
    out = tmp_path / "publish" / "chunks.json"
    manifest = _real_manifest()
    idx, bm, version_dir = build_and_publish(
        manifest, cache, out, require_within_root=tmp_path)
    assert idx.is_file() and bm.is_file()
    bm_obj = json.loads(Path(bm).read_text(encoding="utf-8"))
    assert bm_obj["structural_check"]["status"] == "passed"
    assert bm_obj["index_path"] == str(out), "构建清单 index_path 不得指向临时目录"
    # 活动指针指向版本目录，且记录当前哈希/语料身份
    pointer = json.loads((out.parent / "chunks.active.json").read_text(encoding="utf-8"))
    assert pointer["version"] == Path(version_dir).name
    assert pointer["index_sha256"] == bm_obj["index_sha256"]
    assert pointer["corpus_id"] == manifest.corpus_id
    assert Path(version_dir).is_dir() and (Path(version_dir) / "chunks.json").is_file()
    # 版本目录可回滚：文件齐全
    assert (Path(version_dir) / "chunks.manifest.json").is_file()


def test_build_and_publish_keeps_old_version_on_verify_failure(tmp_path, monkeypatch):
    """校验失败 → 不替换、保留旧版（绝不先替换再自校）。"""
    import finrisk.devcorpus as dc
    cache = _build_real_cache(tmp_path)
    out = tmp_path / "publish" / "chunks.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("OLD_VERSION_SENTINEL", encoding="utf-8")
    monkeypatch.setattr(
        dc, "verify_index",
        lambda *a, **k: IndexVerifyReport(False, "", 0, errors=["forced verify fail"]))
    with pytest.raises(InvalidInput):
        build_and_publish(_real_manifest(), cache, out, require_within_root=tmp_path)
    assert out.read_text(encoding="utf-8") == "OLD_VERSION_SENTINEL"


def test_build_and_publish_keeps_old_version_on_commit_failure(tmp_path, monkeypatch):
    """受控故障：索引已准备好、但"提交活动指针"失败 → 活动版本仍指向完整旧版。

    证明发布是"两份文件成功后才切换活动版本"，不会留下新旧混配。
    """
    import finrisk.devcorpus as dc
    cache = _build_real_cache(tmp_path)
    out = tmp_path / "publish" / "chunks.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("OLD_VERSION_SENTINEL", encoding="utf-8")
    # 预置一个旧活动指针（指向旧版）
    old_pointer = {"version": "vOLD", "index_sha256": "0" * 64,
                   "corpus_id": "finrisk-public-dev", "corpus_version": "0.1.0"}
    pointer_path = out.parent / "chunks.active.json"
    pointer_path.write_text(json.dumps(old_pointer), encoding="utf-8")

    orig = dc._write_json_atomic
    def failing_write(path, data):
        if str(path).endswith(".active.json"):
            raise OSError("simulated commit failure")
        return orig(path, data)
    monkeypatch.setattr(dc, "_write_json_atomic", failing_write)

    with pytest.raises(InvalidInput):
        build_and_publish(_real_manifest(), cache, out, require_within_root=tmp_path)
    # 旧版 canonical 与活动指针均未变
    assert out.read_text(encoding="utf-8") == "OLD_VERSION_SENTINEL"
    assert json.loads(pointer_path.read_text(encoding="utf-8")) == old_pointer


def test_build_and_publish_rejects_path_outside_root(tmp_path):
    """输出路径落在项目开发资产之外 → 拒绝（不允许参数覆盖共享索引）。"""
    cache = _build_real_cache(tmp_path)
    with pytest.raises(InvalidInput):
        build_and_publish(_real_manifest(), cache, "/outside/chunks.json",
                          require_within_root=tmp_path)


def test_build_and_publish_rejects_missing_doc_content(tmp_path):
    """清单引用缓存里没有的内容 → build_chunks 抛错，旧版不动。"""
    cache = _build_real_cache(tmp_path)
    out = tmp_path / "publish" / "chunks.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("OLD2", encoding="utf-8")
    bad = CorpusManifest(
        corpus_id="c", version="0.1.0", purpose="public_dev",
        documents=(CorpusDocument(doc_key="x", url="https://x/missing.pdf",
                                  sha256="0" * 64, role="target_report"),))
    with pytest.raises(InvalidInput):
        build_and_publish(bad, cache, out, require_within_root=tmp_path)
    assert out.read_text(encoding="utf-8") == "OLD2"


# --------------------------------------------------------------------------- #
# §四 健康与检索回执：绑定当前版本
# --------------------------------------------------------------------------- #
def test_resolve_index_path_precedence():
    assert resolve_index_path(explicit="a/chunks.json", env_value="b/chunks.json",
                              default="c/chunks.json") == Path("a/chunks.json")
    assert resolve_index_path(explicit=None, env_value="b/chunks.json",
                              default="c/chunks.json") == Path("b/chunks.json")
    assert resolve_index_path(explicit=None, env_value=None,
                              default="c/chunks.json") == Path("c/chunks.json")


def test_resolve_index_path_relative_resolved_against_root():
    p = resolve_index_path(explicit="rel/chunks.json", default=None,
                            project_root="/proj")
    assert p == Path("/proj/rel/chunks.json")


def test_resolve_index_path_no_silent_shared_fallback():
    with pytest.raises(InvalidInput):
        resolve_index_path(explicit=None, env_value=None, default=None)


def test_health_distinguishes_retrieval_from_readable(tmp_path):
    """健康读到文件 ≠ 真实检索成功：无回执 → recent_retrieval_success 为 False。"""
    idx = tmp_path / "chunks.json"
    idx.write_text(json.dumps([{"分片正文": "x", "chunk_id": "c1",
                                "metadata": {}}]), encoding="utf-8")
    (tmp_path / "chunks.manifest.json").write_text(
        json.dumps({"structural_check": {"status": "passed"}}), encoding="utf-8")
    h = check_health(idx, retrieval_receipt=tmp_path / "nope.receipt")
    assert h.readable and h.recent_retrieval_success is False


def test_health_binds_structural_check_to_current_version(tmp_path):
    """结构检查必须匹配当前索引哈希/语料版本；索引被篡改则不继承旧成功。"""
    cache = _build_real_cache(tmp_path)
    manifest = _real_manifest()
    out = tmp_path / "publish" / "chunks.json"
    build_and_publish(manifest, cache, out, require_within_root=tmp_path)
    sha = hashlib.sha256(out.read_bytes()).hexdigest()

    # 写一份"该版本"检索回执
    receipt = {"run_status": "ok", "subprocess_success": True,
               "response_legal": True, "has_acceptable_candidate": True,
               "index_sha256": sha, "corpus_id": manifest.corpus_id,
               "corpus_version": manifest.version}
    (retrieval_receipt_path(out)).write_text(json.dumps(receipt), encoding="utf-8")

    h = check_health(out, expected_corpus=manifest)
    assert h.version_bound is True
    assert h.structural_check_executed is True
    assert h.recent_retrieval_success is True
    assert h.has_acceptable_candidate is True

    # 篡改索引内容 → 哈希变化 → 一切绑定失效，不继承旧成功
    rows = json.loads(out.read_text(encoding="utf-8"))
    rows[0]["分片正文"] += " tampered"
    out.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    h2 = check_health(out, expected_corpus=manifest)
    assert h2.version_bound is False
    assert h2.structural_check_executed is False
    assert h2.recent_retrieval_success is False


def test_health_receipt_from_other_version_not_inherited(tmp_path):
    """回执属于其他版本（哈希不符）→ 不沿用为"近期该版本检索成功"。"""
    cache = _build_real_cache(tmp_path)
    manifest = _real_manifest()
    out = tmp_path / "publish" / "chunks.json"
    build_and_publish(manifest, cache, out, require_within_root=tmp_path)
    receipt = {"run_status": "ok", "subprocess_success": True,
               "response_legal": True, "has_acceptable_candidate": True,
               "index_sha256": "0" * 64, "corpus_id": manifest.corpus_id,
               "corpus_version": manifest.version}
    (retrieval_receipt_path(out)).write_text(json.dumps(receipt), encoding="utf-8")
    h = check_health(out, expected_corpus=manifest)
    assert h.recent_retrieval_success is False, "回执哈希不符当前索引 → 不继承"


def test_health_reports_subprocess_and_response_separately(tmp_path):
    """分别报告子进程执行成功 / 响应合法 / 有可接受候选 / 近期该版本检索成功。"""
    cache = _build_real_cache(tmp_path)
    manifest = _real_manifest()
    out = tmp_path / "publish" / "chunks.json"
    build_and_publish(manifest, cache, out, require_within_root=tmp_path)
    sha = hashlib.sha256(out.read_bytes()).hexdigest()
    receipt = {"run_status": "incomplete", "subprocess_success": True,
               "response_legal": True, "has_acceptable_candidate": False,
               "index_sha256": sha, "corpus_id": manifest.corpus_id,
               "corpus_version": manifest.version}
    (retrieval_receipt_path(out)).write_text(json.dumps(receipt), encoding="utf-8")
    h = check_health(out, expected_corpus=manifest)
    assert h.subprocess_success is True
    assert h.response_legal is True
    assert h.has_acceptable_candidate is False
    assert h.recent_retrieval_success is False, "无可接受候选 → 不算近期成功"


def test_health_and_command_consistency(tmp_path):
    p = resolve_index_path(explicit="x/chunks.json", default=None)
    cmd = adapter_command(p, "净利润", top_k=3)
    assert "--chunks" in cmd
    assert cmd[cmd.index("--chunks") + 1] == str(p)


# --------------------------------------------------------------------------- #
# §一 候选检索入口：真实清单 + 隔离索引 → 候选子进程 → 共用校验 → 定位
# --------------------------------------------------------------------------- #
def test_candidate_retrieval_real_run_with_3_docs(canonical_index, real_cache, tmp_path):
    """用真实三份公开资料跑通：正常接受候选 + 真实输出的拒绝反例。"""
    if not CANDIDATE_SEARCH.is_file():
        pytest.skip("候选 search_docs.py 未生成（先执行 §六 候选副本生成）")
    run = dr.run_candidate_retrieval(
        "净利润", manifest_path=MANIFEST_PATH, index_path=canonical_index,
        search_script=CANDIDATE_SEARCH, cache=real_cache, top_k=5)
    assert run.returncode == 0, run.stderr
    assert run.parse_ok, "真实响应应可解析"
    assert run.accepted, "至少应有一个可接受候选"
    # 每个接受项都来自清单文档且为候选
    manifest = _real_manifest()
    allowed = {d.doc_key for d in manifest.documents}
    for a in run.accepted:
        assert a["doc_key"] in allowed
        assert a["support_status"] == "candidate"
        assert a["corpus_version"] == manifest.version
    # 落盘完整证据（命令/返回码/stdout/stderr/哈希/接受拒绝）
    # Phase 4A §一：canonical_index 在测试临时目录内，retrieval-run 与检索回执一并隔离。
    run_path = canonical_index.parent / "retrieval-run.json"
    assert not run_path.resolve().is_relative_to(DEMO_DIR.resolve()), \
        "检索证据不得写入演示目录"
    run_path.write_text(json.dumps(run.as_dict(), ensure_ascii=False, indent=2),
                        encoding="utf-8")
    assert run_path.is_file()

    # 真实输出的拒绝反例：用同一份真实检索结果，喂给"错版本"的语料选择 → 必被拒
    from finrisk.corpus import validate_search_result
    wrong_corpus = CorpusManifest(
        corpus_id=manifest.corpus_id, version="0.0.9", purpose="public_dev",
        documents=manifest.documents)
    rejected_any = False
    for raw in json.loads(run.stdout).get("results", []):
        v = validate_search_result(raw, corpus=wrong_corpus,
                                   knowledge_domain="financial_report",
                                   evidence_types=("financial_disclosure",),
                                   query="净利润")
        if v.rejected is not None and v.rejected.get("reason") == "old_corpus_version":
            rejected_any = True
    assert rejected_any, "真实检索结果在错版本选择下必须被拒绝（客户端 fail-closed）"


@pytest.mark.parametrize(("program", "failure"), [
    ("print('{not json')", "invalid_json"),
    ("import sys; sys.stdout.buffer.write(bytes([255]))", "invalid_encoding"),
])
def test_candidate_retrieval_invalid_response_no_success_receipt(tmp_path, program, failure):
    """无效 JSON 或 UTF-8 → 不写成功回执。"""
    fake = tmp_path / "bad_search.py"
    fake.write_text(program, encoding="utf-8")
    out = tmp_path / "idx.json"
    out.write_text(json.dumps([{"分片正文": "x", "chunk_id": "c1",
                                "metadata": {}}]), encoding="utf-8")
    run = dr.run_candidate_retrieval(
        "净利润", manifest_path=MANIFEST_PATH, index_path=out,
        search_script=fake, top_k=3, write_receipt=False)
    assert run.returncode == 0
    assert run.parse_ok is False
    assert not run.accepted
    assert any(e.startswith(failure + ":") for e in run.errors)


def test_real_search_docs_format_echoes_page_and_version(canonical_index):
    """§二 证明：页码 + 来源版本经真实 search_docs.py 格式化真实回显（非仅内部字段）。"""
    if not CANDIDATE_SEARCH.is_file():
        pytest.skip("需先执行 §六 生成候选 search_docs.py")
    proc = subprocess.run(
        [sys.executable, str(CANDIDATE_SEARCH), "净利润",
         "--chunks", str(canonical_index), "--json", "--no-adjacent", "--top-k", "3"],
        capture_output=True, encoding="utf-8", timeout=180,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    rows = data.get("results", [])
    assert rows, f"真实检索应返回结果：{proc.stdout[:300]}"
    for r in rows:
        meta = r.get("metadata", {})
        assert isinstance(meta.get("page_start"), int), f"页码未透传：{r}"
        assert meta.get("corpus_version") == "0.1.0", f"来源版本未透传：{r}"


def test_real_retrieval_traces_back_to_original_pdf(canonical_index, real_cache):
    """Submission v0.3 §三：命中片段**完整**（非前 40 字符）可定位到原始 PDF 页文本。

    同时核验：前 40 相同后文被篡改的反例必须失败；来源定位 ≠ 语义支持。
    """
    if not CANDIDATE_SEARCH.is_file():
        pytest.skip("需先执行 §六 生成候选 search_docs.py")
    from finrisk.pdf.objects import PdfDocument
    from finrisk.pdf.text import extract_page

    proc = subprocess.run(
        [sys.executable, str(CANDIDATE_SEARCH), "净利润",
         "--chunks", str(canonical_index), "--json", "--no-adjacent", "--top-k", "1"],
        capture_output=True, encoding="utf-8", timeout=180,
        env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    assert proc.returncode == 0, proc.stderr
    rows = json.loads(proc.stdout).get("results", [])
    assert rows
    top = rows[0]
    meta = top["metadata"]
    sha = meta["doc_sha256"]
    page = meta["page_start"]
    pdf = _real_pdf_source(sha).read_bytes()
    assert hashlib.sha256(pdf).hexdigest() == sha, "doc_sha256 必须回指真实原始 PDF"
    doc = PdfDocument(pdf)
    page_text = extract_page(doc, page - 1).text or ""
    # 事前冻结规则：只去所有 Unicode 空白，不截断；比较**完整**命中片段。
    from finrisk.devretrieval import (WS_NORMALIZATION_RULE, SnippetLocationCheck,
                                      _norm_ws)
    full_snippet = _norm_ws(top["text"])
    page_norm = _norm_ws(page_text)
    check = SnippetLocationCheck(full_snippet, page_norm)
    assert full_snippet, "命中片段不能为空（空片段不得通过）"
    assert check.ok(), f"完整命中片段须能在原始 PDF 对应页找到：{check.checks()}"
    assert len(full_snippet) > 40, "本用例需 >40 字符，才能验证不再只比前缀"
    # 反例：前 40 字符相同、后文被篡改 → 必须失败（旧实现会假通过）
    tampered = SnippetLocationCheck(full_snippet[:40] + "【后文被篡改】", page_norm)
    assert tampered.ok() is False, "前缀相同但后文被修改必须通过？弱比较复发"
    # 真实入口：trace_hit_to_source 采用同一完整比较器，并保留来源/语义分界
    trace = dr.trace_hit_to_source(sha, page, top["text"], cache=real_cache)
    assert trace.sha_matches is True
    assert trace.page_text_found is True, f"完整比较未生效：{trace.match_checks}"
    assert trace.snippet_checked == full_snippet, "snippet_checked 应为完整规范化片段"
    assert trace.match_checks.get("full_snippet_in_page") is True
    assert trace.normalization_rule == WS_NORMALIZATION_RULE
    # R11：能回原文只说明来源可定位，不说明支持待发布的财务结论
    assert trace.semantic_support == "unverified"
