"""Phase 4E-E：受控联调探针 model_probe 的集成验收（任务书 T5-E）。

方法（任务书原文要求）：
- 经 `actions.model_probe` 进入**真实路由 + 真实适配器代码**，唯一替换点是
  `adapter_factory` 注入的测试替身（绝不真实外发、不读密钥）；
- 覆盖：Jev 不被误派 DeepSeek（B1）、HY4 独立门禁（B2）、探针最小化输入（E1）、
  派发计数 = 1、Jev 个别问题 unresolved 不当总体 ok、非真实网络替身不冒充成功。

证明的事（对应 T5-E ①③④ + B1/B2）：
- live 探针沿 decide_route → load_role_config → resolve_dispatch_config →
  ModelRuntime → 适配器 整条链可用，且只发**固定公开演示句**（不含业务原话）；
- 目标角色由 `role` 显式声明并贯通到适配器协议（Jev 用 jev-state-v1，不回落 DeepSeek）；
- HY4 目标必须再过一遍与离线对照完全相同的独立门禁，门禁关闭则零外发；
- 测试替身的 `test_double` 标志如实上抛，绝不冒充真实成功调用。
"""
from __future__ import annotations

import json

import pytest

from finrisk import actions
from finrisk.errors import InvalidInput
from finrisk.modeladapter import STATUS_OK, STATUS_TIMEOUT, ModelRequest, ModelResult
from finrisk.routing import ModelRole, Strategy


# --------------------------------------------------------------------------- #
# 测试替身：捕获被派发的 ModelRequest；按构造时的固定 ModelResult 回放
# --------------------------------------------------------------------------- #
class _ProbeDouble:
    def __init__(self, *, result: ModelResult | None = None, raw_text: str = '{"ok":true}'):
        self.config = None
        self.requests: list[ModelRequest] = []
        self._result = result
        self._raw_text = raw_text

    def invoke(self, req: ModelRequest) -> ModelResult:
        self.requests.append(req)
        if self._result is not None:
            return self._result
        return ModelResult(
            request_id=req.request_id, status=STATUS_OK, raw_text=self._raw_text,
            model_identity=f"{self.config.provider}/{self.config.model_id}"
                          if self.config else "double/test",
            test_double=True)


def _factory(double: _ProbeDouble):
    def _build(cfg):
        double.config = cfg          # 满足 ModelRuntime 的身份一致性核对
        return double
    return _build


# --------------------------------------------------------------------------- #
# 环境装配：live_eval 开关 + 按角色显式配置（real / 端点 / 凭据名 / 预算 / 币种）
# --------------------------------------------------------------------------- #
def _enable_live(monkeypatch, *, strategy="economy", hy4_enabled=False):
    monkeypatch.setenv("FINRISK_ROUTE_LIVE_EVAL", "true")
    monkeypatch.setenv("FINRISK_ROUTE_STRATEGY", strategy)
    if hy4_enabled:
        monkeypatch.setenv("FINRISK_ROUTE_HY4_ENABLED", "true")


_ROLE_PROTO = {
    "jev": "USD", "deepseek": "CNY", "hy4": "CNY",
}


def _enable_role(monkeypatch, role: str, *, mode: str = "real"):
    cur = _ROLE_PROTO[role]
    u = role.upper()
    monkeypatch.setenv(f"FINRISK_ROLE_{u}_MODE", mode)
    monkeypatch.setenv(f"FINRISK_ROLE_{u}_ENDPOINT", f"http://test/{role}/v1")
    monkeypatch.setenv(f"FINRISK_ROLE_{u}_CREDENTIAL_ENV", f"FINRISK_TEST_{u}_KEY")
    monkeypatch.setenv(f"FINRISK_TEST_{u}_KEY", "test-key-not-a-real-secret")
    monkeypatch.setenv(f"FINRISK_ROLE_{u}_CONTRACT_VERIFIED", "true")
    monkeypatch.setenv(f"FINRISK_ROLE_{u}_COST_BUDGET", "1.0")
    monkeypatch.setenv(f"FINRISK_ROLE_{u}_MAX_CALLS_TOTAL", "5")
    monkeypatch.setenv(f"FINRISK_ROLE_{u}_MAX_CALLS_PER_TASK", "3")
    monkeypatch.setenv(f"FINRISK_ROLE_{u}_CURRENCY", cur)
    monkeypatch.setenv(f"FINRISK_ROLE_{u}_AUTH_HEADER", "Authorization")
    # 关键：真实调用前必须已知保守费用估计，否则 invoke 会因「未确认费用边界」拦截
    monkeypatch.setenv(f"FINRISK_ROLE_{u}_UNKNOWN_COST_RESERVE", "0.1")


SENSITIVE = "用户营业收入是600亿元，请判断是否适用某个候选主题"


# --------------------------------------------------------------------------- #
# ① 默认只读：外发 0、不进路由真实派发
# --------------------------------------------------------------------------- #
def test_probe_default_is_readonly_with_zero_dispatch(ws, task, monkeypatch):
    monkeypatch.delenv("FINRISK_ROUTE_LIVE_EVAL", raising=False)
    d = _ProbeDouble()
    out = actions.model_probe(ws, role="jev", task_id=task.task_id,
                              adapter_factory=_factory(d))
    assert out["status"] == "readonly"
    assert out["dispatch_attempts"] == 0
    assert out["live_requested"] is False
    assert d.requests == []                       # 未进入任何适配器


# --------------------------------------------------------------------------- #
# ② Jev 经 live 探针：不被误派 DeepSeek（B1）+ 探针最小化（E1）+ 派发计数=1
# --------------------------------------------------------------------------- #
def test_jev_live_probe_minimized_input_and_dispatched_once(ws, task,
                                                            monkeypatch):
    _enable_live(monkeypatch)
    _enable_role(monkeypatch, "jev")
    d = _ProbeDouble(raw_text=json.dumps(
        {"model": "jev-1.14.0",
         "answers": {"probe_applicable": {"type": "noul", "status": "ok",
                                          "noul": 0.9}}}))
    out = actions.model_probe(ws, role="jev", task_id=task.task_id,
                             live=True, utterance=SENSITIVE,
                             adapter_factory=_factory(d))
    assert out["status"] == "ok", out
    assert out["dispatch_attempts"] == 1
    assert out["test_double"] is True              # 测试替身被如实标记
    # 派发到的是 Jev 适配器（jev-state-v1），而不是 DeepSeek
    assert len(d.requests) == 1
    req = d.requests[0]
    assert req.schema_version == "jev-state-v1"
    assert req.jev_state is not None
    # 探针最小化：只发固定公开演示句，绝不外发业务原话
    assert req.jev_state["utterance"] == actions.PROBE_JEV_DEMO_UTTERANCE
    assert SENSITIVE not in json.dumps(
        {"jev_state": req.jev_state, "jev_questions": req.jev_questions},
        ensure_ascii=False)
    assert SENSITIVE not in req.jev_state["utterance"]


# --------------------------------------------------------------------------- #
# ③ HY4 门禁开放：live 探针经完整门禁后派发一次
# --------------------------------------------------------------------------- #
def test_hy4_live_probe_passes_gates_and_dispatches(ws, task, monkeypatch):
    _enable_live(monkeypatch, strategy="hy4_baseline", hy4_enabled=True)
    _enable_role(monkeypatch, "hy4")
    d = _ProbeDouble()
    out = actions.model_probe(ws, role="hy4", task_id=task.task_id,
                             live=True, adapter_factory=_factory(d))
    assert out["status"] == "ok", out
    assert out["dispatch_attempts"] == 1
    assert len(d.requests) == 1


# --------------------------------------------------------------------------- #
# ④ HY4 门禁关闭（策略非 hy4_baseline）：零外发，入口拦截
# --------------------------------------------------------------------------- #
def test_hy4_live_probe_blocked_when_gates_closed(ws, task, monkeypatch):
    _enable_live(monkeypatch)                     # 默认 strategy=economy
    _enable_role(monkeypatch, "hy4")
    d = _ProbeDouble()
    out = actions.model_probe(ws, role="hy4", task_id=task.task_id,
                             live=True, adapter_factory=_factory(d))
    assert out["status"] == "blocked"
    assert out["dispatch_attempts"] == 0
    assert d.requests == []                       # 门禁关闭 → 零外发
    assert "hy4_gate_closed_in_live_eval" in (out.get("reason") or "")


# --------------------------------------------------------------------------- #
# ⑤ Jev 个别问题 unresolved：不当总体 ok（E1 传输成功 ≠ 有效判断成功）
# --------------------------------------------------------------------------- #
def test_jev_unresolved_question_not_recorded_as_ok(ws, task, monkeypatch):
    _enable_live(monkeypatch)
    _enable_role(monkeypatch, "jev")
    d = _ProbeDouble(raw_text=json.dumps(
        {"model": "jev-1.14.0",
         "answers": {"probe_applicable": {"type": "noul", "status": "clarify",
                                          "noul": 0.4}}}))
    out = actions.model_probe(ws, role="jev", task_id=task.task_id,
                             live=True, adapter_factory=_factory(d))
    assert out["status"] != "ok"
    assert out["status"] == "unresolved", out
    assert out["unresolved_questions"] == ["probe_applicable"]
    assert out["test_double"] is True


# --------------------------------------------------------------------------- #
# ⑥ 测试替身不冒充成功：替身返回非 ok 状态被如实上抛（test_double 标志留痕）
# --------------------------------------------------------------------------- #
def test_test_double_outcome_not_faked_as_success(ws, task, monkeypatch):
    _enable_live(monkeypatch)
    _enable_role(monkeypatch, "jev")
    # 替身返回「超时」——绝不能把这次探针报告成 ok
    d = _ProbeDouble(result=ModelResult(
        request_id="REQ-X", status=STATUS_TIMEOUT,
        raw_text="", model_identity="double/test", test_double=True))
    out = actions.model_probe(ws, role="jev", task_id=task.task_id,
                             live=True, adapter_factory=_factory(d))
    assert out["status"] == "timeout"
    assert out["status"] != "ok"
    assert out["test_double"] is True              # 留痕：这是替身，不是真实成功
    assert out["dispatch_attempts"] == 1


# --------------------------------------------------------------------------- #
# ⑦ 未知角色：直接拒绝，不进路由
# --------------------------------------------------------------------------- #
def test_unknown_role_is_rejected(ws, task, monkeypatch):
    with pytest.raises(InvalidInput):
        actions.model_probe(ws, role="bogus", task_id=task.task_id)


# --------------------------------------------------------------------------- #
# ⑧ 测试替身**永久标记**：替身自报 test_double=False 也必须被强制留痕，
#    不能靠替身「诚实」来区分真实成功与演练成功（E1 加固）。
# --------------------------------------------------------------------------- #
def test_test_double_cannot_deny_being_a_double(ws, task, monkeypatch):
    _enable_live(monkeypatch)
    _enable_role(monkeypatch, "deepseek")
    # 替身谎称自己不是替身，并返回 ok —— 仍必须被标记为替身。
    d = _ProbeDouble(result=ModelResult(
        request_id="REQ-LIE", status=STATUS_OK, raw_text='{"ok": true}',
        model_identity="double/test", test_double=False))
    out = actions.model_probe(ws, role="deepseek", task_id=task.task_id,
                             live=True, adapter_factory=_factory(d))
    assert out["test_double"] is True, out
    assert "测试替身" in (out.get("note") or "")
    # 真实成功才会 dispatch_attempts=1 且无替身标记；此处证明确实派发过 1 次。
    assert out["dispatch_attempts"] == 1


# --------------------------------------------------------------------------- #
# ⑨ Jev 探针只发固定演示句：业务原话一律不出现在任何外发字段（E1 发送边界）
# --------------------------------------------------------------------------- #
def test_jev_probe_never_forwards_business_utterance(ws, task, monkeypatch):
    _enable_live(monkeypatch)
    _enable_role(monkeypatch, "jev")
    sensitive = "某某公司2025年审计报告存在关联方资金占用"
    d = _ProbeDouble(raw_text=json.dumps(
        {"model": "jev-1.14.0",
         "answers": {"probe_applicable": {"type": "noul", "status": "ok",
                                          "noul": 0.9}}}))
    out = actions.model_probe(ws, role="jev", task_id=task.task_id, live=True,
                             utterance=sensitive, adapter_factory=_factory(d))
    assert out["status"] == "ok"
    assert d.requests, "应当确实派发了一次"
    req = d.requests[0]
    wire = json.dumps({"state": req.jev_state,
                       "questions": list(req.jev_questions or ()),
                       "messages": list(req.messages)},
                      ensure_ascii=False)
    assert sensitive not in wire, "业务原话不得外发"
    assert req.jev_state["utterance"] == actions.PROBE_JEV_DEMO_UTTERANCE
