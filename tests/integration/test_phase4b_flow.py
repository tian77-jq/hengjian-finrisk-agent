"""Phase 4B（离线，真实 Workspace）：服务端筛选、工作区隔离、复用身份、
预算入口与复核重核的正反例与故障注入。

所有「生成成功」都来自明确标注的 StubProvider（test_double=True）。
本文件不评价模型语义表现，也不发起任何真实 provider 调用。
"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from finrisk import explain
from finrisk.enums import CalcStatus, Confirmation, PeriodType, UnitCode
from finrisk.explainprompt import SCHEMA_VERSION
from finrisk.modeladapter import (BudgetLedger, ModelResult, ModelRuntime,
                                  StubProvider)
from finrisk.modelconfig import for_tests
from finrisk.service import FactRef, Workspace

STUB = for_tests(mode="stub")


@pytest.fixture()
def ready(ws, task, doc, sample):
    calc = ws.run_calc(task, "SPEC-001", {
        "ocf": FactRef.of(sample["ocf_ytd_2026"]),
        "profit": FactRef.of(sample["profit_ytd_2026"])})
    return ws, task, doc, sample, calc


def _output(inp, **over) -> str:
    cal = sorted(inp.ctx.calc_ids)
    fids = sorted(inp.ctx.fact_ids)[:1]
    ev = [f["evidence_id"] for f in inp.payload["facts"] if f["fact_id"] in fids]
    scope = inp.ctx.scope_of(fids[0]) if fids else None
    it = {
        "item_id": "EI-1", "phenomenon": "经营现金流与净利润的关系待解释",
        "kind": "disclosure_fact", "fact_refs": fids,
        "calc_refs": cal[:1], "evidence_refs": ev[:1], "candidate_refs": [],
        "support_extent": "披露原文支持到已列示期间与合并口径",
        "possible_causes": [], "hypotheses": [], "insufficient": [],
        "cannot_conclude": [],
        "entity_id": scope["entity_id"] if scope else sorted(inp.ctx.entity_ids)[0],
        "period": scope["period"] if scope else sorted(inp.ctx.periods)[0],
        "unit_code": scope["unit_code"] if scope else sorted(inp.ctx.unit_codes)[0],
        "value_ref": ({"calc_id": cal[0], "value": inp.ctx.calc_values[cal[0]]}
                      if cal and inp.ctx.scope_of(cal[0]) == scope else None),
    }
    it.update(over.pop("item", {}))
    body = {"schema_version": SCHEMA_VERSION, "task_id": inp.task_id,
            "explanation_items": [it], "global_gaps": [],
            "global_cannot_conclude": []}
    body.update(over)
    return json.dumps(body, ensure_ascii=False)


def _runtime(outcome, *, label="p4b-flow") -> ModelRuntime:
    return ModelRuntime(STUB, StubProvider(outcome, config=STUB, label=label))


def _generate(ws, task_id, outcome=None, *, runtime=None, **kw):
    inp = explain.build_explanation_input(ws, task_id, kw.get("focus", ()))
    text = (outcome(inp) if callable(outcome) else
            outcome if outcome is not None else _output(inp))
    rt = runtime or _runtime(text)
    return explain.generate_draft(ws, task_id=task_id, config=STUB,
                                  runtime=rt, **kw)


def _mini(root: Path, name: str, seed: str = "p4b-same-seed"):
    w = Workspace(root / name)
    t = w.new_task(seed=seed)
    d = w.add_document(t, file_sha256="b" * 64, page_count=2,
                       source_url="https://example.invalid/p4b.pdf",
                       announcement_id="ANN-P4B-2")
    ev = w.add_evidence(t, d, page=1, quote="营业收入 215,653 百万元")
    key = w.fact_key(t, field_code="revenue",
                     period_start=date(2026, 1, 1), period_end=date(2026, 9, 30),
                     period_type=PeriodType.DURATION_YTD, unit_code=UnitCode.CNY_MM)
    rev = w.put_fact(t, key, value=Decimal("215653"), doc=d, evidence=ev,
                     raw_value_str="215,653", confirmation=Confirmation.CONFIRMED_HUMAN)
    return w, t, d, rev


class FakeRealAdapter:
    is_test_double = False

    def invoke(self, request):
        return ModelResult(request_id=request.request_id, status="ok",
                           raw_text="{}", model_identity="fake/no-network",
                           usage={"total_cost": 0.2})


# --------------------------------------------------------------------------- #
# ① 输入构造：服务端按可用资格筛选
# --------------------------------------------------------------------------- #
def test_all_facts_and_calcs_in_input_are_code_verified(ready):
    ws, task, _, _, _ = ready
    p = explain.build_explanation_input(ws, task.task_id).payload
    assert p["facts"] and p["calculations"]
    assert all(f["eligibility"] == "code_verified" for f in p["facts"])
    assert all(c["eligibility"] == "code_verified" for c in p["calculations"])
    assert "excluded_materials" in p
    assert "服务端" in p["input_material_policy"]


def test_unconfirmed_fact_is_filtered_out_and_listed_as_excluded(ready):
    ws, task, doc, _, _ = ready
    ev = ws.add_evidence(task, doc, page=3, quote="未确认指标 77777 百万元")
    key = ws.fact_key(task, field_code="unconfirmed_metric",
                      period_start=date(2026, 1, 1), period_end=date(2026, 9, 30),
                      period_type=PeriodType.DURATION_YTD, unit_code=UnitCode.CNY_MM)
    bad = ws.put_fact(task, key, value=Decimal("77777"), doc=doc, evidence=ev,
                      raw_value_str="77777", confirmation=Confirmation.UNCONFIRMED)
    inp = explain.build_explanation_input(ws, task.task_id)
    assert bad.fact_id not in inp.ctx.fact_ids
    assert "77777" not in inp.ctx.allowed_values
    hit = [x for x in inp.payload["excluded_materials"] if x["id"] == bad.fact_id]
    assert hit and any("confirmation=" in r for r in hit[0]["reasons"])


def test_ambiguous_fact_is_filtered_out(ready):
    ws, task, doc, _, _ = ready
    ev = ws.add_evidence(task, doc, page=4, quote="有歧义的指标 88888 百万元")
    key = ws.fact_key(task, field_code="ambiguous_metric",
                      period_start=date(2026, 1, 1), period_end=date(2026, 9, 30),
                      period_type=PeriodType.DURATION_YTD, unit_code=UnitCode.CNY_MM)
    bad = ws.put_fact(task, key, value=Decimal("88888"), doc=doc, evidence=ev,
                      raw_value_str="88888", confirmation=Confirmation.CONFIRMED_HUMAN,
                      ambiguity_flags=("column_split",))
    inp = explain.build_explanation_input(ws, task.task_id)
    assert bad.fact_id not in inp.ctx.fact_ids
    hit = [x for x in inp.payload["excluded_materials"] if x["id"] == bad.fact_id]
    assert hit and any("ambiguity:" in r for r in hit[0]["reasons"])


@pytest.mark.parametrize("status", [CalcStatus.BLOCKED, CalcStatus.NOT_SUPPORTED,
                                    CalcStatus.SKIPPED])
def test_non_applied_calc_is_filtered_out(ready, status):
    ws, task, _, _, calc = ready
    ws.store.calcs.save(replace(calc, status=status, result=Decimal("999.99")))
    inp = explain.build_explanation_input(ws, task.task_id)
    assert calc.calc_id not in inp.ctx.calc_ids
    assert "999.99" not in inp.ctx.allowed_values
    assert "999.99" not in inp.ctx.calc_values.values()
    hit = [x for x in inp.payload["excluded_materials"] if x["id"] == calc.calc_id]
    assert hit and any("status=" in r for r in hit[0]["reasons"])


def test_invalidated_and_historical_calcs_are_filtered_out(ready):
    ws, task, _, _, calc = ready
    ws.store.calcs.save(replace(calc, invalidated=True, historical=True,
                                result=Decimal("888.88")))
    inp = explain.build_explanation_input(ws, task.task_id)
    assert calc.calc_id not in inp.ctx.calc_ids
    hit = [x for x in inp.payload["excluded_materials"] if x["id"] == calc.calc_id]
    assert hit
    reasons = " ".join(hit[0]["reasons"])
    assert "invalidated" in reasons and "historical_recalculation" in reasons


def test_candidate_values_are_not_allowed_business_numbers(ready):
    ws, task, _, _, _ = ready
    inp = explain.build_explanation_input(
        ws, task.task_id,
        retrieval_candidates=[{"candidate_id": "CND-RET-777",
                               "value": "777777",
                               "quote": "候选资料提到 777777 百万元"}])
    assert "777777" not in inp.ctx.allowed_values
    assert "777777" not in inp.ctx.allowed_tokens
    assert all(c["support_status"] == "candidate"
               for c in inp.payload["candidates"])


def test_excluded_id_cannot_be_used_as_a_reference(ready):
    ws, task, doc, _, _ = ready
    ev = ws.add_evidence(task, doc, page=5, quote="未确认指标 66666 百万元")
    key = ws.fact_key(task, field_code="unconfirmed_two",
                      period_start=date(2026, 1, 1), period_end=date(2026, 9, 30),
                      period_type=PeriodType.DURATION_YTD, unit_code=UnitCode.CNY_MM)
    bad = ws.put_fact(task, key, value=Decimal("66666"), doc=doc, evidence=ev,
                      confirmation=Confirmation.UNCONFIRMED)
    d = _generate(ws, task.task_id,
                  lambda inp: _output(inp, item={"fact_refs": [bad.fact_id]}))
    assert d["status"] == "failed"
    assert any(bad.fact_id in e for e in d["failure"]["errors"])


# --------------------------------------------------------------------------- #
# ② 复用身份与工作区隔离
# --------------------------------------------------------------------------- #
def test_two_db_files_in_same_directory_have_isolated_drafts(tmp_path: Path):
    a, ta, _, _ = _mini(tmp_path, "a.db")
    b, tb, _, _ = _mini(tmp_path, "b.db")
    try:
        d = _generate(a, ta.task_id)
        assert d["status"] == "generated"
        assert explain._root(a) != explain._root(b)
        assert explain.list_drafts(b, tb.task_id) == []
        assert explain.load_draft(b, d["draft_id"]) is None
        with pytest.raises(ValueError):
            explain.record_review(b, draft_id=d["draft_id"], decision="accept",
                                  reviewer="cross", expect_basis=d["basis_hash"])
    finally:
        a.close()
        b.close()


def test_stub_draft_is_never_reused_by_real_mode(ready):
    ws, task, _, _, _ = ready
    d1 = _generate(ws, task.task_id)
    assert d1["status"] == "generated"
    d2 = explain.generate_draft(ws, task_id=task.task_id,
                                config=for_tests(mode="real"),
                                request_id="REQ-p4b-real")
    assert d2["reused"] is False
    assert d2["status"] == "failed"
    # Phase 4D：real 模式默认 hy4 provider 在适配器构造**之前**即被成本
    # 门禁拦截（routing_blocked），比旧的 unavailable 更早、外发更少。
    assert d2["failure"]["status"] == "routing_blocked"
    assert d2["items"] == []


def test_reuse_requires_identical_call_identity(ready):
    ws, task, _, _, _ = ready
    inp = explain.build_explanation_input(ws, task.task_id)
    rt1 = _runtime(_output(inp), label="stub-A")
    d1 = explain.generate_draft(ws, task_id=task.task_id, config=STUB,
                                runtime=rt1, request_id="REQ-identity-a")
    rt2 = _runtime(_output(inp), label="stub-B")
    d2 = explain.generate_draft(ws, task_id=task.task_id, config=STUB,
                                runtime=rt2, request_id="REQ-identity-b")
    assert d1["status"] == "generated"
    assert d2["reused"] is False
    assert rt2.calls == 1


def test_identical_call_identity_still_reuses(ready):
    ws, task, _, _, _ = ready
    inp = explain.build_explanation_input(ws, task.task_id)
    rt = _runtime(_output(inp), label="stub-same")
    d1 = explain.generate_draft(ws, task_id=task.task_id, config=STUB,
                                runtime=rt, request_id="REQ-idem-a")
    d2 = explain.generate_draft(ws, task_id=task.task_id, config=STUB,
                                runtime=rt, request_id="REQ-idem-b")
    assert d1["status"] == "generated"
    assert d2["reused"] is True and d2["draft_id"] == d1["draft_id"]
    assert rt.calls == 1


# --------------------------------------------------------------------------- #
# ③ 预算：产品入口绑定持久账本并真的拦截
# --------------------------------------------------------------------------- #
def test_product_entry_binds_persistent_workspace_ledger(ready):
    ws, task, _, _, _ = ready
    inp = explain.build_explanation_input(ws, task.task_id)
    rt = _runtime(_output(inp))
    assert rt.budget.path is None
    explain.generate_draft(ws, task_id=task.task_id, config=STUB,
                           runtime=rt, request_id="REQ-ledger-bind")
    assert rt.budget.path is not None
    assert (explain._root(ws) / "budget.json").is_file()


def test_second_product_entry_call_is_blocked_by_persistent_cap(ready):
    ws, task, _, _, _ = ready
    cfg = for_tests(mode="stub", max_calls_total=1, max_calls_per_task=1,
                    cost_budget=1.0)
    path = explain._root(ws) / "budget.json"
    rt1 = ModelRuntime(cfg, FakeRealAdapter(), budget=BudgetLedger.load(path))
    explain.generate_draft(ws, task_id=task.task_id, config=cfg,
                           runtime=rt1, request_id="REQ-cap-1")
    rt2 = ModelRuntime(cfg, FakeRealAdapter(), budget=BudgetLedger.load(path))
    d2 = explain.generate_draft(ws, task_id=task.task_id, config=cfg,
                                runtime=rt2, request_id="REQ-cap-2")
    assert d2["status"] == "failed"
    assert d2["failure"]["status"] == "budget_exceeded"
    assert d2["items"] == [], "预算拦截不得回退模板"


def test_off_mode_does_not_consume_budget(ready):
    ws, task, _, _, _ = ready
    cfg = for_tests(mode="off")
    d = explain.generate_draft(ws, task_id=task.task_id, config=cfg,
                               request_id="REQ-off-budget")
    assert d["failure"]["status"] == "disabled"
    assert BudgetLedger.load(explain._root(ws) / "budget.json").total_calls == 0


# --------------------------------------------------------------------------- #
# ④ 输出契约在真实入口生效（口径拼接 / 中文紧贴数字 / 六位数字）
# --------------------------------------------------------------------------- #
def test_scope_mixing_is_rejected_at_real_generation_entry(ready):
    ws, task, _, _, _ = ready
    inp = explain.build_explanation_input(ws, task.task_id)
    other_period = sorted(inp.ctx.periods - {
        inp.ctx.scope_of(sorted(inp.ctx.fact_ids)[0])["period"]})[0]
    d = _generate(ws, task.task_id,
                  lambda i: _output(i, item={"period": other_period}))
    assert d["status"] == "failed"
    assert d["failure"]["status"] == "invalid_model_output"


def test_cjk_adjacent_unsourced_number_rejected_at_real_generation_entry(ready):
    # 998877 不在本任务的已确认事实/计算结果里；215653 是夹具中已确认的
    # 营业收入值，属于允许数值，不能拿来冒充「无来源数字」的反例。
    ws, task, _, _, _ = ready
    d = _generate(ws, task.task_id,
                  lambda i: _output(i, item={"phenomenon": "本期为998877元"}))
    assert d["status"] == "failed"
    assert any("无来源业务数值" in e and "998877" in e
               for e in d["failure"]["errors"])


def test_cjk_adjacent_verified_value_is_not_overblocked_at_entry(ready):
    """已确认营业收入由事实引用呈现，并保留完整口径。"""
    ws, task, _, sample, _ = ready
    rev = sample["revenue_ytd_2026"]

    def output(inp):
        scope = inp.ctx.scope_of(rev.fact_id)
        return _output(inp, item={
            **scope, "phenomenon": "本期营业收入为215653百万元",
            "fact_refs": [rev.fact_id], "evidence_refs": [rev.evidence_id],
            "calc_refs": [], "value_ref": None,
        })

    d = _generate(ws, task.task_id, output)
    assert d["status"] == "generated", d.get("failure")
    measure = d["items"][0]["reference_measures"][0]
    assert (measure["ref_id"], measure["value"]) == (rev.fact_id, "215653")


def test_bare_six_digit_number_rejected_at_real_generation_entry(ready):
    ws, task, _, _, _ = ready
    d = _generate(ws, task.task_id,
                  lambda i: _output(i, item={"phenomenon": "无来源数值 123456"}))
    assert d["status"] == "failed"
    assert any("123456" in e for e in d["failure"]["errors"])


def test_extra_top_level_key_rejected_at_real_generation_entry(ready):
    ws, task, _, _, _ = ready
    inp = explain.build_explanation_input(ws, task.task_id)
    payload = json.loads(_output(inp))
    payload["extra_top_key"] = 1
    d = _generate(ws, task.task_id, json.dumps(payload, ensure_ascii=False))
    assert d["status"] == "failed"
    assert d["failure"]["status"] == "invalid_model_output"


# --------------------------------------------------------------------------- #
# ⑤ 复核提交时重算当前依据
# --------------------------------------------------------------------------- #
def test_review_is_rejected_and_draft_staled_when_basis_changed(ready):
    ws, task, doc, _, _ = ready
    d = _generate(ws, task.task_id)
    assert d["status"] == "generated"
    ws.add_evidence(task, doc, page=12, quote="复核前新增的披露原文片段")
    with pytest.raises(ValueError, match="依据"):
        explain.record_review(ws, draft_id=d["draft_id"], decision="accept",
                              reviewer="local", expect_basis=d["basis_hash"])
    after = explain.load_draft(ws, d["draft_id"])
    assert after["status"] == "stale"
    assert after["checks"]["human_decision"]["status"] == "pending"


def test_review_records_rechecked_basis_when_unchanged(ready):
    ws, task, _, _, _ = ready
    d = _generate(ws, task.task_id)
    r = explain.record_review(ws, draft_id=d["draft_id"], decision="question",
                              reviewer="local", expect_basis=d["basis_hash"])
    decision = r["checks"]["human_decision"]
    assert decision["status"] == "recorded"
    assert decision["basis_rechecked_at_review"] == d["basis_hash"]
    assert decision["test_double"] is True
