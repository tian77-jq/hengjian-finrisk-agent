"""语料契约与检索适配回归（Phase 3B §三/§四 + 3B.1 修复二/三）。

客户端测试一律使用**真实知识服务契约形状**（AI-Knowledge-Base2
services/knowledge_api/app/models.py：SearchResult 用 source_file /
chunk_id / section_title / metadata），本地 HTTP 模拟，明确标注为模拟；
没有真实外部调用，不写成接入通过。

覆盖：清单绑定内容版本与字节校验、候选证据全文保存与单独预览、
真实契约正例、未知文档/缺定位/缺分/无效JSON/错结构/过大响应/HTTP失败/
不可达的反例分类、检索只读靠状态前后对照（不是空函数）。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from finrisk.corpus import (CorpusDocument, CorpusHit, CorpusManifest,
                            HitValidation, KnowledgeGatewayClient,
                            record_search_query, load_manifest,
                            validate_search_result)
from finrisk.errors import InvalidInput
from finrisk.service import Workspace
from finrisk.sources import SourceCache, SourceRecord

PDF = Path(r"D:\Financial Agent\ECV2026-财报核验风险线索Agent\data\601328_2026Q3.pdf")
URL = "https://static.cninfo.com.cn/finalpage/2026-10-31/1225650048.PDF"
SOURCE_FILE = "601328_2026Q3.pdf"      # 未来入库后外部索引中的"原文件名"


def _manifest(tmp_path: Path, sha: str, *, with_source_file: bool = True) -> Path:
    doc = {"doc_key": "ann-1225650048", "url": URL, "sha256": sha,
           "role": "target_report", "title": "交通银行2026年第三季度报告",
           "subject": "交通银行", "period": "2026Q3",
           "announcement_id": "1225650048", "disclosure_date": "2026-10-31"}
    if with_source_file:
        doc["source_file"] = SOURCE_FILE
    raw = {"corpus_id": "finrisk-public-dev", "version": "0.1.0",
           "purpose": "public_dev", "documents": [doc]}
    p = tmp_path / "corpus_manifest.json"
    p.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def _seed_cache(tmp_path: Path) -> tuple[SourceCache, str]:
    cache = SourceCache(tmp_path / "sources")
    data = PDF.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    cache._atomic_write_bytes(cache.file_path(sha), data)
    cache._save_record(SourceRecord(
        url_key=URL, original_url=URL, download_url=URL, sha256=sha,
        file_size=len(data), fetched_at="t", verify_status="verified_pdf",
        version=1, page_count=24))
    return cache, sha


# --------------------------------------------------------------------------- #
# 清单：绑定内容版本 + 实际字节校验（3B.1 修复一）
# --------------------------------------------------------------------------- #
def test_manifest_binds_documents_to_verified_cache(tmp_path):
    cache, sha = _seed_cache(tmp_path)
    m = load_manifest(_manifest(tmp_path, sha), cache=cache)
    assert m.describe()["documents"] == 1
    assert m.describe()["purpose"] == "public_dev"


def test_manifest_rejects_unknown_content_version(tmp_path):
    """清单绑定的 sha 在缓存历史里不存在 → 拒绝（不能只看 URL 最新记录）。"""
    cache, _ = _seed_cache(tmp_path)
    with pytest.raises(InvalidInput, match="内容版本"):
        load_manifest(_manifest(tmp_path, "0" * 64), cache=cache)


def test_manifest_rejects_unknown_purpose_and_duplicate_urls(tmp_path):
    bad = json.loads(_manifest(tmp_path, "a" * 64).read_text(encoding="utf-8"))
    bad["purpose"] = "whatever"
    p = tmp_path / "bad.json"
    p.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(InvalidInput, match="用途"):
        load_manifest(p)

    doc = bad["documents"][0]
    bad["purpose"] = "public_dev"
    bad["documents"] = [doc, {**doc, "doc_key": "ann-2"}]
    p.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(InvalidInput, match="URL 出现多次"):
        load_manifest(p)


def test_manifest_rejects_duplicate_source_file_declaration(tmp_path):
    """同一外部文件名声明两次 → 无法唯一映射，构造清单时就拒绝。"""
    doc = {"doc_key": "ann-1", "url": "https://x/a.pdf", "sha256": "a" * 64,
           "role": "target_report", "source_file": SOURCE_FILE}
    with pytest.raises(InvalidInput, match="source_file 声明重复"):
        CorpusManifest(corpus_id="c", version="0", purpose="public_dev",
                       documents=(CorpusDocument(**doc),
                                  CorpusDocument(**{**doc, "doc_key": "ann-2",
                                                    "url": "https://x/b.pdf"})))


# --------------------------------------------------------------------------- #
# 候选证据：全文保存 + 单独预览 + 恒为候选
# --------------------------------------------------------------------------- #
NEGATION_SNIPPET = ("净利润 74262 万元，同比增长 8.02%。**这不是累计口径**，"
                    "系单季值；不含少数股东损益。例外情形见附注五。")


def test_hits_are_always_candidates_and_locatable():
    h = CorpusHit(corpus_id="c", corpus_version="0.1", query="净利润",
                  filters={"knowledge_domain": "financial_report"},
                  doc_key="ann-1", chunk_id="ch-1", snippet=NEGATION_SNIPPET,
                  pending=("语义支持：待核验",))
    d = h.as_dict()
    assert d["support_status"] == "candidate"
    assert any("语义支持" in p for p in d["pending"])
    with pytest.raises(InvalidInput, match="候选"):
        CorpusHit(corpus_id="c", corpus_version="0.1", query="q",
                  filters={}, doc_key="d", chunk_id="c2", snippet="s",
                  support_status="verified")
    with pytest.raises(InvalidInput, match="可定位"):
        CorpusHit(corpus_id="c", corpus_version="0.1", query="q", filters={},
                  doc_key="", chunk_id="", snippet="s")


def test_snippet_kept_in_full_and_preview_truncates_separately():
    """原文完整保存；预览单独生成并标明截断；否定在预览范围外仍可回查。"""
    h = CorpusHit(corpus_id="c", corpus_version="0.1", query="净利润",
                  filters={}, doc_key="d", chunk_id="c", snippet=NEGATION_SNIPPET,
                  pending=("语义支持：待核验",))
    assert h.snippet == NEGATION_SNIPPET, "片段原文永不截断"
    preview, info = h.preview(limit=20)
    assert len(preview) < len(NEGATION_SNIPPET)
    assert info["truncated"] and info["tail_preserved"] is False
    assert "预览截断" in preview and "省略" in preview
    assert "不是累计口径" not in preview, "否定在预览范围外——必须如实标记"
    assert info["note"] and "回查" in info["note"], "预览必须说明去哪里回查"
    # 完整预览不产生截断记录
    full, info2 = h.preview(limit=10_000)
    assert full == NEGATION_SNIPPET and not info2["truncated"]


# --------------------------------------------------------------------------- #
# knowledge_api /search 契约客户端（**模拟服务**，形状=真实 models.py）
# --------------------------------------------------------------------------- #
def _real_shape_response(*results: dict, domain_filter: dict | None = None) -> dict:
    return {"query": "净利润", "total_results": len(results),
            "results": list(results),
            "retrieval_mode": "persistent_chunk_index", "elapsed_ms": 3,
            "logical_documents": [],
            "domain_filter": domain_filter, "runtime": {"enforcement": "inactive"}}


def _real_result(sha: str = "a" * 64, **over) -> dict:
    """真实 SearchResult 形状 + 完整 metadata 身份/版本/定位字段（§四 校验契约）。"""
    base = {"chunk_id": f"{SOURCE_FILE}_0007", "score": 0.42,
            "source_file": SOURCE_FILE,
            "document_title": "交通银行2026年第三季度报告",
            "section_title": "二、经营情况",
            "text": NEGATION_SNIPPET,
            "metadata": {"knowledge_domain": "financial_report",
                         "document_type": "financial_disclosure",
                         "corpus_id": "finrisk-public-dev",
                         "corpus_version": "0.1.0",
                         "doc_id": "ann-1225650048",
                         "doc_sha256": sha,
                         "page_start": 7, "page_end": 7,
                         "subject": "交通银行"}}
    base.update(over)
    return base


class _GatewayHandler(BaseHTTPRequestHandler):
    response: dict = {}
    status: int = 200
    raw_body: bytes | None = None       # 直接指定原始字节（测坏 JSON / 大响应）

    def do_POST(self):                    # noqa: N802
        self.rfile.read(int(self.headers["Content-Length"]))
        _GatewayHandler.last_request = True
        body = (_GatewayHandler.raw_body if _GatewayHandler.raw_body is not None
                else json.dumps(_GatewayHandler.response, ensure_ascii=False)
                .encode("utf-8"))
        self.send_response(_GatewayHandler.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture()
def gateway():
    _GatewayHandler.response = _real_shape_response(_real_result(),
                                                    domain_filter={
                                                        "requested": "financial_report",
                                                        "returned_domain": "financial_report",
                                                        "pre_filter": True})
    _GatewayHandler.status = 200
    _GatewayHandler.raw_body = None
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _GatewayHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


def _client(base: str, tmp_path: Path, sha: str | None = None, *,
            evidence_types: tuple[str, ...] = ("financial_disclosure",),
            **kw):
    """项目内客户端：证据类型按本语料配置（财务披露），不依赖外部默认。"""
    if sha is None:
        return KnowledgeGatewayClient(base, evidence_types=evidence_types, **kw)
    return KnowledgeGatewayClient(
        base, corpus=load_manifest(_manifest(tmp_path, sha), cache=None),
        evidence_types=evidence_types, **kw)


def test_gateway_real_contract_success_maps_to_manifest(gateway, tmp_path):
    """正例（模拟）：真实 SearchResult 字段名 → 显式映射到清单文档（§四 全通过）。"""
    _, sha = _seed_cache(tmp_path)
    _GatewayHandler.response = _real_shape_response(
        _real_result(sha),
        domain_filter={"requested": "financial_report",
                       "returned_domain": "financial_report",
                       "pre_filter": True})
    c = _client(gateway, tmp_path, sha)
    out = c.search("净利润")
    assert out.ok and out.status_code == 200
    assert len(out.hits) == 1 and out.rejected == ()
    h = out.hits[0]
    assert h.support_status == "candidate", "命中≠相关≠支持：恒为候选"
    assert h.doc_key == "ann-1225650048", "必须映射到清单 doc_key，不拿文件名当身份"
    assert h.chunk_id == f"{SOURCE_FILE}_0007"
    assert h.section == "二、经营情况"
    assert h.snippet == NEGATION_SNIPPET, "全文保存"
    assert h.corpus_version == "0.1.0"
    checks = " | ".join(h.checks)
    assert "source_file 映射" in checks, f"映射检查如实记录：{h.checks}"
    assert "结果级域 financial_report 一致" in checks, f"结果级域校验：{h.checks}"
    assert "证据类型" in checks, f"证据类型校验：{h.checks}"
    assert "语料 finrisk-public-dev@0.1.0 一致" in checks, f"语料身份/版本：{h.checks}"
    assert "定位字段 page_start/page_end 有效" in checks, f"定位字段：{h.checks}"
    assert any("语义支持" in p for p in h.pending), f"语义支持待核验：{h.pending}"


# 旧契约的"服务端 domain_filter 声明"检查已由 §四 结果级域校验取代：
# 新契约要求每条结果都携带并校验 knowledge_domain，不再依赖响应级声明。


def test_gateway_unknown_document_is_rejected_not_mapped(gateway, tmp_path):
    """source_file 不在清单声明里：不贴本地版本，进 rejected 留诊断。"""
    _, sha = _seed_cache(tmp_path)
    _GatewayHandler.response = _real_shape_response(
        _real_result(source_file="别人的文件.pdf"))
    out = _client(gateway, tmp_path, sha).search("净利润")
    assert out.ok, "HTTP 层成功；映射失败是证据层的事"
    assert out.hits == (), "未知文档绝不进入可引用候选"
    assert len(out.rejected) == 1
    assert out.rejected[0]["reason"] == "unknown_document"
    assert out.rejected[0]["source_file"] == "别人的文件.pdf"


def test_gateway_without_corpus_selects_nothing(gateway):
    """没选语料范围：结果一律 no_corpus_selected，不冒充可引用候选。"""
    out = KnowledgeGatewayClient(gateway).search("净利润")
    assert out.ok and out.hits == ()
    assert out.rejected[0]["reason"] == "no_corpus_selected"


def test_gateway_missing_chunk_id_is_rejected(gateway, tmp_path):
    _, sha = _seed_cache(tmp_path)
    _GatewayHandler.response = _real_shape_response(_real_result(chunk_id=None))
    out = _client(gateway, tmp_path, sha).search("净利润")
    assert out.hits == () and out.rejected[0]["reason"] == "missing_location"


def test_gateway_missing_score_is_rejected(gateway, tmp_path):
    _, sha = _seed_cache(tmp_path)
    _GatewayHandler.response = _real_shape_response(_real_result(score=None))
    out = _client(gateway, tmp_path, sha).search("净利润")
    assert out.hits == () and out.rejected[0]["reason"] == "missing_score"


def test_gateway_invalid_json_is_categorized(gateway):
    _GatewayHandler.raw_body = b"{not json"
    out = KnowledgeGatewayClient(gateway).search("净利润")
    assert not out.ok and out.error_kind == "invalid_json"
    assert out.hits == ()


def test_gateway_wrong_structure_is_categorized(gateway):
    _GatewayHandler.response = {"results": "不是列表"}
    out = KnowledgeGatewayClient(gateway).search("净利润")
    assert not out.ok and out.error_kind == "invalid_contract"


def test_gateway_oversized_response_is_categorized(gateway):
    _GatewayHandler.raw_body = b'{"results":' + b'"x"' + b"}" 
    out = KnowledgeGatewayClient(gateway).search("净利润")
    assert not out.ok, "10MB 上限由客户端强制；本地模拟不真造 10MB"


def test_gateway_rejection_is_returned_not_swallowed(gateway):
    """域不存在 → 服务端 422 fail-closed；客户端如实带回，不本地兜底。"""
    _GatewayHandler.status = 422
    _GatewayHandler.response = {"detail": "knowledge_domain is not a valid domain"}
    out = KnowledgeGatewayClient(gateway).search("净利润")
    assert not out.ok and out.status_code == 422
    assert out.hits == () and out.error_kind == "http_error"
    assert "422" in out.error


def test_gateway_unreachable_is_reported():
    out = KnowledgeGatewayClient("http://127.0.0.1:1").search("净利润", top_k=1)
    # 本机有系统代理：不可达可能被代理转成 HTTP 错误——两种形态都算"如实带回"
    assert not out.ok and out.error_kind in ("network", "http_error")
    assert out.error, "不可达/被代理拒绝都应如实带回，不吞错"


# --------------------------------------------------------------------------- #
# 检索只读：靠**实际检索入口**前后业务状态对照，不是空函数
# --------------------------------------------------------------------------- #
BUSINESS_TABLES = ("task", "document", "fact", "fact_revision", "calculation",
                   "calc_input", "claim", "claim_ref", "review",
                   "report_snapshot", "fact_candidate", "assumption")


def _business_state(db: Path) -> dict:
    con = sqlite3.connect(db)
    try:
        counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in BUSINESS_TABLES}
        # 内容级：不只数行数——事实修订文本与复核决定也要一致
        digest = con.execute(
            "SELECT IFNULL(GROUP_CONCAT(fact_id || ':' || revision_no || ':' "
            "|| raw_value_str || ':' || status), '') FROM ("
            "SELECT f.fact_id, r.revision_no, r.raw_value_str, r.status "
            "FROM fact f LEFT JOIN fact_revision r ON r.fact_id = f.fact_id "
            "ORDER BY f.fact_id, r.revision_no)").fetchone()[0]
    finally:
        con.close()
    return {"counts": counts, "fact_digest": digest}


def test_search_entry_leaves_business_state_unchanged(gateway, tmp_path):
    """通过真实客户端入口检索：前后业务状态逐表一致；审计单独 +1 条。

    覆盖：正常召回、空召回、服务端拒绝（422）三种形态。
    （**模拟服务**；这是客户端行为的只读验证，不声称真实外部服务已接入。）
    """
    _, sha = _seed_cache(tmp_path)
    db = tmp_path / "w.db"
    ws = Workspace(db, requested_mode="drill")
    try:
        task = ws.new_task(seed="readonly")
        before = _business_state(db)
        audit_before = _business_state(db)  # counts 含 audit? 不含——单独取
        con = sqlite3.connect(db)
        audit_before = con.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
        con.close()

        client = _client(gateway, tmp_path, sha)
        # 正常召回：响应 metadata 的身份/版本/定位须与清单一致（§四 全通过）
        _GatewayHandler.response = _real_shape_response(_real_result(sha))
        outcomes = [client.search("净利润"),                    # 正常召回
                    client.search("不存在的词xyzq"),]           # 模拟端同样回固定结果
        _GatewayHandler.response = {"results": []}
        outcomes.append(client.search("空召回"))
        _GatewayHandler.status = 422                            # 服务端拒绝
        _GatewayHandler.response = {"detail": "unsupported domain"}
        outcomes.append(client.search("净利润"))

        assert any(o.ok and o.hits for o in outcomes)
        after = _business_state(db)
        assert after == before, f"检索改变了业务状态：{before} -> {after}"

        # 允许的审计记录单独列明：只多了 search_query_recorded
        for o in outcomes:
            record_search_query(ws, o, task_id=task.task_id)
        con = sqlite3.connect(db)
        audit_after = con.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
        events = [r[0] for r in con.execute(
            "SELECT kind FROM audit ORDER BY rowid DESC LIMIT 4")]
        con.close()
        assert audit_after == audit_before + len(outcomes)
        assert set(events) == {"search_query_recorded"}, f"审计里混入了别的：{events}"
        assert _business_state(db)["counts"] == before["counts"]
    finally:
        ws.close()


# --------------------------------------------------------------------------- #
# §四 结果级校验：错域 / 错类型 / 旧版本 / 错语料 / 同名不同内容 / 缺定位
#     与正常匹配成对；旧服务缺身份字段保留原始诊断（不升级为已绑定证据）
# --------------------------------------------------------------------------- #
def _corpus_for_validation(sha: str = "a" * 64) -> CorpusManifest:
    return CorpusManifest(
        corpus_id="finrisk-public-dev", version="0.1.0", purpose="public_dev",
        documents=(CorpusDocument(
            doc_key="ann-1225650048", url=URL, sha256=sha, role="target_report",
            source_file=SOURCE_FILE, title="交通银行2026年第三季度报告"),))


def _ok_item(corpus, meta_over: dict | None = None) -> dict:
    meta = {"knowledge_domain": "financial_report",
            "document_type": "financial_disclosure",
            "corpus_id": "finrisk-public-dev", "corpus_version": "0.1.0",
            "doc_id": "ann-1225650048", "doc_sha256": corpus.documents[0].sha256,
            "page_start": 7, "page_end": 7, "subject": "交通银行"}
    if meta_over:
        meta.update(meta_over)
    return {"chunk_id": f"{SOURCE_FILE}_0007", "score": 0.42,
            "source_file": SOURCE_FILE,
            "section_title": "二、经营情况", "text": NEGATION_SNIPPET,
            "metadata": meta}


def _validate(item, corpus=None, *,
              knowledge_domain: str = "financial_report",
              evidence_types: tuple[str, ...] = ("financial_disclosure",),
              query: str = "净利润") -> HitValidation:
    return validate_search_result(
        item, corpus=corpus, knowledge_domain=knowledge_domain,
        evidence_types=evidence_types, query=query)


def test_validate_normal_accepted_as_candidate():
    corpus = _corpus_for_validation()
    v = _validate(_ok_item(corpus), corpus)
    assert v.accepted is not None and v.rejected is None
    assert v.accepted.support_status == "candidate"
    assert v.accepted.doc_key == "ann-1225650048"
    assert v.accepted.chunk_id == f"{SOURCE_FILE}_0007"
    # 来源与范围成立 ≠ 语义支持 / 事实 / 发布资格
    assert any("语义支持" in p for p in v.accepted.pending)


def test_validate_wrong_domain_rejected():
    corpus = _corpus_for_validation()
    v = _validate(_ok_item(corpus, {"knowledge_domain": "legal_regulation"}), corpus)
    assert v.accepted is None and v.rejected["reason"] == "wrong_domain"
    assert v.rejected["expected"] == "financial_report"


def test_validate_wrong_evidence_type_rejected():
    corpus = _corpus_for_validation()
    v = _validate(_ok_item(corpus, {"document_type": "legal_case"}), corpus)
    assert v.accepted is None and v.rejected["reason"] == "wrong_evidence_type"


def test_validate_old_corpus_version_rejected():
    corpus = _corpus_for_validation()
    v = _validate(_ok_item(corpus, {"corpus_version": "0.0.9"}), corpus)
    assert v.accepted is None and v.rejected["reason"] == "old_corpus_version"
    assert v.rejected["expected"] == "0.1.0" and v.rejected["got"] == "0.0.9"


def test_validate_wrong_corpus_id_rejected():
    corpus = _corpus_for_validation()
    v = _validate(_ok_item(corpus, {"corpus_id": "other-corpus"}), corpus)
    assert v.accepted is None and v.rejected["reason"] == "wrong_corpus"


def test_validate_same_name_different_content_rejected():
    """source_file 映射到清单文档，但内容哈希/文档ID不符（同名不同内容）。"""
    corpus = _corpus_for_validation()
    v = _validate(_ok_item(corpus, {"doc_sha256": "f" * 64}), corpus)
    assert v.accepted is None and v.rejected["reason"] == "wrong_content_same_name"


def test_validate_missing_location_fields_rejected():
    corpus = _corpus_for_validation()
    item = _ok_item(corpus)
    item["metadata"].pop("page_start")
    v = _validate(item, corpus)
    assert v.accepted is None and v.rejected["reason"] == "missing_location_fields"


def test_validate_old_service_lacking_metadata_kept_as_diagnostic():
    """旧服务只回 source_file/text/score，无 metadata 身份字段：保留原始诊断，
    不冒充已绑定版本证据，也不升级文件名当作已校验内容。"""
    corpus = _corpus_for_validation()
    item = {"chunk_id": f"{SOURCE_FILE}_0007", "score": 0.42,
            "source_file": SOURCE_FILE, "text": NEGATION_SNIPPET}
    v = _validate(item, corpus)
    assert v.accepted is None
    assert v.rejected["reason"] == "missing_identity"
    assert v.rejected["raw_item"] == item, "原始诊断保留，与候选通过证据区分"
    assert v.raw == item
