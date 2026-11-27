"""会话归档：让"重启之后上下文还在"，同时**不落盘对话原文**。

为什么不直接存对话
------------------
存原文最省事，也最容易出事：那是一份没有审批、没有脱敏、也没有过期策略的
敏感数据副本。本项目对"多一份副本"这件事一直是拒绝的。

所以归档只存**结构化槽位**：任务、主体、期间、指标、口径、单位，加上轮数与
最后一次动作。恢复之后，下一轮能接上"现在在说哪个主体、哪个指标"；
而"刚才那几句话原文是什么"，恢复后如实显示"本地没有历史"。

它带来的一个诚实代价
--------------------
闲置计时用的是单调时钟，重启后无意义。所以恢复时会**重置闲置计时**，
并在返回值里写 `ttl_restarted=True`——重启期间那段空隙不计入过期判断，
这件事要让调用方看得见，而不是假装没发生。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

CONTRACT = "session-archive-v1"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS dialogue_sessions (
    sid         TEXT PRIMARY KEY,
    line        TEXT NOT NULL,
    slots       TEXT NOT NULL,   -- 只存生效槽的 JSON，不存任何对话原文
    turns       INTEGER NOT NULL,
    last_action TEXT,
    updated_at  TEXT NOT NULL
)
"""


class SessionArchive:
    """SQLite 归档。只保存槽位；`utterance_stored` 恒为 0。"""

    def __init__(self, path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=10.0)
        self._db.execute(_SCHEMA)
        self._db.commit()
        self._saves = 0
        self._restores = 0

    # -- 写 ---------------------------------------------------------------
    def save(self, sid: str, line: str, slots: dict, turns: int,
             last_action: str | None, *, now: float | None = None) -> None:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S",
                              time.localtime(now if now is not None else time.time()))
        payload = json.dumps(slots, ensure_ascii=False, sort_keys=True)
        with self._lock:
            self._db.execute(
                "INSERT INTO dialogue_sessions(sid, line, slots, turns, last_action, updated_at)"
                " VALUES(?,?,?,?,?,?)"
                " ON CONFLICT(sid) DO UPDATE SET line=excluded.line, slots=excluded.slots,"
                " turns=excluded.turns, last_action=excluded.last_action,"
                " updated_at=excluded.updated_at",
                (sid, line, payload, int(turns), last_action or "", stamp))
            self._db.commit()
            self._saves += 1

    def forget(self, sid: str) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM dialogue_sessions WHERE sid=?", (sid,))
            self._db.commit()
            return cur.rowcount > 0

    # -- 读 ---------------------------------------------------------------
    def load(self, sid: str) -> dict | None:
        with self._lock:
            row = self._db.execute(
                "SELECT sid, line, slots, turns, last_action, updated_at"
                " FROM dialogue_sessions WHERE sid=?", (sid,)).fetchone()
            if row is None:
                return None
            self._restores += 1
        try:
            slots = json.loads(row[2])
        except json.JSONDecodeError:
            # 归档坏了就当没有：宁可让用户新建会话，也不恢复半个上下文。
            return None
        if not isinstance(slots, dict):
            return None
        return {"sid": row[0], "line": row[1], "slots": slots, "turns": int(row[3]),
                "last_action": row[4] or None, "updated_at": row[5],
                "utterance_stored": False}

    def stats(self) -> dict:
        with self._lock:
            count = self._db.execute("SELECT COUNT(*) FROM dialogue_sessions").fetchone()[0]
            return {"contract": CONTRACT, "path": str(self.path), "rows": int(count),
                    "saves": self._saves, "restores": self._restores,
                    "utterance_stored": False,
                    "note": "只归档槽位；对话原文不进磁盘"}

    def close(self) -> None:
        with self._lock:
            self._db.close()
