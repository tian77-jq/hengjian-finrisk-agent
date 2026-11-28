"""跨任务可检索记忆（词法检索，不是向量语义检索）。

为什么是词法
------------
本项目零新增依赖、只用标准库。向量检索要么引第三方库，要么自带一个模型——
两者都会把"记忆"变成不可解释的分数黑箱。这里改用**字符二元组 + BM25**：
命中的词项、词频、文档长度全部可打印，审计时能逐条解释"为什么召回了这条"。

边界（写对外材料必须原样带上）
------------------------------
- 契约名 `lexical-memory-v1`：它**不理解语义**，同义词/跨语言改写会召回失败。
- 记忆内容只是**文字 + 结构化 payload**，不是事实库；记忆里的数字不参与计算，
  也不能作为断言依据（要成为事实必须走 `service.record_fact`）。
- 不做自动摘要、不做自动遗忘策略推断；过期靠显式 `expires_at`。
"""
from __future__ import annotations

import functools
import hashlib
import json
import math
import re
import sqlite3
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping

from ..ontology.terms import search_hints
from .vector import cosine, vectorize

CONTRACT = "lexical-memory-v1"
#: 混合召回（BM25 + 哈希向量融合）的契约名。它比 `CONTRACT` 多一条向量通道，
#: 但**同理不理解语义**，对外不能写成"语义检索已支持"。
HYBRID_CONTRACT = "hybrid-memory-v1"
SCHEMA_VERSION = "memory-schema-v1"

_K1 = 1.2
_B = 0.75

_TOKEN_ASCII = re.compile(r"[a-z0-9_.:%-]{2,}")
_CJK = re.compile(r"[\u4e00-\u9fff]+")

#: 查询同义扩展表：把**用户常说的简称**映射到记忆里常见的全称。
#:
#: 为什么放在查询侧而不是入库侧
#: ----------------------------
#: 入库文本是"原始记录"，改写它就等于篡改证据；而查询是用户的临时表达，
#: 扩展只影响"怎么找"，不影响"存了什么"。扩展后的每个词都写进返回的
#: `expanded_terms`，审计能看到这次召回是靠哪个同义关系命中的。
#:
#: 表本身**不在本模块定义**：它来自本体词表（`ontology.terms.search_hints`），
#: 与对外表述用的是同一批规范名。此前这里手写了一份同义词表，结果是
#: "产品说营业收入、检索只认营收"，两处各自漂移——现在只有一处真相源。
#: 它仍然**不理解语义**，跨语言/长句改写仍会失败，这一点必须原样写进对外材料。
_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = search_hints()

_DDL = """
CREATE TABLE IF NOT EXISTS memory_item (
    item_id    TEXT PRIMARY KEY,
    scope      TEXT NOT NULL,
    task_id    TEXT,
    kind       TEXT NOT NULL,
    text       TEXT NOT NULL,
    payload    TEXT NOT NULL,
    source     TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT,
    hits       INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS memory_term (
    term    TEXT NOT NULL,
    item_id TEXT NOT NULL,
    tf      INTEGER NOT NULL,
    PRIMARY KEY (term, item_id)
);
CREATE INDEX IF NOT EXISTS ix_term ON memory_term(term);
CREATE INDEX IF NOT EXISTS ix_scope ON memory_item(scope, task_id);
CREATE TABLE IF NOT EXISTS memory_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def tokenize(text: str) -> list[str]:
    """中文按字二元组、其他按整词。返回**有序去重前**的词项列表（含重复，供 tf）。"""
    low = (text or "").lower()
    out: list[str] = [m.group(0) for m in _TOKEN_ASCII.finditer(low)]
    for chunk in _CJK.findall(low):
        if len(chunk) == 1:
            out.append(chunk)
        else:
            out.extend(chunk[i:i + 2] for i in range(len(chunk) - 1))
    return out


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())


def _dedupe_key(text: str) -> str:
    """去重键：只抹平**书写差异**（全角/半角、首尾空白），不改内容。"""
    folded = unicodedata.normalize("NFKC", text or "")
    return re.sub(r"\s+", " ", folded).strip()


def _item_id(text: str, kind: str, scope: str = "task",
             task_id: str | None = None) -> str:
    """内容寻址的条目 id：同一作用域里同一内容只占一行。

    修前 id 里带 `created_at`，同一句话每记一次就多一行——重复条目会把
    同一个内容稀释成多条候选，挤掉真正不同的记忆，并让"这条被召回几次"
    失去意义。现在同一 (作用域, 类型, 内容) 只保留一行，重复写入按更新处理。
    """
    raw = f"{kind}\x00{scope}\x00{task_id or ''}\x00{_dedupe_key(text)}".encode()
    return hashlib.sha256(raw).hexdigest()[:24]


def _locked(method):
    """串行化数据库访问。锁是可重入的，嵌套调用（recall_hybrid → _score）安全。

    放在装饰器里而不是每个方法手写 `with`：手写容易漏一处，而漏掉的那一处
    只在并发下才炸——那是最难复现的一类问题。
    """
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapper


def expand_query(query: str) -> tuple[str, list[dict]]:
    """按简称表扩展查询词，返回 `(扩展后查询, 扩展明细)`。"""
    body = query or ""
    applied: list[dict] = []
    additions: list[str] = []
    for short, longs in _ALIASES:
        if short not in body:
            continue
        for long in longs:
            if long in body or long in additions:
                continue
            additions.append(long)
            applied.append({"short": short, "expanded": long})
    if not additions:
        return body, []
    return body + " " + " ".join(additions), applied


@dataclass(frozen=True, slots=True)
class MemoryItem:
    item_id: str
    scope: str
    task_id: str | None
    kind: str
    text: str
    payload: Mapping[str, object]
    source: str
    created_at: str
    expires_at: str | None
    hits: int = 0


class MemoryStore:
    """单文件 SQLite 记忆库。关闭进程后重开仍可召回（这是"跨任务"的最低要求）。

    **线程安全**：`ThreadingHTTPServer` 每个请求一个线程，而单例记忆库会被
    不同线程使用。`sqlite3` 的连接默认禁止跨线程，且同一连接上的并发游标会
    互相干扰，所以这里用 `check_same_thread=False` + `RLock` 串行化所有
    数据库操作。锁是可重入的，`recall_hybrid` → `_score` 这类嵌套调用不会死锁。

    并发是**串行**的，不是并行的：记忆库是本地小库，读几百行是毫秒级，
    为它引入连接池只会换来一堆"连接泄漏"的新问题。
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_DDL)
        self._conn.execute(
            "INSERT OR IGNORE INTO memory_meta(key, value) VALUES ('schema_version', ?)",
            (SCHEMA_VERSION,))
        self._conn.commit()
        #: 正文 → 向量缓存。只缓存"向量"，不缓存"分数"：分数依赖查询，
        #: 变了就得重算，缓存分数会让两次不同查询拿到同一份排名。
        self._vec_cache: dict[str, tuple[str, dict[int, float]]] = {}

    # ---------------------------------------------------------------- 写
    @_locked
    def remember(self, text: str, *, kind: str, task_id: str | None = None,
                 scope: str = "task", payload: Mapping[str, object] | None = None,
                 source: str = "human", ttl_days: int | None = None) -> str:
        body = (text or "").strip()
        if not body:
            raise ValueError("记忆正文不能为空")
        if scope not in ("task", "global"):
            raise ValueError("scope 只能是 task 或 global")
        if scope == "task" and not task_id:
            raise ValueError("scope=task 必须给 task_id（避免跨任务串味）")
        created = _now()
        expires = None
        if ttl_days is not None:
            if ttl_days <= 0:
                raise ValueError("ttl_days 必须为正")
            expires = time.strftime("%Y-%m-%dT%H:%M:%S",
                                    time.localtime(time.time() + ttl_days * 86400))
        item_id = _item_id(body, kind, scope, task_id)
        terms = tokenize(body)
        self._conn.execute(
            "INSERT INTO memory_item"
            "(item_id, scope, task_id, kind, text, payload, source, created_at, expires_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(item_id) DO UPDATE SET"
            "  text=excluded.text, payload=excluded.payload, source=excluded.source,"
            "  created_at=excluded.created_at, expires_at=excluded.expires_at",
            (item_id, scope, task_id, kind, body,
             json.dumps(payload or {}, ensure_ascii=False), source, created, expires))
        self._conn.execute("DELETE FROM memory_term WHERE item_id=?", (item_id,))
        counts: dict[str, int] = {}
        for t in terms:
            counts[t] = counts.get(t, 0) + 1
        self._conn.executemany(
            "INSERT OR REPLACE INTO memory_term(term, item_id, tf) VALUES (?,?,?)",
            [(t, item_id, c) for t, c in counts.items()])
        self._conn.commit()
        return item_id

    @_locked
    def forget(self, item_id: str) -> bool:
        cur = self._conn.execute("DELETE FROM memory_item WHERE item_id=?", (item_id,))
        self._conn.execute("DELETE FROM memory_term WHERE item_id=?", (item_id,))
        self._conn.commit()
        return cur.rowcount > 0

    @_locked
    def items(self, *, kinds: Iterable[str] | None = None,
              task_id: str | None = None, include_global: bool = True,
              include_expired: bool = False) -> list[MemoryItem]:
        """按类型/作用域**列出**条目（不打分、不改计数）。

        给画像层用：画像要回答的是"哪些偏好已被确认"，不是"哪条最像某个查询"。
        排序固定为 `(created_at, item_id)`，同一份库每次读出的顺序一致，
        否则"同一份记忆算出的画像"会随机漂移。
        """
        sql = ("SELECT item_id, scope, task_id, kind, text, payload, source,"
               "       created_at, expires_at, hits FROM memory_item WHERE 1=1")
        args: list[object] = []
        if kinds:
            names = tuple(str(k) for k in kinds)
            sql += f" AND kind IN ({','.join('?' * len(names))})"
            args.extend(names)
        if not include_expired:
            sql += " AND (expires_at IS NULL OR expires_at > ?)"
            args.append(_now())
        if task_id is None:
            # 没有任务上下文时只看全局条目：把别的任务的条目录出来就是串味。
            sql += " AND scope='global'"
        elif include_global:
            sql += " AND (scope='global' OR task_id = ?)"
            args.append(task_id)
        else:
            sql += " AND scope='task' AND task_id = ?"
            args.append(task_id)
        sql += " ORDER BY created_at, item_id"
        rows = self._conn.execute(sql, tuple(args)).fetchall()
        return [MemoryItem(
            item_id=r["item_id"], scope=r["scope"], task_id=r["task_id"],
            kind=r["kind"], text=r["text"],
            payload=json.loads(r["payload"] or "{}"),
            source=r["source"], created_at=r["created_at"],
            expires_at=r["expires_at"], hits=r["hits"]) for r in rows]

    # ---------------------------------------------------------------- 读
    def _corpus_stats(self, task_id: str | None) -> tuple[int, float]:
        # 括号不能省：`expires_at IS NULL OR expires_at > ? AND (...)` 里 AND 先结合，
        # 会把**其他任务**未设过期的条目算进 n_docs/avgdl，idf 与长度归一化随之失真，
        # 而 `_score`/`_scope_rows` 的候选集是带括号的——两侧口径必须完全一致（B1/HJ-01）。
        rows = self._conn.execute(
            "SELECT item_id, text FROM memory_item"
            " WHERE (expires_at IS NULL OR expires_at > ?)"
            "   AND (scope='global' OR task_id = ?)",
            (_now(), task_id)).fetchall()
        if not rows:
            return 0, 0.0
        total = sum(len(tokenize(r["text"])) for r in rows)
        return len(rows), total / len(rows)

    @_locked
    def recall(self, query: str, *, k: int = 5, task_id: str | None = None,
               expand: bool = True) -> dict:
        """返回命中项与**可解释的打分明细**（命中的词项、tf、idf）。

        `expand=True` 时先按简称表补全查询词（营收→营业收入 等），扩展明细
        原样返回；关掉扩展只影响召回范围，不影响任何已存内容。
        """
        payload = self._score(query, k=k, task_id=task_id, expand=expand)
        self._bump_hits(payload["hits"])
        return payload

    @_locked
    def _bump_hits(self, hits: list[dict]) -> None:
        """召回计数**只在最终返回的那批上**加一次。

        混合召回内部要复用语料侧的 BM25 打分，如果打分本身顺手加计数，
        一次混合召回会把同一批条目记两遍，"这条被召回几次"就失去意义。
        """
        if not hits:
            return
        self._conn.executemany(
            "UPDATE memory_item SET hits = hits + 1 WHERE item_id=?",
            [(h["item_id"],) for h in hits])
        self._conn.commit()

    @_locked
    def _score(self, query: str, *, k: int = 5, task_id: str | None = None,
               expand: bool = True) -> dict:
        """纯 BM25 打分，**不改任何一列**（混合召回直接复用）。"""
        expanded, expansions = expand_query(query) if expand else (query, [])
        terms = list(dict.fromkeys(tokenize(expanded)))
        n_docs, avgdl = self._corpus_stats(task_id)
        if not terms or n_docs == 0:
            return {"contract": CONTRACT, "query": query, "hits": [],
                    "explain": "无可用词项或无记忆条目", "n_docs": n_docs,
                    "expanded_query": expanded, "expansions": expansions}

        placeholders = ",".join("?" * len(terms))
        rows = self._conn.execute(
            f"SELECT t.term, t.item_id, t.tf, m.text, m.kind, m.scope, m.task_id,"
            f"       m.payload, m.created_at, m.source, m.expires_at, m.hits"
            f"  FROM memory_term t JOIN memory_item m ON m.item_id = t.item_id"
            f" WHERE t.term IN ({placeholders})"
            f"   AND (m.expires_at IS NULL OR m.expires_at > ?)"
            f"   AND (m.scope='global' OR m.task_id = ?)",
            (*terms, _now(), task_id)).fetchall()

        by_df: dict[str, set[str]] = {}
        for r in rows:
            by_df.setdefault(r["term"], set()).add(r["item_id"])

        scored: dict[str, dict] = {}
        for r in rows:
            df = len(by_df[r["term"]])
            idf = math.log(1 + (n_docs - df + 0.5) / (df + 0.5))
            dl = len(tokenize(r["text"]))
            denom = r["tf"] + _K1 * (1 - _B + _B * (dl / (avgdl or 1)))
            score = idf * (r["tf"] * (_K1 + 1)) / (denom or 1)
            rec = scored.setdefault(r["item_id"], {
                "item_id": r["item_id"], "kind": r["kind"], "scope": r["scope"],
                "task_id": r["task_id"], "text": r["text"],
                "payload": json.loads(r["payload"] or "{}"),
                "created_at": r["created_at"], "source": r["source"],
                "score": 0.0, "matched_terms": [],
            })
            rec["score"] += score
            rec["matched_terms"].append({"term": r["term"], "tf": r["tf"],
                                         "idf": round(idf, 4)})

        hits = sorted(scored.values(), key=lambda x: (-x["score"], x["created_at"]))
        for h in hits:
            h["score"] = round(h["score"], 4)
        top = hits[:max(1, k)]
        return {"contract": CONTRACT, "query": query, "n_docs": n_docs,
                "terms": terms[:20], "hits": top,
                "expanded_query": expanded, "expansions": expansions,
                "explain": "BM25（k1=1.2,b=0.75）在字符二元组+ASCII 整词上打分；"
                           "命中词项与 idf 逐条可查；同义扩展只补查询词，不改入库文本"}

    @_locked
    def recall_hybrid(self, query: str, *, k: int = 5, task_id: str | None = None,
                      expand: bool = True, rrf_k: int = 60,
                      min_cosine: float = 0.15, max_scan: int = 500) -> dict:
        """BM25 与哈希向量**两路独立打分后按 RRF 融合**（`hybrid-memory-v1`）。

        为什么用 RRF 而不是把两个分数加权相加：BM25 是无上界加和、余弦在
        [-1,1]，两者量纲不同，任何权重都是拍出来的。倒数排名融合只看名次，
        不需要标定，也不会让某一路的高分独裁。

        为什么向量通道要单独扫一遍库：只重排词法候选集的话，词法**完全没命中**
        的条目永远进不了结果——那样"向量"就只是个装饰。这里对作用域内的条目
        直接算余弦，但用 `min_cosine` 与 `max_scan` 两道闸控制噪声与成本，
        实际扫了多少条原样返回（`vector_scanned`），不藏着。

        边界：向量是**字符 n-gram 哈希向量**，不是训练出来的语义模型；
        零共享字符的改写（"净利润" vs "net profit"）仍然召回不到。

        **作用域隔离与 `recall` 一致**：`recall_hybrid` 只会看到
        `scope='global'` 或 `task_id` 相符的条目，向量通道不得绕过这条。
        """
        lexical = self._score(query, k=max(k * 4, 20), task_id=task_id, expand=expand)
        lex_rank = {h["item_id"]: i + 1 for i, h in enumerate(lexical["hits"])}

        rows = self._scope_rows(task_id, limit=max(1, max_scan))
        by_id = {r["item_id"]: r for r in rows}
        qvec = vectorize(query)
        vec_scores: dict[str, float] = {}
        if qvec:
            for item_id, row in by_id.items():
                score = cosine(qvec, self._vector_of(item_id, row["text"]))
                if score >= min_cosine:
                    vec_scores[item_id] = score
        vec_rank = {item_id: i + 1 for i, item_id in enumerate(
            sorted(vec_scores, key=lambda x: (-vec_scores[x], x)))}

        fused: dict[str, float] = {}
        for item_id in set(lex_rank) | set(vec_rank):
            score = 0.0
            if item_id in lex_rank:
                score += 1.0 / (rrf_k + lex_rank[item_id])
            if item_id in vec_rank:
                score += 1.0 / (rrf_k + vec_rank[item_id])
            fused[item_id] = score

        lex_by_id = {h["item_id"]: h for h in lexical["hits"]}
        ordered = sorted(fused, key=lambda x: (-fused[x], x))[:max(1, k)]
        hits: list[dict] = []
        for item_id in ordered:
            row = by_id.get(item_id)
            known = lex_by_id.get(item_id)
            if row is None and known is None:
                continue
            hits.append({
                "item_id": item_id,
                "kind": (known or {}).get("kind") or row["kind"],
                "scope": (known or {}).get("scope") or row["scope"],
                "task_id": (known or {}).get("task_id") if known else row["task_id"],
                "text": (known or {}).get("text") or row["text"],
                "payload": (known or {}).get("payload")
                           or json.loads(row["payload"] or "{}"),
                "created_at": (known or {}).get("created_at") or row["created_at"],
                "source": (known or {}).get("source") or row["source"],
                "score": round(fused[item_id], 6),
                "bm25_score": (known or {}).get("score"),
                "matched_terms": (known or {}).get("matched_terms", []),
                "channels": {"bm25_rank": lex_rank.get(item_id),
                             "vector_rank": vec_rank.get(item_id),
                             "cosine": round(vec_scores[item_id], 4)
                             if item_id in vec_scores else None},
            })
        self._bump_hits(hits)
        return {"contract": HYBRID_CONTRACT, "query": query,
                "n_docs": lexical["n_docs"], "terms": lexical["terms"],
                "hits": hits, "expanded_query": lexical["expanded_query"],
                "expansions": lexical["expansions"],
                "vector_scanned": len(by_id), "vector_hits": len(vec_scores),
                "min_cosine": min_cosine, "rrf_k": rrf_k,
                "explain": "BM25（k1=1.2,b=0.75）与字符 n-gram 哈希向量（512 维、"
                           "单位化、余弦）各自排名后按 RRF 融合；两路名次逐条可查。"
                           "哈希向量不理解语义，零共享字符的改写仍然召回不到"}

    @_locked
    def _scope_rows(self, task_id: str | None, *, limit: int) -> list[sqlite3.Row]:
        """作用域内的候选条目。与 `_score` 的过滤条件**必须完全一致**。"""
        return self._conn.execute(
            "SELECT item_id, scope, task_id, kind, text, payload, source,"
            "       created_at, expires_at, hits FROM memory_item"
            " WHERE (expires_at IS NULL OR expires_at > ?)"
            "   AND (scope='global' OR task_id = ?)"
            " ORDER BY created_at, item_id LIMIT ?",
            (_now(), task_id, limit)).fetchall()

    def _vector_of(self, item_id: str, text: str) -> dict[int, float]:
        """按 `(item_id, 正文)` 缓存向量：正文变了就重算，不返回旧向量。"""
        cached = self._vec_cache.get(item_id)
        if cached is not None and cached[0] == text:
            return cached[1]
        vec = vectorize(text)
        if len(self._vec_cache) >= 2048:
            self._vec_cache.clear()
        self._vec_cache[item_id] = (text, vec)
        return vec

    @_locked
    def stats(self) -> dict:
        row = self._conn.execute(
            "SELECT COUNT(*) AS n,"
            " SUM(CASE WHEN scope='global' THEN 1 ELSE 0 END) AS g,"
            " SUM(hits) AS h FROM memory_item").fetchone()
        terms = self._conn.execute("SELECT COUNT(*) FROM memory_term").fetchone()[0]
        return {"contract": CONTRACT, "items": row["n"] or 0,
                "global_items": row["g"] or 0, "term_postings": terms,
                "total_recalls": row["h"] or 0, "path": str(self.path)}

    @_locked
    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "MemoryStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def seed_from_report(store: MemoryStore, *, task_id: str, facts: Iterable[Mapping]) -> list[str]:
    """把**已确认**的事实摘要写进记忆，作为跨任务的锚点。

    只接受 `confirmation=confirmed_human` 的条目——未确认的东西进记忆就会变成
    "下次看起来像是已知事实"，这是本项目明确要防的。
    """
    written: list[str] = []
    for f in facts:
        if str(f.get("confirmation")) != "confirmed_human":
            continue
        text = f"{f.get('field_code')} {f.get('period')} = {f.get('value')}{f.get('unit')}"
        written.append(store.remember(
            text, kind="fact_anchor", task_id=task_id, scope="task",
            payload={"fact_id": f.get("fact_id"), "confirmation": "confirmed_human"},
            source="workspace"))
    return written
