"""候选检索入口（Phase 3C.1 §一）：真实清单 + 缓存 → 已发布隔离索引 → 候选 search
子进程 → 原始 JSON → 共用结果校验 → candidate / rejected → 原文定位。

与"模拟 HTTP 网关"的区别（§一 明确边界）：
- 这里跑的是**真实子进程**（候选 search_docs.py），不是经 HTTP 服务包装后宣称
  "知识网关已接入"；本入口就是候选 CLI 接入，HTTP 服务接入另行取证。
- 使用**显式**的解释器 / 候选脚本 / 索引版本，不靠测试侧偷偷换参数。
- 保存实际命令、返回码、stdout、stderr、输入清单哈希、索引哈希及接受/拒绝原因；
  子进程失败、无效响应或来源不符，不写成功回执。
- 保持 Runtime Gate 原有行为：本地无租户上下文时如实记录 enforcement=inactive，
  不描述成"已验证权限隔离"。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import devcorpus
from .corpus import (CorpusManifest, load_manifest, validate_search_result)
from .errors import InvalidInput
from .sources import SourceCache


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def candidate_search_command(python: str, script: Path, index_path: Path,
                             query: str, *, top_k: int = 5) -> list[str]:
    """构造候选检索子进程命令（显式解释器/脚本/索引，便于取证与复现）。"""
    return [python, str(script), query, "--chunks", str(index_path),
            "--json", "--no-adjacent", "--top-k", str(top_k)]


# 事前冻结的规范化规则（Submission v0.3 §三）：只删除所有 Unicode 空白字符，
# 不做大小写折叠、全半角转换、标点归一或截断。比较对象必须是**完整**片段。
WS_NORMALIZATION_RULE = "strip-all-unicode-whitespace-v1"


def _norm_ws(s: str) -> str:
    """按 WS_NORMALIZATION_RULE 规范化：去所有 Unicode 空白；不截断、不改字符。"""
    return "".join(str(s).split())


@dataclass(frozen=True)
class SnippetLocationCheck:
    """完整命中片段 → 原始页文本的**来源定位**比较（纯函数，可独立单测）。

    边界（R11）：本检查只证明"片段能在该页原文中找到"，**不**证明片段语义上
    支持任何财务结论；语义支持须另行核验，统一由 support_status 标为 candidate
    或由人工复核判定。
    """
    snippet_normalized: str
    page_text_normalized: str

    def checks(self) -> dict:
        return {
            "snippet_nonempty": bool(self.snippet_normalized),
            "page_text_nonempty": bool(self.page_text_normalized),
            "full_snippet_in_page": bool(self.snippet_normalized)
            and self.snippet_normalized in self.page_text_normalized,
        }

    def ok(self) -> bool:
        """三项独立断言全真才通过：空片段、空页文本、以及完整片段（非前缀）匹配。"""
        return all(self.checks().values())


@dataclass
class CandidateRetrievalRun:
    """一次候选检索的完整证据链（§一：命令/返回码/stdout/stderr/哈希/接受拒绝）。"""
    run_id: str
    query: str
    command: list[str]
    python: str
    script: str
    index_path: str
    manifest_path: str
    returncode: int
    stdout: str
    stderr: str
    manifest_sha256: str
    index_sha256: str
    parse_ok: bool
    elapsed_ms: float
    accepted: list[dict] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    receipt: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class SourceTrace:
    doc_sha256: str
    source_file: str | None
    page: int | None
    pdf_path: str | None
    sha_matches: bool = False
    page_text_found: bool = False
    snippet_checked: str = ""
    match_checks: dict = field(default_factory=dict)
    normalization_rule: str = WS_NORMALIZATION_RULE
    # 只做来源定位；语义支持一律未核验，不因片段能回原文而升级。
    semantic_support: str = "unverified"

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def trace_hit_to_source(doc_sha256: str, page: int | None, snippet: str,
                        *, cache: SourceCache | None = None) -> SourceTrace:
    """把命中片段回追溯加到原始 PDF：doc_sha256 → 原始文件 → 抽该页 →
    **完整**命中片段（按 WS_NORMALIZATION_RULE 规范化，不截断）必须出现在该页。

    Submission v0.3 §三 修复：旧实现只取规范化片段前 40 字符做子串比较，
    "前 40 字符相同、后文被篡改"与"空片段"都会假通过。现改为完整片段比较，
    并把每项断言单独留痕（match_checks）。
    注意：page_text_found 仅表示**来源可定位**，semantic_support 固定
    'unverified'；片段回得到原文 ≠ 片段支持待发布的财务结论（R11）。
    """
    trace = SourceTrace(doc_sha256=doc_sha256, source_file=None, page=page,
                       pdf_path=None)
    if cache is not None:
        pdf = cache.file_path(doc_sha256)
        trace.sha_matches = cache._sha_exists(doc_sha256) if hasattr(cache, "_sha_exists") else pdf.is_file()
    else:
        pdf = (Path("var/sources/files") / doc_sha256[:2] / f"{doc_sha256}.pdf")
        trace.sha_matches = pdf.is_file()
    trace.pdf_path = str(pdf) if pdf.is_file() else None
    if not pdf.is_file() or page is None:
        return trace
    from .pdf.objects import PdfDocument
    from .pdf.text import extract_page
    data = pdf.read_bytes()
    trace.sha_matches = (hashlib.sha256(data).hexdigest() == doc_sha256)
    doc = PdfDocument(data)
    if 1 <= page <= len(doc.pages):
        page_text = extract_page(doc, page - 1).text or ""
        # 完整片段比较：规范化后整段（不截断）必须是页文本的子串。
        full_snippet = _norm_ws(snippet)
        check = SnippetLocationCheck(full_snippet, _norm_ws(page_text))
        trace.page_text_found = check.ok()
        trace.snippet_checked = full_snippet
        trace.match_checks = check.checks()
    return trace


def run_candidate_retrieval(query: str, *, manifest_path: Path | str,
                            index_path: Path | str, search_script: Path | str,
                            cache: SourceCache | None = None,
                            python: str | None = None, top_k: int = 5,
                            corpus: CorpusManifest | None = None,
                            timeout: float = 300.0,
                            write_receipt: bool = True) -> CandidateRetrievalRun:
    """跑一次真实候选检索并把每条结果经共用校验（validate_search_result）分流。

    返回完整证据链；子进程失败/无效响应/无可接受候选都如实写进 errors 与回执，
    **不**伪造成功回执。
    """
    manifest_path = Path(manifest_path)
    index_path = Path(index_path)
    search_script = Path(search_script)
    python = python or sys.executable

    if not manifest_path.is_file():
        raise InvalidInput(f"语料清单不存在：{manifest_path}")
    if not index_path.is_file():
        raise InvalidInput(f"隔离索引不存在：{index_path}")
    if not search_script.is_file():
        raise InvalidInput(f"候选检索脚本不存在：{search_script}")

    manifest_sha = _sha256_file(manifest_path)
    index_sha = _sha256_file(index_path)
    if corpus is None:
        corpus = load_manifest(manifest_path, cache=cache)

    cmd = candidate_search_command(python, search_script, index_path, query, top_k=top_k)
    run_id = uuid.uuid4().hex[:12]
    t0 = time.time()
    try:
        # Candidate JSON is UTF-8 on both sides of the pipe, irrespective of locale.
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout,
                              env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    except subprocess.TimeoutExpired as exc:
        elapsed = (time.time() - t0) * 1000
        run = CandidateRetrievalRun(
            run_id=run_id, query=query, command=cmd, python=python,
            script=str(search_script), index_path=str(index_path),
            manifest_path=str(manifest_path), returncode=-1,
            stdout="", stderr=f"subprocess timeout after {timeout}s",
            manifest_sha256=manifest_sha, index_sha256=index_sha,
            parse_ok=False, elapsed_ms=elapsed,
            errors=[f"subprocess_timeout: {exc}"])
        _finalize(run, write_receipt=write_receipt)
        return run
    elapsed = (time.time() - t0) * 1000

    run = CandidateRetrievalRun(
        run_id=run_id, query=query, command=cmd, python=python,
        script=str(search_script), index_path=str(index_path),
        manifest_path=str(manifest_path), returncode=proc.returncode,
        stdout="", stderr=proc.stderr.decode("utf-8", errors="replace"),
        manifest_sha256=manifest_sha, index_sha256=index_sha,
        parse_ok=False, elapsed_ms=elapsed)

    try:
        run.stdout = proc.stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        run.errors.append(f"invalid_encoding: UTF-8 decode failed at byte {exc.start}")
        _finalize(run, write_receipt=write_receipt)
        return run

    if proc.returncode != 0:
        run.errors.append(f"subprocess_failed: returncode={proc.returncode}")
        _finalize(run, write_receipt=write_receipt)
        return run

    try:
        parsed = json.loads(run.stdout)
        run.parse_ok = isinstance(parsed, dict) and isinstance(parsed.get("results"), list)
    except json.JSONDecodeError as exc:
        run.errors.append(f"invalid_json: {exc}")
        _finalize(run, write_receipt=write_receipt)
        return run

    if not run.parse_ok:
        run.errors.append("response_missing_results_list")
        _finalize(run, write_receipt=write_receipt)
        return run

    for item in parsed.get("results", []) or []:
        v = validate_search_result(
            item, corpus=corpus,
            knowledge_domain="financial_report",
            evidence_types=("financial_disclosure",), query=query)
        if v.accepted is not None:
            h = v.accepted
            run.accepted.append({
                "doc_key": h.doc_key, "chunk_id": h.chunk_id, "snippet": h.snippet,
                "page": h.page, "score": h.score, "section": h.section,
                "corpus_id": h.corpus_id, "corpus_version": h.corpus_version,
                "support_status": h.support_status,
                "checks": list(h.checks), "pending": list(h.pending),
            })
        elif v.rejected is not None:
            run.rejected.append(v.rejected)
    if not run.accepted:
        run.errors.append("no_acceptable_candidate")
    _finalize(run, write_receipt=write_receipt)
    return run


def _finalize(run: CandidateRetrievalRun, *, write_receipt: bool) -> None:
    receipt = {
        "run_id": run.run_id,
        "timestamp": devcorpus._now(),
        "query": run.query,
        "index_path": run.index_path,
        "index_sha256": run.index_sha256,
        "manifest_sha256": run.manifest_sha256,
        "script": run.script,
        "command": run.command,
        "subprocess_success": run.returncode == 0,
        "response_legal": run.parse_ok,
        "has_acceptable_candidate": bool(run.accepted),
        "candidates": len(run.accepted),
        "rejected": len(run.rejected),
        "errors": run.errors,
        "run_status": ("ok" if (run.returncode == 0 and run.parse_ok and run.accepted)
                       else "incomplete"),
    }
    # 从 run 里拿不到 corpus 身份，这里用索引文件旁边构建清单补充
    bm_path = Path(run.index_path).with_suffix(".manifest.json")
    if bm_path.is_file():
        try:
            bm = json.loads(bm_path.read_text(encoding="utf-8"))
            receipt["corpus_id"] = bm.get("corpus_id")
            receipt["corpus_version"] = bm.get("corpus_version")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            # 构建清单坏了不能让健康报告假装「身份已核对」：显式记 degraded。
            receipt["manifest_parse_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
    run.receipt = receipt
    if write_receipt:
        try:
            devcorpus.write_retrieval_receipt(run.index_path, receipt)
        except OSError as exc:
            # 回执写失败必须让调用方看见，否则「已留证」是假象。
            err = f"{type(exc).__name__}: {str(exc)[:200]}"
            receipt["receipt_write_error"] = err
            run.errors.append(f"retrieval_receipt_write_failed: {err}")
