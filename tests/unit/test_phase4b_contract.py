"""Phase 4B（离线）：输出契约、引用口径绑定、数字扫描与调用预算的正反例。

本文件不评价模型语义表现，也不发起任何真实 provider 调用。
"""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from finrisk import explain
from finrisk.errors import InvalidInput
from finrisk.explainprompt import (SCHEMA_VERSION, SYSTEM_PROMPT,
                                   OUTPUT_SCHEMA, ValidationContext,
                                   schema_shape_errors, validate_output)
from finrisk.modeladapter import (BudgetLedger, DisabledProvider, ModelRequest,
                                  ModelResult, ModelRuntime, StubProvider,
                                  UnconfiguredProvider)
from finrisk.modelconfig import for_tests
from finrisk.numrefs import classify_numbers

SCOPE_A = {"entity_id": "ENT-A", "period": "P1", "unit_code": "U1"}
SCOPE_B = {"entity_id": "ENT-B", "period": "P2", "unit_code": "U2"}


def scoped_ctx() -> ValidationContext:
    return ValidationContext(
        task_id="TSK-1",
        fact_ids=frozenset({"FCT-A", "FCT-B"}),
        calc_ids=frozenset({"CAL-1", "CAL-2"}),
        evidence_ids=frozenset({"EV-1"}),
        candidate_ids=frozenset({"CND-1"}),
        entity_ids=frozenset({"ENT-A", "ENT-B"}),
        periods=frozenset({"P1", "P2"}),
        unit_codes=frozenset({"U1", "U2"}),
        calc_values={"CAL-1": "2.8633", "CAL-2": "5.9665"},
        allowed_values=frozenset({"2.8633", "5.9665"}),
        allowed_tokens=frozenset({"2.8633", "5.9665"}),
        fact_scopes={"FCT-A": SCOPE_A, "FCT-B": SCOPE_B},
        calc_scopes={"CAL-1": SCOPE_A, "CAL-2": SCOPE_B},
        allowed_codes=frozenset({"601328"}),
    )


def item(**over) -> dict:
    base = {
        "item_id": "EI-1", "phenomenon": "经营现金流与净利润的关系待解释",
        "kind": "disclosure_fact", "fact_refs": ["FCT-A"],
        "calc_refs": ["CAL-1"], "evidence_refs": ["EV-1"], "candidate_refs": [],
        "support_extent": "披露原文支持到已列示期间与合并口径",
        "possible_causes": [], "hypotheses": [], "insufficient": [],
        "cannot_conclude": [],
        "entity_id": "ENT-A", "period": "P1", "unit_code": "U1",
        "value_ref": {"calc_id": "CAL-1", "value": "2.8633"},
    }
    base.update(over)
    return base


def body(*items, **top) -> str:
    payload = {"schema_version": SCHEMA_VERSION, "task_id": "TSK-1",
               "explanation_items": list(items) or [item()],
               "global_gaps": [], "global_cannot_conclude": []}
    payload.update(top)
    return json.dumps(payload, ensure_ascii=False)


def req(task_id: str = "TSK-1", rid: str = "REQ-1") -> ModelRequest:
    return ModelRequest(request_id=rid, messages=({"role": "user", "content": "x"},),
                        max_output_tokens=10, timeout_seconds=1.0,
                        payload_hash="h", prompt_version="n5-explain-v1",
                        schema_version="n5-explain-schema-v1", task_id=task_id)


class FakeRealAdapter:
    """不联网的真实路径替身：结果不带 test_double，用于验证预算入口。"""

    is_test_double = False

    def __init__(self, *, usage=None, status="ok"):
        self.usage = usage
        self.status = status

    def invoke(self, request):
        return ModelResult(request_id=request.request_id, status=self.status,
                           raw_text="{}", model_identity="fake/no-network",
                           usage=self.usage)


# --------------------------------------------------------------------------- #
# ① 服务端筛选：提示词不再给模型错误信任前提
# --------------------------------------------------------------------------- #
def test_prompt_states_server_side_eligibility_filtering():
    assert "服务端" in SYSTEM_PROMPT and "按可用资格筛选" in SYSTEM_PROMPT
    assert "excluded_materials" in SYSTEM_PROMPT
    assert "已由代码确认、可作为依据的材料" not in SYSTEM_PROMPT
    assert "筛选发生在服务端" in SYSTEM_PROMPT


# --------------------------------------------------------------------------- #
# ④-a schema 真正兑现：额外字段 / 类型 / 嵌套 / 枚举 / const
# --------------------------------------------------------------------------- #
def test_output_schema_declares_additional_properties_false():
    assert OUTPUT_SCHEMA["additionalProperties"] is False
    assert OUTPUT_SCHEMA["properties"]["explanation_items"]["items"][
        "additionalProperties"] is False


def test_valid_output_passes_full_schema_shape_check():
    r = validate_output(body(), scoped_ctx())
    assert r.ok, r.errors
    assert r.checks["schema_shape_valid"] is True
    assert r.checks["reference_scope_binding_valid"] is True


@pytest.mark.parametrize("extra", ["extra_top_key", "decision", "tool_calls"])
def test_extra_top_level_key_rejected(extra):
    r = validate_output(body(**{extra: 1}), scoped_ctx())
    assert not r.ok
    assert r.checks["schema_shape_valid"] is False


def test_extra_item_key_rejected():
    r = validate_output(body(item(extra_item_key=1)), scoped_ctx())
    assert not r.ok
    assert r.checks["schema_shape_valid"] is False


@pytest.mark.parametrize("mutator", [
    lambda b: b.update(global_gaps=123),
    lambda b: b.update(explanation_items={"not": "an array"}),
    lambda b: b.update(schema_version=99),
    lambda b: b["explanation_items"][0].update(fact_refs="FCT-A"),
    lambda b: b["explanation_items"][0].update(possible_causes="文本不是数组"),
    lambda b: b["explanation_items"][0].update(kind="not_a_kind"),
])
def test_wrong_types_and_enums_rejected(mutator):
    parsed = json.loads(body())
    mutator(parsed)
    r = validate_output(json.dumps(parsed, ensure_ascii=False), scoped_ctx())
    assert not r.ok
    assert r.checks["schema_shape_valid"] is False


def test_nested_value_ref_type_and_extra_key_rejected():
    bad = item(value_ref={"calc_id": "CAL-1", "value": 2.8633, "extra": 1})
    r = validate_output(body(bad), scoped_ctx())
    assert not r.ok
    assert r.checks["schema_shape_valid"] is False


def test_value_ref_null_is_allowed_by_schema():
    r = validate_output(body(item(value_ref=None)), scoped_ctx())
    assert r.ok, r.errors


def test_schema_shape_errors_helper_is_recursive():
    errs = schema_shape_errors({"schema_version": SCHEMA_VERSION,
                                "task_id": "TSK-1",
                                "explanation_items": [item(extra=1)],
                                "global_gaps": [], "global_cannot_conclude": [],
                                "top_extra": 1})
    assert any("top_extra" in e for e in errs)
    assert any("explanation_items[0].extra" in e for e in errs)


# --------------------------------------------------------------------------- #
# ④-b 口径绑定到具体引用对象，不允许碎片拼接
# --------------------------------------------------------------------------- #
def test_mixed_scope_combination_is_rejected():
    # ENT-A / U1 与 P2 各自都在全局集合里，但没有任何一条被引用对象是这个组合
    r = validate_output(body(item(period="P2")), scoped_ctx())
    assert not r.ok
    assert r.checks["reference_scope_binding_valid"] is False
    assert any("口径碎片拼接" in e for e in r.errors)


def test_period_taken_from_another_fact_is_rejected_even_when_both_are_referenced():
    r = validate_output(body(item(fact_refs=["FCT-A", "FCT-B"], period="P2")),
                        scoped_ctx())
    assert not r.ok


def test_consistent_triple_bound_to_a_single_referenced_object_passes():
    r = validate_output(body(item(fact_refs=["FCT-B"], calc_refs=["CAL-2"],
                                  entity_id="ENT-B", period="P2", unit_code="U2",
                                  value_ref={"calc_id": "CAL-2", "value": "5.9665"})),
                        scoped_ctx())
    assert r.ok, r.errors


def test_no_reference_with_scope_is_rejected():
    r = validate_output(body(item(fact_refs=[], calc_refs=[])), scoped_ctx())
    assert not r.ok
    assert r.checks["reference_scope_binding_valid"] is False


# --------------------------------------------------------------------------- #
# ④-c 数字扫描两处静态风险
# --------------------------------------------------------------------------- #
def test_cjk_adjacent_unsourced_number_is_caught():
    r = validate_output(body(item(phenomenon="本期为215653元")), scoped_ctx())
    assert not r.ok
    assert "215653" in r.unsourced_numbers


def test_cjk_adjacent_sourced_number_passes():
    r = validate_output(body(item(phenomenon="本期为2.8633倍")), scoped_ctx())
    assert r.ok, r.errors


def test_bare_six_digit_number_is_not_silently_a_security_code():
    r = validate_output(body(item(phenomenon="无来源业务数值 123456")), scoped_ctx())
    assert not r.ok
    assert "123456" in r.unsourced_numbers


def test_known_listing_code_from_input_is_allowed():
    r = validate_output(body(item(phenomenon="证券代码 601328 本期披露")), scoped_ctx())
    assert r.ok, r.errors


def test_structural_ids_are_not_misread_as_business_numbers():
    scan = classify_numbers("见 EI-12 与 F4 及第 12 页", allowed_values=set())
    assert scan.ok


# --------------------------------------------------------------------------- #
# ③ 预算：配置 → 执行约束 → 跨 Runtime / 重启仍成立
# --------------------------------------------------------------------------- #
def test_total_cap_holds_across_fresh_runtimes(tmp_path: Path):
    cfg = for_tests(mode="stub", max_calls_total=1, max_calls_per_task=5)
    path = tmp_path / "budget.json"
    r1 = ModelRuntime(cfg, FakeRealAdapter(), budget=BudgetLedger.load(path))
    r2 = ModelRuntime(cfg, FakeRealAdapter(), budget=BudgetLedger.load(path))
    assert r1.invoke(req())[0].status == "ok"
    second = r2.invoke(req())[0]
    assert second.status == "budget_exceeded"
    assert "max_calls_total_exceeded" in second.error
    assert BudgetLedger.load(path).total_calls == 1


def test_stale_runtime_does_not_overwrite_earlier_ledger_entries(tmp_path: Path):
    """两个 Runtime 同时持有空账本快照：后提交者不得把前一次调用抹掉。"""
    cfg = for_tests(mode="stub", max_calls_total=2, max_calls_per_task=5)
    path = tmp_path / "budget.json"
    r1 = ModelRuntime(cfg, FakeRealAdapter(), budget=BudgetLedger.load(path))
    r2 = ModelRuntime(cfg, FakeRealAdapter(), budget=BudgetLedger.load(path))
    assert r1.invoke(req())[0].status == "ok"
    assert r2.invoke(req("TSK-1", "R2"))[0].status == "ok"
    state = BudgetLedger.load(path)
    assert state.total_calls == 2
    assert len(state.entries) == 2, "执行点重读前会丢失更早的调用记录"
    third = ModelRuntime(cfg, FakeRealAdapter(),
                         budget=BudgetLedger.load(path)).invoke(req("TSK-1", "R3"))[0]
    assert third.status == "budget_exceeded"


def test_corrupt_ledger_at_execution_point_fails_closed(tmp_path: Path):
    """构造后账本损坏：执行点重读必须拒绝调用，不得静默重置额度。"""
    cfg = for_tests(mode="stub", max_calls_total=5)
    path = tmp_path / "budget.json"
    runtime = ModelRuntime(cfg, FakeRealAdapter(), budget=BudgetLedger.load(path))
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(InvalidInput, match="禁止静默重置"):
        runtime.invoke(req())
    assert not runtime.calls


def test_per_task_cap_is_enforced(tmp_path: Path):
    cfg = for_tests(mode="stub", max_calls_total=10, max_calls_per_task=1)
    path = tmp_path / "budget.json"
    led = BudgetLedger.load(path)
    first = ModelRuntime(cfg, FakeRealAdapter(), budget=led).invoke(req("TSK-A"))[0]
    assert first.status == "ok"
    # 同任务第二次、换任务第一次
    led2 = BudgetLedger.load(path)
    same = ModelRuntime(cfg, FakeRealAdapter(), budget=led2).invoke(req("TSK-A", "R2"))[0]
    assert same.status == "budget_exceeded"
    assert "max_calls_per_task_exceeded" in same.error
    led3 = BudgetLedger.load(path)
    other = ModelRuntime(cfg, FakeRealAdapter(), budget=led3).invoke(req("TSK-B", "R3"))[0]
    assert other.status == "ok"


def test_cost_is_accumulated_and_budget_is_consumed(tmp_path: Path):
    cfg = for_tests(mode="stub", max_calls_total=10, max_calls_per_task=10,
                    cost_budget=1.0)
    path = tmp_path / "budget.json"
    led = BudgetLedger.load(path)
    ModelRuntime(cfg, FakeRealAdapter(usage={"total_cost": 0.6}),
                 budget=led).invoke(req())
    assert round(BudgetLedger.load(path).spent("CNY"), 4) == 0.6
    led2 = BudgetLedger.load(path)
    second = ModelRuntime(cfg, FakeRealAdapter(usage={"total_cost": 0.6}),
                          budget=led2).invoke(req("TSK-1", "R2"))[0]
    assert second.status == "ok"      # 调用发生在预算耗尽之前
    assert round(BudgetLedger.load(path).spent("CNY"), 4) == 1.2
    led3 = BudgetLedger.load(path)
    third = ModelRuntime(cfg, FakeRealAdapter(usage={"total_cost": 0.1}),
                         budget=led3).invoke(req("TSK-1", "R3"))[0]
    assert third.status == "budget_exceeded"
    assert "cost_budget_exhausted" in third.error


def test_usage_without_cost_is_not_fabricated(tmp_path: Path):
    cfg = for_tests(mode="stub", cost_budget=1.0)
    path = tmp_path / "budget.json"
    led = BudgetLedger.load(path)
    ModelRuntime(cfg, FakeRealAdapter(usage={"prompt_tokens": 12}),
                 budget=led).invoke(req())
    state = BudgetLedger.load(path)
    assert state.spent("CNY") == 0.0
    assert state.cost_unobserved_calls == 1


@pytest.mark.parametrize("adapter_factory", [
    lambda cfg: DisabledProvider(cfg),
    lambda cfg: UnconfiguredProvider(cfg, ("endpoint_missing",)),
    lambda cfg: StubProvider("{}", config=cfg),
])
def test_non_billable_calls_do_not_consume_budget(tmp_path: Path, adapter_factory):
    cfg = for_tests(mode="stub", max_calls_total=1, max_calls_per_task=1)
    path = tmp_path / "budget.json"
    led = BudgetLedger.load(path)
    ModelRuntime(cfg, adapter_factory(cfg), budget=led).invoke(req())
    assert BudgetLedger.load(path).total_calls == 0


def test_corrupt_ledger_is_not_silently_reset(tmp_path: Path):
    path = tmp_path / "budget.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(InvalidInput):
        BudgetLedger.load(path)


def test_call_identity_separates_stub_from_real_and_tracks_versions():
    cfg = for_tests(mode="stub")
    stub = StubProvider("{}", config=cfg)
    off = for_tests(mode="off")
    disabled = DisabledProvider(off)
    a = explain.call_identity(cfg, stub)
    b = explain.call_identity(off, disabled)
    assert a != b
    assert a["test_double"] is True and b["test_double"] is False
    assert a["model_mode"] == "stub" and b["model_mode"] == "off"
    assert a["prompt_version"] == "n5-explain-v2"  # complete schema now reaches model messages
    assert a["schema_version"] == "n5-explain-schema-v1"
    changed = for_tests(mode="stub", provider="another/provider")
    assert explain.call_identity(changed, stub) != a
