"""缺口 3：复核记录与导出判定必须闭合。

现状（修复前）：
- `review_id` = (task, claim, claim_version=1, basis_hash)，同一依据下二次复核主键冲突；
- 因此"先接受后驳回"根本写不进去；
- 导出用 `latest_accept`，只要历史上出现过 accept 就一直算通过；
- `can_publish` 与 `export_gate` 各写一套规则。

下面断言修复后必须成立的行为。
"""
from dataclasses import replace

import sqlite3
import pytest

from finrisk import gates
from finrisk.domain import ClaimRef
from finrisk.enums import (CalcStatus, ClaimType, FactOrigin, RefKind, ReviewDecision,
                           ReviewState, SupportStatus)
from finrisk.errors import IdempotencyConflict, InvalidInput
from finrisk.service import FactRef

from _helpers import calc_claim, claim_for, fact, fact_claim, version


def _both(ws, task, claim):
    """同一套判据的两个出口必须一致。"""
    decision = ws.export_decision(task)
    included = claim.claim_id in decision.included
    return included, gates.can_publish(ws.store, claim)


# --------------------------------------------------------------------------- #
# 复核是追加事件，不是覆盖
# --------------------------------------------------------------------------- #
def test_accept_then_reject_keeps_both_events(ws, task, doc):
    rev = fact(ws, task, doc, field_code="revenue", value="215653")
    claim = fact_claim(ws, task, rev, text="营业收入 215653")
    ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="甲")
    ws.review_claim(task, claim, decision=ReviewDecision.REJECT, reviewer="乙",
                    note="复核后发现取数口径不对")

    events = ws.store.reviews.list_for_claim(task.task_id, claim.claim_id)
    assert [e.decision for e in events] == ["accept", "reject"]
    assert [e.seq for e in events] == [1, 2]
    assert len({e.review_id for e in events}) == 2
    assert ws.store.claims.get(task.task_id, claim.claim_id).review_state is ReviewState.REJECTED
    assert claim.claim_id not in ws.export_decision(task).included


def test_reject_then_accept_publishes(ws, task, doc):
    rev = fact(ws, task, doc, field_code="revenue", value="215653")
    claim = fact_claim(ws, task, rev, text="营业收入 215653")
    ws.review_claim(task, claim, decision=ReviewDecision.REJECT, reviewer="甲")
    ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="乙",
                    note="补了证据后接受")

    included, publishable = _both(ws, task, claim)
    assert included is True
    assert publishable is True


def test_latest_decision_wins_not_any_accept(ws, task, doc):
    """历史上有 accept，但最新是 question → 不得只因为"曾接受"就放行。"""
    rev = fact(ws, task, doc, field_code="revenue", value="215653")
    claim = fact_claim(ws, task, rev, text="营业收入 215653")
    ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="甲")
    ws.review_claim(task, claim, decision=ReviewDecision.QUESTION, reviewer="乙")

    included, publishable = _both(ws, task, claim)
    assert included is False
    assert publishable is False


def test_replay_same_request_is_idempotent(ws, task, doc):
    rev = fact(ws, task, doc, field_code="revenue", value="215653")
    claim = fact_claim(ws, task, rev, text="营业收入 215653")
    first = ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="甲",
                            idem_key="rv-1")
    second = ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="甲",
                             idem_key="rv-1")
    assert first.replayed is False
    assert second.replayed is True
    assert second.review.review_id == first.review.review_id
    assert len(ws.store.reviews.list_for_claim(task.task_id, claim.claim_id)) == 1


def test_same_key_different_decision_is_a_conflict_not_a_replay(ws, task, doc):
    """同一幂等键、不同决定 = 调用方把两次不同请求用了同一个键：必须显式报错，
    不能被当成"重放"悄悄吞掉新的决定。"""
    rev = fact(ws, task, doc, field_code="revenue", value="215653")
    claim = fact_claim(ws, task, rev, text="营业收入 215653")
    ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="甲", idem_key="rv-2")
    with pytest.raises(IdempotencyConflict):
        ws.review_claim(task, claim, decision=ReviewDecision.REJECT, reviewer="甲",
                        idem_key="rv-2")
    # 换一个键就作为新事件记录，且成为最新决定
    second = ws.review_claim(task, claim, decision=ReviewDecision.REJECT, reviewer="甲",
                             idem_key="rv-3")
    assert second.replayed is False
    events = ws.store.reviews.list_for_claim(task.task_id, claim.claim_id)
    assert [e.decision for e in events] == ["accept", "reject"]


def test_ordering_does_not_depend_on_timestamp(ws, task, doc):
    """同一秒内多次复核，顺序必须由 seq 决定而不是 created_at。"""
    rev = fact(ws, task, doc, field_code="revenue", value="215653")
    claim = fact_claim(ws, task, rev, text="营业收入 215653")
    for decision in (ReviewDecision.ACCEPT, ReviewDecision.QUESTION,
                     ReviewDecision.REJECT, ReviewDecision.ACCEPT):
        ws.review_claim(task, claim, decision=decision, reviewer="甲")
    events = ws.store.reviews.list_for_claim(task.task_id, claim.claim_id)
    assert [e.seq for e in events] == [1, 2, 3, 4]
    assert [e.decision for e in events] == ["accept", "question", "reject", "accept"]
    assert ws.store.claims.get(task.task_id, claim.claim_id).review_state is ReviewState.ACCEPTED


# --------------------------------------------------------------------------- #
# 导出逐项复核引用有效性（不能只看引用 ID 存在）
# --------------------------------------------------------------------------- #
def test_blocked_calc_is_not_publishable(ws, task, doc):
    rev = fact(ws, task, doc, field_code="revenue", value="215653")
    prior = fact(ws, task, doc, field_code="revenue", value="190000",
                 start=__import__("datetime").date(2025, 1, 1),
                 end=__import__("datetime").date(2025, 9, 30))
    yoy = fact(ws, task, doc, field_code="revenue_yoy", value="8.02",
               unit=__import__("finrisk.enums", fromlist=["UnitCode"]).UnitCode.PCT)
    calc = ws.run_calc(task, "SPEC-004", {"current": FactRef.of(rev),
                                          "prior_direct": FactRef.of(prior),
                                          "disclosed_yoy": FactRef.of(yoy)})
    assert calc.status is CalcStatus.BLOCKED
    claim = calc_claim(ws, task, calc, text="收入同比 8.02%")
    ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="甲")

    included, publishable = _both(ws, task, claim)
    assert included is False
    assert publishable is False


def test_invalidated_calc_is_not_publishable(ws, task, doc):
    ocf = fact(ws, task, doc, field_code="ocf", value="212631")
    profit = fact(ws, task, doc, field_code="profit", value="74262")
    calc = ws.run_calc(task, "SPEC-001", {"ocf": FactRef.of(ocf),
                                          "profit": FactRef.of(profit)})
    claim = calc_claim(ws, task, calc, text="现金含量 2.8633")
    ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="甲")
    # 只把计算标失效，不动线索状态：导出仍必须拦住它
    ws.store.conn.execute("UPDATE calculation SET invalidated=1 WHERE calc_id=?",
                          (calc.calc_id,))
    claim_now = ws.store.claims.get(task.task_id, claim.claim_id)
    included, publishable = _both(ws, task, claim_now)
    assert included is False
    assert publishable is False


def test_changed_basis_invalidates_old_review(ws, task, doc):
    rev = fact(ws, task, doc, field_code="revenue", value="215653")
    claim = fact_claim(ws, task, rev, text="营业收入 215653")
    ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="甲")
    # 线索内容不变，但引用依据被换成另一条事实（模拟依据漂移）
    other = fact(ws, task, doc, field_code="revenue_other", value="215653")
    ws.store.claims.save(replace(
        claim, refs=(ClaimRef(kind=RefKind.FACT, ref_id=other.fact_id,
                              revision_no=other.revision_no),)))
    claim_now = ws.store.claims.get(task.task_id, claim.claim_id)
    included, publishable = _both(ws, task, claim_now)
    assert included is False
    assert publishable is False


def test_superseded_claim_is_excluded(ws, task, doc):
    rev = fact(ws, task, doc, field_code="revenue", value="215653")
    claim = fact_claim(ws, task, rev, text="营业收入 215653")
    ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="甲")
    ws.store.claims.save(replace(claim, superseded_by="CLM-newer"))
    assert claim.claim_id not in ws.export_decision(task).included


def test_good_claim_passes_both_exits(ws, task, doc):
    rev = fact(ws, task, doc, field_code="revenue", value="215653")
    claim = fact_claim(ws, task, rev, text="营业收入 215653")
    ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="甲")
    included, publishable = _both(ws, task, claim)
    assert included is True and publishable is True


def test_gate_gap_does_not_block_other_claims(ws, task, doc):
    """一条被排除不影响其余合格内容；缺口要如实列出。"""
    rev = fact(ws, task, doc, field_code="revenue", value="215653")
    good = fact_claim(ws, task, rev, text="营业收入 215653", seq=1)
    ws.review_claim(task, good, decision=ReviewDecision.ACCEPT, reviewer="甲")
    bad = ws.add_claim(task, text="无证据的判断", claim_type=ClaimType.QUALITATIVE,
                       refs=(), support=SupportStatus.NO_EVIDENCE, seq=2)

    decision = ws.export_decision(task)
    assert decision.allowed is True
    assert good.claim_id in decision.included
    assert any(b["claim_id"] == bad.claim_id for b in decision.blocked)


def test_export_gate_still_has_no_bypass_parameter():
    import inspect
    params = list(inspect.signature(gates.export_gate).parameters)
    assert params == ["store", "task_id"]
