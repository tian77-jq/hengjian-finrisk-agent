"""Independent edge cases for the inherited review-fix work, entirely offline."""
import json
import sqlite3
from dataclasses import replace

import pytest

from finrisk.errors import InvalidInput
from finrisk.modeladapter import BudgetLedger, ModelResult
from finrisk.modelconfig import ModelConfig


def cfg(**over):
    base = dict(mode="real", role="deepseek", provider="deepseek/tokenhub",
                model_id="deepseek/deepseek-flash", max_calls_total=5,
                max_calls_per_task=5, cost_budget=5, currency="CNY")
    base.update(over)
    return ModelConfig(**base)


def write_state(path, state, *, table=True):
    with sqlite3.connect(path) as conn:
        if table:
            conn.execute("CREATE TABLE ledger_state(id INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
            conn.execute("INSERT INTO ledger_state VALUES(1, ?)", (json.dumps(state),))
        else:
            conn.execute("CREATE TABLE unrelated(id INTEGER)")


@pytest.mark.parametrize("change", [
    {"version": 999}, {"total_calls": -1}, {"total_calls": True},
    {"by_role": {"deepseek": {"CNY": -1}}},
    {"reserved_calls": 1}, {"reserved_by_currency": {"CNY": 2}},
])
def test_corrupt_sqlite_state_is_rejected_without_repair(tmp_path, change):
    path = tmp_path / "ledger.json"
    state = BudgetLedger()._state_payload()
    state.update(change)
    write_state(path, state)
    before = path.read_bytes()
    with pytest.raises(InvalidInput):
        BudgetLedger.load(path)
    assert path.read_bytes() == before


def test_missing_required_state_fields_never_default_to_zero(tmp_path):
    path = tmp_path / "ledger.json"
    write_state(path, {"version": 3})
    with pytest.raises(InvalidInput):
        BudgetLedger.load(path)


def test_missing_table_read_does_not_create_it(tmp_path):
    path = tmp_path / "ledger.json"
    write_state(path, {}, table=False)
    before = path.read_bytes()
    with pytest.raises(InvalidInput):
        BudgetLedger.load(path)
    assert path.read_bytes() == before


def test_missing_active_with_history_never_initializes_zero(tmp_path):
    path = tmp_path / "ledger.json"
    path.with_suffix(".json.legacy-v2.json").write_text('{"version":2,"total_calls":7}')
    with pytest.raises(InvalidInput):
        BudgetLedger.load(path)
    assert not path.exists()


@pytest.mark.parametrize("version,field,value", [(1, "spent", -1), (1, "spent", True),
    (2, "total_calls", -1), (2, "by_role", {"deepseek": {"CNY": True}})])
def test_malformed_legacy_state_is_not_normalized_into_valid_history(tmp_path, version, field, value):
    path = tmp_path / "legacy.json"
    state = {"version": version, "total_calls": 1, "task_calls": {"T": 1},
             "spent": 0, "spent_by_currency": {"CNY": 1}}
    state[field] = value
    path.write_text(json.dumps(state))
    before = path.read_bytes()
    with pytest.raises(InvalidInput):
        BudgetLedger.load(path)
    assert path.read_bytes() == before


def test_orphan_migration_state_is_not_selected_by_mtime(tmp_path):
    path = tmp_path / "ledger.json"
    temp = tmp_path / "ledger.migrate-unbound.tmp"
    write_state(temp, BudgetLedger()._state_payload())
    with pytest.raises(InvalidInput):
        BudgetLedger.load(path)
    assert not path.exists() and temp.exists()


def test_unknown_or_mismatched_reservation_cannot_be_settled(tmp_path):
    led = BudgetLedger.load(tmp_path / "ledger.json")
    result = ModelResult(request_id="R", status="ok")
    with pytest.raises(InvalidInput):
        led.settle("RES-invented", cfg(), "T", result)
    res = led.reserve(cfg(), "T", 0.1, "CNY")
    with pytest.raises(InvalidInput):
        led.settle(res["reservation_id"], replace(cfg(), role="hy4"), "T", result)
    assert led.refresh().reserved_calls == 1


@pytest.mark.parametrize("raw", ['{}', '{"answers":{}}', 'not-json'])
def test_probe_empty_or_invalid_answer_is_not_success(ws, task, monkeypatch, raw):
    from finrisk import actions
    monkeypatch.setenv("FINRISK_ROUTE_LIVE_EVAL", "true")
    for k, v in dict(MODE="real", ENDPOINT="https://api.typesafe.ai/v1/systemone",
                     CREDENTIAL_ENV="EDGE_FAKE_KEY", CONTRACT_VERIFIED="true",
                     COST_BUDGET="1", AUTH_HEADER="Authorization").items():
        monkeypatch.setenv("FINRISK_ROLE_JEV_" + k, v)
    monkeypatch.setenv("EDGE_FAKE_KEY", "synthetic-offline-only")
    class Adapter:
        def __init__(self, config): self.config = config
        def invoke(self, req):
            return ModelResult(request_id=req.request_id, status="ok", raw_text=raw,
                               test_double=True)
    out = actions.model_probe(ws, role="jev", task_id=task.task_id, live=True,
                              adapter_factory=Adapter)
    assert out["status"] != "ok"


def test_workspace_cap_reaches_explanation_runtime(ws, task, sample, monkeypatch):
    from finrisk import explain
    from finrisk.modeladapter import ModelRuntime, StubProvider
    monkeypatch.setenv("FINRISK_ROUTE_WORKSPACE_MAX_CALLS", "1")
    conf = cfg(mode="stub")
    rt = ModelRuntime(conf, StubProvider("{}", config=conf))
    prepared, terminal = explain.prepare_generate(ws, task_id=task.task_id,
                                                   config=conf, runtime=rt)
    assert prepared is not None, terminal
    assert prepared.runtime.budget.workspace_budget.max_calls_total == 1


@pytest.mark.parametrize("role", ["jev", "deepseek", "hy4"])
def test_probe_role_reaches_actual_wire_adapter(ws, task, monkeypatch, role):
    from finrisk import actions, providers, explain
    monkeypatch.setenv("WIRE_FAKE_KEY", "wire-synthetic-key-only")
    monkeypatch.setenv("FINRISK_ROUTE_LIVE_EVAL", "true")
    monkeypatch.setenv("FINRISK_ROUTE_STRATEGY", "hy4_baseline" if role == "hy4" else "economy")
    monkeypatch.setenv("FINRISK_ROUTE_HY4_ENABLED", "true")
    for k, v in dict(MODE="real", CREDENTIAL_ENV="WIRE_FAKE_KEY", CONTRACT_VERIFIED="true",
                     COST_BUDGET="1", AUTH_HEADER="Authorization").items():
        monkeypatch.setenv("FINRISK_ROLE_" + role.upper() + "_" + k, v)
    captured = []
    def factory(config):
        def opener(request, timeout=None):
            body = json.loads(request.data)
            captured.append(body)
            payload = ({"model": config.model_id, "answers": {"probe_applicable": {"type": "noul", "noul": 0.9}}}
                       if role == "jev" else {"model": config.model_id,
                       "choices": [{"message": {"content": '{"ok":true}'}, "finish_reason": "stop"}]})
            class Response:
                def __enter__(self): return self
                def __exit__(self, *a): pass
                def read(self, n): return json.dumps(payload).encode()[:n]
            return Response()
        cls = providers.PROTOCOL_ADAPTERS[config.request_mapping_version]
        return cls(config, opener=opener)
    out = actions.model_probe(ws, role=role, task_id=task.task_id, live=True,
                              adapter_factory=factory)
    assert out["status"] == "ok", out
    assert out["test_double"] is True and out["dispatch_attempts"] == 1
    assert len(captured) == 1
    if role == "jev":
        assert set(captured[0]["questions"]) == {"probe_applicable"}
    else:
        assert captured[0]["response_format"]["type"] == ("json_schema" if role == "hy4" else "json_object")
    log = (explain._root(ws) / "probe-calls.jsonl").read_text(encoding="utf-8")
    assert json.loads(log.splitlines()[-1])["test_double"] is True
    assert out["budget_after"]["total_calls"] == 0  # offline tests never masquerade as real spend


def test_conflicting_explicit_hy4_cannot_be_dispatched_as_deepseek():
    from finrisk.routing import ModelRole, RouteContext, RoutePolicy, Purpose, decide_route
    decision = decide_route(RouteContext(mode="real", purpose=Purpose.LIVE_EVALUATION,
        requested_role=ModelRole.DEEPSEEK, explicit_hy4=True, live_budget_confirmed=True),
        RoutePolicy(live_eval_enabled=True))
    assert decision.blocks_real_call


def test_hy4_dispatch_limit_cannot_exceed_independent_policy_cap():
    from finrisk.routing import ModelRole, RouteContext, RoutePolicy, Purpose, Strategy, decide_route, resolve_dispatch_config
    policy = RoutePolicy(strategy=Strategy.HY4_BASELINE, hy4_enabled=True,
                         hy4_max_calls_total=1, live_eval_enabled=True)
    ctx = RouteContext(mode="real", strategy=policy.strategy, purpose=Purpose.LIVE_EVALUATION,
        requested_role=ModelRole.HY4, explicit_hy4=True, hy4_budget_confirmed=True,
        live_budget_confirmed=True)
    decision = decide_route(ctx, policy)
    conf = cfg(role="hy4", provider="hy4/tokenhub", model_id="hy4", max_calls_total=99,
               request_mapping_version="tokenhub-hy4-json-v1")
    final, problems = resolve_dispatch_config(conf, decision, policy)
    assert not problems
    assert final.max_calls_total == 1


@pytest.mark.parametrize("amount", [-1.0, float("nan"), float("inf")])
def test_invalid_provider_bill_never_reduces_budget(amount):
    from finrisk.modeladapter import _usage_cost
    assert _usage_cost({"total_cost": amount}) is None
