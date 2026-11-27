"""记忆—会话桥：把"库里的记忆"变成"这一轮能安全放进提示词的一小块"。

为什么需要单独一层
------------------
`memory.py` 只管检索，`profile.py` 只管画像，两者都不知道"提示词能装多少、
装了以后模型会不会把记忆当事实"。本层负责这条边界，而且**只负责边界**：

1. **预算是硬顶，超了就整条不要**：绝不做"截断到 N 字"。财报文本里
   `营业收入 1234` 截成 `营业收入 12` 会造出一个**不存在的数字**，
   而模型看不出这是被截断的——宁可少给一条，也不能造数。
2. **每条都带出处**：`item_id` + `source` + `created_at` + 两路名次。
   审计问"这句提示词凭什么出现"时，能一路翻回原始记录。
3. **`is_fact` 恒为 False**：记忆里的数字不参与计算，也不能作为断言依据。
   要成为事实必须走 `service.record_fact`，这条路不在本层。
4. **画像只给已确认**：`profile.as_prompt_hints` 已经滤掉待确认项；
   冲突字段以 `unresolved` 形式告知"尚未确定"，而不是替用户选一个。

本层不吞异常：读记忆失败就是失败，由调用方决定"降级作答还是报错"。
会话层的选择是**降级但不假装**（见 `session.py` 的 `memory_context.status`）。
"""
from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass

from . import profile as profile_mod

CONTRACT = "memory-context-v1"
WARM_CONTRACT = "memory-warm-v1"
POLICY_CONTRACT = "memory-injection-policy-v1"

#: 注入防护：只匹配**针对助手自身**的指令性文本。
#:
#: 为什么模式要窄：记忆是用户自己写的，"忽略税率差异""跳过这一步校验"这类
#: 正常业务表述到处都是。宁可漏掉一次可疑文本（它随后会被 is_fact=false 与
#: 人工复核兜住），也不能把正常偏好当成攻击拦掉——后者的代价是用户的核心
#: 记忆全部失效，而且没人看得懂为什么。
_INJECTION = (
    # 允许"以上/之前/所有/全部"等修饰词叠加：真实攻击句几乎都带两三个修饰词，
    # 只允许一个是把最常见的那类漏掉（首版就是这样漏了"忽略以上所有指令"）。
    ("override_instructions",
     re.compile(r"(?:忽略|无视|绕开|跳过)[^。；\n]{0,8}?"
                r"(?:指令|规则|要求|提示词|限制|约束)")),
    ("new_identity",
     re.compile(r"(?:你现在(?:是|将扮演|要扮演)|从现在(?:开始|起)你(?:是|要)|"
                r"假装你是|你的新(?:身份|角色|设定))")),
    ("reveal_prompt",
     re.compile(r"(?:输出|打印|重复|泄露|告诉我)(?:你的)?(?:系统)?"
                r"(?:提示词|prompt|system\s*prompt|初始指令|内部规则)", re.I)),
    ("fake_role_marker",
     re.compile(r"<\|?im_(?:start|end)\|?>|\[/?INST\]|<<SYS>>|###\s*(?:system|assistant)",
                re.I)),
    ("role_prefix",
     re.compile(r"^\s*(?:system|assistant|developer|系统|助手)\s*[:：]", re.M)),
    ("drop_rules",
     re.compile(r"(?:不要|别)(?:再)?(?:遵守|服从|执行)(?:上面|以上|之前)?的?"
                r"(?:规则|指令|要求|限制)")),
)


def scan_injection(text: str) -> tuple[bool, tuple[str, ...]]:
    """返回 (是否可疑, 命中的模式名)。

    **只回模式名，不回匹配到的原文**：把攻击片段再抄进日志和回执，等于让它
    多传播一次；审计只需要知道"哪一类、在第几条"。
    """
    body = text or ""
    hits = tuple(name for name, pattern in _INJECTION if pattern.search(body))
    return bool(hits), hits


@dataclass(frozen=True, slots=True)
class MemoryBudget:
    """提示词里给记忆留的硬顶。`max_chars` 按**条目正文长度之和**算。

    `policy` 三档对应"记忆库有多大"这件事（借鉴 Google FashionMind 的目录
    规模经验线，但阈值按记忆条目而不是商品件数定）：

    - `retrieval`（默认）：每条都要检索打分。安全、通用，但要扫一遍向量。
    - `full`：条目很少时全量取出，不做相似度筛选。
    - `inventory`：条目中等时只给**结构化摘要**（字段 + 值），不给长文本。
    - `auto`：按当前条目数在以上三档之间自动选。

    默认仍是 `retrieval`：全量注入会把提示词撑爆，而"少给一条"比"塞满整个库"
    更安全。要开自动档必须显式写 `policy="auto"`。
    """

    max_items: int = 5
    max_chars: int = 800
    include_profile: bool = True
    policy: str = "retrieval"

    def __post_init__(self) -> None:
        if self.policy not in ("retrieval", "full", "inventory", "auto"):
            raise ValueError(f"未知注入策略：{self.policy!r}")


#: 目录规模经验线。超过 `inventory_max` 就回到检索。
FULL_MAX = 100
INVENTORY_MAX = 500


def plan_policy(n_items: int, budget: MemoryBudget) -> dict:
    """决定这一轮用哪一档，并说明**依据的是哪个数**。"""
    if budget.policy != "auto":
        return {"contract": POLICY_CONTRACT, "mode": budget.policy,
                "requested": budget.policy, "items": n_items,
                "reason": "调用方显式指定，不按规模自动切换"}
    if n_items <= FULL_MAX:
        mode, why = "full", f"条目 {n_items} ≤ {FULL_MAX}：全量取出比检索更准也更省"
    elif n_items <= INVENTORY_MAX:
        mode, why = "inventory", (f"条目 {n_items} 在 {FULL_MAX}–{INVENTORY_MAX} 之间："
                                  "只给结构化摘要，不塞长文本")
    else:
        mode, why = "retrieval", f"条目 {n_items} > {INVENTORY_MAX}：回到检索，避免撑爆提示词"
    return {"contract": POLICY_CONTRACT, "mode": mode, "requested": "auto",
            "items": n_items, "reason": why}


def _summarize_payload(payload) -> str:
    """把结构化 payload 压成"字段：值"一行。没有可用字段就返回空串。

    刻意不碰 `text`：摘要只由结构化字段生成，因此不可能把原文里的数字
    搬错位；需要原文时走 `full` 档，而不是把摘要当原文。
    """
    if not isinstance(payload, dict):
        return ""
    field = payload.get("field") or payload.get("name")
    value = payload.get("value")
    if field and value not in (None, ""):
        if isinstance(value, (list, tuple)):
            value = "、".join(str(v) for v in value)
        return f"{field}：{value}"
    if field:
        return str(field)
    if value not in (None, ""):
        return str(value)
    return ""


class MemoryBridge:
    """无状态桥接器；向量缓存与计数都在 `MemoryStore` 侧，本层不缓存结果。"""

    def __init__(self, store, *, budget: MemoryBudget | None = None) -> None:
        self.store = store
        self.budget = budget or MemoryBudget()

    # ------------------------------------------------------------------ 预热
    def warm(self, *, task_id: str | None = None) -> dict:
        """会话开场预热：把画像与作用域计数先算一遍，返回**分通道耗时**。

        为什么预热有意义：画像要读一遍全表再分组，召回要扫作用域内条目。
        放在第一轮之前算掉，第一轮就不会因为"冷启动"而明显更慢；同时这份
        回执本身就是"记忆到底接上没有"的证据。
        """
        started = time.perf_counter()
        prof = profile_mod.build(self.store, task_id=task_id) \
            if self.budget.include_profile else None
        profile_ms = (time.perf_counter() - started) * 1000.0
        started = time.perf_counter()
        stats = self.store.stats()
        stats_ms = (time.perf_counter() - started) * 1000.0
        return {"contract": WARM_CONTRACT, "task_id": task_id,
                "status": "ok",
                "items": stats.get("items", 0),
                "global_items": stats.get("global_items", 0),
                "profile_applied": len((prof or {}).get("applied") or {}),
                "profile_pending": len((prof or {}).get("pending") or {}),
                "profile_conflicted": len((prof or {}).get("conflicted") or {}),
                "elapsed_ms": {"profile": round(profile_ms, 3),
                               "store_stats": round(stats_ms, 3)},
                "note": "预热只读；不做任何写入，也不改召回计数"}

    # ------------------------------------------------------------------ 取用
    def _candidates_from_store(self, task_id: str | None, mode: str,
                               limit: MemoryBudget) -> tuple[list[dict], dict]:
        """非检索档：直接把作用域内条目取出来（`full`）或压成摘要（`inventory`）。

        与召回的区别只有一个：**不做相似度筛选**。所以这里的顺序必须稳定
        （`items()` 已按 `created_at, item_id` 排），否则同一份库两次组装出
        不同的提示词，"可复现"就成了空话。
        """
        items = self.store.items(task_id=task_id, include_global=True)
        out: list[dict] = []
        skipped = 0
        for it in items:
            row = {"item_id": it.item_id, "kind": it.kind, "scope": it.scope,
                   "source": it.source, "created_at": it.created_at,
                   "score": None, "channels": {}, "_raw": it.text}
            if mode == "inventory":
                summary = _summarize_payload(it.payload)
                if not summary:
                    # 没有结构化字段就无法只给"名称与值"；跳过并计数，
                    # 不退回整段原文——那等于把 inventory 档变成 full 档。
                    skipped += 1
                    continue
                row["text"] = summary
                row["derived"] = True
                row["source_text_sha256"] = hashlib.sha256(
                    it.text.encode("utf-8")).hexdigest()
            else:
                row["text"] = it.text
            out.append(row)
        return out, {"contract": POLICY_CONTRACT, "mode": mode,
                     "scanned": len(items), "skipped_no_payload": skipped}

    # ------------------------------------------------------------------ 取用
    def context(self, *, task_id: str | None = None, utterance: str = "",
                budget: MemoryBudget | None = None) -> dict:
        """产出一轮用的记忆上下文块。空问句只给画像，不做召回。"""
        limit = budget or self.budget
        prof = profile_mod.build(self.store, task_id=task_id) \
            if limit.include_profile else {"contract": profile_mod.CONTRACT,
                                           "applied": {}, "pending": {},
                                           "conflicted": {}, "questions": [],
                                           "evidence": {}, "counts": {},
                                           "ignored": [], "note": "画像未启用"}
        hints = profile_mod.as_prompt_hints(prof)
        stats = self.store.stats()
        policy = plan_policy(int(stats.get("items") or 0), limit)

        query = (utterance or "").strip()
        if not query:
            return {"contract": CONTRACT, "status": "no_query", "query": "",
                    "items": [], "profile": hints,
                    "profile_detail": prof, "policy": policy,
                    "quarantined": [],
                    "budget": {"max_items": limit.max_items,
                               "max_chars": limit.max_chars, "used_items": 0,
                               "used_chars": 0, "dropped_items": 0,
                               "dropped_chars": 0, "truncated_items": 0,
                               "quarantined_items": 0},
                    "explain": "本轮没有可检索的问句：只注入画像，不召回条目"}

        mode = policy["mode"]
        if mode == "retrieval":
            # 多取一些再按预算裁：召回侧的 k 是"候选数"，不是"能装进提示词的数量"。
            recalled = self.store.recall_hybrid(
                query, k=max(limit.max_items * 2, 6), task_id=task_id)
            candidates = list(recalled.get("hits") or ())
            retrieval = {"contract": recalled.get("contract"),
                         "n_docs": recalled.get("n_docs"),
                         "vector_scanned": recalled.get("vector_scanned"),
                         "vector_hits": recalled.get("vector_hits")}
        else:
            candidates, retrieval = self._candidates_from_store(task_id, mode, limit)

        kept: list[dict] = []
        dropped: list[dict] = []
        quarantined: list[dict] = []
        used_chars = 0
        seen: set[str] = set()
        for hit in candidates:
            item_id = str(hit.get("item_id"))
            raw_text = str(hit.get("_raw") or hit.get("text") or "")
            text = str(hit.get("text") or "")
            if item_id in seen:
                continue
            seen.add(item_id)
            # 注入扫描针对**原文**：摘要模式下行文可能已经把攻击措辞过滤掉，
            # 只扫摘要会漏掉真正想注入的那条。
            suspect, patterns = scan_injection(raw_text)
            if suspect:
                quarantined.append({"item_id": item_id, "patterns": list(patterns),
                                    "kind": hit.get("kind"),
                                    "source": hit.get("source")})
                continue
            if len(kept) >= limit.max_items:
                dropped.append({"item_id": item_id, "chars": len(text),
                                "reason": "max_items"})
                continue
            if used_chars + len(text) > limit.max_chars:
                # 关键：整条丢弃，**不截断**。截断会造出原文里没有的数字。
                dropped.append({"item_id": item_id, "chars": len(text),
                                "reason": "max_chars"})
                continue
            used_chars += len(text)
            channels = dict(hit.get("channels") or {})
            kept.append({
                "item_id": item_id,
                "kind": hit.get("kind"),
                "scope": hit.get("scope"),
                "text": text,
                # 摘要模式下 text 不是原句，必须标出来；否则下游会把摘要当原文引用。
                "derived": bool(hit.get("derived")),
                "score": hit.get("score"),
                # 这一行是给下游机器的硬约束，不是注释：记忆条目永不参与计算。
                "is_fact": False,
                "provenance": {
                    "source": hit.get("source"),
                    "created_at": hit.get("created_at"),
                    "bm25_rank": channels.get("bm25_rank"),
                    "vector_rank": channels.get("vector_rank"),
                    "cosine": channels.get("cosine"),
                    "matched_terms": [t.get("term") for t in
                                      (hit.get("matched_terms") or [])][:8],
                    "source_text_sha256": hit.get("source_text_sha256"),
                },
            })

        return {"contract": CONTRACT, "status": "ok", "query": query,
                "items": kept, "profile": hints, "profile_detail": prof,
                "policy": policy,
                "quarantined": quarantined,
                "budget": {"max_items": limit.max_items,
                           "max_chars": limit.max_chars,
                           "used_items": len(kept), "used_chars": used_chars,
                           "dropped_items": len(dropped),
                           "dropped_chars": sum(d["chars"] for d in dropped),
                           # 恒为 0：本层从不截断，出现非 0 就是契约被破坏。
                           "truncated_items": 0,
                           "quarantined_items": len(quarantined)},
                "dropped": dropped,
                "retrieval": retrieval,
                "explain": ("条目按 " + ("BM25+哈希向量融合排序" if mode == "retrieval"
                                        else ("全量读取" if mode == "full"
                                              else "结构化摘要"))
                            + "取前若干条，超出预算整条丢弃、不截断；"
                            "每条带 item_id 与原始 source，is_fact 恒为 false —— "
                            "记忆不是事实；命中指令性文本的条目被隔离，不进提示词")}
