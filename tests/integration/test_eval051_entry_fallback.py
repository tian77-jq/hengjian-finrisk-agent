"""EVAL-051 BC-019：默认入口在单模型下可用，且不假装做过语义判定。

修前：`mode=auto` 的意图判定角色写死 Jev，Jev 未配置时 `decide_intent`
返回 unknown(config)，入口直接 `needs_clarification` —— 客户第一次点击
就拿不到任何结果（EVAL-050 真实浏览器实测）。

修后：仅当**语义判定能力本身不存在**（config / policy）时，按已声明的
确定性默认（全部对象 + 日常解释）继续，并在响应里显式标注
`intent_fallback`；能力存在但本次失败（provider）仍如实要求澄清——不能
用默认值掩盖一次真实失败，也不做关键词猜测。
"""
from __future__ import annotations

import pytest

from finrisk import assistance
from finrisk.routing import ModelRole, load_role_config

from test_explain_flow import ready  # noqa: F401  (pytest fixture)


def test_auto_entry_declares_deterministic_default_when_intent_capability_absent(ready):
    ws, task, doc = ready
    assert load_role_config(ModelRole.JEV).is_off, "本用例要求 Jev 处于默认关闭状态"

    prepared, env = assistance.prepare_response(
        ws, task_id=task.task_id, mode="auto", utterance="本期营业收入是多少？")

    fallback = env.get("intent_fallback") or {}
    assert fallback.get("applied") is True
    assert fallback.get("default_scope") == "all"
    assert fallback.get("default_depth") == "daily"
    assert fallback.get("source") in ("config", "policy")
    assert env.get("status") != "needs_clarification"
    assert "未启用自动语义判定" in (env.get("note") or "")
    # 范围必须是代码裁定的 all，不是模型或前端提交的字符串
    assert (env.get("resolved_scope") or {}).get("kind") == "all"


def test_auto_entry_still_clarifies_when_intent_service_fails(ready, monkeypatch):
    ws, task, doc = ready

    def fake_decide(ws, **kwargs):
        return {"status": "unknown",
                "triage_diagnostic": {"source": "provider", "status": "timeout",
                                      "http_status": None, "model_identity": "",
                                      "request_id": None, "test_double": False,
                                      "safe_message": "自动理解服务本次不可用"},
                "decision": {}, "plan": {"steps": []}, "context_shape": {}}

    monkeypatch.setattr(assistance.actions, "decide_intent", fake_decide)
    prepared, env = assistance.prepare_response(
        ws, task_id=task.task_id, mode="auto", utterance="本期营业收入是多少？")

    assert prepared is None
    assert env["status"] == "needs_clarification"
    assert "intent_fallback" not in env


def test_auto_entry_does_not_fall_back_on_semantic_uncertainty(ready, monkeypatch):
    ws, task, doc = ready

    def fake_decide(ws, **kwargs):
        return {"status": "needs_clarification",
                "triage_diagnostic": {"source": "semantic", "status": "unknown",
                                      "http_status": None, "model_identity": "",
                                      "request_id": None, "test_double": False,
                                      "safe_message": "当前表述不足以可靠判断目标"},
                "decision": {}, "plan": {"steps": []}, "context_shape": {}}

    monkeypatch.setattr(assistance.actions, "decide_intent", fake_decide)
    prepared, env = assistance.prepare_response(
        ws, task_id=task.task_id, mode="auto", utterance="这个怎么样？")

    assert prepared is None
    assert env["status"] == "needs_clarification"
    assert "intent_fallback" not in env
