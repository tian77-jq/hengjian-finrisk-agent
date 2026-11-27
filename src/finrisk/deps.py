"""依赖失效：事实/计算一变，把所有**当前任务内**受影响的条目一次标到位。

传播规则（有向图，只在本任务内闭合）：
    事实修订 ─→ 引用该事实的计算 ─→ 引用该计算的计算 ─→ …（传递闭包）
       │                              │
       └────────────→ 线索 ←──────────┘
                        │
                        └────────→ 复核事件（stale=1）

要点：
- 用 `calc_input.kind` 区分事实/计算引用，因此两层及以上依赖会自动扩散；
- 只标 `stale`，**不删除**任何证据、原文或历史记录；
- 与变更无关的计算/线索/复核不进入结果集。
"""
from __future__ import annotations

from dataclasses import dataclass

from .enums import RefKind


@dataclass(frozen=True, slots=True)
class Invalidation:
    calcs: tuple[str, ...] = ()
    claims: tuple[str, ...] = ()
    reviews: tuple[str, ...] = ()

    @property
    def touched(self) -> bool:
        return bool(self.calcs or self.claims or self.reviews)


def _calcs_using(c, task_id: str, kind: RefKind, ref_ids) -> list[str]:
    ids = list(dict.fromkeys(ref_ids))
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    rows = c.execute(
        f"SELECT DISTINCT ci.calc_id FROM calc_input ci JOIN calculation cal"
        f" ON cal.calc_id=ci.calc_id"
        f" WHERE cal.task_id=? AND ci.kind=? AND ci.ref_id IN ({marks})",
        (task_id, kind.value, *ids)).fetchall()
    return [r["calc_id"] for r in rows]


def _claims_using(c, task_id: str, kind: RefKind, ref_ids) -> list[str]:
    ids = list(dict.fromkeys(ref_ids))
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    rows = c.execute(
        f"SELECT DISTINCT cr.claim_id FROM claim_ref cr JOIN claim cl"
        f" ON cl.claim_id=cr.claim_id"
        f" WHERE cl.task_id=? AND cr.kind=? AND cr.ref_id IN ({marks})",
        (task_id, kind.value, *ids)).fetchall()
    return [r["claim_id"] for r in rows]


def invalidate(c, task_id: str, *, fact_ids=(), calc_ids=()) -> Invalidation:
    """在一个已开启的事务里执行失效传播。返回被标记的 ID 集合。"""
    facts = list(dict.fromkeys(fact_ids))
    roots = list(dict.fromkeys(calc_ids))

    # 1) 计算闭包：事实 → 计算，再 计算 → 计算
    affected_calcs: list[str] = []
    frontier = _calcs_using(c, task_id, RefKind.FACT, facts) + roots
    while frontier:
        new = [cid for cid in dict.fromkeys(frontier) if cid not in affected_calcs]
        if not new:
            break
        affected_calcs.extend(new)
        frontier = _calcs_using(c, task_id, RefKind.CALC, new)

    for cid in affected_calcs:
        c.execute("UPDATE calculation SET invalidated=1 WHERE calc_id=?", (cid,))

    # 2) 线索：直接引用事实的 + 引用任一受影响计算的
    claims = list(dict.fromkeys(
        _claims_using(c, task_id, RefKind.FACT, facts)
        + _claims_using(c, task_id, RefKind.CALC, affected_calcs)))

    # 3) 复核事件：受影响线索的全部复核标 stale（保留，不删除）
    reviews: list[str] = []
    for cid in claims:
        rows = c.execute(
            "SELECT review_id FROM review WHERE claim_id=? AND task_id=? AND stale=0",
            (cid, task_id)).fetchall()
        reviews.extend(r["review_id"] for r in rows)
        c.execute("UPDATE review SET stale=1 WHERE claim_id=? AND task_id=?", (cid, task_id))
        c.execute("UPDATE claim SET review_state='stale' WHERE claim_id=? AND task_id=?",
                  (cid, task_id))

    return Invalidation(calcs=tuple(affected_calcs), claims=tuple(claims),
                        reviews=tuple(reviews))
