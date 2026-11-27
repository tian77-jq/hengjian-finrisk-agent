"""Offline Windows credential tests. The real credential API is always replaced."""
import ctypes
import json
from dataclasses import replace

import pytest

from finrisk import credentials as cr
from finrisk.modelconfig import ModelConfig
from finrisk.modeladapter import ModelRequest
from finrisk.providers import DeepSeekJsonProvider, JevStateProvider, TokenHubJsonSchemaProvider

SYNTHETIC = "synthetic-vault-value-for-offline-test-only"


def config(provider="deepseek/direct", **kw):
    base = dict(provider=provider, credential_source="windows", credential_env="UNUSED_ENV_NAME",
                mode="real", provider_contract_verified=True, cost_policy="observe",
                model_id="deepseek-flash", endpoint="https://api.deepseek.com/chat/completions",
                auth_header="Authorization", auth_scheme="Bearer")
    base.update(kw)
    return ModelConfig(**base)


@pytest.mark.parametrize("provider,target", list(cr.TARGETS.items()))
def test_fixed_provider_target_mapping(provider, target):
    assert cr.target_for(config(provider)) == target


def test_unapproved_provider_never_reads_any_windows_target(monkeypatch):
    monkeypatch.setattr(cr, "_windows_api", lambda: pytest.fail("must not load native API"))
    conf = config("unapproved/provider")
    assert conf.credential_available is False
    with pytest.raises(cr.CredentialUnavailable): cr.read_credential(conf)


def test_metadata_check_never_requests_a_python_secret_string(monkeypatch):
    calls = []
    def reader(target, *, reveal):
        calls.append((target, reveal))
        return SYNTHETIC if reveal else True
    monkeypatch.setattr(cr, "_read_windows", reader)
    conf = config()
    assert conf.credential_available
    assert SYNTHETIC not in json.dumps(conf.safe_dict())
    assert not any(reveal for _, reveal in calls)
    assert cr.read_credential(conf) == SYNTHETIC
    assert calls[-1][1] is True


def test_windows_absence_does_not_fall_back_to_env(monkeypatch):
    monkeypatch.setenv("UNUSED_ENV_NAME", SYNTHETIC)
    monkeypatch.setattr(cr, "_read_windows", lambda target, reveal: None if reveal else False)
    assert not config().credential_available
    assert cr.read_credential(config()) == ""


def test_env_source_never_accesses_windows_api(monkeypatch):
    monkeypatch.setenv("UNUSED_ENV_NAME", SYNTHETIC)
    monkeypatch.setattr(cr, "_windows_api", lambda: pytest.fail("unexpected vault access"))
    conf = replace(config(), credential_source="env")
    assert conf.credential_available and cr.read_credential(conf) == SYNTHETIC


@pytest.mark.parametrize("reveal", [False, True])
def test_native_buffer_is_validated_zeroed_and_freed(monkeypatch, reveal):
    value = ctypes.create_unicode_buffer(SYNTHETIC)
    item = cr._Credential()
    item.Type = 1
    item.CredentialBlob = ctypes.addressof(value)
    item.CredentialBlobSize = len(SYNTHETIC) * 2
    class Native:
        freed = False
        def CredReadW(self, target, kind, flags, out):
            assert target == "FinancialAgent/DeepSeek" and kind == 1
            out._obj.value = ctypes.addressof(item)
            return True
        def CredFree(self, pointer): self.freed = True
    native = Native()
    monkeypatch.setattr(cr, "_windows_api", lambda: native)
    result = cr._read_windows("FinancialAgent/DeepSeek", reveal=reveal)
    assert result == (SYNTHETIC if reveal else True)
    assert native.freed
    assert ctypes.string_at(ctypes.addressof(value), len(SYNTHETIC) * 2) == bytes(len(SYNTHETIC) * 2)


@pytest.mark.parametrize("size", [0, 1, 2562])
def test_native_invalid_blob_fails_closed(monkeypatch, size):
    item = cr._Credential(); value = ctypes.create_unicode_buffer("x")
    item.Type = 1; item.CredentialBlob = ctypes.addressof(value); item.CredentialBlobSize = size
    class Native:
        freed = False
        def CredReadW(self, target, kind, flags, out): out._obj.value = ctypes.addressof(item); return True
        def CredFree(self, pointer): self.freed = True
    native = Native(); monkeypatch.setattr(cr, "_windows_api", lambda: native)
    with pytest.raises(cr.CredentialUnavailable): cr._read_windows("FinancialAgent/DeepSeek", reveal=True)
    assert native.freed


@pytest.mark.parametrize("cls,provider,model", [
    (DeepSeekJsonProvider, "deepseek/direct", "deepseek-flash"),
    (TokenHubJsonSchemaProvider, "hy4/tokenhub", "hy4"),
    (JevStateProvider, "typesafe/jev", "jev-1.14.0")])
def test_vault_secret_is_used_for_auth_and_hidden_from_errors(monkeypatch, cls, provider, model):
    monkeypatch.setattr(cr, "_read_windows", lambda target, reveal: SYNTHETIC if reveal else True)
    conf = config(provider, model_id=model)
    def transport(request, timeout=None):
        assert request.get_header("Authorization") == "Bearer " + SYNTHETIC
        assert SYNTHETIC not in request.data.decode()
        raise RuntimeError("unexpected upstream echoed " + SYNTHETIC)
    adapter = cls(conf, opener=transport)
    req = ModelRequest(request_id="R", messages=(), max_output_tokens=20, timeout_seconds=1,
        payload_hash="h", prompt_version="p", schema_version="s", response_schema={"type":"object"},
        jev_state={"public":"probe"}, jev_questions={"q":{"type":"noul","instructions":"clear request?"}})
    result = adapter.invoke(req)
    assert result.status == "upstream_error"
    assert SYNTHETIC not in json.dumps(result.__dict__ if hasattr(result, "__dict__") else {"error":result.error})
    assert "[redacted]" in result.error


@pytest.mark.parametrize("cls,model", [(DeepSeekJsonProvider, "deepseek-flash"),
                                     (TokenHubJsonSchemaProvider, "hy4")])
def test_thinking_defaults_to_disabled_for_chat_json(monkeypatch, cls, model):
    monkeypatch.setattr(cr, "_read_windows", lambda target, reveal: True)
    from finrisk.providers import ROLE_PROTOCOL
    role = "hy4" if model == "hy4" else "deepseek"
    conf = config("hy4/tokenhub" if role == "hy4" else "deepseek/direct", model_id=model,
                  request_mapping_version=ROLE_PROTOCOL[role])
    req = ModelRequest(request_id="R", messages=(), max_output_tokens=20, timeout_seconds=1,
                       payload_hash="h", prompt_version="p", schema_version="s", response_schema={"type":"object"})
    assert cls(conf, opener=lambda *a: None).build_body(req)["thinking"] == {"type": "disabled"}


@pytest.mark.parametrize("cls,provider,model", [
    (DeepSeekJsonProvider, "deepseek/direct", "deepseek-flash"),
    (TokenHubJsonSchemaProvider, "hy4/tokenhub", "hy4")])
@pytest.mark.parametrize("content,finish", [('{}', 'length'), ('', 'stop')])
def test_rejected_chat_output_still_retains_provider_token_usage(monkeypatch, cls, provider, model, content, finish):
    monkeypatch.setattr(cr, "_read_windows", lambda target, reveal: SYNTHETIC if reveal else True)
    usage = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
    payload = dict(model=model, usage=usage,
        choices=[dict(message={"content": content}, finish_reason=finish)])
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self, size): return json.dumps(payload).encode()
    adapter = cls(config(provider, model_id=model), opener=lambda *args, **kw: Response())
    req = ModelRequest(request_id="R", messages=(), max_output_tokens=20, timeout_seconds=1,
        payload_hash="h", prompt_version="p", schema_version="s", response_schema={"type":"object"})
    result = adapter.invoke(req)
    assert result.status == "invalid_format"
    assert result.usage == usage  # unsuccessful output can still be billable
    assert result.raw_text == ""  # rejected content is never a usable draft


def test_real_deepseek_n5_wire_receives_complete_output_contract(monkeypatch):
    monkeypatch.setattr(cr, "_read_windows", lambda target, reveal: SYNTHETIC if reveal else True)
    from finrisk.explainprompt import build_messages
    messages = build_messages({"task_id": "T-public", "focus": ["ocf"]})
    body = DeepSeekJsonProvider(config(), opener=lambda *a: None).build_body(
        ModelRequest(request_id="R", messages=messages, max_output_tokens=2000,
            timeout_seconds=1, payload_hash="h", prompt_version="p", schema_version="s"))
    system = body["messages"][0]["content"]
    # Fixed contract expectations, independent of the renderer under test.
    for required in ('"global_gaps"', '"global_cannot_conclude"', '"value_ref"',
                     '"calc_id"', '"support_extent"', '"unit_code"',
                     '"additionalProperties": false'):
        assert required in system
    assert body["response_format"] == {"type": "json_object"}


def test_draft_reuse_identity_distinguishes_thinking_mode(monkeypatch):
    from finrisk.explain import call_identity
    monkeypatch.setattr(cr, "_read_windows", lambda target, reveal: SYNTHETIC if reveal else True)
    conf = config()
    a = DeepSeekJsonProvider(conf, opener=lambda *a: None)
    other = replace(conf, thinking_mode="enabled")
    assert call_identity(conf, a) != call_identity(other, DeepSeekJsonProvider(other, opener=lambda *a: None))
