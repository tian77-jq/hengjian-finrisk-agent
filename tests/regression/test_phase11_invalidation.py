"""缺口 2：事实变更后的依赖失效不完整。

现状（修复前）：
- 只覆盖「事实 → 直接计算 → 引用该计算的线索」；
- **直接引用事实**的线索不会失效；
- 两层计算（事实 → 计算 A → 计算 B）不会传递失效；
- `put_fact` 追加修订、`confirm_fact` 改确认状态都不触发任何失效。

下面断言修复后必须成立的行为。
"""
from finrisk.domain import ClaimRef
from finrisk.enums import (Confirmation, FactOrigin, RefKind, ReviewDecision, ReviewState)
from finrisk.service import CalcRef, FactRef

from _helpers import calc_claim, fact, fact_claim, version


def _accept(ws, task, claim):
    ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="甲")
    return ws.store.claims.get(task.task_id, claim.claim_id)


def _fact_claim(ws, task, rev, text, seq=1):
    return fact_claim(ws, task, rev, text=text, seq=seq)


# --------------------------------------------------------------------------- #
# 事实 → 直接引用事实的线索 → 复核
# --------------------------------------------------------------------------- #
def test_claim_referencing_fact_directly_goes_stale(ws, task, doc):
    rev = fact(ws, task, doc, field_code="revenue", value="215653")
    claim = _fact_claim(ws, task, rev, "营业收入 215653 百万元")
    _accept(ws, task, claim)

    ws.revise_fact(task, rev, new_value="215700", reason="人工核对",
                   expected_version=version(ws, task))

    assert ws.store.claims.get(task.task_id, claim.claim_id).review_state is ReviewState.STALE
    assert all(r.stale for r in ws.store.reviews.list_for_claim(task.task_id, claim.claim_id))
    assert claim.claim_id not in ws.export_decision(task).included


# --------------------------------------------------------------------------- #
# 两层计算：事实 → 计算 A → 计算 B → 线索 → 复核
# --------------------------------------------------------------------------- #
def test_two_level_calc_dependency_invalidates(ws, task, doc):
    """注：这里让 SPEC-001 的 profit 角色接一个计算结果，只为验证两层依赖的传播机制，
    不代表该组合有经济含义（产品语义上 SPEC-001 的 profit 应接净利润事实）。"""
    profit = fact(ws, task, doc, field_code="profit", value="74262")
    deducted = fact(ws, task, doc, field_code="profit_deducted", value="73966")
    ocf = fact(ws, task, doc, field_code="ocf", value="212631")

    calc_a = ws.run_calc(task, "SPEC-002A", {"profit": FactRef.of(profit),
                                             "profit_deducted": FactRef.of(deducted)})
    calc_b = ws.run_calc(task, "SPEC-001", {"ocf": FactRef.of(ocf),
                                            "profit": CalcRef(calc_a.calc_id)})
    claim_b = calc_claim(ws, task, calc_b, text="第二层线索", seq=2)
    _accept(ws, task, claim_b)
    claim_a = calc_claim(ws, task, calc_a, text="第一层线索", seq=1)
    _accept(ws, task, claim_a)

    ws.revise_fact(task, profit, new_value="74000", reason="人工核对",
                   expected_version=version(ws, task))

    assert ws.store.calcs.get(task.task_id, calc_a.calc_id).invalidated is True
    assert ws.store.calcs.get(task.task_id, calc_b.calc_id).invalidated is True
    for c in (claim_a, claim_b):
        assert ws.store.claims.get(task.task_id, c.claim_id).review_state is ReviewState.STALE
        assert all(r.stale for r in ws.store.reviews.list_for_claim(task.task_id, c.claim_id))


# --------------------------------------------------------------------------- #
# 确认状态变化也算"影响可用性的变更"
# --------------------------------------------------------------------------- #
def test_confirmation_change_invalidates_dependents(ws, task, doc):
    rev = fact(ws, task, doc, field_code="revenue", value="215653",
               confirmation=Confirmation.CONFIRMED_RULE)
    claim = ws.add_claim(
        task, text="规则确认的收入",
        claim_type=__import__("finrisk.enums", fromlist=["ClaimType"]).ClaimType.NUMERIC,
        refs=(ClaimRef(kind=RefKind.FACT, ref_id=rev.fact_id,
                       revision_no=rev.revision_no),),
        support=__import__("finrisk.enums", fromlist=["SupportStatus"]).SupportStatus.SUPPORTED)
    _accept(ws, task, claim)

    ws.confirm_fact(task, rev, Confirmation.CONFIRMED_HUMAN,
                    expected_version=version(ws, task))

    assert ws.store.claims.get(task.task_id, claim.claim_id).review_state is ReviewState.STALE


def test_put_fact_new_revision_invalidates_dependents(ws, task, doc):
    """`put_fact` 追加修订同样要触发失效，不能只有 `revise_fact` 才管。"""
    rev = fact(ws, task, doc, field_code="revenue", value="215653")
    claim = _fact_claim(ws, task, rev, "营业收入")
    _accept(ws, task, claim)

    key = ws.store.facts.key_of(task.task_id, rev.fact_id)
    ws.put_fact(task, key, value=215700, doc=doc,
                confirmation=Confirmation.CONFIRMED_HUMAN, origin=FactOrigin.MANUAL_CORRECTION)

    assert ws.store.claims.get(task.task_id, claim.claim_id).review_state is ReviewState.STALE


# --------------------------------------------------------------------------- #
# 不误伤：无关的计算、线索、复核保持有效
# --------------------------------------------------------------------------- #
def test_unrelated_items_keep_valid(ws, task, doc):
    revenue = fact(ws, task, doc, field_code="revenue", value="215653")
    profit = fact(ws, task, doc, field_code="profit", value="74262")
    ocf = fact(ws, task, doc, field_code="ocf", value="212631")

    claim_profit = _fact_claim(ws, task, profit, "净利润", seq=2)
    _accept(ws, task, claim_profit)
    calc = ws.run_calc(task, "SPEC-001", {"ocf": FactRef.of(ocf),
                                          "profit": FactRef.of(profit)})
    claim_calc = calc_claim(ws, task, calc, text="现金含量", seq=3)
    _accept(ws, task, claim_calc)

    ws.revise_fact(task, revenue, new_value="215700", reason="只改收入",
                   expected_version=version(ws, task))

    assert ws.store.claims.get(task.task_id, claim_profit.claim_id).review_state \
        is ReviewState.ACCEPTED
    assert ws.store.claims.get(task.task_id, claim_calc.claim_id).review_state \
        is ReviewState.ACCEPTED
    assert ws.store.calcs.get(task.task_id, calc.calc_id).invalidated is False
    assert claim_profit.claim_id in ws.export_decision(task).included


# --------------------------------------------------------------------------- #
# 首次导入与后续修订要有明确区别
# --------------------------------------------------------------------------- #
def test_first_import_is_revision_one_and_has_no_downstream(ws, task, doc):
    rev = fact(ws, task, doc, field_code="revenue", value="215653")
    assert rev.revision_no == 1
    assert rev.supersedes is None
    assert ws.store.calcs.list(task.task_id) == []
    assert ws.store.claims.list(task.task_id) == []
