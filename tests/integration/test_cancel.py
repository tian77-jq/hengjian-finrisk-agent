"""取消语义：提交前检查、旧运行不得提交、已提交数据不删除。"""
from decimal import Decimal

import pytest

from finrisk.service import FactRef
from finrisk.errors import RunCanceled, StateUnknown


def test_patch_commits_when_run_active(ws, task, sample):
    run = ws.new_run(task.task_id)
    res = ws.revise_fact(task, sample["revenue_ytd_2026"], new_value=Decimal("1"),
                         reason="正常提交", run_id=run, expected_version=ws.store.tasks.version(task.task_id))
    assert res.replayed is False
    assert ws.store.runs.get(run)["status"] == "running"


def test_cancel_blocks_subsequent_commit(ws, task, sample):
    run = ws.new_run(task.task_id)
    ws.store.runs.request_cancel(run)
    with pytest.raises(RunCanceled):
        ws.revise_fact(task, sample["revenue_ytd_2026"], new_value=Decimal("1"),
                       reason="取消后提交", run_id=run, expected_version=ws.store.tasks.version(task.task_id))
    assert len(ws.store.facts.revisions(task.task_id, sample["revenue_ytd_2026"].fact_id)) == 1


def test_unknown_run_is_state_unknown(ws, task, sample):
    with pytest.raises(StateUnknown):
        ws.revise_fact(task, sample["revenue_ytd_2026"], new_value=Decimal("1"),
                       reason="未知运行", run_id="RUN-does-not-exist", expected_version=ws.store.tasks.version(task.task_id))


def test_cancel_does_not_delete_committed_data(ws, task, sample):
    run = ws.new_run(task.task_id)
    ws.revise_fact(task, sample["revenue_ytd_2026"], new_value=Decimal("215653"),
                   reason="先提交", run_id=run, expected_version=ws.store.tasks.version(task.task_id))
    ws.store.runs.request_cancel(run)
    ws.store.runs.finish(run, "canceled")
    assert len(ws.store.facts.revisions(task.task_id,
                                        sample["revenue_ytd_2026"].fact_id)) == 2
    assert ws.store.runs.get(run)["status"] == "canceled"


def test_canceled_run_cannot_commit_again(ws, task, sample):
    run = ws.new_run(task.task_id)
    ws.store.runs.request_cancel(run)
    ws.store.runs.finish(run, "canceled")
    with pytest.raises(RunCanceled):
        ws.revise_fact(task, sample["revenue_ytd_2026"], new_value=Decimal("2"),
                       reason="已取消的运行", run_id=run, expected_version=ws.store.tasks.version(task.task_id))
