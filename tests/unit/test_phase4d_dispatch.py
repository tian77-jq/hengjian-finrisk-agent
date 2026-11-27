"""Phase 4D（离线）：路由→派发边界、三套协议适配器、预算预占与对账。

覆盖任务书 §五 的核心正反例：
- role=NONE 实际零外发（含 reusable 声明找不到时不得改调模型）；
- 配置身份（provider / model_id）与路由决定不一致时派发前拒绝；
- 三协议分别正确编码与解析（本地 opener / 本地 HTTP 替身，不联网）；
- 未知费用保守预占、对账释放与保留、跨进程预占竞争；
- 配置数值非法（NaN / 无穷 / 负值）拒绝；账本损坏 fail-closed。

所有「成功」响应都来自本地替身（FakeResp / 本地线程 HTTP 服务），
`test_double` 语义分层：适配器级协议替身 ≠ StubProvider 产品替身。
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
import threading
import urllib.error
from pathlib import Path

import pytest

from finrisk.modeladapter import (BudgetLedger, InvalidInput, ModelRequest,
                                  ModelResult, ModelRuntime,
                                  STATUS_BUDGET_EXCEEDED, build_adapter)
from finrisk.modelconfig import ModelMode, for_tests
from finrisk.providers import (DeepSeekJsonProvider, JevStateProvider,
                               PRICE_TABLE, ROLE_PROTOCOL,
                               TokenHubJsonSchemaProvider,
                               estimate_request_cost, estimate_usage_cost)
from finrisk.routing import (ModelRole, Purpose, RouteContext, Strategy,
                             identity_conflict, infer_config_role,
                             load_policy, resolve_dispatch_config)

FAKE_KEY = "TEST_FAKE_KEY_4D"


def real_cfg(**kw):
    import os
    os.environ.setdefault(FAKE_KEY, "not-a-real-secret")
    base = dict(mode="real", provider="deepseek/tokenhub",
                endpoint="https://example.invalid/v1/chat/completions",
                model_id="deepseek/deepseek-flash",
                credential_env=FAKE_KEY, provider_contract_verified=True,
                request_mapping_version="deepseek-flash-json-v1",
                response_mapping_version="deepseek-flash-json-v1",
                auth_header="Authorization", auth_scheme="Bearer",
                cost_budget=10.0, max_calls_total=10, max_calls_per_task=5)
    base.update(kw)
    return for_tests(**base)


# --------------------------------------------------------------------------- #
# ① 身份推断与冲突
# --------------------------------------------------------------------------- #
def test_provider_and_model_disagreement_is_a_conflict():
    cfg = real_cfg(provider="deepseek/tokenhub", model_id="hy4")
    dec_role = ModelRole.DEEPSEEK
    conflict = identity_conflict(cfg, _decision(dec_role))
    assert conflict and "provider 指向 deepseek" in conflict
    assert "model_id 指向 hy4" in conflict
    # 无论路由决定是什么，自相矛盾的配置都拒绝
    assert identity_conflict(cfg, _decision(ModelRole.HY4))


def _decision(role, **kw):
    from finrisk.routing import RouteDecision
    return RouteDecision(role, Strategy.ECONOMY, True, "test", "low", **kw)


def test_infer_config_role_single_source():
    assert infer_config_role(real_cfg()) is ModelRole.DEEPSEEK
    assert infer_config_role(real_cfg(provider="hy4/tokenhub",
                                      model_id="hy4",
                                      request_mapping_version="tokenhub-hy4-json-v1",
                                      response_mapping_version="tokenhub-hy4-json-v1")
                             ) is ModelRole.HY4
    assert infer_config_role(real_cfg(provider="typesafe/jev",
                                      model_id="jev-1.14.0",
                                      request_mapping_version="jev-state-v1",
                                      response_mapping_version="jev-state-v1")
                             ) is ModelRole.JEV
    assert infer_config_role(real_cfg(provider="", model_id="")) is None


def test_role_decision_mismatch_rejected_before_dispatch():
    cfg = real_cfg(provider="hy4/tokenhub", model_id="hy4",
                   request_mapping_version="tokenhub-hy4-json-v1",
                   response_mapping_version="tokenhub-hy4-json-v1")
    conflict = identity_conflict(cfg, _decision(ModelRole.DEEPSEEK))
    assert conflict and "路由决定为 deepseek" in conflict


def test_resolve_dispatch_config_fills_protocol_and_currency():
    cfg = real_cfg(request_mapping_version="")
    resolved, problems = resolve_dispatch_config(cfg, _decision(ModelRole.DEEPSEEK))
    assert not problems
    assert resolved.request_mapping_version == "deepseek-flash-json-v1"
    assert resolved.role == "deepseek"
    assert resolved.currency == "CNY"


def test_resolve_dispatch_config_rejects_protocol_mismatch():
    cfg = real_cfg(request_mapping_version="tokenhub-hy4-json-v1")
    resolved, problems = resolve_dispatch_config(cfg, _decision(ModelRole.DEEPSEEK))
    assert problems and "protocol_mismatch" in problems[0]


def test_resolve_dispatch_config_rejects_identity_conflict():
    cfg = real_cfg(provider="deepseek/tokenhub", model_id="hy4")
    _, problems = resolve_dispatch_config(cfg, _decision(ModelRole.DEEPSEEK))
    assert problems and "identity_conflict" in problems[0]


# --------------------------------------------------------------------------- #
# ② live_evaluation 用途（服务端 env 确认，不信调用方声明）
# --------------------------------------------------------------------------- #
def test_live_evaluation_requires_server_side_confirmation():
    ctx = RouteContext(mode="real", provider="deepseek/tokenhub",
                       purpose=Purpose.LIVE_EVALUATION,
                       live_budget_confirmed=True)  # 调用方声明不算数
    d = load_policy({})  # env 未开 live_eval
    assert not d.live_eval_enabled
    blocked = __import__("finrisk.routing", fromlist=["decide_route"]).decide_route(ctx, d)
    assert not blocked.allowed and "live_eval_unconfirmed" in blocked.reason


def test_live_evaluation_deepseek_allowed_when_env_confirmed(monkeypatch):
    monkeypatch.setenv("FINRISK_ROUTE_LIVE_EVAL", "1")
    pol = load_policy()
    assert pol.live_eval_enabled
    ctx = RouteContext(mode="real", provider="deepseek/tokenhub",
                       purpose=Purpose.LIVE_EVALUATION,
                       live_budget_confirmed=True)
    from finrisk.routing import decide_route
    d = decide_route(ctx, pol)
    assert d.allowed and d.role is ModelRole.DEEPSEEK


# --------------------------------------------------------------------------- #
# ③ 配置数值校验
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("kwargs,fragment", [
    ({"cost_budget": float("nan")}, "cost_budget"),
    ({"cost_budget": float("inf")}, "cost_budget"),
    ({"cost_budget": -1.0}, "cost_budget"),
    ({"unknown_cost_reserve": -0.5}, "unknown_cost_reserve"),
    ({"timeout_seconds": float("inf")}, "timeout_seconds"),
    ({"max_output_tokens": -1}, "max_output_tokens"),
])
def test_numeric_problems_reject_nan_inf_negative(kwargs, fragment):
    cfg = real_cfg(**kwargs)
    assert fragment in cfg.numeric_problems()
    # preflight 也要拦
    missing = cfg.preflight()
    assert any("config_numeric_invalid" in m for m in missing)


def test_output_tokens_zero_means_upstream_default_not_invalid():
    """0 = 不由本地限制（请求不带 max_tokens），不是非法值；负数仍拦。"""
    cfg = real_cfg(max_output_tokens=0)
    assert "max_output_tokens" not in cfg.numeric_problems()
    assert not cfg.preflight()


def test_ledger_check_rejects_negative_caps_and_accepts_zero_as_unlimited():
    """0 = 显式不限次数（产品对话整轮不被次数卡死）；负数仍然 fail-closed。"""
    led = BudgetLedger()
    blocker = led.check(real_cfg(max_calls_total=-1), "T")
    assert blocker and "call_budget_invalid" in blocker
    assert led.check(real_cfg(max_calls_total=0), "T") is None


# --------------------------------------------------------------------------- #
# ④ 账本 v2：预占 / 对账 / 币种分账 / 跨进程
# --------------------------------------------------------------------------- #
class DispatchCounter:
    """不联网派发替身：test_double=False，可指定结局与 usage。"""

    is_test_double = False
    label = "p4d-unit-fake"

    def __init__(self, results=None):
        self.invokes = 0
        self.results = list(results or [])

    def invoke(self, req):
        self.invokes += 1
        if self.results:
            r = self.results.pop(0)
            if isinstance(r, Exception):
                raise r
            if isinstance(r, ModelResult):
                return ModelResult(**{**{k: v for k, v in
                                         vars_from(r).items()},
                                     "request_id": req.request_id})
            return ModelResult(**{**r, "request_id": req.request_id})
        return ModelResult(request_id=req.request_id, status="ok",
                           raw_text="{}", model_identity="p4d/fake")


def vars_from(r: ModelResult) -> dict:
    from dataclasses import asdict
    return asdict(r)


def _req(i="R1", task="T", max_output_tokens=100):
    return ModelRequest(request_id=f"REQ-{i}",
                        messages=({"role": "user", "content": "hi"},),
                        max_output_tokens=max_output_tokens,
                        timeout_seconds=5.0,
                        payload_hash=f"h{i}", prompt_version="n5-explain-v1",
                        schema_version="n5-explain-schema-v1", task_id=task)


def test_unavailable_releases_reservation_fully(tmp_path):
    led = BudgetLedger(path=tmp_path / "b.json")
    cfg = real_cfg(max_calls_total=1, max_calls_per_task=1)
    rt = ModelRuntime(cfg, DispatchCounter(
        [ModelResult(request_id="x", status="unavailable",
                     model_identity="x", error="no")]), budget=led)
    res, _ = rt.invoke(_req())
    assert res.status == "unavailable"
    snap = BudgetLedger.load(tmp_path / "b.json").snapshot()
    assert snap["total_calls"] == 0 and snap["reserved_calls"] == 0
    assert snap["reserved_by_currency"].get("CNY", 0.0) == 0.0


def test_unknown_outcome_keeps_reservation(tmp_path):
    """超时/上游错误是未知结局：保留预占，不退回额度再无限重发。"""
    led = BudgetLedger(path=tmp_path / "b.json")
    cfg = real_cfg(max_calls_total=5, max_calls_per_task=5, cost_budget=1.0)
    rt = ModelRuntime(cfg, DispatchCounter(
        [ModelResult(request_id="x", status="timeout", model_identity="x",
                     error="t")]), budget=led)
    res, _ = rt.invoke(_req())
    assert res.status == "timeout"
    snap = BudgetLedger.load(tmp_path / "b.json").snapshot()
    # 派发已计数（请求确实发出），金额按保守预占保留
    assert snap["total_calls"] == 1
    assert snap["estimated_spent_by_currency"].get("CNY", 0.0) > 0


def test_price_estimate_used_when_provider_omits_cost(tmp_path):
    led = BudgetLedger(path=tmp_path / "b.json")
    cfg = real_cfg(role="deepseek", max_calls_total=5, max_calls_per_task=5,
                   cost_budget=1.0)
    rt = ModelRuntime(cfg, DispatchCounter(
        [ModelResult(request_id="x", status="ok", raw_text="{}",
                     model_identity="d/f", usage={"prompt_tokens": 1000,
                                                  "completion_tokens": 50})]),
        budget=led)
    rt.invoke(_req())
    snap = BudgetLedger.load(tmp_path / "b.json").snapshot()
    # 1000 输入 × 2 元/M + 50 输出 × 8 元/M = 0.0024（高峰价保守估计）
    assert abs(snap["estimated_spent_by_currency"]["CNY"] - 0.0024) < 1e-9
    assert snap["spent_by_currency"] == {}, "无账单金额不得冒充账单"
    assert snap["by_role"]["deepseek"]["CNY"] == pytest.approx(0.0024)


def test_provider_bill_and_estimate_recorded_separately(tmp_path):
    led = BudgetLedger(path=tmp_path / "b.json")
    cfg = real_cfg(max_calls_total=5, max_calls_per_task=5, cost_budget=10.0)
    rt = ModelRuntime(cfg, DispatchCounter(
        [ModelResult(request_id="x", status="ok", raw_text="{}",
                     model_identity="d/f", usage={"prompt_tokens": 1000,
                                                  "completion_tokens": 50,
                                                  "total_cost": 0.3})]),
        budget=led)
    rt.invoke(_req())
    snap = BudgetLedger.load(tmp_path / "b.json").snapshot()
    assert snap["spent_by_currency"]["CNY"] == pytest.approx(0.3)
    assert snap["estimated_spent_by_currency"] == {}


def test_jev_usd_and_deepseek_cny_not_summed(tmp_path):
    led = BudgetLedger(path=tmp_path / "b.json")
    ds_cfg = real_cfg(role="deepseek", currency="CNY", max_calls_total=10,
                      max_calls_per_task=5, cost_budget=10.0)
    ModelRuntime(ds_cfg, DispatchCounter(), budget=led).invoke(_req("R1"))
    jev_cfg = real_cfg(provider="typesafe/jev", model_id="jev-1.14.0",
                       role="jev", currency="USD", max_calls_total=10,
                       max_calls_per_task=5, cost_budget=10.0,
                       request_mapping_version="jev-state-v1",
                       response_mapping_version="jev-state-v1")
    ModelRuntime(jev_cfg, DispatchCounter(), budget=led).invoke(_req("R2"))
    snap = BudgetLedger.load(tmp_path / "b.json").snapshot()
    assert set(snap["by_role"]) == {"deepseek", "jev"}
    assert snap["by_role"]["deepseek"]["CNY"] > 0
    assert snap["by_role"]["jev"]["USD"] > 0
    # 分币种取数可用；跨币种聚合必须报错
    assert led.spent("CNY") > 0 and led.spent("USD") > 0
    with pytest.raises(InvalidInput):
        led.spent()


def test_reservation_blocks_dispatch_when_estimate_exceeds_budget(tmp_path):
    led = BudgetLedger(path=tmp_path / "b.json")
    # 空 role（未按角色配置）：C 修复后仍走**保守总量**金额约束，语义不变。
    cfg = real_cfg(max_calls_total=5, max_calls_per_task=5, cost_budget=0.001)
    rt = ModelRuntime(cfg, DispatchCounter(), budget=led)
    # 2 字输入 + 1000 输出按高峰价估计 ≈ 0.008 > 预算 0.001：派发前拦截
    res, _ = rt.invoke(_req(max_output_tokens=1000))
    assert res.status == STATUS_BUDGET_EXCEEDED
    rt2 = ModelRuntime(cfg, DispatchCounter(),
                       budget=BudgetLedger.load(tmp_path / "b.json"))
    res2, _ = rt2.invoke(_req("R2", max_output_tokens=1000))
    assert res2.status == STATUS_BUDGET_EXCEEDED


def test_cross_process_reservation_race(tmp_path):
    """两个真实子进程竞争最后一份额度：文件锁保证恰好一个成功。"""
    ledger_path = tmp_path / "b.json"
    led = BudgetLedger(path=ledger_path)
    cfg = real_cfg(max_calls_total=1, max_calls_per_task=1)
    res = led.reserve(cfg, "T", 0.0, "CNY")
    assert res["reserved"], "预置占用唯一额度"
    worker = tmp_path / "worker.py"
    worker.write_text(
        "import sys; sys.path.insert(0, r'" + str(Path.cwd() / "src") + "')\n"
        "from pathlib import Path\n"
        "from finrisk.modeladapter import BudgetLedger\n"
        "from finrisk.modelconfig import for_tests\n"
        "cfg = for_tests(mode='real', provider='deepseek/tokenhub',\n"
        "                model_id='deepseek/deepseek-flash', currency='CNY',\n"
        "                credential_env='X', cost_budget=10.0,\n"
        "                max_calls_total=1, max_calls_per_task=1)\n"
        "led = BudgetLedger.load(Path(sys.argv[1]))\n"
        "r = led.reserve(cfg, 'T', 0.0, 'CNY')\n"
        "print('RESERVED' if r['reserved'] else 'BLOCKED')\n",
        encoding="utf-8")
    import os
    env = {**os.environ, FAKE_KEY: "x"}
    p = subprocess.run([sys.executable, str(worker), str(ledger_path)],
                       capture_output=True, text=True, env=env, timeout=60)
    assert p.returncode == 0, p.stderr
    assert "BLOCKED" in p.stdout, f"第二个进程不得抢到额度：{p.stdout}"


def test_lock_timeout_fails_closed(tmp_path):
    """写事务被其他连接持有且不释放时超时失败，绝不无锁继续（Phase 4E：
    持久账本改 sqlite 单事务——互斥与崩溃原子性同源）。"""
    import sqlite3

    led = BudgetLedger(path=tmp_path / "b.db")
    cfg = real_cfg(max_calls_total=5)
    ledger_path = tmp_path / "b.db"
    led.save()  # contention operates on a valid initialized ledger, not a corrupt row-less file
    holder = sqlite3.connect(str(ledger_path), timeout=5.0, isolation_level=None)
    holder.execute("CREATE TABLE IF NOT EXISTS ledger_state ("
                   "id INTEGER PRIMARY KEY CHECK (id = 1), payload TEXT NOT NULL)")
    holder.execute("BEGIN IMMEDIATE")          # 持有写锁不释放
    acquired = threading.Event()
    acquired.set()
    try:
        with pytest.raises(InvalidInput):
            led.reserve(cfg, "T", 0.0, "CNY", lock_timeout=0.3)
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    # 释放后可正常预占
    r = led.reserve(cfg, "T", 0.0, "CNY")
    assert r["reserved"]


# --------------------------------------------------------------------------- #
# ⑤ 三协议适配器（本地 opener 替身，不联网）
# --------------------------------------------------------------------------- #
class FakeResp:
    def __init__(self, body: bytes):
        self._body = body

    def read(self, amt=-1):
        # Phase 4E：适配器按大小上限读取（read(amt)）；返回全部内容
        return self._body if amt < 0 else self._body[:amt]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_opener(response_body: dict | None = None, *, status: int = 200,
                raw: bytes | None = None):
    captured: dict = {}

    def opener(request, timeout=None):
        captured["url"] = request.full_url
        captured["headers"] = {k.lower(): v for k, v in
                               request.header_items()}
        captured["body"] = json.loads(request.data.decode("utf-8"))
        if status != 200:
            raise urllib.error.HTTPError(request.full_url, status, "err",
                                         None, None)
        data = raw if raw is not None else json.dumps(
            response_body or {}, ensure_ascii=False).encode("utf-8")
        return FakeResp(data)

    return opener, captured


def chat_response(model="deepseek/deepseek-flash", content="{}",
                  finish="stop", usage=None):
    body = {"model": model,
            "choices": [{"message": {"role": "assistant", "content": content},
                         "finish_reason": finish}]}
    if usage is not None:
        body["usage"] = usage
    return body


def test_tokenhub_body_encodes_full_output_schema():
    from finrisk.explainprompt import OUTPUT_SCHEMA
    opener, cap = fake_opener(chat_response(model="hy4", content='{"ok":1}'))
    cfg = real_cfg(provider="hy4/tokenhub", model_id="hy4",
                   request_mapping_version="tokenhub-hy4-json-v1",
                   response_mapping_version="tokenhub-hy4-json-v1")
    adapter = TokenHubJsonSchemaProvider(cfg, opener=opener)
    req = ModelRequest(request_id="R", messages=({"role": "user", "content": "hi"},),
                       max_output_tokens=900, timeout_seconds=5.0,
                       payload_hash="h", prompt_version="p", schema_version="s",
                       response_schema=OUTPUT_SCHEMA)
    result = adapter.invoke(req)
    assert result.status == "ok", result.error
    assert cap["body"]["model"] == "hy4"
    rf = cap["body"]["response_format"]
    assert rf["type"] == "json_schema"
    assert rf["json_schema"]["schema"] == OUTPUT_SCHEMA, \
        "必须携带本项目完整输出契约，不是工具入参 schema"
    assert cap["headers"]["authorization"] == f"Bearer {os_env(FAKE_KEY)}"


def os_env(name):
    import os
    return os.environ[name]


def test_tokenhub_rejects_tool_param_schema_as_response_schema():
    cfg = real_cfg(provider="hy4/tokenhub", model_id="hy4",
                   request_mapping_version="tokenhub-hy4-json-v1",
                   response_mapping_version="tokenhub-hy4-json-v1")
    adapter = TokenHubJsonSchemaProvider(cfg, opener=fake_opener({})[0])
    req = ModelRequest(request_id="R", messages=(), max_output_tokens=10,
                       timeout_seconds=5.0, payload_hash="h",
                       prompt_version="p", schema_version="s")
    result = adapter.invoke(req)
    assert result.status == "invalid_format"
    assert "response_schema" in result.error


def test_tokenhub_blank_content_and_truncation_not_ok():
    cfg = real_cfg(provider="hy4/tokenhub", model_id="hy4",
                   request_mapping_version="tokenhub-hy4-json-v1",
                   response_mapping_version="tokenhub-hy4-json-v1")
    adapter = TokenHubJsonSchemaProvider(
        cfg, opener=fake_opener(chat_response(model="hy4", content="  "))[0])
    req = ModelRequest(request_id="R", messages=(), max_output_tokens=10,
                       timeout_seconds=5.0, payload_hash="h",
                       prompt_version="p", schema_version="s",
                       response_schema={"type": "object"})
    assert adapter.invoke(req).status == "invalid_format"
    adapter2 = TokenHubJsonSchemaProvider(
        cfg, opener=fake_opener(chat_response(model="hy4", content='{"ok":1}',
                                              finish="length"))[0])
    assert adapter2.invoke(req).status == "invalid_format"


def test_response_model_identity_mismatch_rejected():
    cfg = real_cfg()
    opener, _cap = fake_opener(chat_response(model="hy4"))  # 冒名响应
    adapter = DeepSeekJsonProvider(cfg, opener=opener)
    req = ModelRequest(request_id="R", messages=(), max_output_tokens=10,
                       timeout_seconds=5.0, payload_hash="h",
                       prompt_version="p", schema_version="s")
    result = adapter.invoke(req)
    assert result.status == "invalid_format"
    assert "model_identity_mismatch" in result.error


def test_deepseek_blank_content_even_with_stop_is_invalid():
    cfg = real_cfg()
    opener, _cap = fake_opener(chat_response(content="", finish="stop"))
    adapter = DeepSeekJsonProvider(cfg, opener=opener)
    req = ModelRequest(request_id="R", messages=(), max_output_tokens=10,
                       timeout_seconds=5.0, payload_hash="h",
                       prompt_version="p", schema_version="s")
    result = adapter.invoke(req)
    assert result.status == "invalid_format"
    assert "空白" in result.error


def test_deepseek_body_uses_json_object():
    opener, cap = fake_opener(chat_response(content='{"a":1}'))
    adapter = DeepSeekJsonProvider(real_cfg(), opener=opener)
    req = ModelRequest(request_id="R", messages=({"role": "user", "content": "x"},),
                       max_output_tokens=10, timeout_seconds=5.0,
                       payload_hash="h", prompt_version="p", schema_version="s")
    assert adapter.invoke(req).status == "ok"
    assert cap["body"]["response_format"] == {"type": "json_object"}


def test_http_errors_classified():
    cfg = real_cfg()
    for status, expected in ((401, "auth_failed"), (403, "auth_failed"),
                             (429, "rate_limited"), (500, "upstream_error")):
        opener, _ = fake_opener({}, status=status)
        adapter = DeepSeekJsonProvider(cfg, opener=opener)
        req = ModelRequest(request_id="R", messages=(), max_output_tokens=10,
                           timeout_seconds=5.0, payload_hash="h",
                           prompt_version="p", schema_version="s")
        assert adapter.invoke(req).status == expected


def test_truncated_json_body_is_invalid_format():
    cfg = real_cfg()
    opener, _ = fake_opener(raw=b'{"choices": [')
    adapter = DeepSeekJsonProvider(cfg, opener=opener)
    req = ModelRequest(request_id="R", messages=(), max_output_tokens=10,
                       timeout_seconds=5.0, payload_hash="h",
                       prompt_version="p", schema_version="s")
    assert adapter.invoke(req).status == "invalid_format"


# -- Jev（Phase 4E：官方线协议——questions/answers 均为按 ID 的 map）---------
def jev_questions():
    return {"q1": {"type": "choice", "instructions": "判断类别",
                   "criteria": {"explain": "解释", "assume": "假设",
                                "unknown": "无法判断"}},
            "q2": {"type": "noul", "instructions": "是否适用？"}}


def jev_response(answers):
    return {"model": "jev-1.14.0", "answers": answers,
            "usage": {"input_tokens": 500, "output_tokens": 80}}


def test_jev_body_sends_state_and_questions_not_messages():
    opener, cap = fake_opener(jev_response({
        "q1": {"type": "choice", "choice": "explain",
               "probabilities": {"explain": 0.9, "assume": 0.05, "unknown": 0.05},
               "confidence": 0.87},
        "q2": {"type": "noul", "noul": 0.9},
    }))
    cfg = real_cfg(provider="typesafe/jev", model_id="jev-1.14.0",
                   request_mapping_version="jev-state-v1",
                   response_mapping_version="jev-state-v1")
    adapter = JevStateProvider(cfg, opener=opener)
    req = ModelRequest(request_id="R", messages=(), max_output_tokens=10,
                       timeout_seconds=5.0, payload_hash="h",
                       prompt_version="p", schema_version="s",
                       jev_state={"utterance": "解释现金流"},
                       jev_questions=jev_questions())
    result = adapter.invoke(req)
    assert result.status == "ok", result.error
    assert cap["body"]["state"] == {"utterance": "解释现金流"}
    # Phase 4E：questions 原样按 question_id 的 map 编码（不是字符串列表）
    assert cap["body"]["questions"]["q1"]["type"] == "choice"
    assert set(cap["body"]["questions"]["q1"]["criteria"]) == \
        {"explain", "assume", "unknown"}
    assert "messages" not in cap["body"]
    parsed = json.loads(result.raw_text)
    assert parsed["answers"]["q1"]["status"] == "ok"
    assert parsed["answers"]["q1"]["choice"] == "explain"
    assert parsed["answers"]["q1"]["selected_probability"] == pytest.approx(0.9)
    assert parsed["answers"]["q2"]["noul"] == pytest.approx(0.9)
    assert parsed["answers"]["q2"]["confidence"] is None


def test_jev_missing_answer_is_unresolved_not_defaulted():
    opener, _ = fake_opener(jev_response({
        "q1": {"type": "choice", "choice": "explain",
               "probabilities": {"explain": 1.0, "assume": 0.0, "unknown": 0.0}},
    }))            # q2 缺答案；顺序无关（按 ID 关联）
    cfg = real_cfg(provider="typesafe/jev", model_id="jev-1.14.0",
                   request_mapping_version="jev-state-v1",
                   response_mapping_version="jev-state-v1")
    adapter = JevStateProvider(cfg, opener=opener)
    req = ModelRequest(request_id="R", messages=(), max_output_tokens=10,
                       timeout_seconds=5.0, payload_hash="h",
                       prompt_version="p", schema_version="s",
                       jev_state={}, jev_questions=jev_questions())
    result = adapter.invoke(req)
    parsed = json.loads(result.raw_text)
    assert parsed["answers"]["q1"]["status"] == "ok"
    assert parsed["answers"]["q2"]["status"] == "unresolved"
    assert any("缺少" in p for p in parsed["parse_problems"])


def test_jev_probability_out_of_bounds_is_unresolved():
    opener, _ = fake_opener(jev_response({
        "q1": {"type": "choice", "choice": "explain",
               "probabilities": {"explain": 1.5, "assume": 0.0, "unknown": 0.0}},
    }))
    cfg = real_cfg(provider="typesafe/jev", model_id="jev-1.14.0",
                   request_mapping_version="jev-state-v1",
                   response_mapping_version="jev-state-v1")
    adapter = JevStateProvider(cfg, opener=opener)
    req = ModelRequest(request_id="R", messages=(), max_output_tokens=10,
                       timeout_seconds=5.0, payload_hash="h",
                       prompt_version="p", schema_version="s",
                       jev_state={}, jev_questions=jev_questions())
    parsed = json.loads(adapter.invoke(req).raw_text)
    assert parsed["answers"]["q1"]["status"] == "unresolved"


def test_jev_noul_does_not_fabricate_confidence():
    # 字符串 Noul（官方协议是 0–1 数值）不再判 ok
    opener, _ = fake_opener(jev_response({
        "q2": {"type": "noul", "noul": "无法判断"},
    }))
    cfg = real_cfg(provider="typesafe/jev", model_id="jev-1.14.0",
                   request_mapping_version="jev-state-v1",
                   response_mapping_version="jev-state-v1")
    adapter = JevStateProvider(cfg, opener=opener)
    req = ModelRequest(request_id="R", messages=(), max_output_tokens=10,
                       timeout_seconds=5.0, payload_hash="h",
                       prompt_version="p", schema_version="s",
                       jev_state={}, jev_questions=jev_questions())
    parsed = json.loads(adapter.invoke(req).raw_text)
    a = parsed["answers"]["q2"]
    assert a["status"] == "unresolved"
    assert a["confidence"] is None, "Noul 不虚构 confidence"


def test_jev_prob_sum_tolerance_and_missing_key_rejected():
    q1 = jev_questions()["q1"]
    cases = [
        # 缺一个选项的概率（官方要求覆盖每个选项且和为 1）
        {"q1": {"type": "choice", "choice": "explain",
                "probabilities": {"explain": 1.0}}},
        # choice 不在 criteria 内
        {"q1": {"type": "choice", "choice": "risk_review",
                "probabilities": {"explain": 1.0, "assume": 0.0,
                                  "unknown": 0.0}}},
        # 概率总和偏离 1 超容差
        {"q1": {"type": "choice", "choice": "explain",
                "probabilities": {"explain": 0.6, "assume": 0.1,
                                  "unknown": 0.1}}},
    ]
    cfg = real_cfg(provider="typesafe/jev", model_id="jev-1.14.0",
                   request_mapping_version="jev-state-v1",
                   response_mapping_version="jev-state-v1")
    for ans in cases:
        opener, _ = fake_opener(jev_response(ans))
        adapter = JevStateProvider(cfg, opener=opener)
        req = ModelRequest(request_id="R", messages=(), max_output_tokens=10,
                           timeout_seconds=5.0, payload_hash="h",
                           prompt_version="p", schema_version="s",
                           jev_state={}, jev_questions={"q1": q1})
        parsed = json.loads(adapter.invoke(req).raw_text)
        assert parsed["answers"]["q1"]["status"] == "unresolved", ans


def test_jev_requires_jev_model_id_and_state():
    with pytest.raises(InvalidInput):
        JevStateProvider(real_cfg(model_id="deepseek/deepseek-flash",
                                  request_mapping_version="jev-state-v1"))
    cfg = real_cfg(provider="typesafe/jev", model_id="jev-1.14.0",
                   request_mapping_version="jev-state-v1",
                   response_mapping_version="jev-state-v1")
    adapter = JevStateProvider(cfg, opener=fake_opener(jev_response({}))[0])
    req = ModelRequest(request_id="R", messages=(), max_output_tokens=10,
                       timeout_seconds=5.0, payload_hash="h",
                       prompt_version="p", schema_version="s")
    assert adapter.invoke(req).status == "invalid_format"
    # 缺 jev_questions / 列表形状（4D 自造协议）→ 发送前拒绝
    req2 = ModelRequest(request_id="R2", messages=(), max_output_tokens=10,
                        timeout_seconds=5.0, payload_hash="h",
                        prompt_version="p", schema_version="s",
                        jev_state={}, jev_questions=("q1", "q2"))
    assert adapter.invoke(req2).status == "invalid_format"


# --------------------------------------------------------------------------- #
# ⑥ build_adapter 协议注册表接线 + 价目估计
# --------------------------------------------------------------------------- #
def test_build_adapter_uses_registered_protocol():
    cfg = real_cfg(endpoint="https://tokenhub.tencentmaas.com/v1/chat/completions")
    adapter = build_adapter(cfg)
    assert type(adapter).__name__ == "DeepSeekJsonProvider"


def test_build_adapter_unregistered_protocol_still_refuses():
    cfg = real_cfg(request_mapping_version="totally-unknown-v1")
    adapter = build_adapter(cfg)
    assert type(adapter).__name__ == "UnconfiguredProvider"
    assert any("provider_mapping_unregistered" in m for m in adapter.missing)


def test_estimate_request_cost_conservative_and_catalog_priced():
    cfg = real_cfg(model_id="deepseek/deepseek-flash")
    req = ModelRequest(request_id="R",
                       messages=({"role": "user", "content": "x" * 1000},),
                       max_output_tokens=1000, timeout_seconds=5.0,
                       payload_hash="h", prompt_version="p", schema_version="s")
    amount, currency = estimate_request_cost(cfg, req)
    assert currency == "CNY"
    # Phase 4E：输入上界覆盖完整 wire JSON（含 role/括号等序列化开销），
    # 不只算正文字符；输出按 max_output_tokens 计。
    import json as _json
    wire = _json.dumps({"role": "user", "content": "x" * 1000},
                       ensure_ascii=False)
    assert amount == pytest.approx((len(wire) * 2.0 + 1000 * 8.0) / 1e6)
    hy4 = PRICE_TABLE["hy4"]
    assert hy4.currency == "CNY" and hy4.input_per_m == 6.0 \
        and hy4.output_per_m == 18.0, \
        "HY4 价目为官方目录价 6/18（腾讯云价目页 2026-11-05 核实）；" \
        "五折期实际更低，按目录价保守预留"
    jev = PRICE_TABLE["jev-1.14.0"]
    assert jev.currency == "USD" and jev.output_per_m == 0.0


def test_role_protocol_registry_matches_three_roles():
    assert ROLE_PROTOCOL == {"hy4": "tokenhub-hy4-json-v1",
                             "deepseek": "deepseek-flash-json-v1",
                             "jev": "jev-state-v1"}
