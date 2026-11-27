"""EVAL-061 上下文交互：归档失败必须可观测，上下文截断必须结构化。

两条都是「把原来藏在自然语言/静默分支里的事实变成可断言字段」——
不改变业务裁决，只让「上下文是否完整」「归档是否成功」能被证明或证伪。
"""
from __future__ import annotations

import pytest

from finrisk.capability.session import DialogueSessions
from finrisk.capability.sessionstore import SessionArchive
from finrisk.intent import IntentContext, MAX_TURNS, Turn


class BrokenArchive:
    """模拟磁盘故障：save 抛异常，其他接口保持可用。"""

    def save(self, *args, **kwargs):
        raise OSError("disk full")

    def forget(self, sid: str) -> bool:
        return True

    def load(self, sid: str) -> dict | None:
        return None

    def stats(self) -> dict:
        return {"status": "ok"}


def test_archive_failure_is_counted_not_silently_swallowed():
    sessions = DialogueSessions(archive=BrokenArchive())
    sid = sessions.open()["session_id"]

    # 归档坏掉不能让一次正常对话失败
    turn = sessions.turn(sid, "看交通银行", {"entity": "交通银行"})
    assert turn["session_id"] == sid

    stats = sessions.stats()
    assert stats["archive_failures"] == 1
    assert "OSError" in stats["archive_last_error"]
    assert "disk full" in stats["archive_last_error"]

    # 多次失败要累加，不能只记最后一次
    sessions.turn(sid, "费率呢", {"metrics": ["管理费率"]})
    assert sessions.stats()["archive_failures"] == 2
    assert sessions.stats()["archive_last_error"].startswith("OSError")


def test_healthy_archive_reports_zero_failures(tmp_path):
    store = SessionArchive(tmp_path / "sessions.db")
    sessions = DialogueSessions(archive=store)
    sid = sessions.open()["session_id"]
    sessions.turn(sid, "看交通银行", {"entity": "交通银行"})
    stats = sessions.stats()
    assert stats["archive_failures"] == 0
    assert stats["archive_last_error"] is None
    assert stats["archive"]["saves"] == 1       # 真实写入，不是「unavailable」占位
    assert stats["archive"]["utterance_stored"] is False
    store.close()


def _ctx(turn_count: int, *, utterance: str = "净利润呢") -> IntentContext:
    return IntentContext(
        utterance=utterance, task_id="TSK-1", task_version=1,
        recent_turns=tuple(Turn("user", f"第{i}轮") for i in range(turn_count)),
    )


def test_context_budget_distinguishes_turn_drop_from_text_truncation():
    # 轮数被裁剪，但每轮文本都短：turns_dropped>0 而 truncated=False
    payload = _ctx(9).minimize()
    budget = payload["context_budget"]
    assert budget["turns_total"] == 9
    assert budget["turns_sent"] == MAX_TURNS
    assert budget["turns_dropped"] == 9 - MAX_TURNS
    assert budget["truncated"] is False
    assert len(payload["recent_turns"]) == MAX_TURNS

    # 文本被截断才置 truncated=True
    long_payload = _ctx(1, utterance="这是一句很长的话" * 500).minimize()
    long_budget = long_payload["context_budget"]
    assert long_budget["truncated"] is True
    assert long_budget["truncation_count"] > 0


def test_context_budget_is_zero_when_nothing_dropped():
    budget = _ctx(2).minimize()["context_budget"]
    assert budget["turns_dropped"] == 0
    assert budget["referable_dropped"] == 0
    assert budget["truncated"] is False


def test_fingerprint_covers_context_budget():
    # 只有上下文预算不同 → 指纹必须不同，才能事后证明「发出去的是什么」
    short = _ctx(2).fingerprint()
    long = _ctx(9).fingerprint()
    assert short != long
    assert _ctx(2).fingerprint() == short
