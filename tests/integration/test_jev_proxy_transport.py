"""Jev 地域封锁出口代理：入口边界与白名单不变量。

背景：TypeSafe/Jev 对中国大陆出口返回 HTTP 451（`{"title":"Typesafe is not
available in your region.","status":451}`），根因在上游地域封锁，与凭据、额度
无关。工程侧只提供**按角色**的出口代理入口，默认关闭；目标主机白名单不得因
代理而放宽。

本文件只验证构造与拒绝路径，不发任何网络请求。
"""

from __future__ import annotations

import pytest

from finrisk.errors import InvalidInput
from finrisk.modeladapter import build_adapter
from finrisk.modelconfig import ModelConfig
from finrisk.providers import JevStateProvider, _default_urlopen

PROXY_ENV = "FINRISK_ROLE_JEV_PROXY"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv(PROXY_ENV, raising=False)
    yield


def _config(**overrides) -> ModelConfig:
    """构造一份前置条件齐备的 Jev 真实配置（仅内存，不读真实凭据）。"""
    base = dict(
        mode="real",
        provider="typesafe/jev",
        role="jev",
        endpoint="https://api.typesafe.ai/v1/systemone",
        model_id="jev-1.14.0",
        credential_source="env",
        credential_env="JEV_PROBE_ONLY_KEY",
        provider_contract_verified=True,
        request_mapping_version="jev-state-v1",
        response_mapping_version="jev-state-v1",
        auth_header="Authorization",
        auth_scheme="Bearer",
        cost_policy="observe",
    )
    base.update(overrides)
    return ModelConfig(**base)


def test_configured_prerequisites_are_complete(monkeypatch):
    """正例：前置条件齐全，否则后面的反例测不到代理分支。"""
    monkeypatch.setenv("JEV_PROBE_ONLY_KEY", "not-a-real-key")
    assert _config().preflight() == ()


def test_no_proxy_env_keeps_default_transport(monkeypatch):
    """无代理变量时行为不变：仍用默认 opener（默认关闭，不引入回归）。"""
    monkeypatch.setenv("JEV_PROBE_ONLY_KEY", "not-a-real-key")
    adapter = build_adapter(_config())
    assert isinstance(adapter, JevStateProvider)
    assert adapter._opener is _default_urlopen


def test_proxy_env_installs_proxy_opener(monkeypatch):
    """正例：设置代理后构造成功，且 opener 不再是默认直连。"""
    monkeypatch.setenv("JEV_PROBE_ONLY_KEY", "not-a-real-key")
    monkeypatch.setenv(PROXY_ENV, "http://127.0.0.1:18080")
    adapter = build_adapter(_config())
    assert isinstance(adapter, JevStateProvider)
    assert adapter._opener is not _default_urlopen
    assert callable(adapter._opener)


def test_proxy_does_not_relax_endpoint_whitelist(monkeypatch):
    """反例：代理只换出口，非官方主机仍必须被拒（不得借 opener 绕过）。"""
    monkeypatch.setenv("JEV_PROBE_ONLY_KEY", "not-a-real-key")
    monkeypatch.setenv(PROXY_ENV, "http://127.0.0.1:18080")
    with pytest.raises(InvalidInput):
        build_adapter(_config(endpoint="https://evil.example.com/v1/x"))


def test_socks_proxy_is_rejected_with_actionable_message(monkeypatch):
    """反例：socks 未接入时给出可操作提示，而不是构造后才崩。"""
    monkeypatch.setenv("JEV_PROBE_ONLY_KEY", "not-a-real-key")
    monkeypatch.setenv(PROXY_ENV, "socks5://127.0.0.1:1080")
    with pytest.raises(InvalidInput) as exc:
        build_adapter(_config())
    assert "socks" in str(exc.value)


@pytest.mark.parametrize("bad", ["127.0.0.1", "http://", "http://host:notaport", ""])
def test_malformed_proxy_is_rejected(monkeypatch, bad):
    """反例：格式非法一律 InvalidInput；空串按未设置处理（不构造代理）。"""
    monkeypatch.setenv("JEV_PROBE_ONLY_KEY", "not-a-real-key")
    monkeypatch.setenv(PROXY_ENV, bad)
    if bad == "":
        assert build_adapter(_config())._opener is _default_urlopen
        return
    with pytest.raises(InvalidInput):
        build_adapter(_config())


def test_proxy_credential_is_not_echoed_in_errors(monkeypatch):
    """反例：代理口令不得出现在异常文本里（避免随日志外泄）。"""
    monkeypatch.setenv("JEV_PROBE_ONLY_KEY", "not-a-real-key")
    monkeypatch.setenv(PROXY_ENV, "http://user:secret-proxy-pass@127.0.0.1:18080")
    adapter = build_adapter(_config())
    assert isinstance(adapter, JevStateProvider)
    with pytest.raises(InvalidInput) as exc:
        build_adapter(_config(endpoint="https://evil.example.com/v1/x"))
    assert "secret-proxy-pass" not in str(exc.value)
