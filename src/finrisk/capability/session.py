"""会话存储：让多轮上下文从"库里能跑"变成"页面上能用"。

三个必须做对的点
----------------
1. **会话过期要明说**：拿到不存在的会话 id，不能悄悄新开一个——否则用户会
   在丢了上下文的空壳里继续提问，得到"没头没脑"的回答却不知道原因。
2. **不落盘**：本机会话只在内存里，进程退出即失效。这是刻意的：把对话原文
   写进磁盘就多了一份没有审批的敏感数据副本。
3. **有上限**：会话数、轮数都有硬顶，防止长跑把内存吃满。淘汰按"最久未用"，
   淘汰是**显式计数**的，能在 `stats()` 里看到，不是静默丢弃。

会话不产生业务写入：它只保存槽位与动作记录，事实、计算、复核一律不经过这里。
"""
from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable, Mapping

from ..errors import InvalidInput
from .dialogue import SLOTS, Dialogue, Slots, Turn

CONTRACT = "dialogue-session-v1"

#: 任务类型 → 工作流。让"这句话属于哪条业务线"有唯一答案。
WORKFLOW_BY_LINE: dict[str, str] = {
    "risk_review": "wf.fin.verify",
    "invest_research": "wf.research.crosscheck",
    "wealth_edu": "wf.wealth.review",
}


class SessionError(InvalidInput):
    """会话层错误。分具体类型，避免页面上只显示"操作失败"。"""


class SessionNotFound(SessionError):
    def __init__(self, sid: str) -> None:
        super().__init__(f"会话 {sid} 不存在：可能已过期或服务已重启；"
                         "请新建会话，不要沿用旧上下文继续提问")


class SessionExpired(SessionError):
    def __init__(self, sid: str, idle: float, ttl: float) -> None:
        super().__init__(f"会话 {sid} 已闲置 {idle:.0f} 秒（上限 {ttl:.0f} 秒），"
                         "上下文已清空；请新建会话")


@dataclass
class Session:
    sid: str
    dialogue: Dialogue
    created: float
    updated: float
    line: str = "risk_review"
    turns: int = 0
    restored: bool = False

    def touch(self, now: float) -> None:
        self.updated = now


@dataclass
class DialogueSessions:
    """线程安全的会话表。默认 30 分钟闲置过期、最多 64 个会话、单会话 40 轮。

    `archive` 传了 `SessionArchive` 就具备跨进程恢复能力——**只恢复槽位**，
    对话原文不进磁盘（见 `sessionstore.py` 的说明）。

    `memory` 传了 `MemoryStore` 才启用长记忆读路径（默认 `None`，行为与旧版
    完全一致）：
    - 开会话时 `warm()` 预热画像与作用域计数，回执挂在 `open()` 的 `memory`；
    - 每一轮把预算内的记忆上下文挂在 `turn()` 的 `memory_context`；
    - 关会话时把**语境完整**的对话锚点写进长记忆（残缺语境一律不写）。
    记忆读取失败**不拖垮对话**（降级为无记忆作答），但会记进 `stats()`，
    且 `memory_context.status` 明确写 `unavailable`——不假装召回过。
    """

    ttl: float = 1800.0
    max_sessions: int = 64
    max_turns: int = 40
    clock: Callable[[], float] = field(default=time.monotonic)
    archive: object | None = None
    memory: object | None = None
    #: 提示词里给记忆留的硬顶（条数与正文总字数），超出整条丢弃、不截断。
    memory_items: int = 5
    memory_chars: int = 800
    _items: dict[str, Session] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _evicted: int = 0
    _expired: int = 0
    # 归档失败计数与最近一次错误：归档坏掉不能拖垮对话，但必须可观测。
    # EVAL-058 把「_save_archive 静默吞异常」登记为真风险，本轮补上观测。
    _archive_failures: int = 0
    _archive_last_error: str | None = None
    # 长记忆通道的计数：读失败、写锚点成败都要能被"上下文莫名丢了"解释。
    _memory_reads: int = 0
    _memory_failures: int = 0
    _memory_last_error: str | None = None
    _anchors_written: int = 0
    _anchor_failures: int = 0
    _anchor_last_error: str | None = None
    _bridge: object | None = field(default=None, repr=False)

    # -- 生命周期 ---------------------------------------------------------
    def open(self, *, line: str = "risk_review", task_id: str | None = None,
             sid: str | None = None) -> dict:
        if line not in WORKFLOW_BY_LINE:
            raise SessionError(f"未知任务类型 {line}；已登记 {sorted(WORKFLOW_BY_LINE)}")
        now = self.clock()
        with self._lock:
            self._sweep_locked(now)
            if sid:
                session = self._restore_locked(sid, now) if sid not in self._items else None
                if session is not None:
                    return {"contract": CONTRACT, "session_id": sid,
                            "line": session.line,
                            "workflow": WORKFLOW_BY_LINE[session.line],
                            "expires_in": self.ttl, "persisted": False,
                            "archived": True, "restored": True, "ttl_restarted": True,
                            "turns": session.turns,
                            "memory": self._warm_memory(
                                session.dialogue.effective.task_id),
                            "note": "已从归档恢复槽位；对话原文没有落盘，恢复后看不到历史原话"}
            if len(self._items) >= self.max_sessions:
                oldest = min(self._items.values(), key=lambda s: s.updated)
                self._items.pop(oldest.sid, None)
                self._evicted += 1
            new_id = sid or uuid.uuid4().hex[:16]
            session = Session(sid=new_id, dialogue=Dialogue(task_id=task_id,
                                                            max_turns=self.max_turns),
                              created=now, updated=now, line=line)
            self._items[new_id] = session
            return {"contract": CONTRACT, "session_id": new_id, "line": line,
                    "workflow": WORKFLOW_BY_LINE[line], "expires_in": self.ttl,
                    "persisted": False, "archived": self.archive is not None,
                    "restored": False,
                    "memory": self._warm_memory(task_id),
                    "note": ("会话只在内存中，不写磁盘；归档只存槽位"
                             if self.archive is None
                             else "内存会话 + 槽位归档：进程重启后槽位可恢复，原话不可")}

    def _restore_locked(self, sid: str, now: float) -> Session | None:
        """从归档恢复一个会话。归档缺失/损坏一律返回 None，由调用方新建。"""
        if self.archive is None:
            return None
        try:
            row = self.archive.load(sid)                     # type: ignore[attr-defined]
        except Exception:                                    # noqa: BLE001 - 归档不可用
            return None
        if not row:
            return None
        line = str(row.get("line") or "risk_review")
        if line not in WORKFLOW_BY_LINE:
            return None
        dialogue = Dialogue(task_id=(row.get("slots") or {}).get("task_id"),
                            max_turns=self.max_turns, prior_turns=int(row.get("turns") or 0))
        dialogue.seed(Slots(**{k: v for k, v in (row.get("slots") or {}).items()
                               if k in SLOTS}))
        session = Session(sid=sid, dialogue=dialogue, created=now, updated=now,
                          line=line, turns=int(row.get("turns") or 0), restored=True)
        self._items[sid] = session
        return session

    def _get(self, sid: str, now: float) -> Session:
        session = self._items.get(sid)
        if session is None:
            restored = self._restore_locked(sid, now)
            if restored is not None:
                return restored
            raise SessionNotFound(sid)
        idle = now - session.updated
        if idle > self.ttl:
            self._items.pop(sid, None)
            self._expired += 1
            # 过期也要把归档删掉：否则"已过期"的会话会在下次重启后复活。
            self._forget_archive(sid)
            raise SessionExpired(sid, idle, self.ttl)
        return session

    def _forget_archive(self, sid: str) -> bool:
        if self.archive is None:
            return False
        try:
            return bool(self.archive.forget(sid))            # type: ignore[attr-defined]
        except Exception:                                    # noqa: BLE001
            return False

    def _save_archive(self, session: Session) -> None:
        if self.archive is None:
            return
        try:
            last = session.dialogue.turns[-1].action if session.dialogue.turns else None
            self.archive.save(session.sid, session.line,
                              session.dialogue.effective.non_empty(),
                              session.turns, last)        # type: ignore[attr-defined]
        except Exception as exc:                             # noqa: BLE001
            # 不重抛：归档失败不能让一次正常对话变成 500。但必须留痕——
            # 此前这里静默吞掉，导致「重启后可恢复槽位」的承诺无法证伪。
            self._archive_failures += 1
            self._archive_last_error = f"{type(exc).__name__}: {str(exc)[:200]}"

    def _memory_bridge(self):
        """懒建桥接器。构造本身无副作用，但只在真挂了记忆时才建。"""
        if self.memory is None:
            return None
        if self._bridge is None:
            from .memory_bridge import MemoryBridge, MemoryBudget
            self._bridge = MemoryBridge(
                self.memory,
                budget=MemoryBudget(max_items=self.memory_items,
                                    max_chars=self.memory_chars))
        return self._bridge

    def _warm_memory(self, task_id: str | None) -> dict:
        """开会话时的预热回执。失败不抛——开会话不该因为记忆坏了而失败。"""
        bridge = self._memory_bridge()
        if bridge is None:
            return {"attached": False,
                    "note": "未挂记忆库：本轮不注入长记忆，行为与旧版一致"}
        try:
            receipt = bridge.warm(task_id=task_id)
            self._memory_reads += 1
            return {"attached": True, **receipt}
        except Exception as exc:                             # noqa: BLE001
            self._memory_failures += 1
            self._memory_last_error = f"{type(exc).__name__}: {str(exc)[:200]}"
            return {"attached": True, "status": "unavailable",
                    "error": self._memory_last_error,
                    "note": "记忆预热失败：会话照常打开，但本轮不会有长记忆"}

    def _memory_status(self) -> dict:
        """只读探测记忆库健康度，**不改计数**（这是"看"，不是"读记忆"）。"""
        if self.memory is None:
            return {"attached": False,
                    "note": "未挂记忆库：本轮不注入长记忆"}
        try:
            return {"attached": True, "status": "ok",
                    "stats": self.memory.stats()}     # type: ignore[attr-defined]
        except Exception as exc:                     # noqa: BLE001
            return {"attached": True, "status": "unavailable",
                    "error": f"{type(exc).__name__}: {str(exc)[:200]}"}

    def _memory_context(self, session: Session, utterance: str) -> dict:
        """取本轮的记忆上下文。失败降级为"没有记忆"，**不冒充召回过**。"""
        bridge = self._memory_bridge()
        if bridge is None:
            return {"contract": "memory-context-v1", "status": "detached",
                    "items": [], "note": "未挂记忆库"}
        try:
            payload = bridge.context(task_id=session.dialogue.effective.task_id,
                                     utterance=utterance)
            self._memory_reads += 1
            return payload
        except Exception as exc:                             # noqa: BLE001
            self._memory_failures += 1
            self._memory_last_error = f"{type(exc).__name__}: {str(exc)[:200]}"
            return {"contract": "memory-context-v1", "status": "unavailable",
                    "items": [], "error": self._memory_last_error,
                    "note": "记忆读取失败：本轮按无记忆作答，不伪造召回"}

    def _persist_anchor_locked(self, session: Session) -> str | None:
        """关会话时把**语境完整**的锚点写进长记忆。

        `dialogue.carry_over()` 只在 任务+主体+指标 都齐时才产出；残缺语境
        写进长记忆，下次就会被当成已知事实——所以这里不做任何补全。
        """
        if self.memory is None:
            return None
        carry = session.dialogue.carry_over()
        if not carry:
            return None
        try:
            item_id = self.memory.remember(                 # type: ignore[attr-defined]
                carry["text"], kind=carry["kind"], task_id=carry["task_id"],
                scope="task", payload=carry["payload"], source="session_close")
            self._anchors_written += 1
            return item_id
        except Exception as exc:                             # noqa: BLE001
            self._anchor_failures += 1
            self._anchor_last_error = f"{type(exc).__name__}: {str(exc)[:200]}"
            return None

    def get(self, sid: str) -> Session:
        with self._lock:
            return self._get(sid, self.clock())

    def close(self, sid: str) -> bool:
        with self._lock:
            session = self._items.get(sid)
            existed = session is not None
            if session is not None:
                # 先落锚点再丢会话：锚点只收完整语境，残缺语境不写。
                self._persist_anchor_locked(session)
            self._items.pop(sid, None)
            archived = self.archive is not None and self._forget_archive(sid)
            return existed or bool(archived)

    def _sweep_locked(self, now: float) -> int:
        dead = [s.sid for s in self._items.values() if now - s.updated > self.ttl]
        for sid in dead:
            self._items.pop(sid, None)
            # 内存里过期了，归档也要一起删：不然重启后它又"活"过来。
            self._forget_archive(sid)
        self._expired += len(dead)
        return len(dead)

    def sweep(self) -> int:
        with self._lock:
            return self._sweep_locked(self.clock())

    # -- 交互 -------------------------------------------------------------
    def turn(self, sid: str, utterance: str, given: Mapping[str, object] | None = None,
             *, line: str | None = None) -> dict:
        now = self.clock()
        with self._lock:
            session = self._get(sid, now)
            turn = session.dialogue.turn(utterance, _slots(given))
            session.turns += 1
            session.touch(now)
            if line and line != session.line:
                if line not in WORKFLOW_BY_LINE:
                    raise SessionError(f"未知任务类型 {line}")
                session.line = line           # 换业务线必须显式给，不允许猜
            self._save_archive(session)
            payload = turn.as_dict()
            payload.update({
                "session_id": sid,
                "turn": session.turns,
                "prompt_state": session.dialogue.prompt_state(),
                "workflow": WORKFLOW_BY_LINE[session.line],
                "expires_in": max(0.0, self.ttl - (now - session.updated)),
                "restored": session.restored,
                "history_available": not session.restored,
            })
            # 长记忆上下文：预算内、带出处、is_fact 恒 False。
            # 未挂记忆库时 status=detached，字段仍在，调用方不需要分支判断。
            payload["memory_context"] = self._memory_context(session, utterance)
            return payload

    def state(self, sid: str) -> dict:
        now = self.clock()
        with self._lock:
            session = self._get(sid, now)
            carry = session.dialogue.carry_over()
            return {"contract": CONTRACT, "session_id": sid, "line": session.line,
                    "workflow": WORKFLOW_BY_LINE[session.line],
                    "turns": session.turns,
                    "restored": session.restored,
                    "history_available": not session.restored,
                    "prompt_state": session.dialogue.prompt_state(),
                    "short_memory": list(session.dialogue.short_memory()),
                    "carry_over": carry,
                    "stats": session.dialogue.stats(),
                    "expires_in": max(0.0, self.ttl - (now - session.updated)),
                    "persisted": False, "archived": self.archive is not None,
                    "memory": self._memory_status()}

    def stats(self) -> dict:
        with self._lock:
            payload = {"contract": CONTRACT,
                       "open": len(self._items),
                       "max_sessions": self.max_sessions,
                       "ttl_seconds": self.ttl,
                       "evicted": self._evicted,
                       "expired": self._expired,
                       "archive_failures": self._archive_failures,
                       "archive_last_error": self._archive_last_error,
                       "memory_attached": self.memory is not None,
                       "memory_reads": self._memory_reads,
                       "memory_failures": self._memory_failures,
                       "memory_last_error": self._memory_last_error,
                       "anchors_written": self._anchors_written,
                       "anchor_failures": self._anchor_failures,
                       "anchor_last_error": self._anchor_last_error,
                       "persisted": False,
                       "archived": self.archive is not None,
                       "note": ("evicted/expired/archive_failures 是显式计数，"
                                "用于发现\"上下文莫名丢了\"与归档静默失败；"
                                "memory_failures/anchor_failures 同理，"
                                "记忆读失败按无记忆作答但不冒充召回过")}
        if self.archive is not None:
            try:
                payload["archive"] = self.archive.stats()   # type: ignore[attr-defined]
            except Exception:                               # noqa: BLE001
                payload["archive"] = {"status": "unavailable"}
        return payload


def _slots(given: Mapping[str, object] | None) -> Slots:
    """把 HTTP/CLI 传来的槽位映射成 `Slots`。

    **只认已登记的槽**：多传的键不报错也不生效，因为让未登记字段悄悄进入
    上下文，等于给后续判断塞了来路不明的条件。调用方要加槽，先改 `SLOTS`。
    """
    if not given:
        return Slots()
    metrics = given.get("metrics")
    if isinstance(metrics, str):
        metrics = (metrics,)
    return Slots(
        task_id=_opt(given.get("task_id")),
        entity=_opt(given.get("entity")),
        period=_opt(given.get("period")),
        metrics=tuple(str(m) for m in metrics) if metrics else (),
        basis=_opt(given.get("basis")),
        unit=_opt(given.get("unit")),
    )


def _opt(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
