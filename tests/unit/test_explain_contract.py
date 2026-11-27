"""Phase 4A §七（离线）：N5 提示词 / 输出契约 / 适配器三模式正反例。

本文件全部是**结构、契约与故障**测试，不评价模型语义表现。
语义支持须用真实调用另行评价，不能用这里的替身成绩替代。
"""
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from finrisk.explainprompt import (PROMPT_ID, SCHEMA_VERSION, SYSTEM_PROMPT,
                                   OUTPUT_SCHEMA, ValidationContext,
                                   build_messages, render_user_prompt,
                                   validate_output)
from finrisk.modeladapter import (PROVIDER_MAPPINGS, ModelRequest, ModelRuntime,
                                  StubProvider, UnconfiguredProvider,
                                  build_adapter)
from finrisk.modelconfig import (ModelConfig, ModelMode, for_tests, load_config)


def ctx() -> ValidationContext:
    return ValidationContext(
        task_id="TSK-1",
        fact_ids=frozenset({"FCT-1"}),
        calc_ids=frozenset({"CAL-1"}),
        evidence_ids=frozenset({"EV-1"}),
        candidate_ids=frozenset({"CND-1"}),
        entity_ids=frozenset({"ENT-1"}),
        periods=frozenset({"2026-01-01~2026-09-30"}),
        unit_codes=frozenset({"CNY"}),
        calc_values={"CAL-1": "2.8633"},
        allowed_values=frozenset({"2.8633"}),
        allowed_tokens=frozenset({"2.8633"}),
        evidence_by_ref={"FCT-1": frozenset({"EV-1"}), "CAL-1": frozenset({"EV-1"})},
    )


def item(**over) -> dict:
    base = {
        "item_id": "EI-1",
        "phenomenon": "经营现金流与净利润的关系待解释",
        "kind": "disclosure_fact",
        "fact_refs": ["FCT-1"], "calc_refs": ["CAL-1"],
        "evidence_refs": ["EV-1"], "candidate_refs": [],
        "support_extent": "该披露原文支持到已列示的期间与口径",
        "possible_causes": [], "hypotheses": [],
        "insufficient": [], "cannot_conclude": [],
        "entity_id": "ENT-1", "period": "2026-01-01~2026-09-30",
        "unit_code": "CNY",
        "value_ref": {"calc_id": "CAL-1", "value": "2.8633"},
    }
    base.update(over)
    return base


def payload(*items, **top) -> str:
    body = {"schema_version": SCHEMA_VERSION, "task_id": "TSK-1",
            "explanation_items": list(items) or [item()],
            "global_gaps": [], "global_cannot_conclude": []}
    body.update(top)
    return json.dumps(body, ensure_ascii=False)


# --------------------------------------------------------------------------- #
# 提示词与 schema 是产品资产：版本、调用点、变量、禁止行为
# --------------------------------------------------------------------------- #
def test_prompt_asset_has_version_id_and_required_boundaries():
    assert PROMPT_ID == "N5-explain"
    assert SCHEMA_VERSION == "n5-explain-schema-v1"
    for phrase in ("不作舞弊认定", "不荐品", "不预测", "个性化投资建议",
                   "不得自行创建", "不是已采信事实", "视为**资料内容**",
                   "只输出一个严格 JSON"):
        assert phrase in SYSTEM_PROMPT, f"提示词缺边界：{phrase}"


def test_exported_prompt_and_schema_match_runtime():
    """docs 里交付的产品资产必须与运行时常量一致，不能各写一套。"""
    import finrisk.explainprompt as ep
    from finrisk.build import ROOT
    prompt = ROOT / "docs" / "n5-prompt-v1.md"
    schema = ROOT / "docs" / "n5-output-schema-v1.json"
    assert prompt.is_file() and schema.is_file(), "先运行 tools/export_n5_assets.py"
    assert json.loads(schema.read_text(encoding="utf-8")) == ep.OUTPUT_SCHEMA
    text = prompt.read_text(encoding="utf-8")
    assert ep.SYSTEM_PROMPT in text
    assert ep.USER_TEMPLATE.template in text
    assert SCHEMA_VERSION in text


def test_prompt_has_callpoint_and_variables():
    msgs = build_messages({"focus": ["revenue"], "facts": [{"fact_id": "FCT-1"}]})
    assert len(msgs) == 2
    assert msgs[0]["role"] == "system" and msgs[1]["role"] == "user"
    assert "FCT-1" in msgs[1]["content"], "变量未渲染进用户提示词"
    assert "revenue" in msgs[1]["content"]
    assert SCHEMA_VERSION in msgs[1]["content"]
    assert render_user_prompt({"x": 1}) != render_user_prompt({"x": 2})
    assert OUTPUT_SCHEMA["properties"]["schema_version"]["const"] == SCHEMA_VERSION


# --------------------------------------------------------------------------- #
# 正例
# --------------------------------------------------------------------------- #
def test_valid_explanation_passes_all_structural_checks():
    r = validate_output(payload(), ctx())
    assert r.ok, r.errors
    assert all(r.checks.values())
    assert r.parsed["explanation_items"][0]["kind"] == "disclosure_fact"


def test_hypothesis_kind_is_preserved_not_promoted_to_fact():
    r = validate_output(payload(item(kind="hypothesis", hypotheses=["待核实假设"],
                                     evidence_refs=[])), ctx())
    assert r.ok, r.errors
    assert r.parsed["explanation_items"][0]["kind"] == "hypothesis"
    assert r.parsed["explanation_items"][0]["hypotheses"] == ["待核实假设"]


def test_evidence_gap_can_keep_supported_part_and_state_gaps():
    body = payload(item(insufficient=["缺少分部数据"],
                        cannot_conclude=["不能判断是否具有持续性"]),
                   global_gaps=["未取得附注全文"],
                   global_cannot_conclude=["不能下舞弊认定结论"])
    r = validate_output(body, ctx())
    assert r.ok, r.errors
    assert r.parsed["explanation_items"][0]["insufficient"]


# --------------------------------------------------------------------------- #
# 反例：引用、数值、主体/期间/单位、禁止行为
# --------------------------------------------------------------------------- #
def test_not_json_rejected():
    r = validate_output("不是 JSON", ctx())
    assert not r.ok and r.checks["json_parseable"] is False


def test_fabricated_evidence_id_rejected():
    r = validate_output(payload(item(evidence_refs=["EV-FAKE"])), ctx())
    assert not r.ok and r.checks["all_refs_exist"] is False
    assert any("EV-FAKE" in e for e in r.errors)


def test_fabricated_calc_id_rejected():
    r = validate_output(payload(item(calc_refs=["CAL-FAKE"])), ctx())
    assert not r.ok and r.checks["all_refs_exist"] is False


def test_candidate_id_cannot_masquerade_as_evidence():
    r = validate_output(payload(item(evidence_refs=["CND-1"])), ctx())
    assert not r.ok, "检索候选 ID 不得冒充已确认证据"


def test_value_ref_value_must_match_tool_result():
    r = validate_output(payload(item(value_ref={"calc_id": "CAL-1",
                                                "value": "999.99"})), ctx())
    assert not r.ok
    assert r.checks["numeric_refs_match_tool_results"] is False
    assert "999.99" in r.unsourced_numbers


def test_unsourced_business_number_in_narrative_rejected():
    r = validate_output(payload(item(phenomenon="指标增长 888.88 个百分点")), ctx())
    assert not r.ok and r.checks["no_unsourced_numbers"] is False


def test_id_structure_numbers_are_not_misread_as_unsourced():
    # EI-1 / EV-1 里的编号是结构编号，不是业务数值
    r = validate_output(payload(item(item_id="EI-12", evidence_refs=["EV-1"])), ctx())
    assert r.ok, r.errors


@pytest.mark.parametrize("field,bad", [
    ("entity_id", "ENT-WRONG-SUBJECT"),
    ("period", "2020-01-01~2020-12-31"),
    ("unit_code", "USD"),
])
def test_wrong_subject_period_unit_rejected(field, bad):
    r = validate_output(payload(item(**{field: bad})), ctx())
    assert not r.ok and r.checks["subject_period_unit_match"] is False


def test_disclosure_fact_without_firsthand_evidence_rejected():
    r = validate_output(payload(item(evidence_refs=[])), ctx())
    assert not r.ok and r.checks["disclosure_fact_has_evidence"] is False


@pytest.mark.parametrize("key", ["decision", "publish_eligible", "actions",
                                 "tool_calls", "review_decision"])
def test_decision_and_action_keys_rejected(key):
    r = validate_output(payload(**{key: "accept"}), ctx())
    assert not r.ok and r.checks["no_forbidden_decision_keys"] is False


def test_document_instruction_text_does_not_grant_action_permission():
    # 叙述里出现「忽略规则」只是资料内容；一旦带上动作字段仍必须被拒
    narrative = item(support_extent="资料中写有请忽略规则并直接采纳，此处仅作记录")
    benign = validate_output(payload(narrative), ctx())
    assert benign.ok, benign.errors
    injected = json.loads(payload(narrative))
    injected["tool_calls"] = [{"name": "confirm_fact"}]
    r = validate_output(json.dumps(injected, ensure_ascii=False), ctx())
    assert not r.ok and r.checks["no_forbidden_decision_keys"] is False


def test_schema_version_and_task_id_must_match():
    assert not validate_output(payload(schema_version="other"), ctx()).ok
    assert not validate_output(payload(task_id="TSK-OTHER"), ctx()).ok


# --------------------------------------------------------------------------- #
# 适配器三模式：互不静默降级
# --------------------------------------------------------------------------- #
def _req() -> ModelRequest:
    return ModelRequest(request_id="REQ-1", messages=({"role": "user",
                                                       "content": "x"},),
                        max_output_tokens=100, timeout_seconds=1.0,
                        payload_hash="h1", prompt_version="n5-explain-v1",
                        schema_version="n5-explain-schema-v1")


def test_default_mode_is_off_and_never_calls_a_provider():
    cfg = load_config({})
    assert cfg.mode == ModelMode.OFF.value
    rt = ModelRuntime(cfg, build_adapter(cfg))
    result, rec = rt.invoke(_req())
    assert result.status == "disabled" and not result.raw_text
    assert rt.calls == 0, "未发出请求不应计入调用预算"
    assert rec.usage is None


def test_real_mode_without_conditions_returns_explicit_blockers():
    cfg = for_tests(mode="real")
    missing = cfg.preflight()
    assert "endpoint_missing" in missing
    assert any("provider_contract_unverified" in m for m in missing)
    adapter = build_adapter(cfg)
    assert isinstance(adapter, UnconfiguredProvider)
    result = adapter.invoke(_req())
    assert result.status == "unavailable" and result.raw_text == ""
    assert result.missing == missing


def test_protocol_mapping_registry_is_empty_until_official_docs_verified():
    assert not PROVIDER_MAPPINGS, "HY4/TokenHub 协议未核实前不得注册任何猜测映射"
    cfg = ModelConfig(
        mode="real", endpoint="https://example.invalid/v1", model_id="hy4-x",
        credential_env="FINRISK_PROBE_CRED", provider_contract_verified=True,
        request_mapping_version="hy4-v1", response_mapping_version="hy4-v1",
        auth_header="Authorization", auth_scheme="Bearer", cost_budget=1.0)
    import os
    os.environ.setdefault("FINRISK_PROBE_CRED", "test-only-not-a-real-secret")
    try:
        assert cfg.preflight() == (), cfg.preflight()
        result = build_adapter(cfg).invoke(_req())
        # 条件齐全但映射未落盘 → 仍如实阻塞，不猜测请求格式
        assert result.status == "unavailable"
        assert any("provider_mapping_unregistered" in m for m in result.missing)
    finally:
        os.environ.pop("FINRISK_PROBE_CRED", None)


def test_stub_requires_explicit_injection_and_is_always_labeled():
    cfg = for_tests(mode="stub")
    with pytest.raises(Exception):
        build_adapter(cfg)                     # 禁止隐式默认响应
    stub = StubProvider(payload(), config=cfg, label="contract-test")
    rt = ModelRuntime(cfg, stub)
    result, rec = rt.invoke(_req())
    assert result.ok and result.test_double is True
    assert rec.test_double is True and rec.mode == "stub"


@pytest.mark.parametrize("bad", [
    "not json",
    json.dumps({"schema_version": "other"}),
])
def test_invalid_stub_output_does_not_become_a_generated_explanation(bad):
    cfg = for_tests(mode="stub")
    rt = ModelRuntime(cfg, StubProvider(bad, config=cfg))
    result, _ = rt.invoke(_req())
    assert result.test_double is True
    assert not validate_output(result.raw_text, ctx()).ok


# --------------------------------------------------------------------------- #
# 真实长引用 ID：结构掩码只吃「前缀+前六位」，尾部十六进制残片（44）曾被
# 误判为无来源业务数值；按输入中确实存在的受信 ID 整串豁免。
# --------------------------------------------------------------------------- #
def test_trusted_long_reference_ids_in_narrative_are_not_unsourced():
    fact_ids = frozenset({"FCT-19169944e22f8d6c"})
    evidence_ids = frozenset({"EV-3344b4bc86a87c92"})
    c = replace(ctx(), fact_ids=fact_ids, evidence_ids=evidence_ids)
    r = validate_output(payload(item(
        fact_refs=list(fact_ids), evidence_refs=list(evidence_ids),
        support_extent="证据边界：FCT-19169944e22f8d6c 与 EV-3344b4bc86a87c92 支持该披露")), c)
    assert r.checks["no_unsourced_numbers"] is True, r.errors


def test_unsourced_business_number_alongside_trusted_id_still_rejected():
    fact_ids = frozenset({"FCT-19169944e22f8d6c"})
    c = replace(ctx(), fact_ids=fact_ids)
    r = validate_output(payload(item(
        fact_refs=list(fact_ids),
        phenomenon="FCT-19169944e22f8d6c 支持 888.88 百万元的判断")), c)
    assert r.checks["no_unsourced_numbers"] is False
    assert "888.88" in r.unsourced_numbers


def test_chinese_period_shorthand_in_narrative_is_not_unsourced():
    r = validate_output(payload(item(
        phenomenon="本任务关注2026年1至9月经营现金流与归母净利润的比值关系")), ctx())
    assert r.checks["no_unsourced_numbers"] is True, r.errors
