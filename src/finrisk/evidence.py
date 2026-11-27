"""一次取证：把本地语料与外网候选并排放在一个可核对的信封里。

为什么要有这一层
----------------
两条通道各自返回自己的结构，前端如果各写一套，很快就会出现"网页结果看起来
和本地结果一样可信"的错觉。这里统一做三件事：

1. **分开报状态**。本地跑失败不代表外网也失败，反之亦然。合并成一个
   `ok` 会把"半边没跑到"藏起来。
2. **统一标等级**。所有命中都是 `candidate`，`semantic_support` 固定
   `unreviewed`。这一层没有能力、也没有资格把候选升级成证据。
3. **说清没做什么**。`note` 是固定文字，由代码给，不由调用方给——
   否则迟早会有人在页面上写"已核实"。

本模块只读：不写库、不改任务状态、不进发布闸门。
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping

CONTRACT = "evidence-bundle-v1"

#: 固定说明。措辞是产品承诺的一部分，不接受调用方覆盖。
NOTE = ("两条通道的返回都只是候选：本地命中能定位到文档与页，但未回溯源 PDF 校验"
        "字节身份；外网命中只证明链接可达，不代表内容可信。语义支持一律未复核，"
        "不能直接写成结论。")

SOURCE_LABELS = {"local": "本地知识库", "web": "公开网页"}


@dataclass(frozen=True)
class SourceResult:
    """单一通道的一次结果。`detail` 保留过程证据（命令、返回码、耗时等）。"""

    name: str
    status: str
    dispatched: bool
    hits: tuple[dict, ...] = ()
    reason: str = ""
    detail: Mapping[str, object] = field(default_factory=dict)

    @property
    def label(self) -> str:
        return SOURCE_LABELS.get(self.name, self.name)

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def as_dict(self) -> dict:
        return {"name": self.name, "label": self.label, "status": self.status,
                "dispatched": self.dispatched, "count": len(self.hits),
                "hits": list(self.hits), "reason": self.reason,
                "detail": dict(self.detail or {})}


@dataclass(frozen=True)
class EvidenceBundle:
    query: str
    sources: tuple[SourceResult, ...]

    @property
    def status(self) -> str:
        """四态：ok（至少一条通道有结果）／empty（都跑到了但没结果）／
        unavailable（一条都没跑起来）／partial 不单列，看各通道自己的 status。"""
        if any(s.ok for s in self.sources):
            return "ok"
        if self.sources and all(s.dispatched for s in self.sources):
            return "empty"
        return "unavailable"

    @property
    def candidate_count(self) -> int:
        return sum(len(s.hits) for s in self.sources)

    def source(self, name: str) -> SourceResult | None:
        return next((s for s in self.sources if s.name == name), None)

    def as_dict(self) -> dict:
        return {"contract": CONTRACT, "query": self.query, "status": self.status,
                "candidate_count": self.candidate_count,
                "evidence_status": "candidate", "semantic_support": "unreviewed",
                "sources": [s.as_dict() for s in self.sources], "note": NOTE}


def _invoke(registry, tool: str, args: Mapping[str, object], name: str) -> SourceResult:
    """调用一个已登记工具；契约态（未绑定）与执行失败要分开说。"""
    from .capability.tool_registry import ToolCallRejected

    try:
        out = registry.invoke(tool, dict(args))
    except ToolCallRejected as exc:
        # "只登记了契约"和"执行时出错"是两件事，混成一句会让人以为修一下就好。
        reason = "；".join(exc.reasons)
        status = "contract_only" if any("没有绑定本地执行器" in r for r in exc.reasons) \
            else "rejected"
        return SourceResult(name=name, status=status, dispatched=False, reason=reason)
    except (ValueError, TypeError) as exc:
        return SourceResult(name=name, status="invalid_input", dispatched=False,
                            reason=str(exc))
    if not isinstance(out, dict):
        return SourceResult(name=name, status="invalid_response", dispatched=False,
                            reason="执行器返回的不是对象")
    hits = tuple(h for h in (out.get("hits") or []) if isinstance(h, dict))
    detail = {k: v for k, v in out.items() if k != "hits"}
    return SourceResult(name=name, status=str(out.get("status") or "unknown"),
                        dispatched=bool(out.get("dispatched")), hits=hits,
                        reason=str(out.get("reason") or ""), detail=detail)


def gather(registry, query: str, *, limit: int = 5, include_local: bool = True,
           include_web: bool = False) -> EvidenceBundle:
    """按需查询两条通道。默认**不**打外网——外发是显式动作，不是默认行为。"""
    text = str(query or "").strip()
    if not text:
        raise ValueError("检索词不能为空")
    if not 1 <= limit <= 20:
        raise ValueError("limit 必须在 1–20 之间")
    sources: list[SourceResult] = []
    if include_local:
        sources.append(_invoke(registry, "corpus_search", {"query": text, "k": limit},
                               "local"))
    if include_web:
        sources.append(_invoke(registry, "web_search", {"query": text, "limit": limit},
                               "web"))
    if not sources:
        raise ValueError("至少要选择一条检索通道")
    return EvidenceBundle(query=text, sources=tuple(sources))


def default_index(root, *, python: str | None = None):
    """按仓库约定定位开发索引与检索脚本；不存在就原样返回一个不可用的句柄。"""
    from .skills.retrieval import CorpusIndex

    base = Path(root)
    return CorpusIndex(index_path=base / "var" / "kb-dev-index" / "chunks.json",
                       script=base / "var" / "candidate" / "search_docs.py",
                       python=python or sys.executable)


def build_registry(index=None, client=None, *, memory_store=None, local_receipt: bool = False):
    """建一个绑好检索通道的工具注册表：`(registry, binding)`。"""
    from .capability.tool_registry import build_default_registry
    from .skills.retrieval import bind_retrieval

    reg = build_default_registry(memory_store=memory_store)
    binding = bind_retrieval(reg, index=index, client=client, local_receipt=local_receipt)
    return reg, binding


def merge_sources(results: Iterable[SourceResult]) -> list[dict]:
    """给界面用的扁平清单：每条都带来源标签，避免两栏看混。"""
    flat: list[dict] = []
    for result in results:
        for hit in result.hits:
            flat.append({**hit, "source": result.name, "source_label": result.label})
    return flat


def bundle_from_dict(payload: Mapping[str, object]) -> EvidenceBundle:
    """把 `as_dict()` 的结果还原成信封。

    用途：界面/技能之间传的是 JSON，若各处自己遍历 dict 取 hits，很快就会
    出现"某处把 contract_only 的通道当成了没命中"。还原走同一份映射。
    """
    if not isinstance(payload, Mapping):
        raise ValueError("evidence 必须是信封对象")
    sources: list[SourceResult] = []
    for row in payload.get("sources") or ():
        if not isinstance(row, Mapping):
            continue
        hits = tuple(h for h in (row.get("hits") or ()) if isinstance(h, Mapping))
        detail = row.get("detail") if isinstance(row.get("detail"), Mapping) else {}
        sources.append(SourceResult(
            name=str(row.get("name") or ""), status=str(row.get("status") or "unknown"),
            dispatched=bool(row.get("dispatched")), hits=hits,
            reason=str(row.get("reason") or ""), detail=dict(detail)))
    if not sources:
        raise ValueError("evidence.sources 为空：这不是一次取证结果")
    return EvidenceBundle(query=str(payload.get("query") or ""), sources=tuple(sources))
