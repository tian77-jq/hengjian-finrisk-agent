"""Phase 4C 真实入口：成本门禁在构造请求前生效；HTTP 透传 decision 被服务端拒绝。

所有「生成成功」都来自显式 `test_double=True` 的 StubProvider；本文件不发起
任何真实 provider 调用，也不联网。占位凭据不是真实密钥，且被门禁提前拦截。
"""
from __future__ import annotations

import json

import pytest

from finrisk import explain
from finrisk.explainprompt import SCHEMA_VERSION
from finrisk.modeladapter import ModelRuntime, StubProvider
from finrisk.modelconfig import ModelConfig, for_tests
from finrisk.service import FactRef, Workspace

STUB = for_tests(mode="stub")


@pytest.fixture()
def ready(ws, task, doc, sample):
    calc = ws.run_calc(task, "SPEC-001", {
        "ocf": FactRef.of(sample["ocf_ytd_2026"]),
        "profit": FactRef.of(sample["profit_ytd_2026"])})
    return ws, task, doc, sample, calc


def _output(inp) -> str:
    cal = sorted(inp.ctx.calc_ids)
    fids = sorted(inp.ctx.fact_ids)[:1]
    ev = [f["evidence_id"] for f in inp.payload["facts"] if f["fact_id"] in fids]
    scope = inp.ctx.scope_of(fids[0]) if fids else None
    it = {
        "item_id": "EI-1", "phenomenon": "经营现金流与净利润的关系待解释",
        "kind": "disclosure_fact", "fact_refs": fids,
        "calc_refs": cal[:1], "evidence_refs": ev[:1], "candidate_refs": [],
        "support_extent": "披露原文支持到已列示期间与合并口径",
        "possible_causes": [], "hypotheses": [], "insufficient": [],
        "cannot_conclude": [],
        "entity_id": scope["entity_id"] if scope else sorted(inp.ctx.entity_ids)[0],
        "period": scope["period"] if scope else sorted(inp.ctx.periods)[0],
        "unit_code": scope["unit_code"] if scope else sorted(inp.ctx.unit_codes)[0],
        "value_ref": ({"calc_id": cal[0], "value": inp.ctx.calc_values[cal[0]]}
                      if cal and inp.ctx.scope_of(cal[0]) == scope else None),
    }
    return json.dumps({"schema_version": SCHEMA_VERSION, "task_id": inp.task_id,
                       "explanation_items": [it], "global_gaps": [],
                       "global_cannot_conclude": []}, ensure_ascii=False)


def _generate(ws, task_id):
    inp = explain.build_explanation_input(ws, task_id, ())
    rt = ModelRuntime(STUB, StubProvider(_output(inp), config=STUB,
                                         label="p4c-flow"))
    return explain.generate_draft(ws, task_id=task_id, config=STUB, runtime=rt)


def _preflight_ready_cfg() -> ModelConfig:
    """构造一个 preflight 全通过、本可外发的 real 配置（默认已提交 HY4 路线）。"""
    return ModelConfig(
        mode="real", provider="hy4/tokenhub",
        endpoint="https://tokenhub.tencentmaas.com/v1/chat/completions",
        model_id="hy4", credential_env="FINRISK_TEST_ROUTE_CRED",
        provider_contract_verified=True,
        request_mapping_version="test-m1", response_mapping_version="test-m1",
        auth_header="Authorization", auth_scheme="Bearer",
        cost_budget=100.0, max_calls_total=10, max_calls_per_task=3,
    )


def test_real_entry_is_blocked_before_adapter_is_even_built(ready, monkeypatch):
    """配置齐全、真要花钱时，HY4 默认路线仍被成本闸门在构造请求前拦下。"""
    ws, task, *_ = ready
    monkeypatch.setenv("FINRISK_TEST_ROUTE_CRED", "placeholder-not-a-real-key")
    monkeypatch.setenv("FINRISK_ROUTE_STRATEGY", "economy")
    cfg = _preflight_ready_cfg()
    assert cfg.preflight() == (), "前置条件应齐全，才能验证是成本门禁而非配置缺失在拦"

    d = explain.generate_draft(ws, task_id=task.task_id, config=cfg)
    assert d["status"] == "failed"
    assert d["failure"]["status"] == "routing_blocked"
    assert "hy4_gate_closed" in d["failure"]["error"]
    assert d["call"] is None                      # 没有适配器调用记录
    assert d["items"] == []                       # 没有模型内容被挂载
    assert d["route"]["blocks_real_call"] is True
    assert d["route"]["role"] == "none"
    assert d["route"]["cost_class"] == "none"
    view = explain.draft_view(d)
    assert "门禁" in view["display_kind"] and "费用 0" in view["display_kind"]
    assert view["route"]["blocks_real_call"] is True


def test_blocked_entry_does_not_consume_call_budget(ready, monkeypatch):
    ws, task, *_ = ready
    monkeypatch.setenv("FINRISK_TEST_ROUTE_CRED", "placeholder-not-a-real-key")
    monkeypatch.setenv("FINRISK_ROUTE_STRATEGY", "development")
    d = explain.generate_draft(ws, task_id=task.task_id,
                               config=_preflight_ready_cfg())
    assert d["failure"]["status"] == "routing_blocked"
    assert "development_strategy" in d["failure"]["error"]
    assert d["call"] is None
    ledger_path = explain._root(ws) / "budget.json"
    assert not ledger_path.exists(), "门禁拦截不应产生任何真实调用账目"


def test_stub_path_still_generates_and_records_a_route_decision(ready):
    """离线路径不受成本门禁影响；决策仍写入草稿，便于审计。"""
    ws, task, *_ = ready
    d = _generate(ws, task.task_id)
    assert d["status"] == "generated"
    assert d["route"]["allowed"] is True
    assert d["route"]["role"] == "deepseek"
    assert d["call"]["test_double"] is True


def test_http_style_review_decision_is_rejected_server_side(ready):
    """CLI 的 --decision choices 不能代替服务端校验；HTTP 会直接透传字符串。"""
    ws, task, *_ = ready
    d = _generate(ws, task.task_id)
    with pytest.raises(ValueError, match="枚举"):
        explain.record_review(ws, draft_id=d["draft_id"], decision="approve",
                              reviewer="tester", expect_basis=d["basis_hash"])
    # 被拒后草稿状态不变，不产生伪复核记录
    again = explain.load_draft(ws, d["draft_id"])
    assert again["status"] == "generated"
    assert again["checks"]["human_decision"]["status"] == "pending"


def test_valid_review_decisions_still_record(ready):
    ws, task, *_ = ready
    d = _generate(ws, task.task_id)
    review = explain.draft_view(d)["assertion_review"]
    verdicts = {row["assertion_id"]: {"verdict": "supported", "source_refs": row["primary_refs"]}
                for row in review["assertions"]}
    out = explain.record_review(ws, draft_id=d["draft_id"], decision="accept",
        reviewer="tester", expect_basis=d["basis_hash"],
        expect_assertions=review["binding"], assertion_reviews=verdicts)
    assert out["checks"]["human_decision"]["decision"] == "accept"
    assert out["checks"]["human_decision"]["basis_rechecked_at_review"] == d["basis_hash"]
