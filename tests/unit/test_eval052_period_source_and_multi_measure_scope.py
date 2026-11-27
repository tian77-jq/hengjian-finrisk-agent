"""EVAL-052：期间识别单一真相源 + 多度量条目口径集合语义（代码层修复）。

修前实测（EVAL-050 原始响应，`var/eval050/raw/S03-attempt3.json`）：

1. 模型写的是 `2025年1—9月`（U+2014 破折号）。`numrefs` 自带的 `_DATE`
   只认半角 `-`，把这一整段拆成 `2025`/`1`/`9` 三个"无来源业务数值"，
   内容与口径全对的条目被整条拒绝。根因是**两套期间正则各写一份**，
   不是模型算错。
2. 同一个现象同时给金额与比率（营业收入 133,368 百万元、同比增长 8.0182%）
   时，条目级 `unit_code` 只能填一个，另一个度量必然与受信口径不符，
   登记为 BC-026。

本文件锁死修复边界：
- 期间表达统一由 `periods` 语法识别（含破折号/全角波浪线变体与"前三季度"），
  **结构非法仍报 issue**，不因统一而放宽；
- 多度量条目只放开**单位**（必须是本条引用口径之一），主体与期间仍强校验，
  期间串槽、跨主体、单位写错照旧失败；
- `value_ref`（本条主值）口径仍要求严格相等。
"""
from __future__ import annotations

import json
from datetime import date

from finrisk.explainprompt import SCHEMA_VERSION, ValidationContext, validate_output
from finrisk.numrefs import classify_numbers
from finrisk.periods import TrustedPeriod

PERIOD = "2026-01-01~2026-09-30"


# --------------------------------------------------------------------------- #
# 一、期间识别：一套语法，不因书写变体漏识别，也不因统一而放行非法结构
# --------------------------------------------------------------------------- #
def test_period_variants_are_metadata_not_business_numbers():
    """破折号/全角波浪线/全角连字符都是中文报告里的常规期间写法。"""
    for text in ("2025年1—9月", "2025年1–9月", "2025年1-9月",
                 "2025年1～9月", "2025年1－9月", "2025年1至9月"):
        scan = classify_numbers(text)
        assert scan.unsourced == (), text
        assert scan.metadata == (text,), text


def test_ytd_quarter_phrase_is_a_period_not_an_amount():
    """`2026年前三季度` 里的 2026 是期间标识（BC-027）。"""
    scan = classify_numbers("2026年前三季度营业收入增长。")
    assert scan.unsourced == ()


def test_bare_year_label_is_a_period_not_an_amount():
    """`2026年半年报` / `2026年度` 里的 2026 是年度标识。

    EVAL-050 S09 第四轮实测：模型写「2026年半年报」说明口径缺口，9 个 `2026`
    被记成无来源业务数值，`evidence_gap` 条目被整条拒绝。
    """
    for text in ("2026年半年报的营业收入不可得。", "2026年度口径不同。", "2026年"):
        scan = classify_numbers(text)
        assert scan.unsourced == (), text
        assert scan.metadata == ("2026年",), text


def test_bare_year_does_not_swallow_amounts():
    """年度语法不得顺手放行金额：`2026万元` 没有「年」字，仍要溯源。"""
    scan = classify_numbers("本期支出2026万元。")
    assert scan.unsourced == ("2026",)


def test_invalid_calendar_still_fails_after_unification():
    """统一语法后比修前更严：长得像日期不再整体豁免。"""
    scan = classify_numbers("2099年99月99日披露。")
    assert scan.unsourced == ()
    assert [s.reason for s in scan.period_issues] == ["日历或期间结构不合法"]


def test_unmasked_amount_is_still_unsourced():
    """期间语法不得顺手放行真正的业务金额。"""
    scan = classify_numbers("本期营业收入199645百万元。")
    assert scan.unsourced == ("199645",)


# --------------------------------------------------------------------------- #
# 二、多度量条目：只放开单位，主体/期间保持强校验
# --------------------------------------------------------------------------- #
def _multi_ctx(*, money_entity="ENT-1", money_period=PERIOD,
               ratio_entity="ENT-1", ratio_period=PERIOD) -> ValidationContext:
    money = {"entity_id": money_entity, "period": money_period, "unit_code": "CNY_MM"}
    ratio = {"entity_id": ratio_entity, "period": ratio_period, "unit_code": "PCT"}
    return ValidationContext(
        task_id="TSK-1",
        fact_ids=frozenset({"FCT-M"}),
        calc_ids=frozenset({"CAL-R"}),
        evidence_ids=frozenset({"EV-1"}),
        candidate_ids=frozenset(),
        entity_ids=frozenset({"ENT-1"}),
        periods=frozenset({PERIOD}),
        unit_codes=frozenset({"CNY_MM", "PCT"}),
        calc_values={"CAL-R": "8.0182"},
        allowed_values=frozenset({"133368", "8.0182"}),
        allowed_tokens=frozenset(),
        fact_scopes={"FCT-M": dict(money)},
        calc_scopes={"CAL-R": dict(ratio)},
        trusted_periods=(TrustedPeriod(date(2026, 1, 1), date(2026, 9, 30), "reported"),),
        task_period="2026-09-30",
        numeric_values_by_ref={"FCT-M": "133368", "CAL-R": "8.0182"},
        evidence_by_ref={"FCT-M": frozenset({"EV-1"}),
                         "CAL-R": frozenset({"EV-1"})},
    )


TEXT = "2026年1—9月营业收入133,368百万元，同比增长8.0182%。"


def _item(*, text=TEXT, unit="CNY_MM", period=PERIOD, entity="ENT-1") -> dict:
    money = text.index("营业收入133,368百万元")
    ratio = text.index("同比增长8.0182%")
    return {
        "item_id": "EXP-001", "phenomenon": text, "kind": "disclosure_fact",
        "fact_refs": ["FCT-M"], "calc_refs": ["CAL-R"],
        "evidence_refs": ["EV-1"], "candidate_refs": [],
        "support_extent": "披露原文支持到已列示期间",
        "possible_causes": [], "hypotheses": [], "insufficient": [],
        "cannot_conclude": [], "entity_id": entity, "period": period,
        "unit_code": unit, "value_ref": None,
        "narrative_bindings": {"contract": "numeric-mentions-v2", "mentions": [
            {"field": "phenomenon", "start": money, "end": money + len("营业收入133,368百万元"),
             "ref_id": "FCT-M"},
            {"field": "phenomenon", "start": ratio, "end": ratio + len("同比增长8.0182%"),
             "ref_id": "CAL-R"},
        ]},
    }


def _payload(item: dict) -> str:
    return json.dumps({"schema_version": SCHEMA_VERSION, "task_id": "TSK-1",
                       "explanation_items": [item], "global_gaps": [],
                       "global_cannot_conclude": []}, ensure_ascii=False)


def test_one_item_two_measures_passes():
    """金额与比率同句：条目级单位只需是**本条引用口径之一**（BC-026）。"""
    result = validate_output(_payload(_item()), _multi_ctx())
    assert result.ok is True, result.errors
    assert result.checks["numeric_mention_bindings_valid"] is True


def test_unit_outside_cited_scopes_still_fails():
    """条目级单位若不属于任何被引用口径，仍是写错。"""
    result = validate_output(_payload(_item(unit="TIMES")), _multi_ctx())
    assert result.ok is False
    assert any("数值/期间/主体/单位不符" in e for e in result.errors), result.errors


def test_cross_entity_multi_measure_still_fails():
    """主体一致性不放宽：一条现象不能跨两个主体。"""
    result = validate_output(_payload(_item()), _multi_ctx(ratio_entity="ENT-2"))
    assert result.ok is False
    assert any("数值/期间/主体/单位不符" in e for e in result.errors), result.errors


def test_multi_measure_period_crosstalk_still_fails():
    """期间不放宽：把上期口径的度量标成本期仍是串槽。"""
    result = validate_output(_payload(_item()),
                             _multi_ctx(ratio_period="2025-01-01~2025-09-30"))
    assert result.ok is False
    assert any("数值/期间/主体/单位不符" in e for e in result.errors), result.errors


def test_single_measure_unit_mismatch_still_fails():
    """单度量条目保持逐字相等，集合语义不得溢出到这一路。"""
    item = _item(unit="PCT")
    item["narrative_bindings"]["mentions"] = [
        m for m in item["narrative_bindings"]["mentions"] if m["ref_id"] == "FCT-M"]
    item["calc_refs"] = []
    result = validate_output(_payload(item), _multi_ctx())
    assert result.ok is False
    assert any("数值/期间/主体/单位不符" in e for e in result.errors), result.errors


def test_value_ref_keeps_strict_scope():
    """`value_ref` 是主值，只允许一个口径：口径不符仍失败。"""
    item = _item(unit="CNY_MM")
    item["value_ref"] = {"calc_id": "CAL-R", "value": "8.0182"}
    result = validate_output(_payload(item), _multi_ctx())
    assert result.ok is False
    assert result.checks["numeric_refs_match_tool_results"] is False


# --------------------------------------------------------------------------- #
# 三、定位交给代码：模型照抄原文片段，不再自己数中文字符偏移
# --------------------------------------------------------------------------- #
def _lit(*, field: str, literal: str, ref: str, occurrence=None) -> dict:
    mention = {"field": field, "literal": literal, "ref_id": ref}
    if occurrence is not None:
        mention["occurrence"] = occurrence
    return mention


def _item_with(text: str, mentions: list[dict], *, unit="CNY_MM",
               fact_refs=("FCT-M",), calc_refs=("CAL-R",)) -> dict:
    return {
        "item_id": "EXP-001", "phenomenon": text, "kind": "disclosure_fact",
        "fact_refs": list(fact_refs), "calc_refs": list(calc_refs),
        "evidence_refs": ["EV-1"], "candidate_refs": [],
        "support_extent": "披露原文支持到已列示期间",
        "possible_causes": [], "hypotheses": [], "insufficient": [],
        "cannot_conclude": [], "entity_id": "ENT-1", "period": PERIOD,
        "unit_code": unit, "value_ref": None,
        "narrative_bindings": {"contract": "numeric-mentions-v2",
                               "mentions": mentions},
    }


def test_literal_locating_replaces_model_char_offsets():
    """模型照抄片段、代码算偏移：修前模型给 24-30 切出「，合并口径披」。"""
    item = _item_with(TEXT, [
        _lit(field="phenomenon", literal="营业收入133,368百万元", ref="FCT-M"),
        _lit(field="phenomenon", literal="同比增长8.0182%", ref="CAL-R"),
    ])
    result = validate_output(_payload(item), _multi_ctx())
    assert result.ok is True, result.errors
    assert result.checks["numeric_mention_bindings_valid"] is True


def test_repeated_literal_is_auto_located_but_uncovered_copy_still_fails():
    """同一片段出现两次、只绑一次：定位由代码消歧，**覆盖**仍按严格处理。

    EVAL-053 起，未给 occurrence 的重复片段按「第一个未占用位置」定位：
    候选片段文字相同、下游核对结果必然一致，让模型数第几次只是增加一次
    随机失败。自动定位不等于放宽覆盖——没绑的那一处数值仍然算未绑定。
    """
    text = "营业收入133,368百万元，营业收入133,368百万元。"
    item = _item_with(text, [
        _lit(field="phenomenon", literal="营业收入133,368百万元", ref="FCT-M"),
    ], calc_refs=())
    result = validate_output(_payload(item), _multi_ctx())
    assert result.ok is False
    assert any("未逐项绑定" in e for e in result.errors), result.errors


def test_occurrence_disambiguates_repeated_literal():
    """重复片段逐处绑定：只绑一处，另一处的数值仍算未绑定（余量检查）。"""
    text = "营业收入133,368百万元，营业收入133,368百万元。"
    both = _item_with(text, [
        _lit(field="phenomenon", literal="营业收入133,368百万元", ref="FCT-M",
             occurrence=0),
        _lit(field="phenomenon", literal="营业收入133,368百万元", ref="FCT-M",
             occurrence=1),
    ], calc_refs=())
    assert validate_output(_payload(both), _multi_ctx()).ok is True

    only_second = _item_with(text, [
        _lit(field="phenomenon", literal="营业收入133,368百万元", ref="FCT-M",
             occurrence=1),
    ], calc_refs=())
    partial = validate_output(_payload(only_second), _multi_ctx())
    assert partial.ok is False
    assert any("仍有未逐项绑定的数值" in e for e in partial.errors), partial.errors


def test_literal_that_is_absent_fails_closed():
    item = _item_with(TEXT, [
        _lit(field="phenomenon", literal="这句话不在叙述里", ref="FCT-M"),
    ], calc_refs=())
    result = validate_output(_payload(item), _multi_ctx())
    assert result.ok is False
    assert any("literal 不在该字段中" in e for e in result.errors), result.errors


def test_literal_does_not_waive_numeric_source_checks():
    """定位改由代码做，不影响「片段数值必须来自该引用」。"""
    item = _item_with(TEXT, [
        _lit(field="phenomenon", literal="2026年1—9月", ref="FCT-M"),
    ], calc_refs=())
    result = validate_output(_payload(item), _multi_ctx())
    assert result.ok is False
    assert any("数值/期间/主体/单位不符" in e or "无来源" in e
               for e in result.errors), result.errors


def test_legacy_start_end_contract_still_accepted():
    """旧写法（start/end）不删，历史响应仍可核验。"""
    money = TEXT.index("营业收入133,368百万元")
    ratio = TEXT.index("同比增长8.0182%")
    item = _item_with(TEXT, [
        {"field": "phenomenon", "start": money,
         "end": money + len("营业收入133,368百万元"), "ref_id": "FCT-M"},
        {"field": "phenomenon", "start": ratio,
         "end": ratio + len("同比增长8.0182%"), "ref_id": "CAL-R"},
    ])
    result = validate_output(_payload(item), _multi_ctx())
    assert result.ok is True, result.errors
