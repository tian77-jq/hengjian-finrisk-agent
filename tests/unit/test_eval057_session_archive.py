"""EVAL-057 会话归档：跨进程恢复槽位，但**不把对话原文写进磁盘**。

这两条是一起的：只做恢复、不管隐私，就等于悄悄多存了一份敏感副本；
只讲隐私、不做恢复，用户重启后照样丢上下文。所以用例成对写。
"""
from __future__ import annotations

import json

import pytest

from finrisk.capability.dialogue import Dialogue, Slots
from finrisk.capability.session import DialogueSessions, SessionExpired, SessionNotFound
from finrisk.capability.sessionstore import SessionArchive


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture()
def archive(tmp_path):
    store = SessionArchive(tmp_path / "sessions.db")
    yield store
    store.close()


def test_slots_saved_but_utterance_never_reaches_disk(tmp_path, archive):
    sessions = DialogueSessions(archive=archive)
    sid = sessions.open(line="risk_review")["session_id"]
    sessions.turn(sid, "看交通银行 2026 年半年度营业收入",
                  {"entity": "交通银行", "metrics": ["营业收入"],
                   "period": "2026年半年度"})
    raw = (tmp_path / "sessions.db").read_bytes().decode("utf-8", "ignore")
    assert "看交通银行 2026 年半年度营业收入" not in raw
    assert "交通银行" in raw                     # 槽位在
    row = archive.load(sid)
    assert row["slots"]["entity"] == "交通银行"
    assert row["utterance_stored"] is False


def test_new_process_restores_slots_and_continues_turn_numbering(tmp_path):
    first = DialogueSessions(archive=SessionArchive(tmp_path / "s.db"))
    sid = first.open(line="wealth_edu")["session_id"]
    first.turn(sid, "看这只产品", {"entity": "示例稳健增利90天"})
    first.turn(sid, "费率呢", {"metrics": ["管理费率"]})

    second = DialogueSessions(archive=SessionArchive(tmp_path / "s.db"))
    reopened = second.open(sid=sid)
    assert reopened["restored"] is True and reopened["turns"] == 2
    assert reopened["ttl_restarted"] is True
    turn = second.turn(sid, "那锁定期呢", {"metrics": ["锁定期"]})
    assert turn["seq"] == 3                       # 序号接上，不从头开始
    assert turn["effective"]["entity"] == "示例稳健增利90天"
    assert turn["restored"] is True
    assert turn["history_available"] is False     # 原话没落盘，恢复后看不到


def test_restored_session_reports_no_history(tmp_path):
    first = DialogueSessions(archive=SessionArchive(tmp_path / "s.db"))
    sid = first.open()["session_id"]
    first.turn(sid, "第一家", {"entity": "交通银行"})
    second = DialogueSessions(archive=SessionArchive(tmp_path / "s.db"))
    state = second.state(sid)
    assert state["restored"] is True
    assert state["short_memory"] == []            # 不伪造历史
    assert state["prompt_state"]["effective"]["entity"] == "交通银行"


def test_close_removes_archive_row(tmp_path):
    archive = SessionArchive(tmp_path / "s.db")
    sessions = DialogueSessions(archive=archive)
    sid = sessions.open()["session_id"]
    sessions.turn(sid, "看交通银行", {"entity": "交通银行"})
    assert archive.load(sid) is not None
    assert sessions.close(sid) is True
    assert archive.load(sid) is None
    archive.close()


def test_expired_session_is_not_resurrected_by_archive(tmp_path):
    clock = Clock()
    archive = SessionArchive(tmp_path / "s.db")
    sessions = DialogueSessions(archive=archive, ttl=60.0, clock=clock)
    sid = sessions.open()["session_id"]
    sessions.turn(sid, "看交通银行", {"entity": "交通银行"})
    clock.now += 120.0
    with pytest.raises(SessionExpired):
        sessions.turn(sid, "还在吗", {})
    assert archive.load(sid) is None              # 过期即从归档删除
    archive.close()


def test_unknown_sid_creates_new_session_not_restore(tmp_path):
    sessions = DialogueSessions(archive=SessionArchive(tmp_path / "s.db"))
    opened = sessions.open(sid="does-not-exist")
    assert opened["session_id"] == "does-not-exist"
    assert opened["restored"] is False


def test_without_archive_behaviour_is_unchanged(tmp_path):
    sessions = DialogueSessions()
    sid = sessions.open()["session_id"]
    assert sessions.turn(sid, "看交通银行", {"entity": "交通银行"})["restored"] is False
    assert sessions.stats()["archived"] is False
    other = DialogueSessions()
    with pytest.raises(SessionNotFound):
        other.state(sid)


def test_archive_stats_are_counted_not_estimated(tmp_path):
    archive = SessionArchive(tmp_path / "s.db")
    sessions = DialogueSessions(archive=archive)
    sid = sessions.open()["session_id"]
    sessions.turn(sid, "看交通银行", {"entity": "交通银行"})
    stats = sessions.stats()["archive"]
    assert stats["rows"] == 1 and stats["saves"] == 1
    assert stats["utterance_stored"] is False
    archive.close()


def test_corrupt_row_is_ignored_not_half_restored(tmp_path, archive):
    sessions = DialogueSessions(archive=archive)
    sid = sessions.open()["session_id"]
    sessions.turn(sid, "看交通银行", {"entity": "交通银行"})
    # 直接把 slots 列写坏：恢复必须当作"没有"，不能拿半个上下文
    archive._db.execute("UPDATE dialogue_sessions SET slots='{broken' WHERE sid=?", (sid,))
    archive._db.commit()
    archive.close()
    reopened = SessionArchive(tmp_path / "sessions.db")
    fresh = DialogueSessions(archive=reopened)
    assert reopened.load(sid) is None
    opened = fresh.open(sid=sid)
    assert opened["restored"] is False
    reopened.close()


def test_dialogue_seed_does_not_fake_turns():
    dialogue = Dialogue(task_id=None, prior_turns=5)
    dialogue.seed(Slots(entity="交通银行"))
    assert dialogue.seq == 5
    assert dialogue.effective.entity == "交通银行"
    assert dialogue.short_memory() == ()
    turn = dialogue.turn("同比增长多少", Slots(metrics=("营业收入",)))
    assert turn.seq == 6


def test_archive_payload_is_json_slots_only(tmp_path, archive):
    sessions = DialogueSessions(archive=archive)
    sid = sessions.open(line="invest_research")["session_id"]
    sessions.turn(sid, "两期对一下", {"entity": "交通银行", "metrics": ["营业收入", "净利润"]})
    payload = archive.load(sid)
    assert json.loads(json.dumps(payload["slots"], ensure_ascii=False))["metrics"] == [
        "营业收入", "净利润"]
    assert payload["line"] == "invest_research"
