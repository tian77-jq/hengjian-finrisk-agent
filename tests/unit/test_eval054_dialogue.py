"""EVAL-054：会话内上下文（短记忆）与多轮槽位解析的回归用例。

这份测试盯的是**代码裁定**，不是模型理解：
- 该继承的继承（第二轮只问"同比增长多少"不能丢主体与期间）；
- 该覆盖的覆盖（换指标要生效并记录 changed）；
- 该问的问（变更未给值、空输入、歧义、指代无对象）；
- 不该串的不串（换任务清任务级槽；残缺语境不写长记忆）。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from finrisk.capability.dialogue import Dialogue, Slots, replay

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import eval_dialogue_gold as gold_runner  # noqa: E402


# --------------------------------------------------------------------------- #
# 基准集：12 个场景 / 31 轮
# --------------------------------------------------------------------------- #
def test_dialogue_gold_fixture_is_valid():
    cases = gold_runner.load(gold_runner.FIXTURE)
    assert len(cases) >= 12
    ids = [c["case_id"] for c in cases]
    assert len(set(ids)) == len(ids)
    for case in cases:
        assert case["script"], f"{case['case_id']} 脚本为空"
        # expect 要么为空（只看 action 不细究），要么与轮数对齐
        if case.get("expect"):
            assert len(case["expect"]) == len(case["script"]), case["case_id"]


def test_dialogue_gold_all_cases_pass():
    results = [gold_runner.run_case(c) for c in gold_runner.load(gold_runner.FIXTURE)]
    failed = [(r["case_id"], r["problems"]) for r in results if not r["ok"]]
    assert failed == [], failed


# --------------------------------------------------------------------------- #
# 单点行为
# --------------------------------------------------------------------------- #
def test_inherit_keeps_previous_slots():
    d = Dialogue()
    d.turn("看 601328 的三季报营业收入",
           Slots(entity="LST-SH:601328", period="2026Q3", metrics=("营业收入",)))
    t = d.turn("同比增长多少", Slots())
    assert t.action == "inherit"
    assert t.effective.entity == "LST-SH:601328"
    assert t.effective.period == "2026Q3"
    assert t.effective.metrics == ("营业收入",)


def test_override_records_changed():
    d = Dialogue()
    d.turn("看营业收入", Slots(entity="ISS-1", metrics=("营业收入",)))
    t = d.turn("换成归母净利润", Slots(metrics=("归母净利润",)))
    assert t.action == "override" and t.changed == ("metrics",)
    assert t.effective.metrics == ("归母净利润",)
    assert t.effective.entity == "ISS-1"          # 没被换掉的槽要留住


def test_change_marker_without_value_clarifies():
    """说"换一个"却不说换成什么，必须澄清；沉默沿用旧值就是答错东西。"""
    d = Dialogue()
    d.turn("看营业收入", Slots(entity="ISS-1", metrics=("营业收入",)))
    t = d.turn("不是这个，换一个", Slots())
    assert t.action == "clarify"
    assert t.clarification["slot"] == "metrics"


def test_empty_input_clarifies_instead_of_explaining():
    d = Dialogue()
    t = d.turn("", Slots())
    assert t.action == "empty_input" and not t.ok
    assert "空" in t.clarification["question"]


def test_ambiguous_metric_asks_instead_of_guessing():
    d = Dialogue()
    t = d.turn("利润怎么样", Slots())
    assert t.action == "clarify"
    assert len(t.clarification["candidates"]) >= 3
    assert "营业利润" in t.clarification["question"]


def test_ambiguous_metric_resolved_by_entry_is_not_asked_again():
    d = Dialogue()
    t = d.turn("利润情况", Slots(entity="ISS-1", metrics=("净利润",)))
    assert t.action == "override" and t.effective.metrics == ("净利润",)


def test_switch_task_clears_task_scoped_slots():
    d = Dialogue(task_id="TSK-A")
    d.turn("看这家公司的营业收入",
           Slots(entity="ISS-1", period="2026Q3", metrics=("营业收入",)))
    t = d.turn("换一个任务", Slots(task_id="TSK-B"))
    assert t.action == "switch_task"
    assert t.effective.task_id == "TSK-B"
    assert t.effective.entity is None and t.effective.metrics == ()


def test_anaphora_without_antecedent_clarifies():
    d = Dialogue()
    t = d.turn("它怎么样", Slots())
    assert t.action == "clarify"
    assert "指" in t.clarification["question"]


# --------------------------------------------------------------------------- #
# 输出与长记忆衔接
# --------------------------------------------------------------------------- #
def test_prompt_state_contains_only_effective_slots():
    d = Dialogue()
    d.turn("看营业收入", Slots(entity="ISS-1", metrics=("营业收入",)))
    state = d.prompt_state()
    assert state["effective"] == {"entity": "ISS-1", "metrics": ["营业收入"]}
    assert "basis" not in state["effective"]      # 未确定的槽不得自行补全


def test_carry_over_requires_complete_context():
    """残缺语境写进长记忆，下次会被当成已知事实——这里必须拒绝。"""
    d = Dialogue()
    d.turn("看营业收入", Slots(entity="ISS-1", metrics=("营业收入",)))
    assert d.carry_over() is None                  # 缺 task_id

    d2 = Dialogue(task_id="TSK-C")
    d2.turn("核验营业收入", Slots(entity="ISS-1", metrics=("营业收入",)))
    carry = d2.carry_over()
    assert carry is not None and carry["kind"] == "dialogue_anchor"
    assert carry["payload"]["metrics"] == ["营业收入"]


def test_short_memory_keeps_recent_turns():
    d = Dialogue()
    for i in range(6):
        d.turn(f"第 {i} 轮", Slots(metrics=("营业收入",)))
    assert len(d.short_memory(n=3)) == 3
    assert d.short_memory(n=3)[-1]["seq"] == 6


def test_max_turns_truncates_history_but_keeps_slots():
    d = Dialogue(max_turns=3)
    d.turn("看营业收入", Slots(entity="ISS-1", metrics=("营业收入",)))
    for i in range(6):
        d.turn(f"继续 {i}", Slots())
    assert d.seq == 3
    assert d.effective.metrics == ("营业收入",)


def test_reset_clears_everything():
    d = Dialogue(task_id="TSK-A")
    d.turn("看营业收入", Slots(entity="ISS-1", metrics=("营业收入",)))
    d.reset(task_id="TSK-B")
    assert d.seq == 0 and d.effective.entity is None


def test_replay_returns_auditable_trace():
    out = replay([{"utterance": "看营业收入",
                   "slots": {"entity": "ISS-1", "metrics": ["营业收入"]}},
                  {"utterance": "同比增长呢", "slots": {}}])
    assert out["stats"]["turns"] == 2
    assert [r["action"] for r in out["turns"]] == ["override", "inherit"]
    assert json.loads(json.dumps(out, ensure_ascii=False))["turns"][1]["action"] == "inherit"
