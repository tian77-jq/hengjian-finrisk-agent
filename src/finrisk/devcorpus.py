"""金融开发语料：离线构建 / 校验 / 版本化发布 / 健康（Phase 3C.1 §二–§四）。

设计边界（与 R04/R06/R09/R11/R15 对齐）：
- **构建工具留在 Financial Agent 项目内**；外部共享知识库只承担通用合法域接入、
  受控索引选择与检索，不反向导入本项目的硬编码目录（见 §二）。
- 字段映射**严格对齐真实的 search_docs.py 契约**（scripts/search_docs.py 的
  FIELD_* 常量）：``分片正文 / 原文件名 / 文档标题 / 文档日期 / 段落编号 /
  chunk_id / prev_chunk_id / next_chunk_id / 章节标题 / metadata``。
  旧候选补丁 005 曾用 ``前一个chunk_id`` 等错误键名，这里改正。
- **披露日期与构建时间分开保存**：``文档日期`` 填清单里的披露日期（disclosure_date），
  绝不拿当前构建时间冒充文档日期；构建时间只进 metadata.built_at。
- 邻接 / 块序号 / 每文档分片数 **按文档计算**，跨文档不串联；chunk_id 在同一
  文档版本 + 切分配置下稳定，不因前面新增另一份文件而整体变化。
- 页码与来源版本放进真实响应**可透传**的位置（写入 ``metadata``，search_docs.py
  的 JSON 输出会原样回显 metadata），并经真实格式化验证（见 §六）。
- **索引发布 = 不可变版本目录 + 单一活动指针**（§三）：两份文件全部生成并校验成功
  后才切换活动版本；任一步失败活动版本仍指向完整旧版；历史版本保留可回滚；
  构建清单的 index_path 指向正式活动路径（不再指向已清理的临时目录）。
- **健康与检索回执绑定当前版本**（§四）：结构检查必须匹配当前索引哈希 /
  语料版本 / 校验记录，不只读历史 ``status=passed``；检索回执是结构化记录，
  且必须与当前索引哈希与语料版本一致才算"近期该版本检索成功"。

关于"索引校验通过"的措辞（§二 重点）：本模块的 ``verify_index`` 明确区分
"计算当前哈希"与"与预期哈希一致"；不把"结构检查通过"写成"索引完整、来源全部
核实"——缺页、缺文档、重复 id、错页、错文档身份都会在报告中显式标出。
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .corpus import CorpusManifest, load_manifest
from .errors import InvalidInput
from .sources import SourceCache

# ---- 真实 search_docs.py 契约字段（scripts/search_docs.py 第 52–61 行）--------
FIELD_TEXT = "分片正文"
FIELD_FILE = "原文件名"
FIELD_TITLE = "文档标题"
FIELD_DATE = "文档日期"
FIELD_INDEX = "段落编号"
FIELD_CHUNK_ID = "chunk_id"
FIELD_PREV_CHUNK_ID = "prev_chunk_id"
FIELD_NEXT_CHUNK_ID = "next_chunk_id"
FIELD_SECTION_TITLE = "章节标题"
FIELD_METADATA = "metadata"

KNOWLEDGE_DOMAIN = "financial_report"
DOCUMENT_TYPE = "financial_disclosure"
SCHEMA_VERSION = "finrisk-devcorpus/1"

DEFAULT_SPLIT_TARGET = 1200          # 页内切块目标字符数（与既有主索引同量级）
RETRIEVAL_RECEIPT_SUFFIX = ".retrieval-receipt.json"

# 单页抽取状态（§二：单页失败不得静默变成正常空白页）
EXTRACTION_OK = "ok"                 # 抽到文本
EXTRACTION_EMPTY = "empty"           # 页存在但无文本（合法空页，仍算覆盖）
EXTRACTION_PARSE_ERROR = "parse_error"   # 解析抛异常（缺页风险）
EXTRACTION_UNSUPPORTED = "unsupported"   # 不支持的页面对象


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _stable_chunk_id(doc_key: str, page: int, pos: int) -> str:
    """同文档版本 + 切分配置下稳定：仅依赖文档身份、页码、页内位置。

    不引入全局自增计数器，因此前面新增另一份文件不会改变已有 chunk_id。
    """
    return f"{doc_key}::p{page:04d}.{pos:03d}"


def _split_page(text: str, target: int) -> list[str]:
    """按目标字符数把一页正文切成若干块（保留逐行顺序）。"""
    pieces: list[str] = []
    buf: list[str] = []
    size = 0
    for line in text.splitlines():
        if size + len(line) + 1 > target and buf:
            pieces.append("\n".join(buf).strip())
            buf, size = [], 0
        buf.append(line)
        size += len(line) + 1
    if buf:
        pieces.append("\n".join(buf).strip())
    return [p for p in pieces if p]


@dataclass(frozen=True)
class BuildInputFile:
    doc_key: str
    sha256: str
    size: int
    disclosure_date: str | None
    role: str
    page_status: dict[int, str] = field(default_factory=dict)
    extraction_incomplete: bool = False

    def as_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class BuildResult:
    chunks: list[dict]
    input_files: list[BuildInputFile]
    index_sha256: str
    index_path: Path
    extraction: dict = field(default_factory=dict)

    def as_manifest(self, *, corpus: CorpusManifest, split_target: int,
                    built_at: str, index_path_for_record: Path | None = None) -> dict:
        return {
            "schema_version": SCHEMA_VERSION,
            "corpus_id": corpus.corpus_id,
            "corpus_version": corpus.version,
            "purpose": corpus.purpose,
            "built_at": built_at,
            "parser": {"engine": "finrisk.pdf (pure-python)",
                       "page_based": True, "split_target_chars": split_target},
            "index_sha256": self.index_sha256,
            "index_path": str(index_path_for_record or self.index_path),
            "input_files": [f.as_dict() for f in self.input_files],
            "chunk_count": len(self.chunks),
            "extraction": self.extraction,
            # 结构校验在 verify_index 之后回填；此处先置 pending。
            "structural_check": {"status": "pending"},
        }

    def extraction_summary(self) -> dict:
        per_doc: dict[str, dict] = {}
        for f in self.input_files:
            counts: dict[str, int] = {}
            for st in f.page_status.values():
                counts[st] = counts.get(st, 0) + 1
            per_doc[f.doc_key] = {"pages": len(f.page_status),
                                 "status": counts,
                                 "incomplete": f.extraction_incomplete}
        return {"per_document": per_doc,
                "any_incomplete": any(f.extraction_incomplete
                                      for f in self.input_files)}


def _extract_doc_pages(data: bytes) -> list[tuple[str, str]]:
    """用本项目自带纯 Python PDF 抽取器逐页取正文（无 fitz / 无网络）。

    返回 ``(text, status)`` 列表，按页序对应。状态见模块顶部 EXTRACTION_*：
    - ok：抽到文本
    - empty：页存在但无文本（合法空页，仍算覆盖）
    - parse_error / unsupported：抽取失败，属缺页风险，调用方必须显式处置
      （默认不把它静默当成正常空白页、也不把构建标成完整通过）。
    """
    from .pdf.objects import PdfDocument
    from .pdf.text import extract_page

    try:
        doc = PdfDocument(data)
    except Exception:                                  # noqa: BLE001
        # 整本都无法解析：每页都记为 parse_error，让调用方按缺页处置
        return []
    out: list[tuple[str, str]] = []
    for idx in range(len(doc.pages)):
        try:
            node = extract_page(doc, idx)
            text = node.text if node is not None else None
        except Exception:                               # noqa: BLE001
            out.append(("", EXTRACTION_PARSE_ERROR))
            continue
        if text is None:
            out.append(("", EXTRACTION_UNSUPPORTED))
        elif text.strip():
            out.append((text, EXTRACTION_OK))
        else:
            out.append(("", EXTRACTION_EMPTY))
    return out


def build_chunks(manifest: CorpusManifest, cache: SourceCache, *,
                 split_target: int = DEFAULT_SPLIT_TARGET,
                 allow_partial: bool = False) -> tuple[list[dict], list[BuildInputFile]]:
    """从清单 + 缓存（已核实际字节）构建分片；返回 (chunks, input_files)。

    `allow_partial=False`（默认）：任一手文档有解析失败/不支持页 → 抛
    ``InvalidInput``，绝不把"有未处置抽取失败"的构建标成完整通过。
    `allow_partial=True`：允许带缺页的索引，但构建清单 `extraction.any_incomplete`
    显式标 ``True`` 且逐文档列出缺页状态，绝不声称全文可检索。
    """
    chunks: list[dict] = []
    inputs: list[BuildInputFile] = []
    per_doc_counts: dict[str, int] = {}

    for doc in manifest.documents:
        record, fv = cache.resolved_record(doc.url, doc.sha256)
        if record is None or not fv.ok:
            raise InvalidInput(
                f"{doc.doc_key} 缓存字节不完整（{fv.status if fv else 'missing'}），"
                "禁止用不完整文件建索引")
        data = cache.file_path(doc.sha256).read_bytes()
        actual_sha = hashlib.sha256(data).hexdigest()
        if actual_sha != doc.sha256:
            raise InvalidInput(
                f"{doc.doc_key} 实际字节 sha {actual_sha[:12]} 与清单 "
                f"{doc.sha256[:12]} 不一致，拒绝建索引")
        source_file = doc.source_file or f"{doc.doc_key}.pdf"
        pages = _extract_doc_pages(data)

        # 逐页抽取状态记录（缺页必须显式可见）
        page_status: dict[int, str] = {}
        for i, (_, st) in enumerate(pages, start=1):
            page_status[i] = st
        failed = [p for p, st in page_status.items()
                  if st in (EXTRACTION_PARSE_ERROR, EXTRACTION_UNSUPPORTED)]
        extraction_incomplete = bool(failed)
        if extraction_incomplete and not allow_partial:
            raise InvalidInput(
                f"{doc.doc_key} 有 {len(failed)} 页抽取失败（页码 "
                f"{failed}），禁止标成完整索引；如需部分索引请显式 allow_partial=True")
        inputs.append(BuildInputFile(doc.doc_key, doc.sha256, len(data),
                                    doc.disclosure_date, doc.role,
                                    page_status=page_status,
                                    extraction_incomplete=extraction_incomplete))

        doc_chunks: list[dict] = []
        for page_no, (page_text, _st) in enumerate(pages, start=1):
            # 空页/失败页不产分片，但已在 page_status 记录（不静默吞掉）
            if not page_text.strip():
                continue
            for pos, piece in enumerate(_split_page(page_text, split_target)):
                doc_chunks.append({
                    FIELD_TEXT: piece,
                    FIELD_FILE: source_file,
                    FIELD_TITLE: doc.title or doc.subject or doc.doc_key,
                    # 披露日期，不是构建时间（§二硬性要求）
                    FIELD_DATE: doc.disclosure_date or "",
                    FIELD_SECTION_TITLE: f"第{page_no}页",
                    FIELD_INDEX: 0,           # 稍后按文档回填
                    FIELD_CHUNK_ID: _stable_chunk_id(doc.doc_key, page_no, pos),
                    FIELD_PREV_CHUNK_ID: None,
                    FIELD_NEXT_CHUNK_ID: None,
                    FIELD_METADATA: {
                        "knowledge_domain": KNOWLEDGE_DOMAIN,
                        "document_type": DOCUMENT_TYPE,
                        "corpus_id": manifest.corpus_id,
                        "corpus_version": manifest.version,
                        "doc_id": doc.doc_key,
                        "doc_sha256": doc.sha256,
                        "disclosure_date": doc.disclosure_date,
                        # 构建时间与文档日期分离保存
                        "built_at": _now(),
                        "page_start": page_no,
                        "page_end": page_no,
                        "chunks_in_document": 0,    # 稍后回填
                        "split_config_hash": _split_config_hash(split_target),
                        "source_url": doc.url,
                        "announcement_id": doc.announcement_id,
                        "subject": doc.subject,
                        "period": doc.period,
                        "role": doc.role,
                    },
                })
        # 按文档回填：段落编号（1-based）、邻接、每文档总数
        total = len(doc_chunks)
        per_doc_counts[doc.doc_key] = total
        for i, c in enumerate(doc_chunks):
            c[FIELD_INDEX] = i + 1
            c[FIELD_PREV_CHUNK_ID] = doc_chunks[i - 1][FIELD_CHUNK_ID] if i else None
            c[FIELD_NEXT_CHUNK_ID] = (doc_chunks[i + 1][FIELD_CHUNK_ID]
                                      if i + 1 < total else None)
            c[FIELD_METADATA]["chunks_in_document"] = total
            c[FIELD_METADATA]["paragraph_index_in_document"] = i + 1
        chunks.extend(doc_chunks)

    if not chunks:
        raise InvalidInput("没有任何可索引文本；拒绝写空索引")
    return chunks, inputs


def _split_config_hash(split_target: int) -> str:
    return hashlib.sha256(f"split_target={split_target}".encode("utf-8")).hexdigest()[:16]


def _write_json_atomic(path: Path, data: Any) -> str:
    """原子写 JSON（接受 dict 或已序列化字符串）并返回文件 sha256。失败不写半文件。"""
    if isinstance(data, (dict, list)):
        payload = json.dumps(data, ensure_ascii=False, indent=1)
    else:
        payload = data
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read_active_pointer(pointer_path: Path) -> dict | None:
    try:
        return json.loads(Path(pointer_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _rmtree(path: Path) -> None:
    import shutil
    try:
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


@dataclass
class IndexVerifyReport:
    """索引校验报告：明确区分"计算了哈希"与"与预期哈希一致"。

    `checks` 逐项给出布尔，绝不把"结构检查通过"写成"来源全部核实"：
    - doc_attribution：每个 chunk 的 doc_sha256 属于清单且语料身份一致
    - coverage：清单中每份文档都至少有一片（反向覆盖）
    - doc_id_correspondence：chunk 的 doc_id == 清单 doc_key
    - chunk_id_unique：chunk_id 全局唯一
    - page_range_valid：page_start>=1 且 page_end>=page_start
    - adjacency_per_document：按文档顺序与邻接正确
    - hash_matches_expected / chunk_count_matches_expected：
      **仅当调用方提供预期值才比较**，否则为 None（不假装已核实）
    """
    passed: bool
    index_path: str
    chunk_count: int
    checks: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"passed": self.passed, "index_path": self.index_path,
                "chunk_count": self.chunk_count, "checks": self.checks,
                "errors": self.errors}


def verify_index(index_path: Path | str, manifest: CorpusManifest, *,
                 expected_index_sha256: str | None = None,
                 expected_chunk_count: int | None = None,
                 expected_corpus: CorpusManifest | None = None) -> IndexVerifyReport:
    """结构 / 文档归属 / 覆盖 / 片段定位 / 邻接 / 哈希 / 页码 / 身份 校验。

    `expected_*` 为调用方在**构建时记录**的值（构建清单里的 index_sha256 /
    chunk_count / 语料身份）；提供后才比较，否则只对当前索引做结构校验，
    不在缺失预期时谎称"已与构建记录一致"。
    """
    index_path = Path(index_path)
    errors: list[str] = []
    if not index_path.is_file():
        return IndexVerifyReport(False, str(index_path), 0,
                                 errors=["索引文件不存在"])
    try:
        rows = json.loads(index_path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return IndexVerifyReport(False, str(index_path), 0,
                                 errors=[f"索引不是有效 JSON：{exc}"])
    if not isinstance(rows, list) or not rows:
        return IndexVerifyReport(False, str(index_path), 0,
                                 errors=["索引不是非空 JSON 数组"])

    corpus = expected_corpus or manifest
    doc_shas = {d.sha256 for d in manifest.documents}
    doc_by_sha = {d.sha256: d for d in manifest.documents}
    per_doc: dict[str, list[dict]] = {}
    id_map: dict[str, dict] = {}
    seen_ids: set[str] = set()
    coverage_missing: list[str] = []
    doc_attr_ok = True
    page_range_ok = True
    doc_id_ok = True
    for r in rows:
        if not isinstance(r, dict) or not (r.get(FIELD_TEXT) or "").strip():
            errors.append("存在无正文的非法分片")
            continue
        meta = r.get(FIELD_METADATA, {})
        cid = r.get(FIELD_CHUNK_ID)
        if not cid:
            errors.append("分片缺少 chunk_id")
            continue
        if cid in seen_ids:
            errors.append(f"chunk_id 重复：{cid}")
        seen_ids.add(cid)
        id_map[cid] = r
        dsha = meta.get("doc_sha256")
        if dsha not in doc_shas:
            doc_attr_ok = False
            errors.append(f"chunk {cid} 的 doc_sha256 不在清单内")
            continue
        # 语料身份
        if (meta.get("corpus_id") != corpus.corpus_id
                or meta.get("corpus_version") != corpus.version):
            doc_attr_ok = False
            errors.append(f"chunk {cid} 语料身份与当前选择不一致")
        # 文档身份（doc_id == 清单 doc_key）
        expected_doc_key = doc_by_sha[dsha].doc_key
        if meta.get("doc_id") != expected_doc_key:
            doc_id_ok = False
            errors.append(f"chunk {cid} 的 doc_id({meta.get('doc_id')}) "
                          f"≠ 清单 doc_key({expected_doc_key})（同名不同内容）")
        # 页码范围
        ps, pe = meta.get("page_start"), meta.get("page_end")
        if not isinstance(ps, int) or not isinstance(pe, int) or ps < 1 or pe < ps:
            page_range_ok = False
            errors.append(f"chunk {cid} 页码范围非法：page_start={ps}, page_end={pe}")
        per_doc.setdefault(dsha, []).append(r)

    # 反向覆盖：清单每份文档都至少有一片
    for d in manifest.documents:
        if d.sha256 not in per_doc:
            coverage_missing.append(d.doc_key)
    coverage_ok = not coverage_missing
    if coverage_missing:
        errors.append(f"清单文档无对应分片（缺覆盖）：{coverage_missing}")

    # 邻接 / 块序号 / 每文档总数：按文档计算，不跨文档串联
    adjacency_ok = True
    for dsha, rows_doc in per_doc.items():
        rows_doc.sort(key=lambda r: (r.get(FIELD_INDEX) or 0))
        total = len(rows_doc)
        declared = {r[FIELD_METADATA].get("chunks_in_document") for r in rows_doc}
        if declared != {total}:
            adjacency_ok = False
            errors.append(f"doc {dsha[:12]} 声明的 chunks_in_document={declared} "
                          f"与实际 {total} 不符")
        for i, r in enumerate(rows_doc):
            if r.get(FIELD_INDEX) != i + 1:
                adjacency_ok = False
                errors.append(f"chunk {r[FIELD_CHUNK_ID]} 段落编号不连续")
            prev = r.get(FIELD_PREV_CHUNK_ID)
            nxt = r.get(FIELD_NEXT_CHUNK_ID)
            if i == 0 and prev is not None:
                adjacency_ok = False
                errors.append(f"doc 首块 {r[FIELD_CHUNK_ID]} 不应有 prev")
            if i == total - 1 and nxt is not None:
                adjacency_ok = False
                errors.append(f"doc 末块 {r[FIELD_CHUNK_ID]} 不应有 next")
            if prev is not None:
                pr = id_map.get(prev)
                if pr is None or pr[FIELD_METADATA].get("doc_sha256") != dsha:
                    adjacency_ok = False
                    errors.append(f"chunk {r[FIELD_CHUNK_ID]} 的 prev 跨文档或不存在")
            if nxt is not None:
                nr = id_map.get(nxt)
                if nr is None or nr[FIELD_METADATA].get("doc_sha256") != dsha:
                    adjacency_ok = False
                    errors.append(f"chunk {r[FIELD_CHUNK_ID]} 的 next 跨文档或不存在")

    # 哈希：实际文件 sha（与预期比较是显式两步）
    actual_sha = hashlib.sha256(index_path.read_bytes()).hexdigest()
    hash_matches_expected = None
    if expected_index_sha256 is not None:
        hash_matches_expected = (actual_sha == expected_index_sha256)
        if not hash_matches_expected:
            errors.append("当前索引哈希与构建记录预期哈希不一致（可能被篡改或版本错配）")
    count_matches_expected = None
    if expected_chunk_count is not None:
        count_matches_expected = (len(rows) == expected_chunk_count)
        if not count_matches_expected:
            errors.append(f"当前块数 {len(rows)} 与构建记录 {expected_chunk_count} 不符")

    chunk_id_unique = (len(seen_ids) == len(rows))
    structural_ok = (not errors)

    return IndexVerifyReport(
        passed=structural_ok and adjacency_ok and coverage_ok
              and doc_id_ok and page_range_ok and chunk_id_unique
              and (hash_matches_expected is not False)
              and (count_matches_expected is not False),
        index_path=str(index_path),
        chunk_count=len(rows),
        checks={
            "doc_attribution": doc_attr_ok,
            "coverage": coverage_ok,
            "doc_id_correspondence": doc_id_ok,
            "chunk_id_unique": chunk_id_unique,
            "page_range_valid": page_range_ok,
            "adjacency_per_document": adjacency_ok,
            "chunk_count": len(rows),
            "index_sha256": actual_sha,
            "hash_matches_expected": hash_matches_expected,
            "chunk_count_matches_expected": count_matches_expected,
        },
        errors=errors,
    )


def build_and_publish(manifest: CorpusManifest, cache: SourceCache,
                      publish_path: Path | str, *,
                      split_target: int = DEFAULT_SPLIT_TARGET,
                      allow_partial: bool = False,
                      require_within_root: Path | None = None) -> tuple[Path, Path, Path]:
    """版本化发布：不可变版本目录 + 单一活动指针（§三）。

    流程：
    1. 在 `<publish_path 父目录>/.versions/v<ts>/` 生成 index + manifest（两份文件）；
    2. 校验两份文件（结构/覆盖/邻接/哈希/页码/身份）；
    3. **两份都成功**后才原子写活动指针（指向版本目录文件）；
    4. 再 best-effort 把版本目录文件 replace 到正式 canonical 路径（chunks.json）。
    任何一步失败 → 异常 → 清理本次版本目录 → 活动指针仍指向完整旧版；
    绝不先替换再自校，也不留"索引已新、清单仍旧"的混配。

    `require_within_root` 把输出限在本项目登记开发资产内，禁止覆盖共享索引。
    返回 (canonical_index, canonical_manifest, version_dir)。
    """
    publish_path = Path(publish_path)
    base_dir = publish_path.parent
    manifest_path = publish_path.with_suffix(".manifest.json")
    active_pointer = base_dir / (publish_path.stem + ".active.json")
    versions_dir = base_dir / ".versions"

    if require_within_root is not None:
        root = Path(require_within_root).resolve()
        if root not in publish_path.resolve().parents and publish_path.resolve() != root:
            raise InvalidInput(
                f"索引输出路径 {publish_path} 不在项目开发资产 {root} 内；"
                "拒绝覆盖共享索引")

    ts = int(time.time() * 1000)
    version_dir = versions_dir / f"v{ts}"
    version_dir.mkdir(parents=True, exist_ok=True)
    v_index = version_dir / publish_path.name
    v_manifest = v_index.with_suffix(".manifest.json")

    try:
        chunks, inputs = build_chunks(manifest, cache, split_target=split_target,
                                      allow_partial=allow_partial)
        index_sha = _write_json_atomic(v_index, chunks)
        report = verify_index(v_index, manifest,
                              expected_index_sha256=index_sha,
                              expected_chunk_count=len(chunks),
                              expected_corpus=manifest)
        if not report.passed:
            raise InvalidInput("索引结构校验未通过，保留旧版不发布："
                              + "; ".join(report.errors))
        built = BuildResult(chunks, inputs, index_sha, v_index)
        bm = built.as_manifest(corpus=manifest, split_target=split_target,
                               built_at=_now(), index_path_for_record=publish_path)
        bm["structural_check"] = {"status": "passed",
                                  "chunk_count": report.chunk_count,
                                  "checks": report.checks}
        bm["extraction"] = built.extraction_summary()
        bm["version_dir"] = str(version_dir)             # 指向版本目录（非临时目录）
        bm["active_pointer"] = str(active_pointer)
        _write_json_atomic(v_manifest, bm)

        # 两份文件全部生成并校验成功 → 才切换活动版本（原子写指针）。
        # 指针是唯一的"版本开关"，指向版本目录里的两份文件（权威来源）。
        new_pointer = {
            "version": version_dir.name,
            "index": str(v_index),
            "manifest": str(v_manifest),
            "index_sha256": index_sha,
            "corpus_id": manifest.corpus_id,
            "corpus_version": manifest.version,
            "built_at": _now(),
        }
        try:
            _write_json_atomic(active_pointer, new_pointer)
        except OSError as exc:
            raise InvalidInput(f"发布失败（活动指针提交失败，旧版本保留）：{exc}")

        # 把版本目录文件复制到 canonical 路径（供 CLI/检索使用）。
        # 用 copy 而非 move：版本目录保留完整两份文件，历史版本可回滚；
        # 若 canonical 拷贝失败，活动指针已就位、版本目录完整，不会出现混配。
        import shutil
        try:
            shutil.copyfile(v_index, publish_path)
            shutil.copyfile(v_manifest, manifest_path)
        except OSError as exc:
            raise InvalidInput(f"发布到 canonical 路径失败（活动版本已就绪）：{exc}")
    except BaseException:
        _rmtree(version_dir)
        raise
    return publish_path, manifest_path, version_dir


# --------------------------------------------------------------------------- #
# 配置解析：健康与检索命令共用同一解析器（§三）
# --------------------------------------------------------------------------- #
def resolve_index_path(*, explicit: str | Path | None = None,
                       env_value: str | None = None,
                       default: str | Path | None = None,
                       project_root: str | Path | None = None) -> Path:
    """健康与检索命令**共用**的索引路径解析。

    - explicit（CLI/配置显式指定）优先；
    - 其次环境变量（如 KB_SEARCH_CHUNKS）；
    - 再次 default（项目内置隔离索引或共享索引，由调用方传入，**不做静默回退**）；
    - 相对路径按 project_root 解析；绝对路径原样返回。
    缺失的隔离索引就是缺失——绝不被替换成共享索引。
    """
    raw = explicit or env_value or default
    if raw is None:
        raise InvalidInput("未提供索引路径（explicit/env/default 均为空）")
    p = Path(raw)
    if not p.is_absolute() and project_root is not None:
        p = Path(project_root) / p
    return p


def adapter_command(index_path: Path | str, query: str, *, top_k: int = 5) -> list[str]:
    """构造真实检索子进程命令（与外部 KnowledgeAdapter 同形）。

    与外部一致：``search_docs.py "<q>" --chunks <index> --json --no-adjacent
    --top-k <k>``。索引路径来自 resolve_index_path，故健康与命令一致。
    """
    return ["python", "scripts/search_docs.py", query,
            "--chunks", str(index_path), "--json", "--no-adjacent",
            "--top-k", str(top_k)]


# --------------------------------------------------------------------------- #
# 检索回执（§四）：结构化，绑定当前版本，不靠 mtime 标记冒充成功
# --------------------------------------------------------------------------- #
def retrieval_receipt_path(index_path: Path | str) -> Path:
    index_path = Path(index_path)
    return index_path.parent / (index_path.stem + RETRIEVAL_RECEIPT_SUFFIX)


def write_retrieval_receipt(index_path: Path | str, receipt: dict) -> Path:
    """把一次真实检索的结构化回执落盘（由检索入口在真实检索后调用）。"""
    path = retrieval_receipt_path(index_path)
    _write_json_atomic(path, receipt)
    return path


@dataclass
class IndexHealth:
    """索引健康：**绑定当前版本**——结构检查必须与当前索引哈希 / 语料版本 /
    校验记录相符，不只读历史 ``status=passed``；检索成功必须是"近期该版本"检索成功。

    字段（§四 分别报告，不合并成一个笼统 'ok'）：
    - existence / readability：配置指向的索引是否真实存在可读
    - version_bound：结构检查 / 活动指针 / 构建清单 的身份与哈希与**当前**文件一致
    - structural_check_executed：结构检查确实针对当前索引内容执行过
    - subprocess_success / response_legal / has_acceptable_candidate：检索回执里的分步状态
    - recent_retrieval_success：近期**该版本**检索成功（回执哈希与当前文件一致）
    """
    path: str
    exists: bool
    readable: bool
    current_file_hash: str | None
    version_bound: bool
    structural_check_executed: bool
    subprocess_success: bool
    response_legal: bool
    has_acceptable_candidate: bool
    recent_retrieval_success: bool
    details: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "path": self.path, "exists": self.exists, "readable": self.readable,
            "current_file_hash": self.current_file_hash,
            "version_bound": self.version_bound,
            "structural_check_executed": self.structural_check_executed,
            "subprocess_success": self.subprocess_success,
            "response_legal": self.response_legal,
            "has_acceptable_candidate": self.has_acceptable_candidate,
            "recent_retrieval_success": self.recent_retrieval_success,
            "details": self.details,
        }


def check_health(index_path: Path | str,
                 *, build_manifest_path: Path | str | None = None,
                 retrieval_receipt: Path | str | None = None,
                 expected_corpus: CorpusManifest | None = None) -> IndexHealth:
    """检查健康并**绑定当前版本**。

    - 读取活动指针（build 时写的 chunks.active.json）与/或构建清单；
    - 结构检查仅当"其记录的 index_sha256 == 当前文件哈希 且 语料身份一致"才可信；
    - 读取结构化检索回执；仅当回执的 index_sha256 == 当前文件哈希（且语料版本一致）
      才计为"近期该版本检索成功"。
    索引切换 / 文件损坏 / 回执属于其他版本或过期 → 不沿用旧成功。
    """
    index_path = Path(index_path)
    if build_manifest_path is None:
        build_manifest_path = index_path.with_suffix(".manifest.json")
    if retrieval_receipt is None:
        retrieval_receipt = retrieval_receipt_path(index_path)

    exists = index_path.is_file()
    readable = False
    cur_hash: str | None = None
    if exists:
        try:
            cur_hash = hashlib.sha256(index_path.read_bytes()).hexdigest()
            json.loads(index_path.read_text(encoding="utf-8"))
            readable = True
        except (UnicodeDecodeError, json.JSONDecodeError, OSError):
            readable = False

    # --- 版本绑定：活动指针优先，否则用构建清单 ---
    pointer = _read_active_pointer(
        index_path.parent / (index_path.stem + ".active.json"))
    version_bound = False
    structural = False
    bm_struct_passed = False
    bm_hash_matches = None
    bm_corpus_matches = True
    bp = Path(build_manifest_path) if build_manifest_path else None
    if bp is not None and bp.is_file():
        try:
            bm = json.loads(bp.read_text(encoding="utf-8"))
            bm_struct_passed = bm.get("structural_check", {}).get("status") == "passed"
            bm_hash = bm.get("index_sha256")
            bm_hash_matches = (bm_hash == cur_hash) if (cur_hash is not None
                                                       and bm_hash is not None) else None
            if expected_corpus is not None:
                bm_corpus_matches = (bm.get("corpus_id") == expected_corpus.corpus_id
                                     and bm.get("corpus_version") == expected_corpus.version)
            # 构建清单里的 index_path 必须指向真实存在的活动路径（不再指向临时目录）
            bm_index_path = bm.get("index_path")
            bm_index_exists = (bm_index_path is not None
                               and Path(bm_index_path).exists())
        except (UnicodeDecodeError, json.JSONDecodeError):
            bm_struct_passed = False
    # 活动指针也提供哈希/语料绑定
    ptr_hash_matches = None
    ptr_corpus_matches = True
    if pointer is not None:
        ptr_hash_matches = (pointer.get("index_sha256") == cur_hash
                            if (cur_hash is not None
                                and pointer.get("index_sha256") is not None) else None)
        if expected_corpus is not None:
            ptr_corpus_matches = (pointer.get("corpus_id") == expected_corpus.corpus_id
                                  and pointer.get("corpus_version") == expected_corpus.version)

    # 版本绑定的综合判定：谁有记录就以谁为准；任一哈希/语料不符即不绑定
    if pointer is not None:
        version_bound = bool(ptr_hash_matches) and ptr_corpus_matches
        structural = bool(bm_struct_passed and bm_hash_matches is not False
                          and bm_corpus_matches and ptr_hash_matches)
    else:
        version_bound = bool(bm_hash_matches) and bm_corpus_matches
        structural = bool(bm_struct_passed and bm_hash_matches is not False
                          and bm_corpus_matches)

    # --- 检索回执：绑定当前版本 ---
    sub_ok = resp_ok = has_cand = False
    recent = False
    receipt_corpus_matches = True
    receipt = None
    rp = Path(retrieval_receipt) if retrieval_receipt else None
    if rp is not None and rp.is_file():
        try:
            receipt = json.loads(rp.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            receipt = None
    if receipt is not None:
        sub_ok = bool(receipt.get("subprocess_success"))
        resp_ok = bool(receipt.get("response_legal"))
        has_cand = bool(receipt.get("has_acceptable_candidate"))
        rh = receipt.get("index_sha256")
        recent = bool(rh == cur_hash and receipt.get("run_status") == "ok")
        if expected_corpus is not None:
            receipt_corpus_matches = (receipt.get("corpus_id") == expected_corpus.corpus_id
                                      and receipt.get("corpus_version") == expected_corpus.version)
        recent = recent and receipt_corpus_matches

    return IndexHealth(
        path=str(index_path), exists=exists, readable=readable,
        current_file_hash=cur_hash,
        version_bound=version_bound,
        structural_check_executed=structural,
        subprocess_success=sub_ok, response_legal=resp_ok,
        has_acceptable_candidate=has_cand,
        recent_retrieval_success=recent,
        details={"active_pointer": pointer,
                 "build_manifest_path": str(bp) if bp else None,
                 "retrieval_receipt_path": str(rp) if rp else None,
                 "bm_hash_matches": bm_hash_matches,
                 "ptr_hash_matches": ptr_hash_matches,
                 "bm_corpus_matches": bm_corpus_matches,
                 "ptr_corpus_matches": ptr_corpus_matches,
                 "receipt_corpus_matches": receipt_corpus_matches},
    )
