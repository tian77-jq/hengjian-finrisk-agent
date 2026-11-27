# -*- coding: utf-8 -*-
"""Phase 1.1 行为探针：用**当前**服务入口逐条验证六类问题已不可再触发。

修复前的同一批探针（旧 API）输出留在 `docs/phase11_gap_probe_before.txt`。
现在这一版走新入口，打印的是"被哪条规则挡住、原因是什么"。
"""
from __future__ import annotations

import json
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finrisk.domain import ClaimRef  # noqa: E402
from finrisk.enums import (ClaimType, Confirmation, RefKind, ReviewDecision,  # noqa: E402
                           SupportStatus, UnitCode)
from finrisk.errors import VersionConflict  # noqa: E402
from finrisk.service import FactRef, Workspace  # noqa: E402

OUT: list[str] = []


def say(tag: str, text: str) -> None:
    line = f"[{tag}] {text}"
    print(line)
    OUT.append(line)


def guard(tag: str, fn):
    say(tag, "-" * 40)
    try:
        fn()
    except Exception as exc:                        # noqa: BLE001 - 探针
        say(tag, f"被拒绝 → {type(exc).__name__}: {str(exc)[:200]}")


def add_fact(ws, task, doc, *, code="ocf", value="212631", unit=UnitCode.CNY_MM,
             confirmation=Confirmation.CONFIRMED_HUMAN, with_ev=True):
    key = ws.fact_key(task, field_code=code, period_start=task.period_start,
                      period_end=task.period_end, period_type=task.period_type,
                      unit_code=unit)
    ev = ws.add_evidence(task, doc, page=12, quote=f"{code} {value}") if with_ev else None
    return ws.put_fact(task, key, value=Decimal(value), doc=doc, evidence=ev,
                       confirmation=confirmation, column_label=code, raw_value_str=value)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="finrisk-probe-"))
    ws = Workspace(tmp / "probe.db")
    try:
        task = ws.new_task(seed="probe")
        doc = ws.import_document(task, file_sha256="0" * 64, page_count=24).document

        def probe1():
            unconf = add_fact(ws, task, doc, code="bad_ocf",
                              confirmation=Confirmation.UNCONFIRMED)
            good = add_fact(ws, task, doc, code="profit", value="74262")
            ws.run_calc(task, "SPEC-001", {"ocf": FactRef.of(unconf),
                                           "profit": FactRef.of(good)})

        def probe1b():
            good = add_fact(ws, task, doc, code="profit", value="74262")
            ws.run_calc(task, "SPEC-001", {"ocf": ("FCT-forged", 1),
                                           "profit": FactRef.of(good)})

        def probe2():
            rev = add_fact(ws, task, doc, code="revenue", value="215653")
            claim = ws.add_claim(task, text="收入 215653", claim_type=ClaimType.NUMERIC,
                                 refs=(ClaimRef(RefKind.FACT, rev.fact_id, rev.revision_no),),
                                 support=SupportStatus.SUPPORTED)
            ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="甲")
            ws.revise_fact(task, rev, new_value=Decimal("215700"), reason="改收入",
                           expected_version=ws.store.tasks.version(task.task_id))
            now = ws.store.claims.get(task.task_id, claim.claim_id)
            dec = ws.export_decision(task)
            say("2", f"事实改版后：review_state={now.review_state.value}，"
                     f"仍在 included？{claim.claim_id in dec.included}")

        def probe2b():
            profit = add_fact(ws, task, doc, code="profit2", value="74262")
            ded = add_fact(ws, task, doc, code="deducted2", value="73966")
            ocf2 = add_fact(ws, task, doc, code="ocf2", value="212631")
            from finrisk.service import CalcRef
            a = ws.run_calc(task, "SPEC-002A", {"profit": FactRef.of(profit),
                                                "profit_deducted": FactRef.of(ded)})
            b = ws.run_calc(task, "SPEC-001", {"ocf": FactRef.of(ocf2),
                                               "profit": CalcRef(a.calc_id)})
            ws.revise_fact(task, profit, new_value=Decimal("74000"), reason="改净利润",
                           expected_version=ws.store.tasks.version(task.task_id))
            say("2b", f"A.invalidated={ws.store.calcs.get(task.task_id, a.calc_id).invalidated} "
                      f"B.invalidated={ws.store.calcs.get(task.task_id, b.calc_id).invalidated}")

        def probe3():
            rev = add_fact(ws, task, doc, code="revenue2", value="215653")
            claim = ws.add_claim(task, text="收入 215653", claim_type=ClaimType.NUMERIC,
                                 refs=(ClaimRef(RefKind.FACT, rev.fact_id, rev.revision_no),),
                                 support=SupportStatus.SUPPORTED, seq=90)
            first = ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="甲")
            second = ws.review_claim(task, claim, decision=ReviewDecision.REJECT, reviewer="乙")
            rows = ws.store.reviews.list_for_claim(task.task_id, claim.claim_id)
            dec = ws.export_decision(task)
            say("3", f"两条事件 seq={[r.seq for r in rows]} decisions="
                     f"{[r.decision for r in rows]}；最新={second.review.decision}；"
                     f"仍在 included？{claim.claim_id in dec.included}")
            say("3", f"事件 ID 不同？{first.review.review_id != second.review.review_id}")

        def probe4():
            t1 = ws.new_task(seed="dup-1")
            t2 = ws.new_task(seed="dup-2")
            d1 = ws.import_document(t1, file_sha256="c" * 64, page_count=24)
            d2 = ws.import_document(t2, file_sha256="c" * 64, page_count=24)
            again = ws.import_document(t1, file_sha256="c" * 64, page_count=24)
            say("4", f"任务1={d1.document.doc_id} 任务2={d2.document.doc_id} "
                     f"互不相同={d1.document.doc_id != d2.document.doc_id}")
            say("4", f"任务1 重复导入复用同一文档={again.reused} "
                     f"variant={again.document.variant_no}")

        def probe5():
            ocf3 = add_fact(ws, task, doc, code="ocf3", value="212631")
            pr3 = add_fact(ws, task, doc, code="profit3", value="74262")
            calc = ws.run_calc(task, "SPEC-001", {"ocf": FactRef.of(ocf3),
                                                  "profit": FactRef.of(pr3)})
            for i in ws.store.calcs.get(task.task_id, calc.calc_id).inputs:
                say("5", f"{i.role}: value={i.value} unit={i.unit_code.value} "
                         f"currency={i.currency} entity={i.entity_id} "
                         f"period={i.period_start}~{i.period_end} type={i.period_type.value} "
                         f"source={i.source_value}{i.source_unit_code.value}")

        def probe6():
            rev = add_fact(ws, task, doc, code="revenue3", value="215653")
            v = ws.store.tasks.version(task.task_id)
            a = ws.revise_fact(task, rev, new_value=Decimal("215700"), reason="人工核对",
                               expected_version=v, idem_key="req-A")
            b = ws.revise_fact(task, rev, new_value=Decimal("215700"), reason="人工核对",
                               expected_version=ws.store.tasks.version(task.task_id),
                               idem_key="req-B")
            say("6", f"两个不同请求同内容：patch A={a.patch_id} B={b.patch_id} "
                     f"不同={a.patch_id != b.patch_id}")

        def probe6b():
            rev = add_fact(ws, task, doc, code="revenue4", value="215653")
            seen = ws.store.tasks.version(task.task_id)
            ws.revise_fact(task, rev, new_value=Decimal("215700"), reason="第一次",
                           expected_version=seen)
            try:
                ws.revise_fact(task, rev, new_value=Decimal("215800"), reason="旧视图再改",
                               expected_version=seen)
                say("6b", "！！旧视图再改竟然成功")
            except VersionConflict as exc:
                say("6b", f"旧视图再改被拒绝 → {exc}")

        for tag, fn in [("1", probe1), ("1b", probe1b), ("2", probe2), ("2b", probe2b),
                        ("3", probe3), ("4", probe4), ("5", probe5), ("6", probe6),
                        ("6b", probe6b)]:
            guard(tag, fn)
    finally:
        ws.close()

    Path(ROOT / "docs" / "phase11_probe_after.txt").write_text("\n".join(OUT) + "\n",
                                                              encoding="utf-8")
    print("\n" + "=" * 70)
    print("以上每段是【修复后】的实际行为；修复前的对照见 docs/phase11_gap_probe_before.txt")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
