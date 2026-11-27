"""数值证据作用域与确定性计数绑定的常驻回归（走产品校验入口）。

对应《Agent开发经》项目过失第 4 组「候选修复未在真实入口生效」与
R15 / R17 / R24：每个修复点都要有正反例；反证必须能真的让测试失败。

借鉴的开源思路（仅思路与契约，标准库实现、零运行时依赖）：
- FActScore：知识源是全局注册一次，逐条原子事实只引用它的一个子集；
- FinQA：gold_inds 是证据索引，程序与 exe_ans 由代码执行得到；
- DocMath-Eval：python_solution → ground_truth，可计数的量由代码执行；
- TAT-QA：answer-from 一类的元数据与业务断言分开处理。

修复点（explainprompt.py::_inspect_narrative / explain.py 上下文构造）：
1. 合法数值集合由**整份证据包**构造，不再被错误限定到单条 fact_refs；
2. global_* 里的「N条事实 / M条计算」由代码从 excluded_materials 计数
   生成完整短语，只有逐字相等才排除，且只对非断言元数据字段生效；
3. 按字段契约区分：`global_cannot_conclude` 是「不能得出何种结论」的非断言
   声明，只做数值/期间/公式溯源后保留；`global_gaps` 是「缺什么证据」的声明，
   **不得承载业务数额**——即使数值已登记也按无来源扣留。这条边界由定稿全量的
   `test_explain_flow::borrow_global` 与下面的 `test_global_gaps_*` 共同锁定。

不做的事：不扩大业务数值白名单、不改提示词、不删失败记录、不把
「未提供 narrative_bindings」升级成已具备逐表达绑定（D1 仍隔离）。
"""
from __future__ import annotations

import copy
from datetime import date

import pytest

from finrisk.explainprompt import ValidationContext, _inspect_narrative
from finrisk.periods import TrustedPeriod

TRUSTED_PERIOD = TrustedPeriod(
    start=date(2026, 1, 1), end=date(2026, 9, 30),
    period_type="duration_ytd",
    ref_ids=frozenset({"FCT-A", "FCT-B", "FCT-C", "CAL-YOY"}),
    evidence_ids=frozenset({"EV-60912ff868e2c857"}),
    label="duration_ytd",
)


def _ctx() -> ValidationContext:
    """代码侧证据包：允许数值完全来自输入，不含任何模型输出反推值。"""
    return ValidationContext(
        task_id="TSK-scope",
        fact_ids=frozenset({"FCT-A", "FCT-B", "FCT-C"}),
        calc_ids=frozenset({"CAL-YOY"}),
        evidence_ids=frozenset({"EV-60912ff868e2c857"}),
        candidate_ids=frozenset(),
        entity_ids=frozenset({"601328"}),
        periods=frozenset({"2026-01-01~2026-09-30"}),
        unit_codes=frozenset({"CNY_MM"}),
        calc_values={"CAL-YOY": "8.0182"},
        allowed_values=frozenset({"215653", "199645", "8.02", "8.0182"}),
        allowed_tokens=frozenset({"215653", "199645", "8.02", "8.0182"}),
        allowed_codes=frozenset({"601328"}),
        trusted_periods=(TRUSTED_PERIOD,),
        task_period="2026-01-01~2026-09-30",
        numeric_values_by_ref={"FCT-A": "215653", "FCT-B": "199645",
                               "FCT-C": "8.02", "CAL-YOY": "8.0182"},
        # 由代码从 excluded_materials 的 fact=8 / calculation=4 生成
        bound_count_phrases=frozenset({"8条事实", "4条计算"}),
    )


def _doc() -> dict:
    return {
        "global_gaps": [
            "excluded_materials中有8条事实与4条计算因不在本次请求范围内被排除，"
            "本解释未引用其ID或数值。",
        ],
        "global_cannot_conclude": [
            "不能判断本期营业收入同比增长8.0182%的具体驱动因素。",
        ],
        "explanation_items": [{
            "item_id": "EXP-LEVELS", "kind": "observation",
            "period": "2026-01-01~2026-09-30",
            "entity_id": "601328", "unit_code": "CNY_MM",
            "fact_refs": ["FCT-A"], "calc_refs": [], "value_ref": None,
            "phenomenon": "本期累计营业收入215653百万元。",
            "support_extent": "披露同比8.02%与计算8.0182%一致；"
                              "证据EV-60912ff868e2c857第12页直接列示。",
        }],
    }


def _inspect(doc: dict, ctx: ValidationContext | None = None):
    return _inspect_narrative(doc, ctx or _ctx())


def test_registered_values_in_global_evidence_set_are_not_unsourced():
    """P2/P3/P4：合法数值不再被误判为无来源，元数据说明原文完整保留。"""
    expected_gaps = copy.deepcopy(_doc()["global_gaps"])
    expected_cannot = copy.deepcopy(_doc()["global_cannot_conclude"])
    doc = _doc()

    unsourced, period_issues, formula_errors, withheld, _ = _inspect(doc)

    assert unsourced == [], unsourced
    assert not period_issues, period_issues
    assert not formula_errors, formula_errors
    # 修复前这两段会被投影成占位句；这是反证的直接锁点。
    assert doc["global_gaps"] == expected_gaps
    assert doc["global_cannot_conclude"] == expected_cannot
    assert not [w for w in withheld if w["field"].startswith("global_")]


def test_support_extent_may_cite_values_outside_its_own_fact_refs():
    """P4：允许集合是 answer-level，逐条 ref_ids 仍用于锚定与期间来源。"""
    doc = _doc()
    unsourced, _, _, _, _ = _inspect(doc)
    # 8.02（另一条已登记事实）与 8.0182（计算结果）都不再误判
    assert "8.02" not in unsourced
    assert "8.0182" not in unsourced
    # 本条 fact_refs 只有 FCT-A，未因此把整包数值排除掉
    assert _ctx().fact_ids == frozenset({"FCT-A", "FCT-B", "FCT-C"})


@pytest.mark.parametrize("case,mutate,expect_unsourced,expect_period", [
    ("count_is_wrong", "bad_count", "9", False),
    ("count_phrase_is_a_business_amount", "bad_context", "8", False),
    ("injected_unsourced_amount", "inject_amount", "987654", False),
    ("out_of_scope_evidence_id", "inject_bad_id", "9999999999", False),
    ("untrusted_period", "inject_bad_period", None, True),
])
def test_gate_stays_fail_closed(case, mutate, expect_unsourced, expect_period):
    """有效变异反例：任何绕过都必须被同一入口扣住。"""
    doc = _doc()
    if mutate == "bad_count":
        doc["global_gaps"] = [doc["global_gaps"][0].replace("8条事实", "9条事实")]
    elif mutate == "bad_context":
        doc["global_gaps"] = [doc["global_gaps"][0].replace("8条事实", "8百万元")]
    elif mutate == "inject_amount":
        doc["explanation_items"][0]["support_extent"] += " 另有新增营业收入987654百万元。"
    elif mutate == "inject_bad_id":
        doc["explanation_items"][0]["support_extent"] += " 证据EV-9999999999999999第2页。"
    elif mutate == "inject_bad_period":
        doc["global_cannot_conclude"].append("对应期间2024年3月1日至6月30日止3个月期间。")
    else:  # pragma: no cover
        raise AssertionError(mutate)

    unsourced, period_issues, _, _, _ = _inspect(doc)

    if expect_unsourced is not None:
        assert expect_unsourced in unsourced, (case, unsourced)
    if expect_period:
        assert period_issues, (case, "untrusted period was not detected")


def test_count_phrase_is_code_generated_not_whitelisted():
    """短语来自代码计数：同一数字换成业务数额语境必须仍被拦截。"""
    ctx = _ctx()
    assert "8条事实" in ctx.bound_count_phrases
    assert "4条计算" in ctx.bound_count_phrases
    doc = _doc()
    # 同一个数字换成业务数额语境，代码生成的短语匹配不上，仍须溯源。
    doc["global_gaps"] = ["另有新增营业收入8百万元。"]
    unsourced, _, _, _, _ = _inspect(doc, ctx)
    assert "8" in unsourced


def test_global_gaps_business_number_stays_unsourced_and_withheld():
    """定稿全量回归门禁：证据缺口声明不得承载业务数额。

    199645 确实在整包证据包里（前置断言）；但 `global_gaps` 没有逐表达绑定，
    即使数值已登记也必须判无来源并扣留。对应产品入口
    `test_explain_flow::...[borrow_global-generated]` 的 partial /
    `withheld_narrative[0].field == "global_gaps"`。
    作用域全局化只能消除「已登记数值被误判」，不能把这个字段整段放行。
    """
    ctx = _ctx()
    assert "199645" in ctx.allowed_values
    assert "199645" in ctx.allowed_tokens
    doc = _doc()
    doc["global_gaps"] = ["确认金额199645百万元"]

    unsourced, _, _, withheld, _ = _inspect(doc, ctx)

    assert "199645" in unsourced, unsourced
    assert any(w["field"] == "global_gaps" for w in withheld), withheld
