"""Phase 4J J2：期间元数据与业务数字分开判定，且两者都要有来源。

修前实测（`.git-local/phase4j-*/j2-before.json`）：
- `2025年同期` / `2026年第三季度（7-9月）` / `1-9月` 的数字被当无来源金额拒掉；
- `2099年9月30日`（与本期不符）与 `2099年99月99日`（日历非法）整体放行。

修后要求：只有当期间表达落到**被本条引用**的受信期间上才排除业务数字扫描；
日历非法单独报 `metadata_valid=false`，无来源单独报 `metadata_sourced=false`。
"""
from __future__ import annotations

import json

import pytest

from finrisk import explain
from finrisk.explainprompt import (SCHEMA_VERSION, validate_output,
                                   validation_policy_version)

P26 = "2026-01-01~2026-09-30"
PQ3 = "2026-07-01~2026-09-30"


def _facts_by_period(payload):
    buckets = {}
    for f in payload["facts"]:
        buckets.setdefault((f["period_start"], f["period_end"]), []).append(f)
    return buckets


def _scope(ctx, fact):
    sc = ctx.scope_of(fact["fact_id"]) or {}
    return (sc.get("entity_id") or fact["entity_id"],
            sc.get("unit_code") or fact["unit_code"])


def _document(task_id, ctx, text, refs, period):
    entity, unit = _scope(ctx, refs[0])
    evidence = refs[0].get("evidence_id") or ""
    return {
        "schema_version": SCHEMA_VERSION,
        "task_id": task_id,
        "explanation_items": [{
            "item_id": "EXP-001", "phenomenon": text, "kind": "disclosure_fact",
            "fact_refs": [r["fact_id"] for r in refs], "calc_refs": [],
            "evidence_refs": [evidence] if evidence else [],
            "candidate_refs": [],
            "support_extent": "仅支持被引用事实的口径",
            "possible_causes": [], "hypotheses": [],
            "insufficient": [], "cannot_conclude": [],
            "entity_id": entity, "period": period, "unit_code": unit,
            "value_ref": None,
        }],
        "global_gaps": [], "global_cannot_conclude": [],
    }


@pytest.fixture()
def env(ws, task, sample):
    inp = explain.build_explanation_input(ws, task.task_id)
    buckets = _facts_by_period(inp.payload)
    f26 = buckets[("2026-01-01", "2026-09-30")][0]
    f25 = buckets[("2025-01-01", "2025-09-30")][0]
    fq3 = buckets[("2026-07-01", "2026-09-30")][0]
    return {"inp": inp, "ctx": inp.ctx, "task_id": task.task_id,
            "f26": f26, "f25": f25, "fq3": fq3}


def _check(env, text, refs, period):
    doc = _document(env["task_id"], env["ctx"], text, refs, period)
    return validate_output(json.dumps(doc, ensure_ascii=False), env["ctx"])


# (名称, 文本, 引用键, 期间, 期望 ok, 期望 checks 片段)
CASES = [
    ("yoy_sourced", "2025年同期营业收入与本期口径一致", ("f26", "f25"), P26, True,
     {"metadata_sourced": True, "metadata_valid": True}),
    ("yoy_not_referenced", "2025年同期营业收入与本期口径一致", ("f26",), P26, False,
     {"metadata_sourced": False}),
    ("quarter_sourced", "2026年第三季度（7-9月）经营情况见披露", ("fq3",), PQ3, True,
     {"metadata_sourced": True}),
    ("quarter_borrowed_from_ytd", "2026年第三季度（7-9月）经营情况见披露",
     ("f26",), P26, False, {"metadata_sourced": False}),
    ("month_span_no_year", "1-9月累计收入保持增长", ("f26",), P26, True,
     {"metadata_sourced": True}),
    ("first_three_quarters", "2026年前三季度合并营业收入", ("f26",), P26, True,
     {"metadata_sourced": True, "metadata_valid": True}),
    ("cumulative_not_single_quarter", "2026年前三季度营业收入", ("fq3",), PQ3, False,
     {"metadata_sourced": False}),
    ("disclosed_day_span", "1月1日至9月30日止9个月期间的营业收入", ("f26",), P26, True,
     {"metadata_sourced": True, "metadata_valid": True}),
    ("disclosed_day_span_with_year", "2026年1月1日至9月30日累计收入", ("f26",), P26, True,
     {"metadata_sourced": True, "metadata_valid": True}),
    ("wrong_explicit_year_in_day_span", "2025年1月1日至9月30日累计收入",
     ("f26",), P26, False, {"metadata_sourced": False}),
    ("wrong_explicit_endpoint_in_day_span", "2026年1月1日至9月29日累计收入",
     ("f26",), P26, False, {"metadata_sourced": False}),
    ("wrong_duration_for_day_span", "1月1日至9月30日止8个月期间的营业收入",
     ("f26",), P26, False, {"metadata_valid": False}),
    ("nonmatching_day_span", "1月1日至8月31日期间的营业收入",
     ("f26",), P26, False, {"metadata_sourced": False}),
    ("wrong_period_date", "本期为2099年9月30日，营业收入为215653百万元",
     ("f26",), P26, False, {"metadata_valid": True, "metadata_sourced": False}),
    ("invalid_calendar", "本期为2099年99月99日，营业收入为215653百万元",
     ("f26",), P26, False, {"metadata_valid": False}),
    ("mixed_span_and_amount", "2026年1-9月，净利润999999百万元",
     ("f26",), P26, False, {"metadata_valid": True, "metadata_sourced": True}),
    ("leap_day_valid_but_unsourced", "2024年2月29日的披露材料", ("f26",), P26, False,
     {"metadata_valid": True, "metadata_sourced": False}),
    ("nonleap_day_invalid", "2025年2月29日的披露材料", ("f26",), P26, False,
     {"metadata_valid": False}),
    ("month_span_reversed", "2026年9-1月期间", ("f26",), P26, False,
     {"metadata_valid": False}),
    ("quarter_months_mismatch", "2026年第三季度（1-9月）", ("fq3",), PQ3, False,
     {"metadata_valid": False}),
]


@pytest.mark.parametrize("name,text,ref_keys,period,expect_ok,expect_checks", CASES,
                         ids=[c[0] for c in CASES])
def test_period_metadata_rules(env, name, text, ref_keys, period, expect_ok,
                               expect_checks):
    refs = [env[k] for k in ref_keys]
    check = _check(env, text, refs, period)
    assert check.ok is expect_ok, (name, check.checks, check.errors)
    for key, value in expect_checks.items():
        assert check.checks.get(key) is value, (name, key, check.checks, check.errors)


def test_mixed_case_only_rejects_the_unsourced_amount(env):
    """同段里合法期间 + 无来源金额：只拦金额，不能吞掉整段。"""
    check = _check(env, "2026年1-9月，净利润999999百万元", [env["f26"]], P26)
    assert check.unsourced_numbers == ("999999",), check.unsourced_numbers
    assert check.checks["metadata_valid"] is True
    assert check.checks["metadata_sourced"] is True


def test_cumulative_quarters_and_day_span_do_not_mask_business_amount(env):
    check = _check(env, "2026年前三季度（1月1日至9月30日），净利润999999百万元",
                   [env["f26"]], P26)
    assert check.unsourced_numbers == ("999999",)
    assert check.checks["metadata_sourced"] is True


def test_only_standalone_trusted_metric_code_is_not_a_formula(env):
    from dataclasses import replace

    env = {**env, "ctx": replace(env["ctx"], metric_codes=frozenset({"M-REVENUE-YOY"}))}
    refs = [env["f26"]]
    assert _check(env, "关注指标 M-REVENUE-YOY：营业收入", refs, P26).ok
    for text in ("M-REVENUE-YOY + 1234", "M-NOT-A-METRIC"):
        assert not _check(env, text, refs, P26).checks["formula_references_exact"]


def test_period_issues_are_locatable(env):
    """无来源期间要能指回原跨度，而不是只说「数字不对」。"""
    check = _check(env, "本期为2099年9月30日的口径", [env["f26"]], P26)
    assert any("2099年9月30日" in e for e in check.errors), check.errors
    assert all("无来源业务数值" not in e for e in check.errors), check.errors


def test_policy_version_bumped_for_period_rules():
    """期间规则变了，验证策略版本必须跟着变，否则旧草稿会被错误复用。"""
    version = validation_policy_version()
    assert version.startswith("output-validation-v9:"), version


def test_trusted_periods_come_only_from_input(env):
    """受信期间只由代码侧输入构造；不含模型输出里的任何日期。"""
    periods = env["ctx"].trusted_periods
    assert periods, "校验上下文缺少受信期间记录"
    ends = {p.end.isoformat() for p in periods}
    assert "2099-09-30" not in ends
    assert "2026-09-30" in ends
