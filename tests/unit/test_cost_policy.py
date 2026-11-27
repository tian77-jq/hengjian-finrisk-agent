"""User-approved role-based cost control; a numeric money limit is optional."""
from dataclasses import replace

import pytest

from finrisk.modeladapter import BudgetLedger, ModelResult, ModelRuntime, ModelRequest
from finrisk.modelconfig import ModelConfig
from finrisk.routing import ModelRole, load_role_config


@pytest.mark.parametrize("role", [ModelRole.JEV, ModelRole.DEEPSEEK, ModelRole.HY4])
def test_role_observe_policy_does_not_require_money_budget(role, monkeypatch):
    monkeypatch.setenv("OBSERVE_FAKE_KEY", "synthetic-only-observe")
    prefix = "FINRISK_ROLE_" + role.value.upper() + "_"
    env = {prefix + k: v for k, v in dict(MODE="real", CONTRACT_VERIFIED="true",
        CREDENTIAL_ENV="OBSERVE_FAKE_KEY", COST_BUDGET="0").items()}
    conf = load_role_config(role, env=env)
    assert not any("cost_budget_unconfirmed" in p for p in conf.preflight())
    assert conf.cost_policy == "observe"


def test_observe_still_limits_call_count_and_marks_unknown_cost(tmp_path):
    conf = ModelConfig(mode="real", role="deepseek", cost_policy="observe",
                       cost_budget=0, max_calls_total=1, max_calls_per_task=1)
    class OfflineTransport:
        config = conf
        def invoke(self, req):
            return ModelResult(request_id=req.request_id, status="timeout")
    rt = ModelRuntime(conf, OfflineTransport(), budget=BudgetLedger.load(tmp_path / "ledger.json"))
    req = ModelRequest(request_id="R", messages=(), max_output_tokens=4,
                       timeout_seconds=1, payload_hash="h", prompt_version="p", schema_version="s")
    assert rt.invoke(req)[0].status == "timeout"
    assert rt.budget.cost_unobserved_calls == 1
    assert rt.budget.entries[-1]["cost_estimate"] is None
    assert rt.invoke(replace(req, request_id="R2"))[0].status == "budget_exceeded"


def test_explicit_cap_policy_remains_strict_and_unknown_policy_is_invalid():
    conf = ModelConfig(mode="real", cost_policy="cap", cost_budget=0)
    assert any("cost_budget_unconfirmed" in p for p in conf.preflight())
    assert any("cost_policy" in p for p in replace(conf, cost_policy="typo").preflight())
