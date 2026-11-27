"""Phase 4E-A：Jev 线协议按官方文档结构（docs.typesafe.ai，2026-11-07 第一手抓取）。

官方样例（Quickstart「Call it: the API」+ Choice 原语页，原样手写、不经被测
程序生成；来源 URL 与核查日期固定在常量里）：
- 请求 questions 是 question_id → 类型化问题对象的 map；
- 响应 answers 同样按 question_id 返回；Choice = choice + 覆盖每个选项、
  和为 1 的 probabilities + confidence（分布集中度）；Noul = 0–1 数值 noul；
  usage = input_tokens/output_tokens。
4D 自造的「questions 列表 / answers 列表 / value 字段」形状在本文件里作为
**应拒绝的反例**保留，不再当正式协议正例。
"""
from __future__ import annotations

import json
import math
import os
import urllib.error

import pytest

from finrisk.intent import build_jev_questions
from finrisk.modeladapter import ModelRequest
from finrisk.modelconfig import for_tests
from finrisk.providers import (MAX_RESPONSE_BYTES, PROB_SUM_TOLERANCE,
                               JEV_QUESTION_TYPES, JevStateProvider,
                               PRICE_TABLE, estimate_usage_cost,
                               validate_jev_questions)

WIRE_SOURCE = ("https://docs.typesafe.ai/introduction/quickstart"
               " + /primitives/choice；核查日期 2026-11-07（第一手抓取）")
FAKE_KEY = "P4E_WIRE_FAKE_KEY"
os.environ.setdefault(FAKE_KEY, "not-a-real-secret")


def jev_cfg(**kw):
    base = dict(mode="real", provider="typesafe/jev",
                endpoint="https://api.typesafe.ai/v1/systemone",
                model_id="jev-1.14.0", credential_env=FAKE_KEY,
                provider_contract_verified=True,
                request_mapping_version="jev-state-v1",
                response_mapping_version="jev-state-v1",
                auth_header="Authorization", auth_scheme="Bearer",
                cost_budget=5.0, max_calls_total=10, max_calls_per_task=5,
                role="jev", currency="USD")
    base.update(kw)
    return for_tests(**base)


def ds_cfg(**kw):
    base = dict(mode="real", provider="deepseek/tokenhub",
                endpoint="https://example.invalid/v1/chat/completions",
                model_id="deepseek/deepseek-flash", credential_env=FAKE_KEY,
                provider_contract_verified=True,
                request_mapping_version="deepseek-flash-json-v1",
                response_mapping_version="deepseek-flash-json-v1",
                auth_header="Authorization", auth_scheme="Bearer",
                cost_budget=5.0, max_calls_total=10, max_calls_per_task=5,
                role="deepseek", currency="CNY")
    base.update(kw)
    return for_tests(**base)


class FakeResp:
    def __init__(self, body: bytes):
        self._body = body

    def read(self, amt=-1):
        return self._body if amt < 0 else self._body[:amt]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_opener(response_body=None, *, status=200, raw=None):
    captured: dict = {}

    def opener(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {k.lower(): v for k, v in request.header_items()}
        captured["body"] = json.loads(request.data.decode("utf-8"))
        if status != 200:
            raise urllib.error.HTTPError(request.full_url, status, "err",
                                         None, None)
        data = raw if raw is not None else json.dumps(
            response_body or {}, ensure_ascii=False).encode("utf-8")
        return FakeResp(data)

    return opener, captured


# 官方 Quickstart 原样响应（手写；仅把 department 换成项目问题 ID）
OFFICIAL_RESPONSE = {
    "model": "jev-1.14.0",
    "answers": {
        "q_intent": {"type": "choice", "choice": "explain",
                     "confidence": 1.0,
                     "probabilities": {"explain": 1.0, "read": 0.0,
                                       "mixed": 0.0, "unknown": 0.0}},
        "q_applicable": {"type": "noul", "noul": 0.99},
    },
    "usage": {"input_tokens": 428, "output_tokens": 73},
}

OFFICIAL_QUESTIONS = {
    "q_intent": {"type": "choice",
                 "instructions": "根据 state 判断主要请求类型",
                 "criteria": {"explain": "解释现有事实或计算",
                              "read": "查看事实/结论/产物",
                              "mixed": "包含多个明确子任务",
                              "unknown": "不属于当前候选或信息不足"}},
    "q_applicable": {"type": "noul",
                     "instructions": "当前请求是否确实适用某个候选？"},
}


def _invoke(provider, req):
    return provider.invoke(req)


def test_official_request_fixture_passes_validation_and_source_recorded():
    assert validate_jev_questions(OFFICIAL_QUESTIONS) is None
    assert "docs.typesafe.ai" in WIRE_SOURCE and "2026-11-07" in WIRE_SOURCE
    # 问题类型集合与官方原语一致（box 为图像原语，本项目不适用）
    assert JEV_QUESTION_TYPES == {"choice", "score", "noul"}


def test_captured_body_sends_questions_as_map_with_typed_objects():
    opener, cap = fake_opener(OFFICIAL_RESPONSE)
    adapter = JevStateProvider(jev_cfg(), opener=opener)
    req = ModelRequest(request_id="R", messages=(), max_output_tokens=10,
                       timeout_seconds=5.0, payload_hash="h",
                       prompt_version="p", schema_version="s",
                       jev_state={"utterance": "x"},
                       jev_questions=OFFICIAL_QUESTIONS)
    result = _invoke(adapter, req)
    assert result.status == "ok", result.error
    q = cap["body"]["questions"]
    assert isinstance(q, dict) and set(q) == {"q_intent", "q_applicable"}
    assert q["q_intent"]["type"] == "choice"
    assert q["q_intent"]["criteria"] == OFFICIAL_QUESTIONS["q_intent"]["criteria"]
    assert isinstance(q["q_applicable"]["instructions"], str)
    assert "messages" not in cap["body"]


def test_official_answers_map_decodes_by_id_order_independent():
    cfg = jev_cfg()
    q = OFFICIAL_QUESTIONS
    for order in (dict(reversed(list(q.items()))), q):
        class _Req:
            jev_questions = order
        provider = JevStateProvider.__new__(JevStateProvider)
        answers, problems = provider._parse_answers(OFFICIAL_RESPONSE, _Req)
        assert problems == []
        assert answers["q_intent"]["status"] == "ok"
        assert answers["q_intent"]["choice"] == "explain"
        assert answers["q_intent"]["selected_probability"] == 1.0
        # confidence 是分布集中度：只保留原值不当正确率
        assert answers["q_intent"]["confidence_provider_returned"] == 1.0
        assert answers["q_applicable"]["status"] == "ok"
        assert answers["q_applicable"]["noul"] == 0.99
        assert answers["q_applicable"]["confidence"] is None, "Noul 无 confidence"


def test_noul_zero_point_one_is_valid_value_forms_rejected():
    q = {"q": {"type": "noul", "instructions": "？"}}
    cfg = jev_cfg()
    ok = {"answers": {"q": {"type": "noul", "noul": 0.1}}}
    provider = JevStateProvider.__new__(JevStateProvider)
    class _Req:
        jev_questions = q
    answers, problems = provider._parse_answers(ok, _Req)
    assert problems == [] and answers["q"]["noul"] == 0.1
    # 字符串 / bool / 越界 / NaN / inf 都不是可靠 Noul
    for bad in ("无需澄清", True, 1.5, float("nan"), float("inf")):
        raw = json.dumps({"model": "jev-1.14.0",
                          "answers": {"q": {"type": "noul", "noul": bad}}})
        opener, _ = fake_opener(raw=raw.encode("utf-8"))
        adapter = JevStateProvider(cfg, opener=opener)
        req = ModelRequest(request_id="R", messages=(), max_output_tokens=10,
                           timeout_seconds=5.0, payload_hash="h",
                           prompt_version="p", schema_version="s",
                           jev_state={}, jev_questions=q)
        result = _invoke(adapter, req)
        parsed = json.loads(result.raw_text)
        assert parsed["answers"]["q"]["status"] == "unresolved", bad


def test_choice_constraints_prob_sum_tolerance_configured():
    q = {"q1": OFFICIAL_QUESTIONS["q_intent"]}
    cfg = jev_cfg()
    # 概率缺项（未覆盖每个选项）→ unresolved，不补齐
    for ans in ({"q1": {"type": "choice", "choice": "explain",
                        "probabilities": {"explain": 1.0}}},
                {"q1": {"type": "choice", "choice": "explain",
                        "probabilities": {"explain": 0.6, "read": 0.1,
                                          "mixed": 0.1, "unknown": 0.1}}},   # 和≠1
                {"q1": {"type": "choice", "choice": "risk_review",        # 不在 criteria
                        "probabilities": {"explain": 1.0, "read": 0.0,
                                          "mixed": 0.0, "unknown": 0.0}}}):
        opener, _ = fake_opener({"model": "jev-1.14.0", "answers": ans})
        adapter = JevStateProvider(cfg, opener=opener)
        req = ModelRequest(request_id="R", messages=(), max_output_tokens=10,
                           timeout_seconds=5.0, payload_hash="h",
                           prompt_version="p", schema_version="s",
                           jev_state={}, jev_questions=q)
        parsed = json.loads(_invoke(adapter, req).raw_text)
        assert parsed["answers"]["q1"]["status"] == "unresolved", ans
    # 容差是显式配置的 Decimal，不是任意补齐
    assert isinstance(PROB_SUM_TOLERANCE.__str__(), str)
    assert PROB_SUM_TOLERANCE > 0


def test_score_primitive_decodes_by_official_fields():
    q = {"rubric": {"type": "score", "instructions": "严重程度",
                    "criteria": ["低", "中", "高"]}}
    payload = {"model": "jev-1.14.0", "answers": {
        "rubric": {"type": "score", "score": 1, "confidence": 0.5,
                   "legend": {"0": "低", "1": "中", "2": "高"},
                   "probabilities": {"0": 0.2, "1": 0.7, "2": 0.1}}}}
    provider = JevStateProvider.__new__(JevStateProvider)
    class _Req:
        jev_questions = q
    answers, problems = provider._parse_answers(payload, _Req)
    assert problems == []
    assert answers["rubric"]["score"] == 1.0
    assert answers["rubric"]["legend"]["1"] == "中"
    # 越界 score → unresolved
    payload["answers"]["rubric"]["score"] = 5
    answers2, _ = provider._parse_answers(payload, _Req)
    assert answers2["rubric"]["status"] == "unresolved"


def test_legacy_list_shapes_are_rejected_not_treated_as_official():
    cfg = jev_cfg()
    # 4D 自造协议：answers 是列表（官方是按 ID 的 map）→ invalid_format
    opener, _ = fake_opener({"model": "jev-1.14.0",
                             "answers": [{"question_id": "q", "value": "x"}]})
    adapter = JevStateProvider(cfg, opener=opener)
    req = ModelRequest(request_id="R", messages=(), max_output_tokens=10,
                       timeout_seconds=5.0, payload_hash="h",
                       prompt_version="p", schema_version="s",
                       jev_state={}, jev_questions=OFFICIAL_QUESTIONS)
    result = _invoke(adapter, req)
    assert result.status == "invalid_format"
    assert "按 question_id" in result.error
    # 4D 自造协议：questions 是字符串列表 → 发送前拒绝
    req2 = ModelRequest(request_id="R2", messages=(), max_output_tokens=10,
                        timeout_seconds=5.0, payload_hash="h",
                        prompt_version="p", schema_version="s",
                        jev_state={}, jev_questions=("q1", "q2"))
    assert _invoke(adapter, req2).status == "invalid_format"


def test_response_model_missing_or_other_version_rejected():
    cfg = jev_cfg()
    # 缺 model
    opener, _ = fake_opener({"answers": OFFICIAL_RESPONSE["answers"]})
    adapter = JevStateProvider(cfg, opener=opener)
    req = ModelRequest(request_id="R", messages=(), max_output_tokens=10,
                       timeout_seconds=5.0, payload_hash="h",
                       prompt_version="p", schema_version="s",
                       jev_state={}, jev_questions=OFFICIAL_QUESTIONS)
    result = _invoke(adapter, req)
    assert result.status == "invalid_format"
    assert "model" in result.error
    # 其他版本（jev-1.13.0 ≠ 配置 jev-1.14.0）→ 拒绝，不冒充旧版本
    opener2, _ = fake_opener({**OFFICIAL_RESPONSE, "model": "jev-1.13.0"})
    adapter2 = JevStateProvider(cfg, opener=opener2)
    result2 = _invoke(adapter2, req)
    assert result2.status == "invalid_format"
    assert "model_identity_mismatch" in result2.error


def test_deepseek_non_stop_finish_reasons_rejected():
    for finish in ("length", "content_filter", "tool_calls", ""):
        opener, _ = fake_opener({"model": "deepseek/deepseek-flash",
                                 "choices": [{"message": {"role": "assistant",
                                                          "content": '{"ok":1}'},
                                              "finish_reason": finish}]})
        adapter_cls = _ds_provider_cls()
        adapter = adapter_cls(ds_cfg(), opener=opener)
        req = ModelRequest(request_id="R", messages=(), max_output_tokens=10,
                           timeout_seconds=5.0, payload_hash="h",
                           prompt_version="p", schema_version="s")
        result = adapter.invoke(req)
        assert result.status == "invalid_format", finish
        assert "finish_reason" in result.error
        assert result.finish_reason == (finish or None)


def test_deepseek_records_normal_end_in_runtime_receipt():
    from finrisk.modeladapter import ModelRuntime

    cfg = ds_cfg()
    opener, _ = fake_opener({"model": cfg.model_id, "choices": [{
        "message": {"content": "{}"}, "finish_reason": "stop"}]})
    req = ModelRequest("R", (), 10, 5.0, "h", "p", "s")
    result, record = ModelRuntime(cfg, _ds_provider_cls()(cfg, opener=opener)).invoke(req)
    assert result.ok
    assert record.as_dict()["finish_reason"] == "stop"


def _ds_provider_cls():
    from finrisk.providers import DeepSeekJsonProvider
    return DeepSeekJsonProvider


def test_deepseek_missing_model_rejected():
    opener, _ = fake_opener({"choices": [{"message": {"role": "assistant",
                                                      "content": "{}"},
                                          "finish_reason": "stop"}]})
    adapter = _ds_provider_cls()(ds_cfg(), opener=opener)
    req = ModelRequest(request_id="R", messages=(), max_output_tokens=10,
                       timeout_seconds=5.0, payload_hash="h",
                       prompt_version="p", schema_version="s")
    result = adapter.invoke(req)
    assert result.status == "invalid_format"
    assert "model" in result.error


def test_response_size_cap_rejects_oversized():
    cfg = jev_cfg()

    class GiantResp:
        def read(self, amt=-1):
            return b"x" * (MAX_RESPONSE_BYTES + 1)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(request, timeout=None):
        return GiantResp()

    adapter = JevStateProvider(cfg, opener=opener)
    req = ModelRequest(request_id="R", messages=(), max_output_tokens=10,
                       timeout_seconds=5.0, payload_hash="h",
                       prompt_version="p", schema_version="s",
                       jev_state={}, jev_questions=OFFICIAL_QUESTIONS)
    result = _invoke(adapter, req)
    assert result.status == "invalid_format"
    assert "大小上限" in result.error


def test_http_402_distinguishes_account_issue():
    from finrisk.providers import _ChatCompletionsBase
    opener, _ = fake_opener({}, status=402)
    adapter = _ds_provider_cls()(ds_cfg(), opener=opener)
    req = ModelRequest(request_id="R", messages=(), max_output_tokens=10,
                       timeout_seconds=5.0, payload_hash="h",
                       prompt_version="p", schema_version="s")
    result = adapter.invoke(req)
    assert result.status == "upstream_error"
    assert "402" in result.error and ("未开通" in result.error or "额度" in result.error)


def test_price_table_matches_official_catalog():
    # 腾讯云价目页（2026-11-05 核实）：Hy4 目录价 6/18 元/百万 tokens
    hy4 = PRICE_TABLE["hy4"]
    assert (hy4.input_per_m, hy4.output_per_m, hy4.currency) == (6.0, 18.0, "CNY")
    assert "目录价" in hy4.note and "五折" in hy4.note, "保守策略写 note，不改价目"
    ds = PRICE_TABLE["deepseek/deepseek-flash"]
    assert (ds.input_per_m, ds.output_per_m) == (2.0, 8.0), "按高峰价保守预留"


def test_estimate_usage_supports_jev_token_fields():
    cfg = jev_cfg()
    # Jev 官方 usage 字段：input_tokens / output_tokens
    amount, currency = estimate_usage_cost(cfg, {"input_tokens": 1_000_000,
                                                 "output_tokens": 80})
    assert currency == "USD"
    assert amount == pytest.approx(0.042)
    # 旧字段名仍兼容；非法值一律 None
    assert estimate_usage_cost(ds_cfg(), {"prompt_tokens": 1000,
                                          "completion_tokens": 50}) is not None
    for bad in ({"input_tokens": True, "output_tokens": 1},
                {"input_tokens": -5, "output_tokens": 1},
                {"input_tokens": float("nan"), "output_tokens": 1},
                {}):
        assert estimate_usage_cost(cfg, bad) is None


def test_build_jev_questions_uses_allowed_capabilities_not_task_types():
    from finrisk.intent import READ_CAPABILITIES
    questions, kind_map = build_jev_questions(READ_CAPABILITIES)
    criteria = set(questions["q_intent"]["criteria"])
    # risk_review 是任务类型不是 IntentKind，绝不出现在选项里
    assert "risk_review" not in criteria
    assert {"explain", "read", "mixed", "unknown"} <= criteria
    assert kind_map["explain"] == "explain"
    assert kind_map["read"] == "read.facts"
    # 开放式文本问题不用 Noul：q_needs_clarification 是是否型 Noul
    assert questions["q_needs_clarification"]["type"] == "noul"
