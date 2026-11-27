"""审计：独立连接、独立事务、立即提交。

业务事务回滚**不影响**审计；审计也不参与业务门禁判定（避免"日志写失败就阻断业务"）。
"""
from __future__ import annotations

from pathlib import Path

from ..ids import execution_id
from ..store.db import connect, dumps


class AuditLog:
    def __init__(self, db_path: str | Path):
        self.conn = connect(db_path)

    def write(self, kind: str, *, task_id: str | None = None, run_id: str | None = None,
              payload: dict | None = None) -> str:
        from ..domain import utcnow
        event_id = "AUD-" + execution_id(run_id or "-", kind, self.count() + 1)[4:]
        self.conn.execute(
            "INSERT INTO audit(event_id,task_id,run_id,kind,payload,created_at)"
            " VALUES(?,?,?,?,?,?)",
            (event_id, task_id, run_id, kind, dumps(payload or {}), utcnow().isoformat()))
        return event_id

    def count(self, kind: str | None = None) -> int:
        if kind is None:
            row = self.conn.execute("SELECT COUNT(*) AS n FROM audit").fetchone()
        else:
            row = self.conn.execute("SELECT COUNT(*) AS n FROM audit WHERE kind=?",
                                    (kind,)).fetchone()
        return int(row["n"])

    def kinds(self) -> list[str]:
        return [r["kind"] for r in self.conn.execute(
            "SELECT kind FROM audit ORDER BY created_at")]

    def close(self) -> None:
        self.conn.close()
