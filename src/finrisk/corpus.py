"""公开开发语料与检索适配（Phase 3B §三/§四）。

三条边界，防砼智销旧错重演：

1. **命中 ≠ 相关 ≠ 支持**：检索返回的每一条都只是**候选证据**
   （`support_status="candidate"`）；来源身份、过滤与可定位性由代码保证，
   语义支持必须另行核验，未核验就留在 `pending` 里。
2. **检索不得改变业务状态**：本模块只读，不确认事实、不改金额、
   不给任何东西发布资格。
3. **语料有用途与版本**：公开开发语料（`public_dev`）与未来的赛事资料
   （`competition`）用用途标记区分；清单绑定文档 sha256，防止清单与缓存漂移。

关于 AI-Knowledge-Base2（2026-11-06 只读核对 + 3B.1 沿调用链复核，未修改其代码）：
- `KnowledgeDomain` 是硬编码 Literal（7 个域，**无金融/财报域**）；检索后按
  `metadata.knowledge_domain` / `document_type` 硬过滤（fail-closed）；
- 调用链：HTTP `/search` → `KnowledgeAdapter` → 子进程 `scripts/search_docs.py`
  → 固定加载脚本工程根下的 `index/chunks.json`。`KNOWLEDGE_BASE_ROOT`/
  `SEARCH_SCRIPT` 决定脚本与根位置；`INDEX_FILE` 只影响 `/health`（且仅在
  root=="/data" 分支），**不影响真实检索读取的索引**——见 external_changes/ 审计；
- knowledge_api **没有入库端点**；接入金融域必须改外部受保护代码——按任务书
  停在**外部变更检查点**，本模块只做：语料清单、候选证据契约、
  `/search` 契约客户端（fail-closed、只按真实契约字段解析）。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .errors import InvalidInput

#: 用途标记。公开开发语料与赛事资料分开；切换不是改名，是换清单。
CORPUS_PURPOSES = ("public_dev", "competition_test", "competition")

#: 资料用途：目标报告 / 对照材料 / 参考资料（监管解释等）。
DOCUMENT_ROLES = ("target_report", "comparison", "reference")

#: 候选证据上已知的核验状态；`candidate` 恒定，其余是**已完成**的核验项。
SUPPORT_CANDIDATE = "candidate"


@dataclass(frozen=True)
class CorpusDocument:
    """语料清单里的一份资料：绑定一手来源与内容哈希。

    `source_file` 是**映射规则**，不是服务端返回：当这份文档未来被离线入库到
    外部索引时，其 chunk 行的"原文件名"（SearchResult.source_file）应等于该值；
    客户端只依据这个显式声明把检索结果映射回清单文档，不做模糊猜测。
    """

    doc_key: str                    # 本项目内稳定标识，如 ann-1225650048
    url: str                        # 一手来源 URL（= 来源缓存的 url_key）
    sha256: str
    role: str                       # DOCUMENT_ROLES 之一
    title: str | None = None
    subject: str | None = None      # 报告主体（公司）
    period: str | None = None       # 报告期间，如 2026Q3
    announcement_id: str | None = None
    disclosure_date: str | None = None
    source_file: str | None = None  # 外部索引中的原文件名（入库后映射用）

    def __post_init__(self) -> None:
        if self.role not in DOCUMENT_ROLES:
            raise InvalidInput(f"未知资料用途：{self.role!r}（应为 {DOCUMENT_ROLES}）")
        if not self.url or not self.sha256:
            raise InvalidInput("语料文档必须绑定一手来源 URL 与内容 sha256")


@dataclass(frozen=True)
class CorpusManifest:
    """一个语料范围：版本 + 用途 + 文档清单。"""

    corpus_id: str
    version: str
    purpose: str
    documents: tuple[CorpusDocument, ...]

    def __post_init__(self) -> None:
        if self.purpose not in CORPUS_PURPOSES:
            raise InvalidInput(f"未知语料用途：{self.purpose!r}（应为 {CORPUS_PURPOSES}）")
        urls = [d.url for d in self.documents]
        if len(urls) != len(set(urls)):
            raise InvalidInput("语料清单里同一 URL 出现多次；同一来源只能登记一份")
        keys = [d.doc_key for d in self.documents]
        if len(keys) != len(set(keys)):
            raise InvalidInput("语料清单 doc_key 重复")
        declared = [norm_source_file(d.source_file) for d in self.documents
                    if d.source_file]
        if len(declared) != len(set(declared)):
            raise InvalidInput("语料清单 source_file 声明重复；同一外部文件名"
                               "无法唯一映射回清单文档")

    def describe(self) -> dict:
        return {"corpus_id": self.corpus_id, "version": self.version,
                "purpose": self.purpose, "documents": len(self.documents),
                "roles": sorted({d.role for d in self.documents})}


def load_manifest(path: str | Path, *, cache=None) -> CorpusManifest:
    """加载并校验语料清单。给 `cache` 时做两层核对（共用同一字节校验路径）：

    1. 按清单 sha256 在缓存历史里解析**内容版本**——URL 后来出现新版本时，
       旧清单仍定位到保留的旧字节，而不是"只看 URL 最新记录"；
    2. 核对该版本记录的**实际文件字节**（存在、大小、SHA-256 都要匹配），
       元数据一致但文件被替换/损坏 → 拒绝。
    """
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    docs = tuple(CorpusDocument(**d) for d in raw.get("documents", []))
    manifest = CorpusManifest(corpus_id=raw.get("corpus_id", ""),
                              version=raw.get("version", ""),
                              purpose=raw.get("purpose", ""), documents=docs)
    if cache is not None:
        for doc in manifest.documents:
            record, fv = cache.resolved_record(doc.url, doc.sha256)
            if record is None:
                raise InvalidInput(
                    f"{doc.doc_key} 清单绑定的内容版本（sha {doc.sha256[:12]}）"
                    f"在来源缓存里不存在：{doc.url}")
            if not record.verified:
                raise InvalidInput(f"{doc.doc_key} 的来源未通过 PDF 验证：{doc.url}")
            if not fv.ok:
                raise InvalidInput(
                    f"{doc.doc_key} 的缓存文件字节完整性校验失败（{fv.status}，"
                    f"实际 sha256={fv.actual_sha256 or '文件不存在'}）："
                    "清单与实际字节漂移，禁止作为已验证文档使用")
    return manifest


# --------------------------------------------------------------------------- #
# 候选证据：检索结果进入业务前的唯一形态
# --------------------------------------------------------------------------- #
def norm_source_file(name: str | None) -> str:
    """外部索引"原文件名"的归一化：分隔符与大小写不参与身份区分。"""
    return str(name or "").replace("\\", "/").strip().casefold()


@dataclass(frozen=True)
class CorpusHit:
    """一条检索命中。**只是候选**：来源可定位由代码保证，语义支持待核验。

    `snippet` 保存**完整原文片段**（不截断）——否定、单位、期间、例外条款
    必须可回查。界面短预览用 `preview()` 单独生成并标明截断。
    """

    corpus_id: str
    corpus_version: str
    query: str
    filters: dict
    doc_key: str
    chunk_id: str
    snippet: str                     # 完整片段原文，永不截断
    score: float | None = None
    page: int | None = None
    section: str | None = None
    support_status: str = SUPPORT_CANDIDATE
    checks: tuple[str, ...] = ()     # **实际执行且通过**的检查，逐条写明
    pending: tuple[str, ...] = ()    # 未完成的核验，逐条写明缺什么

    def __post_init__(self) -> None:
        if self.support_status != SUPPORT_CANDIDATE:
            raise InvalidInput(
                "检索结果只能是候选证据；支持/采信必须来自另行的人工或获准 AI 审阅")
        if not self.chunk_id or not self.doc_key:
            raise InvalidInput("候选证据必须可定位：doc_key 与 chunk_id 不可缺")

    def preview(self, limit: int = 300) -> tuple[str, dict]:
        """界面短预览：单独生成、标明截断；**不替换全文**，回查永远用 snippet。"""
        if limit <= 0 or len(self.snippet) <= limit:
            return self.snippet, {"truncated": False,
                                  "original_chars": len(self.snippet)}
        kept = self.snippet[:limit]
        info = {"truncated": True, "original_chars": len(self.snippet),
                "kept_chars": limit, "tail_preserved": False,
                "note": "预览头部截断；否定/单位/期间/例外可能在被截部分，"
                        "回查必须用完整 snippet"}
        return kept + f"…（预览截断，省略 {len(self.snippet) - limit} 字）", info

    def as_dict(self) -> dict:
        d = dict(self.__dict__)
        d["filters"] = dict(self.filters)
        d["checks"] = list(self.checks)
        d["pending"] = list(self.pending)
        return d


def record_search_query(ws, outcome: "SearchOutcome", *,
                        task_id: str | None = None) -> None:
    """把一次检索**只记进审计**：不创建事实、不改结论、不给发布资格。

    审计事件与业务状态变化分开列——检索的"只读"由状态前后对照测试证明
    （tests/integration/test_corpus_contract.py），不由本函数声明。
    """
    ws.audit.write("search_query_recorded", task_id=task_id, payload={
        "request_url": outcome.request_url, "query": outcome.payload.get("query"),
        "ok": outcome.ok, "status_code": outcome.status_code,
        "hits": len(outcome.hits), "rejected": len(outcome.rejected),
        "error": outcome.error, "executed": False,
        "note": "仅记录检索行为；检索本身不改变任何业务状态"})


# --------------------------------------------------------------------------- #
# 结果级校验：域 / 证据类型 / 文档身份 / 内容版本 / 定位（Phase 3C §四）
# --------------------------------------------------------------------------- #
#: 结果级校验专用拒绝原因（在 REJECT_REASONS 之外）
RESULT_REJECT_REASONS = ("unknown_document", "no_corpus_selected", "missing_location",
                         "missing_identity", "wrong_domain", "wrong_evidence_type",
                         "wrong_corpus", "old_corpus_version",
                         "wrong_content_same_name", "missing_location_fields")


@dataclass(frozen=True)
class HitValidation:
    """一条真实 SearchResult 的校验结果：要么成为候选证据，要么带原因拒绝。"""
    accepted: "CorpusHit | None"
    rejected: dict | None            # {reason, detail, ...}
    raw: dict


def _map_source_file(corpus, source_file: str | None):
    if corpus is None:
        return None
    mapping = {norm_source_file(d.source_file): d for d in corpus.documents
               if d.source_file}
    return mapping.get(norm_source_file(source_file))


def validate_search_result(item: dict, *, corpus: "CorpusManifest | None",
                           knowledge_domain: str,
                           evidence_types: tuple[str, ...],
                           query: str = "") -> "HitValidation":
    """把一条真实 SearchResult 校验成候选证据或拒绝项（§四）。

    校验顺序即"首错责任层"：形状 → 映射 → 结果级域 → 证据类型 → 语料身份/版本
    → 文档身份（同名不同内容）→ 定位字段。任何一项不符都进 rejected（带原因与
    原始诊断），绝不拿文件名升级为已绑定版本的证据。

    support_status 恒为 candidate：来源与范围成立 ≠ 语义支持 / 事实 / 发布资格。
    旧服务缺 metadata 身份字段时保留原始诊断（raw_item），与候选通过证据区分。
    """
    if not isinstance(item, dict):
        return HitValidation(None, {"reason": "invalid_result",
                                   "detail": repr(item)[:160]}, item)
    chunk_id = str(item.get("chunk_id") or "")
    score = item.get("score")
    text = item.get("text")
    if not isinstance(score, (int, float)):
        return HitValidation(None, {"reason": "missing_score", "chunk_id": chunk_id}, item)
    if not isinstance(text, str) or not text.strip():
        return HitValidation(None, {"reason": "invalid_result", "chunk_id": chunk_id}, item)
    source_file = item.get("source_file")
    doc = _map_source_file(corpus, source_file)
    if doc is None:
        return HitValidation(None, {"reason": ("no_corpus_selected" if corpus is None
                                              else "unknown_document"),
                                   "source_file": source_file, "chunk_id": chunk_id}, item)
    if not chunk_id:
        return HitValidation(None, {"reason": "missing_location",
                                   "source_file": source_file,
                                   "detail": "chunk_id 缺失，片段不可定位"}, item)
    meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    # 旧服务可能缺 metadata 身份字段：保留原始诊断，区别于候选通过证据
    if not meta:
        return HitValidation(None, {"reason": "missing_identity",
                                   "detail": "结果无 metadata，无法校验身份/版本",
                                   "raw_item": item}, item)
    # 结果级域
    if meta.get("knowledge_domain") != knowledge_domain:
        return HitValidation(None, {"reason": "wrong_domain",
                                   "expected": knowledge_domain,
                                   "got": meta.get("knowledge_domain")}, item)
    # 证据类型
    dtype = meta.get("document_type")
    if dtype not in evidence_types:
        return HitValidation(None, {"reason": "wrong_evidence_type",
                                   "expected": list(evidence_types), "got": dtype}, item)
    # 语料身份 + 版本
    if meta.get("corpus_id") != corpus.corpus_id:
        return HitValidation(None, {"reason": "wrong_corpus",
                                   "expected": corpus.corpus_id,
                                   "got": meta.get("corpus_id")}, item)
    if meta.get("corpus_version") != corpus.version:
        return HitValidation(None, {"reason": "old_corpus_version",
                                   "expected": corpus.version,
                                   "got": meta.get("corpus_version")}, item)
    # 文档身份（同名不同内容）
    if meta.get("doc_id") != doc.doc_key or meta.get("doc_sha256") != doc.sha256:
        return HitValidation(None, {
            "reason": "wrong_content_same_name",
            "detail": "source_file 映射到清单文档，但内容哈希/文档ID不符（同名不同内容）"},
            item)
    # 定位字段
    ps, pe = meta.get("page_start"), meta.get("page_end")
    if not isinstance(ps, int) or not isinstance(pe, int):
        return HitValidation(None, {"reason": "missing_location_fields",
                                   "detail": "page_start/page_end 缺失或类型错误"}, item)
    hit = CorpusHit(
        corpus_id=corpus.corpus_id, corpus_version=corpus.version, query=query,
        filters={"knowledge_domain": knowledge_domain,
                 "evidence_types": list(evidence_types)},
        doc_key=doc.doc_key, chunk_id=chunk_id, snippet=text,
        score=float(score), page=(ps if ps == pe else None),
        section=item.get("section_title"),
        checks=(f"source_file 映射 {source_file!r} → 清单文档 {doc.doc_key}",
                f"结果级域 {knowledge_domain} 一致",
                f"证据类型 {dtype} 在允许范围 {list(evidence_types)}",
                f"文档身份 doc_sha256 与清单一致",
                f"语料 {corpus.corpus_id}@{corpus.version} 一致",
                f"定位字段 page_start/page_end 有效（{ps}–{pe}）"),
        pending=("语义支持：命中≠相关≠支持具体断言（须另行核验，"
                 "来源/范围成立不自动确认语义支持）",))
    return HitValidation(hit, None, item)


# --------------------------------------------------------------------------- #
# knowledge_api /search 契约客户端（fail-closed，不做本地绕过）
# --------------------------------------------------------------------------- #
#: 契约版本：按 AI-Knowledge-Base2 services/knowledge_api/app/models.py 的
#: SearchRequest / SearchResponse / SearchResult 冻结（2026-11-06 只读核对）。
#: SearchResult 字段：chunk_id / score / source_file / document_title /
#: section_title / text / metadata。字段不足之处（无内容哈希、无页码、
#: 无语料范围参数）作为契约缺口如实记录，不伪造。
CONTRACT_VERSION = "kb-knowledge-api-search-v1"

#: 响应体大小上限：超过按 response_too_large 失败，不解析。
RESPONSE_MAX_BYTES = 10 * 1024 * 1024

#: 拒绝原因类别（诊断用，逐条给出，不留"成功空结果"）：
#: unknown_document / no_corpus_selected / missing_location /
#: missing_score / invalid_result
REJECT_REASONS = ("unknown_document", "no_corpus_selected", "missing_location",
                  "missing_score", "invalid_result")


@dataclass(frozen=True)
class SearchOutcome:
    """一次检索请求的**如实**结果：被拒/失败也要把原因带回来。

    `hits` 只包含**成功映射到当前清单文档**的可引用候选；
    `rejected` 是逐条诊断（原因类别 + 身份信息），不混进 hits。
    """

    request_url: str
    payload: dict
    ok: bool
    status_code: int | None
    hits: tuple[CorpusHit, ...] = ()
    rejected: tuple[dict, ...] = ()
    error: str | None = None
    error_kind: str | None = None    # invalid_json | invalid_contract |
                                     # response_too_large | http_error | network
    raw: dict | None = None


class KnowledgeGatewayClient:
    """AI-Knowledge-Base2 `POST /search` 的只读客户端（按真实契约解析）。

    - 域名与证据类型**如实发出**；服务端拒了就是拒了，本客户端不做本地
      关键词兜底、不换接口绕过 Gateway——那正是任务书禁止的旁路。
    - **语料范围不发给服务端**：当前外部契约只有 knowledge_domain 过滤，
      没有"只检索某清单"的参数——所以**不得声称服务端完成了语料范围过滤**，
      这一层只能由客户端做 source_file 映射（checks/pending 如实区分）。
    - 结果只有显式映射回清单文档（source_file 声明匹配）才进入 `hits`；
      未知文档、缺定位、缺分数进 `rejected`，带原因类别。
    - 当前外部契约没有金融域，真实调用预期 fail-closed；失败原样记录。
    """

    def __init__(self, base_url: str, *, corpus: CorpusManifest | None = None,
                 knowledge_domain: str = "financial_report",
                 evidence_types: tuple[str, ...] = ("financial_disclosure",),
                 timeout: float = 10.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.corpus = corpus
        self.knowledge_domain = knowledge_domain
        self.evidence_types = tuple(evidence_types)
        self.timeout = timeout

    def search(self, query: str, *, top_k: int = 5) -> SearchOutcome:
        if not query.strip():
            raise InvalidInput("检索词不能为空")
        payload = {"query": query, "knowledge_domain": self.knowledge_domain,
                   "evidence_types": list(self.evidence_types),
                   "top_k": max(1, min(int(top_k), 10))}
        url = f"{self.base_url}/search"
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status = resp.status
                body = resp.read(RESPONSE_MAX_BYTES + 1)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:500]
            return SearchOutcome(url, payload, ok=False, status_code=exc.code,
                                 error=f"HTTP {exc.code}：{detail}",
                                 error_kind="http_error")
        except (urllib.error.URLError, OSError) as exc:
            return SearchOutcome(url, payload, ok=False, status_code=None,
                                 error=f"{type(exc).__name__}: {exc}",
                                 error_kind="network")
        if len(body) > RESPONSE_MAX_BYTES:
            return SearchOutcome(url, payload, ok=False, status_code=status,
                                 error=f"响应体超过 {RESPONSE_MAX_BYTES} 字节，拒绝解析",
                                 error_kind="response_too_large")
        try:
            raw = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return SearchOutcome(url, payload, ok=False, status_code=status,
                                 error=f"响应不是有效 JSON：{exc}",
                                 error_kind="invalid_json")
        if (not isinstance(raw, dict)
                or not isinstance(raw.get("results"), list)):
            return SearchOutcome(url, payload, ok=False, status_code=status,
                                 error="响应结构不符合 SearchResponse 契约"
                                       "（缺 results 或类型不对）",
                                 error_kind="invalid_contract", raw=raw)
        hits, rejected = self._to_hits(query, raw)
        return SearchOutcome(url, payload, ok=True, status_code=status,
                             hits=hits, rejected=rejected, raw=raw)

    # -- 契约解析与清单映射 ---------------------------------------------------
    def _mapping(self) -> dict[str, "CorpusDocument"]:
        """source_file（归一化）→ 清单文档。只认清单里的**显式声明**。"""
        if self.corpus is None:
            return {}
        return {norm_source_file(d.source_file): d for d in self.corpus.documents
                if d.source_file}

    def _to_hits(self, query: str, raw: dict
                 ) -> tuple[tuple[CorpusHit, ...], tuple[dict, ...]]:
        """真实 SearchResult 字段 → 候选证据；每条经结果级校验（§四）。

        - 校验通过才成为候选证据，且 support_status 恒为 candidate；
        - 任何一项不符（域/类型/版本/身份/定位）进 rejected 带原因诊断，
          绝不把本地清单版本贴到未验证归属的结果，也不以文件名升级为已绑定版本。
        """
        hits: list[CorpusHit] = []
        rejected: list[dict] = []
        for item in raw.get("results", []) or []:
            v = validate_search_result(
                item, corpus=self.corpus,
                knowledge_domain=self.knowledge_domain,
                evidence_types=self.evidence_types, query=query)
            if v.accepted is not None:
                hits.append(v.accepted)
            elif v.rejected is not None:
                rejected.append(v.rejected)
        return tuple(hits), tuple(rejected)
