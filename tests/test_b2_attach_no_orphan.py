"""B2/HJ-02 回归：聊天库 INSERT 失败时，主库不能留下孤儿任务。

修前：`chat_service.py:1153` 先调 `persist_for_chat` 在主库建任务 + 文档 + 事实并提交，
1161 行再 INSERT 到聊天库。聊天库写失败（锁超时 / 磁盘满）时用户看到"上传失败"，
但主库已经多了一条没有附件记录的任务（出现在 /api/bootstrap 列表里）。
本文件在修前跑会 fail，修后 pass。
"""
from __future__ import annotations

import base64
import sqlite3
from pathlib import Path

import pytest

from finrisk.errors import InvalidInput
from finrisk.web.chat_service import ChatService
from finrisk.web.server import Workbench

ROOT = Path(__file__).resolve().parents[1]


def _real_report() -> bytes:
    return next((ROOT / "var/sources/files/44").glob("*.pdf")).read_bytes()


class _FailingChatDb:
    """包装真实的聊天库连接：只让 `INSERT INTO attachment` 抛错，其余透传。"""

    def __init__(self, inner):
        self._inner = inner

    def execute(self, sql, params=()):
        if sql.lstrip().upper().startswith("INSERT INTO ATTACHMENT VALUES"):
            raise sqlite3.OperationalError("database is locked")
        return self._inner.execute(sql, params)

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def __enter__(self):
        self._inner.__enter__()
        return self

    def __exit__(self, *args):
        return self._inner.__exit__(*args)


@pytest.fixture
def workbench(tmp_path):
    return Workbench(db=tmp_path / "product.db", out_dir=tmp_path / "out", requested_mode="normal", port=0)


def _chat_seeded_tasks(workbench) -> list[str]:
    ws = workbench.workspace()
    try:
        rows = ws.store.tasks.conn.execute("SELECT task_id FROM task").fetchall()
    finally:
        ws.close()
    return [row["task_id"] for row in rows]


def test_chat_db_insert_failure_leaves_no_orphan_task(workbench, monkeypatch) -> None:
    service = ChatService(workbench)
    cid = service.new()["conversation"]["id"]
    assert _chat_seeded_tasks(workbench) == []

    real_connect = service.connect

    def connect_with_failing_insert():
        return _FailingChatDb(real_connect())

    monkeypatch.setattr(service, "connect", connect_with_failing_insert)
    with pytest.raises(sqlite3.OperationalError):
        service.attach(cid, "年报.pdf", base64.b64encode(_real_report()).decode())

    # 主库里不能有这条 chat:financial: 种子的任务
    orphan = _chat_seeded_tasks(workbench)
    assert orphan == [], f"聊天库写失败后主库仍留下了任务：{orphan}"
    # 聊天库也不能有半截记录（事务回滚）
    monkeypatch.undo()
    with service.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM attachment").fetchone()[0] == 0


def test_successful_attach_still_persists_task_and_attachment(workbench) -> None:
    """对照组：正常路径下主库任务与聊天库附件都要在，且 task_id 一致。"""
    service = ChatService(workbench)
    cid = service.new()["conversation"]["id"]
    state = service.attach(cid, "年报.pdf", base64.b64encode(_real_report()).decode())
    attachment = state["attachments"][-1]
    task_id = attachment["document_evidence"]["task_id"]
    assert task_id
    assert task_id in _chat_seeded_tasks(workbench)
    assert state["conversation"]["task_id"] == task_id


def test_persist_failure_rolls_back_chat_db_too(workbench, monkeypatch) -> None:
    """另一侧：主库写失败时，聊天库不能留下没有 task_id 的附件。"""
    service = ChatService(workbench)
    cid = service.new()["conversation"]["id"]

    import finrisk.web.document_evidence as de

    def boom(*args, **kwargs):
        raise RuntimeError("synthetic main-store failure")

    monkeypatch.setattr(de, "persist_for_chat", boom)
    with pytest.raises(Exception):
        service.attach(cid, "年报.pdf", base64.b64encode(_real_report()).decode())
    with service.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM attachment").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM attachment_evidence").fetchone()[0] == 0
