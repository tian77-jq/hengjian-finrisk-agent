"""Phase 4J：截断/过滤时的被拒输出必须留下可复算诊断。

背景：本轮三次真实调用（DeepSeek×2、HY4×1）都在 `completion_tokens=1200`
处 `finish_reason=length`，旧实现只保留一句 finish_reason，原始内容直接丢弃，
于是「契约太大 / 模型啰嗦 / 跑循环」三种解释都无法排除。

输入消息摘要可核对重建身份，但输入字符/token 比不能证明输出 token 需求；
简短示例的长度也不能代表模型实际会生成的长度。原因尚待实际诊断取证。
本文件只锁住失败状态及可观测性，不证明1200足够或任何模型质量结论：

- 截断必须仍然判失败（内容看起来像合法 JSON 也不行）；
- 但失败必须带上 finish_reason / 长度 / 摘要 / 首尾片段 / 可解析性；
- 诊断里的首尾片段不得回显凭据值；
- 正常结束不得带诊断（避免把诊断当成功信号）。

全部为离线替身（`fake_opener`），无外发；netguard 在本会话内强制阻断非回环。
"""
from __future__ import annotations

import hashlib
import json
import urllib.error
from dataclasses import replace

import pytest

from finrisk.modeladapter import ModelRequest
from finrisk.modelconfig import for_tests
from finrisk.providers import (DeepSeekJsonProvider, TokenHubJsonSchemaProvider,
                               rejected_output_diagnostics)

FAKE_KEY = "P4J_TRUNC_FAKE_KEY"
FAKE_VALUE = "sk-fake-p4j-truncation-secret"
@pytest.fixture(autouse=True)
def fake_credential(monkeypatch):
    monkeypatch.setenv(FAKE_KEY, FAKE_VALUE)


class _FakeResp:
    def __init__(self, body: bytes):
        self._body = body

    def read(self, amt=-1):
        return self._body if amt < 0 else self._body[:amt]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _opener(content: str, finish: str, model="deepseek/deepseek-flash"):
    def opener(request, timeout=None):
        body = json.dumps({
            "model": model,
            "choices": [{"message": {"role": "assistant", "content": content},
                         "finish_reason": finish}],
            "usage": {"prompt_tokens": 7721, "completion_tokens": 1200,
                      "total_tokens": 8921},
        }, ensure_ascii=False).encode("utf-8")
        return _FakeResp(body)

    return opener


def _cfg():
    return for_tests(
        mode="real", provider="deepseek/tokenhub",
        endpoint="https://example.invalid/v1/chat/completions",
        model_id="deepseek/deepseek-flash", credential_env=FAKE_KEY,
        provider_contract_verified=True,
        request_mapping_version="deepseek-flash-json-v1",
        response_mapping_version="deepseek-flash-json-v1",
        auth_header="Authorization", auth_scheme="Bearer",
        cost_budget=5.0, max_calls_total=10, max_calls_per_task=5,
        role="deepseek", currency="CNY")


def _req():
    return ModelRequest(request_id="REQ-trunc", messages=(),
                        max_output_tokens=1200, timeout_seconds=5.0,
                        payload_hash="h", prompt_version="n5-explain-v2",
                        schema_version="n5-explain-schema-v1")


def _invoke(content, finish):
    return DeepSeekJsonProvider(_cfg(), opener=_opener(content, finish)).invoke(_req())


# --------------------------------------------------------------------------- #
# 纯函数：结构诊断
# --------------------------------------------------------------------------- #
def test_diagnostics_on_unterminated_json_reports_not_parsable():
    body = ('{"schema_version": "n5-explain-schema-v1", "task_id": "TSK-1", '
            '"explanation_items": [{"item_id": "IT-1", "phenomenon": "营业收入')
    diag = rejected_output_diagnostics(body, "length")
    assert diag["finish_reason"] == "length"
    assert diag["content_chars"] == len(body)
    assert diag["content_sha256"] == hashlib.sha256(
        body.encode("utf-8")).hexdigest()
    assert diag["json_parsable"] is False, "未闭合的 JSON 不得被当成可解析"
    assert diag["json_top_keys"] == []
    assert diag["starts_with_code_fence"] is False
    assert diag["head"] == body[:160]


def test_diagnostics_on_parsable_json_still_records_top_keys():
    """内容恰好是完整 JSON 但被标截断：可解析性如实记录，结论仍由 status 决定。"""
    body = json.dumps({"schema_version": "n5-explain-schema-v1",
                       "task_id": "TSK-1", "explanation_items": [],
                       "global_gaps": [], "global_cannot_conclude": []},
                      ensure_ascii=False)
    diag = rejected_output_diagnostics(body, "length")
    assert diag["json_parsable"] is True
    assert set(diag["json_top_keys"]) == {
        "schema_version", "task_id", "explanation_items",
        "global_gaps", "global_cannot_conclude"}


def test_diagnostics_flag_code_fence_wrapping():
    diag = rejected_output_diagnostics("```json\n{\"a\": 1", "length")
    assert diag["starts_with_code_fence"] is True
    assert diag["json_parsable"] is False


def test_diagnostics_redact_credential_value_in_head_and_tail():
    body = f'{{"task_id": "TSK-1", "leak": "{FAKE_VALUE}", ' + "x" * 40
    diag = rejected_output_diagnostics(body, "length", FAKE_KEY)
    assert FAKE_VALUE not in diag["head"]
    assert FAKE_VALUE not in diag["tail"]


def test_diagnostics_keep_tail_of_truncated_output():
    body = "A" * 500 + "尾部标记"
    diag = rejected_output_diagnostics(body, "length")
    assert diag["tail"].endswith("尾部标记")


# --------------------------------------------------------------------------- #
# provider 层：截断必须失败，但必须带诊断
# --------------------------------------------------------------------------- #
def test_length_finish_is_rejected_and_carries_diagnostics():
    content = '{"schema_version": "n5-explain-schema-v1", "task_id": "TSK-1"'
    result = _invoke(content, "length")
    assert result.status == "invalid_format"
    assert result.ok is False, "有诊断不等于成功"
    assert "finish_reason" in result.error
    diag = result.output_diagnostics
    assert diag is not None
    assert diag["finish_reason"] == "length"
    assert diag["content_chars"] == len(content)
    assert diag["json_parsable"] is False


def test_parsable_json_with_length_finish_is_still_rejected():
    """反例：看起来完整也不能忽略截断标志（Phase 4E 既有约束不得被诊断削弱）。"""
    content = json.dumps({"schema_version": "n5-explain-schema-v1",
                          "task_id": "TSK-1", "explanation_items": [],
                          "global_gaps": [], "global_cannot_conclude": []},
                         ensure_ascii=False)
    result = _invoke(content, "length")
    assert result.status == "invalid_format"
    assert result.ok is False
    assert result.output_diagnostics["json_parsable"] is True


@pytest.mark.parametrize("finish", ["content_filter", "tool_calls"])
def test_other_non_stop_finish_reasons_also_carry_diagnostics(finish):
    result = _invoke("partial", finish)
    assert result.status == "invalid_format"
    assert result.output_diagnostics["finish_reason"] == finish


def test_normal_stop_has_no_diagnostics():
    """正例：正常结束不带诊断，避免上层把诊断存在当异常信号或反过来当成功。"""
    content = json.dumps({"schema_version": "n5-explain-schema-v1",
                          "task_id": "TSK-1", "explanation_items": [],
                          "global_gaps": [], "global_cannot_conclude": []},
                         ensure_ascii=False)
    result = _invoke(content, "stop")
    assert result.status == "ok"
    assert result.ok is True
    assert result.output_diagnostics is None


def test_redaction_happens_before_preview_windows_are_cut():
    # The secret crosses BOTH preview boundaries. Cutting first leaks fragments.
    value = "private-boundary-credential-123456789"
    body = "x" * 150 + value + "y" * 70
    diag = rejected_output_diagnostics(body, "length", secret_values=(value,))
    assert "private-bo" not in diag["head"]
    assert "credential-123456789" not in diag["tail"]


def test_untrusted_json_keys_do_not_become_unbounded_diagnostic_fields():
    key = "private-key-" + "x" * 5000
    body = json.dumps({key: "text", "task_id": "TSK-1"})
    diag = rejected_output_diagnostics(body, "length")
    assert all(len(k) <= 64 for k in diag["json_top_keys"])
    assert key not in diag["json_top_keys"]


@pytest.mark.parametrize("content", ["", "partial", '{"task_id":"TSK-1"}'])
def test_hy4_truncation_has_diagnostics_even_when_content_is_empty(content):
    cfg = replace(_cfg(), provider="hy4/tokenhub", model_id="hy4",
                  request_mapping_version="tokenhub-hy4-json-v1",
                  response_mapping_version="tokenhub-hy4-json-v1")
    req = replace(_req(), response_schema={"type": "object"})
    result = TokenHubJsonSchemaProvider(
        cfg, opener=_opener(content, "length", model="hy4")).invoke(req)
    assert result.status == "invalid_format" and not result.ok
    assert result.output_diagnostics["finish_reason"] == "length"
    assert result.output_diagnostics["content_chars"] == len(content)


@pytest.mark.parametrize("content", ["[]", "null"])
def test_json_parseability_does_not_imply_schema_or_success(content):
    result = _invoke(content, "length")
    assert result.output_diagnostics["json_parsable"] is True
    assert result.output_diagnostics["json_top_keys"] == []
    assert result.status == "invalid_format" and not result.ok
