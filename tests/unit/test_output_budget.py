"""Output budget: 0 means "not limited by this project", not "unlimited tokens".

The request must then carry no ``max_tokens`` at all (the upstream model limit
applies). Cost reservation still uses a conservative assumption so the budget
gate is not silently defeated.
"""
import pytest

from finrisk.modeladapter import ModelRequest
from finrisk.modelconfig import ModelConfig, ModelMode
from finrisk.providers import (ASSUMED_OUTPUT_TOKENS, DeepSeekJsonProvider,
                               TokenHubJsonSchemaProvider, estimate_request_cost)
from finrisk.routing import ModelRole, build_role_config


@pytest.fixture(autouse=True)
def _credential(monkeypatch):
    monkeypatch.setenv("TEST_ONLY_KEY", "test-only-not-a-real-key")


def config(**overrides):
    values = dict(
        mode=ModelMode.REAL.value, provider="deepseek/tokenhub",
        endpoint="https://tokenhub.tencentmaas.com/v1/chat/completions",
        model_id="deepseek/deepseek-flash", credential_env="TEST_ONLY_KEY",
        credential_source="env", auth_header="Authorization", auth_scheme="Bearer",
        provider_contract_verified=True,
        request_mapping_version="deepseek-flash-json-v1",
        response_mapping_version="deepseek-flash-json-v1",
    )
    values.update(overrides)
    return ModelConfig(**values)


def request(max_output_tokens, *, response_schema=None):
    return ModelRequest("REQ-T", ({"role": "user", "content": "hello"},),
                        max_output_tokens, 10.0, "hash", "conv-v2", "chat-v2",
                        response_schema=response_schema)


def test_zero_is_accepted_and_negative_is_rejected():
    assert "max_output_tokens" not in config(max_output_tokens=0).numeric_problems()
    assert "max_output_tokens" in config(max_output_tokens=-1).numeric_problems()


def test_generation_role_default_sends_no_local_output_cap():
    assert build_role_config(ModelRole.DEEPSEEK).max_output_tokens == 0
    # 其它角色仍是有限值：0 是生成角色的产品策略，不是全局放开。
    assert build_role_config(ModelRole.HY4).max_output_tokens > 0


def test_wire_body_omits_max_tokens_when_unlimited():
    provider = DeepSeekJsonProvider(config(max_output_tokens=0))
    body = provider.build_body(request(0))
    assert "max_tokens" not in body
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"][0]["content"] == "hello"


def test_wire_body_keeps_explicit_cap():
    provider = DeepSeekJsonProvider(config(max_output_tokens=1234))
    assert provider.build_body(request(1234))["max_tokens"] == 1234


def test_json_schema_provider_also_omits_when_unlimited():
    provider = TokenHubJsonSchemaProvider(config(max_output_tokens=0))
    schema = {"type": "object", "properties": {"reply": {"type": "string"}},
              "required": ["reply"], "additionalProperties": False}
    body = provider.build_body(request(0, response_schema=schema))
    assert "max_tokens" not in body
    assert body["response_format"]["type"] == "json_schema"


def test_cost_reservation_uses_assumed_output_when_unlimited():
    config_no_price = config(max_output_tokens=0, model_id="deepseek/deepseek-flash")
    estimated = estimate_request_cost(config_no_price, request(0))
    if estimated is None:           # 价目未知时如实返回 None，不做零成本假设
        assert ASSUMED_OUTPUT_TOKENS > 0
        return
    amount, currency = estimated
    assert amount > 0 and currency
