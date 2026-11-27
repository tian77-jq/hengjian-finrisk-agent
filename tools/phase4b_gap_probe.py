"""Phase 4B 五处缺陷的反例复现 / 修复后复验探针。

只写临时目录与 `var/phase4b/`，不改演示数据、共享知识库，也不发起真实 provider 调用。
输出 `reproduced: true` 表示**缺陷仍然存在**；修复后全项应为 false。

用法：
    python tools/phase4b_gap_probe.py                       # gap-probe-before.json
    python tools/phase4b_gap_probe.py --out after          # gap-probe-after.json
    python tools/phase4b_gap_probe.py --out after-refresh  # 新标签，不覆盖历史快照
"""
from __future__ import annotations

import json
import sys
import tempfile
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finrisk import explain, modeladapter  # noqa: E402
from finrisk.enums import CalcStatus, Confirmation, PeriodType, UnitCode  # noqa: E402
from finrisk.explainprompt import (SCHEMA_VERSION, SYSTEM_PROMPT,  # noqa: E402
                                   ValidationContext, validate_output)
from finrisk.modeladapter import ModelRequest, ModelRuntime, StubProvider  # noqa: E402
from finrisk.modelconfig import for_tests  # noqa: E402
from finrisk.numrefs import classify_numbers  # noqa: E402
from finrisk.service import FactRef, Workspace  # noqa: E402

STUB = for_tests(mode="stub")
RESULT: dict[str, object] = {}


def make_ws(root: Path, name: str = "finrisk.db", seed: str = "p4b-gap"):
    w = Workspace(root / name)
    t = w.new_task(seed=seed)
    d = w.add_document(t, file_sha256="a" * 64, page_count=2,
                       source_url="https://example.invalid/p4b.pdf",
                       announcement_id="ANN-P4B-1")
    ev = w.add_evidence(t, d, page=1, quote="营业收入 215,653 百万元")
    key = w.fact_key(t, field_code="revenue",
                     period_start=date(2026, 1, 1), period_end=date(2026, 9, 30),
                     period_type=PeriodType.DURATION_YTD, unit_code=UnitCode.CNY_MM)
    rev = w.put_fact(t, key, value=Decimal("215653"), doc=d, evidence=ev,
                     raw_value_str="215,653", raw_text="营业收入 215,653 百万元",
                     confirmation=Confirmation.CONFIRMED_HUMAN)
    return w, t, d, ev, rev


def valid_output(inp) -> str:
    """构造一份当前校验器会接受的解释输出（口径绑定到实际引用的事实）。"""
    ev = sorted(inp.ctx.evidence_ids)
    cal = sorted(inp.ctx.calc_ids)
    fids = sorted(inp.ctx.fact_ids)[:1]
    scope = inp.ctx.scope_of(fids[0]) if fids and hasattr(inp.ctx, "scope_of") else None
    it = {
        "item_id": "EI-1", "phenomenon": "经营现金流与净利润的关系待解释",
        "kind": "disclosure_fact",
        "fact_refs": fids, "calc_refs": cal[:1], "evidence_refs": ev[:1],
        "candidate_refs": [], "support_extent": "披露原文支持到已列示期间与合并口径",
        "possible_causes": [], "hypotheses": [], "insufficient": [],
        "cannot_conclude": [],
        "entity_id": scope["entity_id"] if scope else sorted(inp.ctx.entity_ids)[0],
        "period": scope["period"] if scope else sorted(inp.ctx.periods)[0],
        "unit_code": scope["unit_code"] if scope else sorted(inp.ctx.unit_codes)[0],
        "value_ref": {"calc_id": cal[0], "value": inp.ctx.calc_values[cal[0]]} if cal else None,
    }
    return json.dumps({"schema_version": SCHEMA_VERSION, "task_id": inp.task_id,
                       "explanation_items": [it], "global_gaps": [],
                       "global_cannot_conclude": []}, ensure_ascii=False)


def gap1_input_eligibility(root: Path) -> dict:
    w, t, d, _, rev = make_ws(root)
    try:
        ev2 = w.add_evidence(t, d, page=1, quote="未确认指标 77777 百万元")
        key2 = w.fact_key(t, field_code="unconfirmed_metric",
                          period_start=date(2026, 1, 1), period_end=date(2026, 9, 30),
                          period_type=PeriodType.DURATION_YTD, unit_code=UnitCode.CNY_MM)
        w.put_fact(t, key2, value=Decimal("77777"), doc=d, evidence=ev2,
                   raw_value_str="77777", confirmation=Confirmation.UNCONFIRMED)
        calc = w.run_calc(t, "SPEC-001", {"ocf": FactRef.of(rev),
                                          "profit": FactRef.of(rev)})
        w.store.calcs.save(replace(calc, status=CalcStatus.BLOCKED,
                                   invalidated=True, historical=True,
                                   result=Decimal("999.99")))
        inp = explain.build_explanation_input(w, t.task_id)
        unconfirmed = [f["fact_id"] for f in inp.payload["facts"]
                       if f["confirmation"] == Confirmation.UNCONFIRMED.value]
        bad_calc = calc.calc_id in {c["calc_id"] for c in inp.payload["calculations"]}
        bad_value = "999.99" in inp.ctx.allowed_values
        trust = "已由代码确认、可作为依据的材料" in SYSTEM_PROMPT
        return {"reproduced": bool(unconfirmed) or bad_calc or bad_value or trust,
                "unconfirmed_fact_ids_sent": unconfirmed,
                "blocked_calc_sent": bad_calc,
                "blocked_result_in_allowed_values": bad_value,
                "prompt_still_claims_all_confirmed": trust,
                "fact_count": len(inp.payload["facts"]),
                "calc_count": len(inp.payload["calculations"]),
                "excluded_count": len(inp.payload.get("excluded_materials", []))}
    finally:
        w.close()


def gap2_reuse_and_isolation(root: Path) -> dict:
    w, t, d, _, _ = make_ws(root)
    w2 = None
    try:
        inp = explain.build_explanation_input(w, t.task_id)
        rt = ModelRuntime(STUB, StubProvider(valid_output(inp), config=STUB))
        d1 = explain.generate_draft(w, task_id=t.task_id, config=STUB,
                                    runtime=rt, request_id="REQ-gap2-stub")
        d2 = explain.generate_draft(w, task_id=t.task_id,
                                    config=for_tests(mode="real"),
                                    request_id="REQ-gap2-real")
        stub_reused_by_real = (d2.get("reused") is True
                               and d2.get("status") == "generated"
                               and (d2.get("call") or {}).get("test_double") is True)
        w2 = Workspace(root / "other.db")
        t2 = w2.new_task(seed="p4b-gap")
        shared = [x["draft_id"] for x in explain.list_drafts(w2, t2.task_id)
                  if x["draft_id"] == d1["draft_id"]]
        return {"reproduced": bool(stub_reused_by_real or shared
                                   or explain._root(w) == explain._root(w2)),
                "stub_draft_status": d1.get("status"),
                "stub_reused_by_real_mode": stub_reused_by_real,
                "second_call_status": d2.get("status"),
                "second_call_reused": d2.get("reused"),
                "draft_root_workspace_a": str(explain._root(w)),
                "draft_root_workspace_b": str(explain._root(w2)),
                "same_root": explain._root(w) == explain._root(w2),
                "ws_a_draft_visible_from_ws_b": shared}
    finally:
        w.close()
        if w2 is not None:
            w2.close()


class _FakeRealAdapter:
    """只用于预算探针：返回不带 test_double 的结构化结果（不联网）。"""

    is_test_double = False

    def invoke(self, req):
        return modeladapter.ModelResult(request_id=req.request_id,
                                        status="ok", raw_text="{}",
                                        model_identity="fake/no-network",
                                        usage={"total_cost": 0.6})


def gap3_budget_not_enforced(root: Path) -> dict:
    cfg = for_tests(mode="stub", max_calls_total=1, max_calls_per_task=1,
                    cost_budget=1.0)
    req = ModelRequest(request_id="REQ-gap3", messages=({"role": "user",
                                                          "content": "x"},),
                       max_output_tokens=10, timeout_seconds=1.0,
                       payload_hash="h", prompt_version="n5-explain-v1",
                       schema_version="n5-explain-schema-v1",
                       task_id="TSK-gap3")
    ledger_path = root / "budget.json"
    if not hasattr(modeladapter, "BudgetLedger"):
        return {"reproduced": True, "note": "无持久预算账本类"}
    # 模拟连续点击 / 重新运行 CLI / 进程重启：每次都新建 Runtime，重新 load 账本
    statuses = []
    for i in range(2):
        ledger = modeladapter.BudgetLedger.load(ledger_path)
        rt = ModelRuntime(cfg, _FakeRealAdapter(), budget=ledger)
        statuses.append(rt.invoke(req)[0].status)
    ledger = modeladapter.BudgetLedger.load(ledger_path)
    return {"reproduced": statuses[1] == "ok",
            "cap_total": cfg.max_calls_total,
            "cap_per_task": cfg.max_calls_per_task,
            "statuses_across_two_runtimes": statuses,
            "ledger_total_calls": ledger.total_calls,
            "ledger_spent": round(ledger.spent, 4),
            "persistent_ledger_exists": ledger_path.is_file()}


def gap4_schema_scope_and_numbers() -> dict:
    base = dict(
        task_id="TSK-1", fact_ids=frozenset({"FCT-A", "FCT-B"}),
        calc_ids=frozenset({"CAL-1"}), evidence_ids=frozenset({"EV-1"}),
        candidate_ids=frozenset(), entity_ids=frozenset({"ENT-A", "ENT-B"}),
        periods=frozenset({"P1", "P2"}), unit_codes=frozenset({"U1", "U2"}),
        calc_values={"CAL-1": "2.8633"},
        allowed_values=frozenset({"2.8633"}), allowed_tokens=frozenset({"2.8633"}))
    scopes = {
        "fact_scopes": {"FCT-A": {"entity_id": "ENT-A", "period": "P1",
                                  "unit_code": "U1"},
                        "FCT-B": {"entity_id": "ENT-B", "period": "P2",
                                  "unit_code": "U2"}},
        "calc_scopes": {"CAL-1": {"entity_id": "ENT-A", "period": "P1",
                                  "unit_code": "U1"}},
    }
    try:
        ctx = ValidationContext(**base, **scopes)
        scope_available = True
    except TypeError:      # 修复前的上下文不支持逐引用口径
        ctx = ValidationContext(**base)
        scope_available = False

    item = {"item_id": "EI-1", "phenomenon": "经营现金流与净利润的关系待解释",
            "kind": "disclosure_fact", "fact_refs": ["FCT-A"],
            "calc_refs": ["CAL-1"], "evidence_refs": ["EV-1"], "candidate_refs": [],
            "support_extent": "支持到已列示期间", "possible_causes": [],
            "hypotheses": [], "insufficient": [], "cannot_conclude": [],
            "entity_id": "ENT-A", "period": "P2", "unit_code": "U1",
            "value_ref": {"calc_id": "CAL-1", "value": "2.8633"}}
    body = {"schema_version": SCHEMA_VERSION, "task_id": "TSK-1",
            "explanation_items": [item], "global_gaps": [],
            "global_cannot_conclude": []}
    mixed = validate_output(json.dumps(body, ensure_ascii=False), ctx).ok
    body2 = dict(body)
    body2["extra_top_key"] = "should be rejected by additionalProperties=false"
    body2["explanation_items"] = [dict(item, extra_item_key=1)]
    body2["global_gaps"] = 123
    extra = validate_output(json.dumps(body2, ensure_ascii=False), ctx).ok

    cjk = classify_numbers("本期为215653元", allowed_values=set(),
                           allowed_tokens=set())
    cjk_missed = "215653" not in cjk.unsourced
    code6 = classify_numbers("无来源业务数值 123456", allowed_values=set(),
                             allowed_tokens=set())
    code6_masked = "123456" in code6.metadata
    return {"reproduced": bool(mixed or extra or cjk_missed or code6_masked),
            "scope_fields_supported": scope_available,
            "mixed_scope_accepted": mixed,
            "extra_keys_and_wrong_type_accepted": extra,
            "cjk_adjacent_number_missed": cjk_missed,
            "six_digit_number_auto_masked_as_code": code6_masked,
            "cjk_scan_unsourced": list(cjk.unsourced),
            "code6_metadata": list(code6.metadata)}


def gap5_review_without_rechecking_basis(root: Path) -> dict:
    w, t, d, _, _ = make_ws(root)
    try:
        inp = explain.build_explanation_input(w, t.task_id)
        rt = ModelRuntime(STUB, StubProvider(valid_output(inp), config=STUB))
        draft = explain.generate_draft(w, task_id=t.task_id, config=STUB,
                                       runtime=rt, request_id="REQ-gap5")
        old_basis = draft["basis_hash"]
        w.add_evidence(t, d, page=2, quote="复核前新增的依据片段")
        current_basis = explain.compute_basis_hash(w, t.task_id)
        accepted = True
        try:
            explain.record_review(w, draft_id=draft["draft_id"],
                                  decision="accept", reviewer="probe",
                                  expect_basis=old_basis)
        except ValueError:
            accepted = False
        after = explain.load_draft(w, draft["draft_id"])
        return {"reproduced": accepted and current_basis != old_basis,
                "draft_status_before_review": draft["status"],
                "basis_changed": current_basis != old_basis,
                "review_accepted_on_old_basis": accepted,
                "draft_status_after_review": after.get("status") if after else None}
    finally:
        w.close()


def main() -> int:
    out_dir = ROOT / "var" / "phase4b"
    out_dir.mkdir(parents=True, exist_ok=True)
    if "--out" in sys.argv:
        idx = sys.argv.index("--out")
        tag = sys.argv[idx + 1] if idx + 1 < len(sys.argv) else "after"
    else:
        tag = "before"
    with tempfile.TemporaryDirectory(prefix="p4b-gap-") as td:
        root = Path(td)
        for name, fn in (
            ("gap1_input_eligibility", gap1_input_eligibility),
            ("gap2_reuse_and_isolation", gap2_reuse_and_isolation),
            ("gap5_review_basis", gap5_review_without_rechecking_basis),
        ):
            case_root = root / (name + "-dir")
            case_root.mkdir(parents=True, exist_ok=True)
            RESULT[name] = fn(case_root)
        RESULT["gap3_budget"] = gap3_budget_not_enforced(root)
        RESULT["gap4_schema_scope_numbers"] = gap4_schema_scope_and_numbers()
    RESULT["_meta"] = {"purpose": "True = 缺陷仍可复现；修复后应全为 false",
                       "run_tag": tag,
                       "scope": "仅临时目录，未改演示数据，未发起任何真实 provider 调用"}
    text = json.dumps(RESULT, ensure_ascii=False, indent=2)
    print(text)
    (out_dir / f"gap-probe-{tag}.json").write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
