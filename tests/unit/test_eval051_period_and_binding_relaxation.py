"""EVAL-051：四条判定规则的责任层修正（正反例成对）。

修前实测（EVAL-050 阶段 A 首跑原始响应）：
- S03 模型给出 `start=0,end=0` 的空跨度，内容与口径全对，被判
  「引用或跨度无效」→ 整份草稿作废；
- S09 条目引用两条**同值**事实且未给 value_ref，被判「引用存在歧义」；
- S10 条目用期末日标识「较年初」区间对象，被判「期间与输入不符」。

本文件只验证这些**结构判定**是否按声明放宽，不评价模型语义表现：
- 空跨度改为「条目级严格覆盖」，数值来源仍必须来自本条声明的引用；
- 多引用同值锚定，值不同仍歧义；
- 区间期间只接受**期末**等价，不接受起始日。
"""
from __future__ import annotations

import json
from datetime import date

from finrisk.explainprompt import (SCHEMA_VERSION, ValidationContext,
                                   validate_output)
from finrisk.periods import TrustedPeriod, same_period


def _fact_ctx(*, values=None, period="2025-01-01~2025-09-30",
              periods=None) -> ValidationContext:
    values = dict(values or {"FCT-A": "199645"})
    scope = {"entity_id": "ENT-1", "period": period, "unit_code": "CNY_MM"}
    left, right = period.split("~")
    return ValidationContext(
        task_id="TSK-1",
        fact_ids=frozenset(values),
        calc_ids=frozenset(),
        evidence_ids=frozenset({"EV-1"}),
        candidate_ids=frozenset(),
        entity_ids=frozenset({"ENT-1"}),
        periods=frozenset(periods or {period}),
        unit_codes=frozenset({"CNY_MM"}),
        calc_values={},
        allowed_values=frozenset(values.values()),
        allowed_tokens=frozenset(),
        fact_scopes={k: dict(scope) for k in values},
        trusted_periods=(TrustedPeriod(date.fromisoformat(left),
                                       date.fromisoformat(right), "reported"),),
        task_period=right,
        numeric_values_by_ref=dict(values),
        evidence_by_ref={k: frozenset({"EV-1"}) for k in values},
    )


def _calc_ctx() -> ValidationContext:
    """「较年初」类对象：受信期间是区间，单位是百分点。"""
    return ValidationContext(
        task_id="TSK-1",
        fact_ids=frozenset(),
        calc_ids=frozenset({"CAL-A"}),
        evidence_ids=frozenset({"EV-1"}),
        candidate_ids=frozenset(),
        entity_ids=frozenset({"ENT-1"}),
        periods=frozenset({"2025-12-31~2026-09-30"}),
        unit_codes=frozenset({"PCT"}),
        calc_values={"CAL-A": "5.97"},
        allowed_values=frozenset({"5.97"}),
        allowed_tokens=frozenset(),
        calc_scopes={"CAL-A": {"entity_id": "ENT-1",
                               "period": "2025-12-31~2026-09-30",
                               "unit_code": "PCT"}},
        trusted_periods=(TrustedPeriod(date(2025, 12, 31), date(2026, 9, 30),
                                      "reported"),),
        task_period="2026-09-30",
        numeric_values_by_ref={"CAL-A": "5.97"},
        evidence_by_ref={"CAL-A": frozenset({"EV-1"})},
    )


def _item(*, text, fact_refs=(), calc_refs=(), period, unit="CNY_MM",
          value_ref=None, mentions=(),
          support="披露原文支持到已列示期间与合并口径") -> dict:
    return {
        "item_id": "EXP-001", "phenomenon": text, "kind": "disclosure_fact",
        "fact_refs": list(fact_refs), "calc_refs": list(calc_refs),
        "evidence_refs": ["EV-1"], "candidate_refs": [],
        "support_extent": support,
        "possible_causes": [], "hypotheses": [], "insufficient": [],
        "cannot_conclude": [], "entity_id": "ENT-1", "period": period,
        "unit_code": unit, "value_ref": value_ref,
        "narrative_bindings": {"contract": "numeric-mentions-v2",
                               "mentions": list(mentions)},
    }


def _payload(item: dict) -> str:
    return json.dumps({"schema_version": SCHEMA_VERSION, "task_id": "TSK-1",
                       "explanation_items": [item], "global_gaps": [],
                       "global_cannot_conclude": []}, ensure_ascii=False)


def _empty_mention(ref: str) -> list[dict]:
    return [{"field": "phenomenon", "start": 0, "end": 0, "ref_id": ref}]


# --------------------------------------------------------------------------- #
# 一、same_period：只放宽区间期末，不接受起始日
# --------------------------------------------------------------------------- #
def test_same_period_accepts_range_end_only():
    assert same_period("2025-12-31~2026-09-30", "2025-12-31~2026-09-30")
    assert same_period("2026-09-30", "2025-12-31~2026-09-30")
    assert not same_period("2025-12-31", "2025-12-31~2026-09-30")
    assert not same_period("2025-09-30", "2026-09-30")
    assert not same_period("", "")
    assert not same_period(None, "2026-09-30")


# --------------------------------------------------------------------------- #
# 二、空跨度：条目自身引用能解释全部数值才放行；解释不了仍拒
# --------------------------------------------------------------------------- #
def test_empty_span_bound_by_item_level_coverage():
    item = _item(text="该期间营业收入为199645（CNY_MM）。",
                 fact_refs=["FCT-A"], period="2025-01-01~2025-09-30",
                 mentions=_empty_mention("FCT-A"))
    result = validate_output(_payload(item), _fact_ctx())
    assert result.ok is True, result.errors
    assert result.checks["numeric_mention_bindings_valid"] is True


def test_empty_span_still_rejects_extra_unsourced_number():
    item = _item(text="该期间营业收入为199645，另多出234（CNY_MM）。",
                 fact_refs=["FCT-A"], period="2025-01-01~2025-09-30",
                 mentions=_empty_mention("FCT-A"))
    result = validate_output(_payload(item), _fact_ctx())
    assert result.ok is False
    assert any("空跨度且本条数值不能由声明引用解释" in e for e in result.errors), \
        result.errors


# --------------------------------------------------------------------------- #
# 三、多引用同值：数值唯一即不歧义；值不同仍按歧义隔离
# --------------------------------------------------------------------------- #
def test_multiple_refs_resolve_by_value_identity():
    """现象段未逐项绑定时，按**数值身份**选锚点：只有登记值等于观测值的引用
    才可能承载该断言；同口径干扰项不该把正确断言判成歧义。"""
    support = "该披露原文支持 199645 这一口径。"
    a = support.index("199645")
    mention = [{"field": "support_extent", "start": a, "end": a + 6,
                "ref_id": "FCT-A"}]
    ctx = _fact_ctx(values={"FCT-A": "199645", "FCT-B": "215653"})
    item = _item(text="该期间营业收入为199645（CNY_MM）。",
                 fact_refs=["FCT-A", "FCT-B"], period="2025-01-01~2025-09-30",
                 support=support, mentions=mention)
    result = validate_output(_payload(item), ctx)
    assert result.ok is True, result.errors
    assert result.checks["core_numeric_prose_bound"] is True


def test_refs_whose_scope_does_not_match_stay_ambiguous():
    """值对得上但口径都对不上本条：不得挑一个凑数，仍按未绑定隔离。"""
    support = "该披露原文支持 199645 这一口径。"
    a = support.index("199645")
    mention = [{"field": "support_extent", "start": a, "end": a + 6,
                "ref_id": "FCT-A"}]
    ctx = _fact_ctx(values={"FCT-A": "199645", "FCT-B": "199645"},
                    period="2026-01-01~2026-09-30",
                    periods={"2026-01-01~2026-09-30", "2025-01-01~2025-09-30"})
    item = _item(text="该期间营业收入为199645（CNY_MM）。",
                 fact_refs=["FCT-A", "FCT-B"], period="2025-01-01~2025-09-30",
                 support=support, mentions=mention)
    result = validate_output(_payload(item), ctx)
    assert result.ok is False
    assert result.checks["core_numeric_prose_bound"] is False
    assert any("核心断言数值的引用存在歧义" in e for e in result.errors), result.errors


# --------------------------------------------------------------------------- #
# 四、区间对象用期末日标识：放行；用起始日标识：仍拒
# --------------------------------------------------------------------------- #
def test_range_object_accepts_period_end_date():
    item = _item(text="总资产较年初增长5.97（PCT）。", calc_refs=["CAL-A"],
                 period="2026-09-30", unit="PCT",
                 value_ref={"calc_id": "CAL-A", "value": "5.97"},
                 mentions=_empty_mention("CAL-A"))
    result = validate_output(_payload(item), _calc_ctx())
    assert result.ok is True, result.errors
    assert result.checks["subject_period_unit_match"] is True
    assert result.checks["reference_scope_binding_valid"] is True


def test_range_object_still_rejects_period_start_date():
    item = _item(text="总资产较年初增长5.97（PCT）。", calc_refs=["CAL-A"],
                 period="2025-12-31", unit="PCT",
                 value_ref={"calc_id": "CAL-A", "value": "5.97"},
                 mentions=_empty_mention("CAL-A"))
    result = validate_output(_payload(item), _calc_ctx())
    assert result.ok is False
    assert any("period:2025-12-31" in e for e in result.errors), result.errors


def _calc_with_baseline_ctx() -> ValidationContext:
    scope = {"entity_id": "ENT-1", "period": "2025-12-31~2026-09-30",
             "unit_code": "PCT"}
    return ValidationContext(
        task_id="TSK-1", fact_ids=frozenset({"FCT-P"}),
        calc_ids=frozenset({"CAL-A"}), evidence_ids=frozenset({"EV-1"}),
        candidate_ids=frozenset(), entity_ids=frozenset({"ENT-1"}),
        periods=frozenset({"2025-12-31~2026-09-30"}),
        unit_codes=frozenset({"PCT"}), calc_values={"CAL-A": "5.9665"},
        allowed_values=frozenset({"5.97", "5.9665"}), allowed_tokens=frozenset(),
        fact_scopes={"FCT-P": dict(scope)}, calc_scopes={"CAL-A": dict(scope)},
        trusted_periods=(TrustedPeriod(date(2025, 12, 31), date(2026, 9, 30),
                                      "reported"),),
        task_period="2026-09-30",
        numeric_values_by_ref={"FCT-P": "5.97", "CAL-A": "5.9665"},
        evidence_by_ref={"FCT-P": frozenset({"EV-1"}),
                         "CAL-A": frozenset({"EV-1"})},
    )


def test_calc_value_and_disclosed_baseline_in_one_sentence():
    """重算值 5.9665 与披露基线 5.97 同句：两者都来自本条声明的引用即合法，
    旧实现要求全部等于单一锚点值，会把这种正确表达判成未绑定。"""
    support = "重算依据该计算 5.9665。"
    a = support.index("5.9665")
    mention = [{"field": "support_extent", "start": a, "end": a + 6,
                "ref_id": "CAL-A"}]
    item = _item(text="重算增长5.9665（PCT），披露增减5.97（PCT）。",
                 calc_refs=["CAL-A"], period="2026-09-30", unit="PCT",
                 value_ref={"calc_id": "CAL-A", "value": "5.9665"},
                 support=support, mentions=mention)
    item["fact_refs"] = ["FCT-P"]
    result = validate_output(_payload(item), _calc_with_baseline_ctx())
    assert result.ok is True, result.errors
    assert result.checks["core_numeric_prose_bound"] is True


# --------------------------------------------------------------------------- #
# 五、输出预算：截断修复必须落在代码默认，不能只靠本轮环境变量
# --------------------------------------------------------------------------- #
def test_default_output_budget_is_not_the_truncating_1200():
    from finrisk.modelconfig import ModelConfig, load_config
    assert ModelConfig().max_output_tokens >= 6000
    assert load_config(env={}).max_output_tokens >= 6000
