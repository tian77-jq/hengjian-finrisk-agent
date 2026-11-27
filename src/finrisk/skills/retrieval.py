"""检索执行器：把 `web_search` / `corpus_search` 两份契约接到**真实通道**。

为什么要单独一层
----------------
工具注册表原先只登记了 schema（`handler=None`），`invoke` 会明确拒绝——
这不是缺陷，是刻意的"没接通就说没接通"。可一旦真要用，就必须有人把
"契约 → 真实进程/真实 HTTP" 这段补上，并且**每次调用都留下可核对的过程证据**，
否则界面上一句"已支持联网检索"就变成了无法复核的承诺。

两条通道的性质完全不同，绝不能混着说
------------------------------------
- `corpus_search`：**本地**子进程检索（`search_docs.py` + 隔离索引），不联网。
  可复现、可断网跑；代价是只有已发布的语料，不是全网。
- `web_search`：**外发**到 DeepSeek 官方检索接口。会真正出网、会产生费用
  （费用本模块**观测不到**，一律 `cost_unobserved`）。返回的是**候选**：
  链接可达不等于内容可信，`semantic_support` 固定 `unreviewed`。

三条硬约束
----------
1. **失败就报失败**。索引缺、脚本缺、返回码非零、JSON 不合格、通道未启用，
   全部走 `status != "ok"` 的分支并把原因写清楚；绝不返回空列表冒充"没有结果"。
2. **不自动重试**。超时与网络错误一律如实返回，外部执行结果未知就说未知。
3. **不升级证据等级**。两条通道的命中都只是 `candidate`；本模块不写库、
   不改任何业务状态、不参与发布闸门。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

CONTRACT = "skill-retrieval-v1"

#: 命中片段的展示长度上限。原文片段本身不截断保存（由索引承担），
#: 这里只是**给人看**的预览，必须显式标注是否被截断。
PREVIEW_CHARS = 300

#: 子进程超时。检索是只读操作，超时即放弃，不排队不重试。
LOCAL_TIMEOUT = 60.0

#: DeepSeek 检索接口单次返回条数上限（服务端契约，超出会被拒）。
WEB_MAX_COUNT = 10

_PAGE = re.compile(r"第\s*(\d+)\s*页")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _clean_query(value: object) -> str:
    query = str(value or "").strip()
    if not query:
        raise ValueError("检索词不能为空")
    if len(query) > 200:
        raise ValueError(f"检索词超长（{len(query)} > 200）")
    return query


# --------------------------------------------------------------------------- #
# 本地语料检索
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class CorpusIndex:
    """一份已发布的隔离索引 + 检索脚本。缺失即不可用，不做任何兜底猜测。"""

    index_path: Path
    script: Path
    manifest_path: Path | None = None
    python: str = sys.executable

    def status(self) -> dict:
        index_ok = self.index_path.is_file()
        script_ok = self.script.is_file()
        info = {
            "kind": "local_corpus",
            "index_path": str(self.index_path),
            "script": str(self.script),
            "index_exists": index_ok,
            "script_exists": script_ok,
            "available": index_ok and script_ok,
        }
        manifest = self.manifest_path or self.index_path.with_suffix(".manifest.json")
        if manifest.is_file():
            try:
                meta = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                meta = {}
            info["corpus_id"] = meta.get("corpus_id")
            info["corpus_version"] = meta.get("corpus_version")
            info["chunk_count"] = meta.get("chunk_count")
        if index_ok:
            info["index_sha256"] = _sha256(self.index_path)
        if not index_ok:
            info["reason"] = "隔离索引文件不存在；本地检索不可用"
        elif not script_ok:
            info["reason"] = "检索脚本不存在；本地检索不可用"
        return info


def _local_hits(query: str, raw: object, *, limit: int) -> list[dict]:
    """把检索脚本的原始输出映射成候选命中。

    字段只做**搬运与截断**，不做语义加工：分数照抄，页码从章节标题里取，
    取不到就是 `None`——宁可显示"页码未知"，也不拿构建序号充当页码。
    """
    if not isinstance(raw, dict) or not isinstance(raw.get("results"), list):
        raise ValueError("检索输出缺少 results 数组")
    hits: list[dict] = []
    for row in raw["results"]:
        if not isinstance(row, dict):
            continue
        text = str(row.get("text") or "")
        excerpt = text[:PREVIEW_CHARS]
        section = str(row.get("section_title") or "")
        page_match = _PAGE.search(section)
        score = row.get("score")
        hits.append({
            "chunk_id": row.get("chunk_id"),
            "source_file": row.get("source_file"),
            "document_title": row.get("document_title"),
            "section": section,
            "page": int(page_match.group(1)) if page_match else None,
            "date": row.get("date"),
            "score": score if isinstance(score, (int, float)) else None,
            "snippet": excerpt,
            "snippet_chars": len(text),
            "snippet_truncated": len(text) > PREVIEW_CHARS,
            # 本地索引能定位到文档与页，但**没有**回溯源 PDF 校验字节身份；
            # 所以这里只能写 candidate，不能写 verified。
            "evidence_status": "candidate",
            "semantic_support": "unreviewed",
            "identity_checked": False,
        })
        if len(hits) >= limit:
            break
    return hits


def corpus_search(index: CorpusIndex, *, write_receipt: bool = False
                  ) -> Callable[[Mapping[str, object]], dict]:
    """返回一个**真实执行**的本地检索执行器。

    `write_receipt=True` 时把每次检索的回执写进索引目录（供取证与复现）；
    服务端按请求调用时保持 False，避免读请求不断在 `var/` 下堆文件。
    """

    def handler(args: Mapping[str, object]) -> dict:
        query = _clean_query(args.get("query"))
        limit = int(args.get("k", 5) or 5)
        if not 1 <= limit <= 20:
            raise ValueError("k 必须在 1–20 之间")
        status = index.status()
        started = time.time()
        if not status["available"]:
            return {"tool": "corpus_search", "status": "unavailable", "query": query,
                    "dispatched": False, "hits": [], "reason": status["reason"],
                    "index": status, "cost": "none"}
        cmd = [index.python, str(index.script), query, "--chunks", str(index.index_path),
               "--json", "--no-adjacent", "--top-k", str(limit)]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=LOCAL_TIMEOUT,
                                  env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        except subprocess.TimeoutExpired:
            return {"tool": "corpus_search", "status": "timeout", "query": query,
                    "dispatched": True, "hits": [], "command": cmd,
                    "elapsed_ms": round((time.time() - started) * 1000, 3),
                    "reason": f"本地检索超过 {LOCAL_TIMEOUT:.0f}s，已放弃；未重试",
                    "index": status, "cost": "none"}
        elapsed = round((time.time() - started) * 1000, 3)
        base = {"tool": "corpus_search", "query": query, "dispatched": True,
                "command": cmd, "returncode": proc.returncode, "elapsed_ms": elapsed,
                "index": status, "cost": "none"}
        if proc.returncode != 0:
            return {**base, "status": "error", "hits": [],
                    "reason": f"检索子进程返回 {proc.returncode}："
                              + proc.stderr.decode("utf-8", "replace")[:400]}
        try:
            raw = json.loads(proc.stdout.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return {**base, "status": "invalid_response", "hits": [],
                    "reason": f"检索输出不是合法 JSON：{exc}"}
        try:
            hits = _local_hits(query, raw, limit=limit)
        except ValueError as exc:
            return {**base, "status": "invalid_response", "hits": [], "reason": str(exc)}
        result = {**base, "status": "ok" if hits else "empty", "hits": hits,
                  "total_results": raw.get("total_results")}
        if write_receipt:
            result["receipt_path"] = _write_receipt(index, result)
        return result

    return handler


def _write_receipt(index: CorpusIndex, result: Mapping[str, object]) -> str:
    """把一次检索的过程证据落到索引目录旁；写不进去不影响结果本身。"""
    stamp = time.strftime("%Y%m%dT%H%M%S")
    target = index.index_path.parent / f"search-receipt-{stamp}.json"
    try:
        target.write_text(json.dumps({"contract": CONTRACT, **result}, ensure_ascii=False,
                                     indent=2, default=str) + "\n", encoding="utf-8")
    except OSError:
        return ""
    return str(target)


# --------------------------------------------------------------------------- #
# 外网检索
# --------------------------------------------------------------------------- #
def web_search(client) -> Callable[[Mapping[str, object]], dict]:
    """返回一个真实外发检索的执行器。

    `client` 需具备 `invoke(operation, payload)`（见 `finrisk.websearch`）。
    未启用 / 无凭据 / 服务报错，一律原样透出，**不**返回任何"示例结果"。
    """

    def handler(args: Mapping[str, object]) -> dict:
        query = _clean_query(args.get("query"))
        asked = int(args.get("limit", 5) or 5)
        if not 1 <= asked <= 20:
            raise ValueError("limit 必须在 1–20 之间")
        count = min(asked, WEB_MAX_COUNT)
        out = client.invoke("search", {"query": query, "count": count,
                                      "need_content": False})
        status = str(out.get("status") or "unknown")
        base = {"tool": "web_search", "query": query, "status": status,
                "http_status": out.get("http_status"),
                "dispatched": bool(out.get("dispatched")),
                "count": count, "limit_clamped": asked > WEB_MAX_COUNT,
                # 费用观测不到就不写 0：这里固定标注未观测。
                "cost": "cost_unobserved"}
        if status not in ("ok", "empty"):
            return {**base, "hits": [], "reason": out.get("message") or "外网检索未成功"}
        rows = out.get("data") or []
        hits = [{
            "title": row.get("title"), "url": row.get("url"),
            "site": row.get("site_name"), "date": row.get("date"),
            "snippet": str(row.get("snippet") or "")[:PREVIEW_CHARS],
            "summary": str(row.get("summary") or "")[:PREVIEW_CHARS],
            "rerank_score": row.get("rerank_score"),
            "authority": row.get("authority"),
            "url_allowed": bool(row.get("url_allowed")),
            "evidence_status": "candidate",
            "semantic_support": "unreviewed",
        } for row in rows if isinstance(row, dict)]
        return {**base, "status": "ok" if hits else "empty", "hits": hits}

    return handler


# --------------------------------------------------------------------------- #
# 绑定
# --------------------------------------------------------------------------- #
def bind_retrieval(registry, *, index: CorpusIndex | None = None,
                   client=None, local_receipt: bool = False) -> dict:
    """把可用通道绑到已登记的工具上，返回实际绑定情况（含未绑定原因）。

    这是**运行时绑定**，不是验收：返回值里的 `bound` 只表示"函数挂上了"，
    通道能不能用要看 `status()` 与每次调用的 `status` / `dispatched`。
    """
    bound: list[str] = []
    skipped: list[dict] = []
    if index is not None:
        registry.bind("corpus_search", corpus_search(index, write_receipt=local_receipt))
        bound.append("corpus_search")
    else:
        skipped.append({"tool": "corpus_search", "reason": "未提供本地索引"})
    if client is not None:
        registry.bind("web_search", web_search(client))
        bound.append("web_search")
    else:
        skipped.append({"tool": "web_search", "reason": "未提供外网检索客户端"})
    return {"contract": CONTRACT, "bound": bound, "skipped": skipped}
