"""Phase 1.1 回归测试共用工厂。

这些测试都从**服务入口**（`Workspace`）触发，不直接测辅助判定函数。
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from finrisk.domain import ClaimRef, FactKey
from finrisk.enums import (Adjustment, Basis, ClaimType, Confirmation, FactOrigin,
                           PeriodType, RefKind, SupportStatus, UnitCode)
from finrisk.service import CalcRef, FactRef


def fact(ws, task, doc, *, field_code="revenue", value="100", unit=UnitCode.CNY_MM,
         basis=Basis.CONSOLIDATED, confirmation=Confirmation.CONFIRMED_HUMAN,
         with_evidence=True, origin=FactOrigin.DISCLOSURE, start=None, end=None,
         ptype=PeriodType.DURATION_YTD, entity_id=None, ambiguity=()):
    """按需造一条事实修订（默认：有证据、已确认、可用）。"""
    start = start or task.period_start
    end = end or task.period_end
    if ptype is PeriodType.INSTANT:
        start = end
    key = ws.fact_key(task, field_code=field_code, period_start=start, period_end=end,
                      period_type=ptype, unit_code=unit, basis=basis)
    if entity_id is not None:
        key = FactKey(field_code=key.field_code, entity_id=entity_id, basis=key.basis,
                      adjustment=key.adjustment, period_start=key.period_start,
                      period_end=key.period_end, period_type=key.period_type,
                      unit_code=key.unit_code, currency=key.currency)
    ev = None
    if with_evidence:
        ev = ws.add_evidence(task, doc, page=12, quote=f"{field_code} {value}",
                             section_title="主要会计数据", locator_hint=field_code)
    return ws.put_fact(task, key, value=Decimal(value), doc=doc, evidence=ev,
                       column_label=field_code, raw_value_str=value,
                       confirmation=confirmation, origin=origin,
                       ambiguity_flags=tuple(ambiguity))


def claim_for(ws, task, *, refs, text="线索", support=SupportStatus.SUPPORTED, seq=1,
              claim_type=ClaimType.NUMERIC):
    return ws.add_claim(task, text=text, claim_type=claim_type, refs=refs,
                        support=support, seq=seq)


def fact_claim(ws, task, rev, **kw):
    return claim_for(ws, task, refs=(ClaimRef(kind=RefKind.FACT, ref_id=rev.fact_id,
                                              revision_no=rev.revision_no),), **kw)


def calc_claim(ws, task, calc, **kw):
    return claim_for(ws, task, refs=(ClaimRef(kind=RefKind.CALC, ref_id=calc.calc_id),), **kw)


def version(ws, task) -> int:
    return ws.store.tasks.version(task.task_id)


__all__ = ["FactRef", "CalcRef", "fact", "claim_for", "fact_claim", "calc_claim", "version",
           "Adjustment", "Basis", "ClaimType", "Confirmation", "date", "Decimal",
           "FactOrigin", "PeriodType", "SupportStatus", "UnitCode", "RefKind", "ClaimRef"]
