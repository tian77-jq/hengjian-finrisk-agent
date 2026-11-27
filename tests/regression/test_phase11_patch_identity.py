"""缺口 6（顺带核对）：Patch 身份与乐观锁。

现状（修复前）：
- `patch_id = hash(task, reason, payload_hash)`：两个不同逻辑请求、内容相同 → 同一个 patch_id，
  第二次直接撞主键；
- `payload_hash` 只含 (fact, value, reason)，confirmation / origin / evidence / 单位都不在内，
  同一 idem_key 下换确认状态也判成"重放"；
- `revise_fact` 自己读最新 task version，调用方拿旧视图改也不会冲突。
"""
import pytest

from finrisk.errors import IdempotencyConflict, VersionConflict
from finrisk.enums import Confirmation, FactOrigin, RevisionKind

from _helpers import fact, version


def test_two_requests_same_content_do_not_collide(ws, task, doc):
    rev = fact(ws, task, doc, field_code="revenue", value="215653")
    a = ws.revise_fact(task, rev, new_value="215700", reason="人工核对",
                       expected_version=version(ws, task), idem_key="req-A")
    b = ws.revise_fact(task, rev, new_value="215700", reason="人工核对",
                       expected_version=version(ws, task), idem_key="req-B")
    assert a.replayed is False and b.replayed is False
    assert a.patch_id != b.patch_id
    assert len(ws.store.facts.revisions(task.task_id, rev.fact_id)) == 3


def test_payload_hash_covers_origin(ws, task, doc):
    """Phase 2B：`origin` 由 `kind` 决定（correction → MANUAL_CORRECTION，
    override → MANUAL_OVERRIDE）。同键换语义必须判成不同请求，落库的来源也必须跟着变。"""
    rev = fact(ws, task, doc, field_code="revenue", value="215653")
    ws.revise_fact(task, rev, new_value="215700", reason="人工核对",
                   expected_version=version(ws, task), idem_key="req-D",
                   kind=RevisionKind.CORRECTION)
    with pytest.raises(IdempotencyConflict):
        ws.revise_fact(task, rev, new_value="215700", reason="人工核对",
                       expected_version=version(ws, task), idem_key="req-D",
                       kind=RevisionKind.OVERRIDE)

    ws.revise_fact(task, rev, new_value="215700", reason="人工核对",
                   expected_version=version(ws, task), idem_key="req-D2",
                   kind=RevisionKind.OVERRIDE)
    origins = [r.origin for r in ws.store.facts.revisions(task.task_id, rev.fact_id)]
    assert origins[1:] == [FactOrigin.MANUAL_CORRECTION, FactOrigin.MANUAL_OVERRIDE]


def test_payload_hash_covers_confirmation(ws, task, doc):
    """Phase 2B：人工修改不再接受调用方自填确认状态，一律落 `confirmed_human`；
    同一逻辑请求重放必须返回同一补丁，内容变了则是新请求、必须冲突。"""
    rev = fact(ws, task, doc, field_code="revenue", value="215653")
    first = ws.revise_fact(task, rev, new_value="215700", reason="人工核对",
                           expected_version=version(ws, task), idem_key="req-C",
                           kind=RevisionKind.CORRECTION)
    replay = ws.revise_fact(task, rev, new_value="215700", reason="人工核对",
                            expected_version=version(ws, task), idem_key="req-C",
                            kind=RevisionKind.CORRECTION)
    assert replay.replayed is True
    assert replay.patch_id == first.patch_id
    assert len(ws.store.facts.revisions(task.task_id, rev.fact_id)) == 2

    with pytest.raises(IdempotencyConflict):
        ws.revise_fact(task, rev, new_value="215800", reason="人工核对",
                       expected_version=version(ws, task), idem_key="req-C",
                       kind=RevisionKind.CORRECTION)

    after = ws.store.facts.effective(task.task_id, rev.fact_id)
    assert after.confirmation is Confirmation.CONFIRMED_HUMAN
    assert after.origin is FactOrigin.MANUAL_CORRECTION


def test_expected_version_is_required(ws, task, doc):
    rev = fact(ws, task, doc, field_code="revenue", value="215653")
    with pytest.raises(TypeError):
        ws.revise_fact(task, rev, new_value="215700", reason="漏传版本")


def test_stale_expected_version_conflicts(ws, task, doc):
    rev = fact(ws, task, doc, field_code="revenue", value="215653")
    seen = version(ws, task)
    ws.revise_fact(task, rev, new_value="215700", reason="第一次",
                   expected_version=seen)
    with pytest.raises(VersionConflict):
        ws.revise_fact(task, rev, new_value="215800", reason="拿着旧视图再改",
                       expected_version=seen)


def test_other_writer_bumps_version_so_stale_write_fails(ws, task, doc):
    a = fact(ws, task, doc, field_code="revenue", value="215653")
    b = fact(ws, task, doc, field_code="profit", value="74262")
    seen = version(ws, task)
    ws.revise_fact(task, b, new_value="74000", reason="另一处修改",
                   expected_version=seen)
    with pytest.raises(VersionConflict):
        ws.revise_fact(task, a, new_value="215700", reason="基于旧版本的修改",
                       expected_version=seen)
