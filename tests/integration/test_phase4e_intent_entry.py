"""Phase 4E-B：意图**真实入口**的集成验收（任务书 T5-B）。

边界与方法（任务书原文要求）：
- 从当前工厂/服务入口走**真实适配器代码**，唯一替换网络 opener；
- 输入**正式 wire 响应**（按官方线协议结构构造），不直接喂归一化答案；
- CLI 用 subprocess 起真实进程；HTTP 用真实受控本地服务客户端，
  至少一次工作台真实交互（导入样例 PDF → 生成等待中取消）。

证明的事（对应 T2/T6 ③④）：
- off 模式下入口诚实 unknown、外发 0 次；
- real 模式（注入捕获 opener 的 JevStateProvider，其余全是产品代码）从
  `actions.decide_intent` → 路由 → 配置核对 → 适配器 → 账本 → 审计整条链
  可用，state 是 `ctx.minimize()` 白名单快照（含 anchor/truncation/redaction，
  原话数字不出服务端）；
- 账本绑定工作区持久化：跨 Decider/Runtime 重建仍守上限；不同工作区隔离；
- HTTP 服务端：生成等待期间不持全局锁——cancel 与 intent/decide 可达，
  迟到结果不采纳。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path

import pytest

from finrisk import actions
from finrisk.errors import InvalidInput
from finrisk.explain import _root
from finrisk.intent import Turn
from finrisk.modeladapter import BudgetLedger
from finrisk.modelconfig import ModelConfig
from finrisk.providers import JevStateProvider
from finrisk.service import Workspace
from finrisk.web.server import Sample, Workbench, make_server

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
PDF = Path(r"D:\Financial Agent\ECV2026-财报核验风险线索Agent\data\601328_2026Q3.pdf")


# --------------------------------------------------------------------------- #
# 受控网络层：唯一替换点 = opener（适配器代码原样运行）
# --------------------------------------------------------------------------- #
class _FakeResp:
    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self, amt=-1):
        if amt is None or amt < 0:
            return self._payload
        return self._payload[:amt]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _wire_response(req_body: dict, *, choice: str = "explain",
                   noul_applicable: float = 0.9,
                   noul_clarify: float = 0.1,
                   input_tokens: int = 1500) -> bytes:
    """按**官方线协议**构造响应：answers 按 question_id 组织、概率覆盖每个
    criteria 选项且和为 1、confidence 为分布集中度；model 回显请求身份。"""
    criteria = list(req_body["questions"]["q_intent"]["criteria"].keys())
    if choice in criteria:
        rest = [k for k in criteria if k != choice]
        share = 0.38 / max(len(rest), 1)
        probs = {k: (0.62 if k == choice else share) for k in criteria}
        if choice != criteria[-1]:
            probs[criteria[-1]] = 1.0 - 0.62 - share * (len(rest) - 1)
    else:
        probs = {k: round(1.0 / len(criteria), 4) for k in criteria}
    answers = {"q_intent": {"type": "choice", "choice": choice,
                            "probabilities": probs, "confidence": 0.71}}
    if req_body["questions"].get("q_applicable"):
        answers["q_applicable"] = {"type": "noul", "noul": noul_applicable}
    if req_body["questions"].get("q_needs_clarification"):
        answers["q_needs_clarification"] = {"type": "noul",
                                            "noul": noul_clarify}
    return json.dumps({"model": "jev-1.14.0", "answers": answers,
                       "usage": {"input_tokens": input_tokens,
                                 "output_tokens": 0}},
                      ensure_ascii=False).encode("utf-8")


class _CaptureOpener:
    """捕获请求正文与头；按序返回预置响应（默认按请求动态构造正式响应）。"""

    def __init__(self, *, fixed_responses: list[bytes] | None = None,
                 choice: str = "explain"):
        self.bodies: list[dict] = []
        self.headers: list[dict] = []
        self.fixed = fixed_responses or []
        self.choice = choice
        self.calls = 0

    def __call__(self, request: urllib.request.Request, timeout=None):
        self.calls += 1
        self.bodies.append(json.loads(bytes(request.data).decode("utf-8")))
        self.headers.append({k.lower(): v for k, v in request.header_items()})
        if self.calls <= len(self.fixed):
            payload = self.fixed[self.calls - 1]
        else:
            payload = _wire_response(self.bodies[-1], choice=self.choice)
        return _FakeResp(payload)


def _factory(capture: _CaptureOpener):
    def _build(cfg: ModelConfig):
        return JevStateProvider(cfg, opener=capture)
    return _build


def _enable_jev_real(monkeypatch, *, total: int = 5, per_task: int = 3,
                     budget: str = "1.0"):
    monkeypatch.setenv("FINRISK_ROLE_JEV_MODE", "real")
    monkeypatch.setenv("FINRISK_ROLE_JEV_ENDPOINT",
                       "http://jev.test/v1/systemone")
    monkeypatch.setenv("FINRISK_ROLE_JEV_MODEL_ID", "jev-1.14.0")
    monkeypatch.setenv("FINRISK_ROLE_JEV_CREDENTIAL_ENV",
                       "FINRISK_TEST_JEV_KEY")
    monkeypatch.setenv("FINRISK_TEST_JEV_KEY", "test-key-not-a-real-secret")
    monkeypatch.setenv("FINRISK_ROLE_JEV_CONTRACT_VERIFIED", "true")
    monkeypatch.setenv("FINRISK_ROLE_JEV_COST_BUDGET", budget)
    monkeypatch.setenv("FINRISK_ROLE_JEV_MAX_CALLS_TOTAL", str(total))
    monkeypatch.setenv("FINRISK_ROLE_JEV_MAX_CALLS_PER_TASK", str(per_task))
    monkeypatch.setenv("FINRISK_ROLE_JEV_CURRENCY", "USD")


def _ledger(ws) -> BudgetLedger:
    return BudgetLedger.load(_root(ws) / "budget.json")


# --------------------------------------------------------------------------- #
# ① off：诚实 unknown，外发 0
# --------------------------------------------------------------------------- #
def test_off_mode_is_honest_unknown_with_zero_dispatch(ws, task,
                                                       monkeypatch):
    monkeypatch.delenv("FINRISK_ROLE_JEV_MODE", raising=False)
    payload = actions.decide_intent(ws, task_id=task.task_id,
                                    utterance="解释营业收入的变化")
    assert payload["status"] == "unknown"
    assert payload["advisory"] is True
    assert payload["mode"] == "off"
    assert payload["budget"] is None                 # 未绑定 Runtime，无外发
    assert payload["decision"]["unknown"] is True
    assert payload["decision"]["candidates"] == []
    # off 模式走 DisabledProvider：如实「未成功/按不确定处理」，不猜测
    assert "未成功" in payload["decision"]["reason"] or \
           "不确定" in payload["decision"]["reason"]


# --------------------------------------------------------------------------- #
# ② real 全链路：wire 响应 → candidate；state 是 minimize 快照；账本持久
# --------------------------------------------------------------------------- #
def test_real_mode_full_chain_wire_to_candidate_and_persisted_budget(
        ws, task, monkeypatch):
    _enable_jev_real(monkeypatch)
    cap = _CaptureOpener()
    payload = actions.decide_intent(
        ws, task_id=task.task_id,
        utterance="请解释营业收入600亿的变化原因", allowed=("explain",),
        adapter_factory=_factory(cap))
    assert payload["status"] == "candidate", payload
    cand = payload["decision"]["candidates"][0]
    assert cand["kind"] == "explain"
    assert cand["capability"] == "explain"
    assert cand["confidence_kind"] == "probability"
    assert float(cand["confidence"]) == pytest.approx(0.62, abs=1e-6)
    assert payload["plan"]["executable"] is False     # advisory 结构性约束

    # 线协议形状：请求是 {model, state, questions} 三键 map
    assert cap.calls == 1
    body = cap.bodies[0]
    assert set(body) == {"model", "state", "questions"}
    assert body["model"] == "jev-1.14.0"
    qs = body["questions"]
    assert set(qs) == {"q_intent", "q_applicable", "q_needs_clarification"}
    assert qs["q_intent"]["type"] == "choice"
    assert qs["q_applicable"]["type"] == "noul"

    # state 是 minimize 白名单快照：含锚点/截断/脱敏结构，不含原话数字
    state = body["state"]
    for key in ("anchor", "truncation", "redaction", "degraded", "utterance",
                "recent_turns", "task", "allowed", "locale"):
        assert key in state, key
    assert state["task"]["task_id"] == task.task_id
    assert "600" not in json.dumps(body, ensure_ascii=False)
    assert state["redaction"]["placeholders"] >= 1

    # 鉴权头走配置（环境变量名 → 进程内读取值），密钥值只出现在头里
    hdr = cap.headers[0]
    assert any("test-key-not-a-real-secret" in v for v in hdr.values())

    # 账本绑定工作区持久化：角色独立计数 + 价目估计入账
    assert payload["budget"]["total_calls"] == 1
    assert payload["budget"]["calls_by_role"] == {"jev": 1}
    led = _ledger(ws)
    snap = led.snapshot()
    assert snap["total_calls"] == 1
    assert snap["calls_by_role"] == {"jev": 1}
    # usage input_tokens=1500 × $0.042/百万 = 0.000063 USD（价目估计入账）
    assert snap["estimated_spent_by_currency"]["USD"] == pytest.approx(
        0.000063, abs=1e-8)
    assert snap["by_role"]["jev"]["USD"] == pytest.approx(0.000063, abs=1e-8)

    # 响应与审计不含原话数字与脱敏映射。
    # 只扫描可能回显原话的文本字段：request_id/attempt/logical id 是随机
    # 十六进制标识（Phase 4I 诊断带上本次 request_id），偶发包含 "600"
    # 三位数字不构成原话泄漏，不能靠整包 JSON 做子串判断。
    def _texts(value, key=""):
        if isinstance(value, dict):
            for k, v in value.items():
                yield from _texts(v, k)
        elif isinstance(value, (list, tuple)):
            for v in value:
                yield from _texts(v, key)
        elif isinstance(value, str):
            lowered = key.lower()
            if not any(tag in lowered for tag in
                       ("id", "identity", "hash", "digest", "version", "at")):
                yield key, value

    echoed = [(k, v) for k, v in _texts(payload) if "600" in v]
    assert echoed == [], echoed
    assert "600" not in json.dumps(payload.get("decision", {}).get("reason", ""),
                                   ensure_ascii=False)
    assert "600" not in json.dumps(
        (payload.get("triage_diagnostic") or {}).get("safe_message", ""),
        ensure_ascii=False)


# --------------------------------------------------------------------------- #
# ③ 两轮上下文 / task_version 绑定进入 state
# --------------------------------------------------------------------------- #
def test_recent_turns_and_task_version_bound_into_state(ws, task,
                                                        monkeypatch):
    _enable_jev_real(monkeypatch)
    cap = _CaptureOpener()
    turns = (Turn(role="user", text="上一轮我提到净利润是600亿元"),
             Turn(role="assistant", text="好的，我基于该上下文继续"))
    actions.decide_intent(ws, task_id=task.task_id,
                          utterance="那帮我解释一下收入变化",
                          recent_turns=turns, allowed=("explain",),
                          adapter_factory=_factory(cap))
    state = cap.bodies[0]["state"]
    assert [t["role"] for t in state["recent_turns"]] == ["user", "assistant"]
    assert state["anchor"]["task_version"] == \
        ws.store.tasks.version(task.task_id)
    assert state["anchor"]["pending_refs"] == []
    # 近期对话里的金额数字同样被脱敏（年份按设计保留，不属脱敏范围）
    assert "600" not in json.dumps(cap.bodies[0], ensure_ascii=False)


# --------------------------------------------------------------------------- #
# ④ criteria 之外的 choice（如任务类型冒充意图 review）→ 不采纳
# --------------------------------------------------------------------------- #
def test_out_of_criteria_choice_is_not_adopted(ws, task, monkeypatch):
    _enable_jev_real(monkeypatch)
    # 固定响应：choice=review 不在默认只读能力映射的 criteria 内
    fixed = json.dumps({
        "model": "jev-1.14.0",
        "answers": {
            "q_intent": {"type": "choice", "choice": "review",
                         "probabilities": {"explain": 0.4, "read": 0.3,
                                           "mixed": 0.2, "unknown": 0.1},
                         "confidence": 0.7},
            "q_applicable": {"type": "noul", "noul": 0.9},
            "q_needs_clarification": {"type": "noul", "noul": 0.1},
        },
        "usage": {"input_tokens": 1200, "output_tokens": 0},
    }, ensure_ascii=False).encode("utf-8")
    cap = _CaptureOpener(fixed_responses=[fixed])
    payload = actions.decide_intent(ws, task_id=task.task_id,
                                    utterance="帮我把这条复核通过",
                                    adapter_factory=_factory(cap))
    # 线协议层就该拒：choice 不在请求 criteria 内 → unresolved → 不采纳
    assert payload["status"] == "unknown"
    assert payload["decision"]["candidates"] == []
    assert payload["decision"]["needs_clarification"] is True
    assert cap.calls == 1


# --------------------------------------------------------------------------- #
# ⑤ mixed → 混合意图标记；提案不可执行
# --------------------------------------------------------------------------- #
def test_mixed_choice_flags_mixed_and_plan_not_executable(ws, task,
                                                          monkeypatch):
    _enable_jev_real(monkeypatch)
    cap = _CaptureOpener(choice="mixed")
    payload = actions.decide_intent(
        ws, task_id=task.task_id, utterance="解释收入并把新数字记录下来",
        allowed=("explain", "record.fact"), adapter_factory=_factory(cap))
    assert payload["decision"]["mixed"] is True
    assert payload["plan"]["executable"] is False
    assert payload["status"] in ("candidate", "needs_clarification")


# --------------------------------------------------------------------------- #
# ⑥ 账本跨 Decider/Runtime 重建仍守上限（预占不再按毫秒生成 id）
# --------------------------------------------------------------------------- #
def test_call_budget_survives_decider_restart(ws, task, monkeypatch):
    _enable_jev_real(monkeypatch, total=1)
    cap = _CaptureOpener()
    first = actions.decide_intent(ws, task_id=task.task_id,
                                  utterance="解释一下", allowed=("explain",),
                                  adapter_factory=_factory(cap))
    assert first["status"] == "candidate"
    # 第二次：全新 Runtime/Decider（同一持久账本路径）
    cap2 = _CaptureOpener()
    second = actions.decide_intent(ws, task_id=task.task_id,
                                   utterance="再解释一次",
                                   allowed=("explain",),
                                   adapter_factory=_factory(cap2))
    assert second["status"] == "unknown"
    assert "预算" in second["decision"]["reason"]
    assert cap2.calls == 0                       # 外发 0：账本入口拦截
    snap = _ledger(ws).snapshot()
    assert snap["total_calls"] == 1
    assert snap["settled_count"] == 1


# --------------------------------------------------------------------------- #
# ⑦ 不同工作区账本隔离
# --------------------------------------------------------------------------- #
def test_separate_workspaces_have_independent_ledgers(ws, task, tmp_path,
                                                      monkeypatch):
    _enable_jev_real(monkeypatch, total=1)
    ws2 = Workspace(tmp_path / "other.db")
    try:
        task2 = ws2.new_task(seed="t2")
        cap = _CaptureOpener()
        p1 = actions.decide_intent(ws, task_id=task.task_id,
                                   utterance="解释", allowed=("explain",),
                                   adapter_factory=_factory(cap))
        p2 = actions.decide_intent(ws2, task_id=task2.task_id,
                                   utterance="解释", allowed=("explain",),
                                   adapter_factory=_factory(cap))
        assert p1["status"] == "candidate"
        assert p2["status"] == "candidate"       # 工作区二有自己的预算
        assert cap.calls == 2
        s1 = _ledger(ws).snapshot()
        s2 = _ledger(ws2).snapshot()
        assert s1["total_calls"] == 1 and s2["total_calls"] == 1
        assert s1["settled_count"] == 1 and s2["settled_count"] == 1
    finally:
        ws2.close()


# --------------------------------------------------------------------------- #
# ⑧ CLI 真实子进程：intent-decide / model-check / 缺凭据 fail-closed
# --------------------------------------------------------------------------- #
def _run_cli(args: list[str], extra_env: dict | None = None):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC)
    env.pop("FINRISK_ROLE_JEV_MODE", None)
    if extra_env:
        env.update(extra_env)
    return subprocess.run([sys.executable, "-m", "finrisk.cli", *args],
                          capture_output=True, text=True, encoding="utf-8",
                          env=env, timeout=120, cwd=str(ROOT))


def test_cli_intent_decide_and_model_check(ws, task, monkeypatch):
    monkeypatch.delenv("FINRISK_ROLE_JEV_MODE", raising=False)
    db = Path(str(ws.db_path))
    r = _run_cli(["intent-decide", "--db", str(db), "--task", task.task_id,
                  "--utterance", "解释营业收入变化", "--json"])
    assert r.returncode == 0, r.stderr
    payload = json.loads(r.stdout)
    assert payload["status"] == "unknown"
    assert payload["mode"] == "off"
    assert payload["advisory"] is True

    r = _run_cli(["model-check", "--db", str(db), "--role", "jev", "--json"])
    assert r.returncode == 0, r.stderr
    chk = json.loads(r.stdout)
    assert chk["role"] == "jev"
    assert chk["dispatch_attempts"] == 0
    assert "credential_env_name" in chk           # 只显示环境变量名
    assert "test-key" not in r.stdout             # 绝不回显密钥值


def test_cli_real_mode_without_credential_is_honestly_unknown(ws, task,
                                                              monkeypatch):
    """real 模式但缺凭据：preflight 不齐 → UnconfiguredProvider → 入口如实
    unknown（mode=real 被识别，绝不冒充成功，也绝不静默回退 off 语义）。"""
    monkeypatch.delenv("FINRISK_TEST_JEV_KEY", raising=False)
    db = Path(str(ws.db_path))
    r = _run_cli(["intent-decide", "--db", str(db), "--task", task.task_id,
                  "--utterance", "解释", "--json"],
                 extra_env={"FINRISK_ROLE_JEV_MODE": "real",
                            "FINRISK_ROLE_JEV_ENDPOINT":
                                "http://jev.test/v1/systemone",
                            "FINRISK_ROLE_JEV_CREDENTIAL_ENV":
                                "FINRISK_MISSING_KEY",
                            "FINRISK_ROLE_JEV_CONTRACT_VERIFIED": "true",
                            "FINRISK_ROLE_JEV_COST_BUDGET": "1"})
    assert r.returncode == 0, r.stderr
    payload = json.loads(r.stdout)
    assert payload["status"] == "unknown"
    assert payload["mode"] == "real"
    assert payload["decision"]["unknown"] is True
    assert payload["decision"]["candidates"] == []


# --------------------------------------------------------------------------- #
# ⑨ HTTP：真实工作台交互——生成等待期间 cancel 与 intent/decide 可达，
#    迟到结果不采纳（证明网络等待不在全局锁内）
# --------------------------------------------------------------------------- #
class _HTTPClient:
    def __init__(self, base: str, token: str):
        self.base = base
        self.token = token

    def post(self, path: str, body: dict):
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data,
                                     method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("X-Finrisk-Token", self.token)
        req.add_header("Origin", self.base.rstrip("/"))
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode("utf-8"))


@pytest.fixture(scope="module")
def bench(tmp_path_factory):
    root = tmp_path_factory.mktemp("p4e-web")
    app = Workbench(db=root / "wb.db", out_dir=root / "reports",
                    samples=(Sample(PDF, "2026-01-01", "2026-09-30",
                                    "样例季报"),),
                    allow_files=(PDF,), requested_mode="drill", port=0,
                    sources_dir=root / "sources",
                    corpus_manifest=root / "corpus_manifest.json")
    httpd = make_server(app)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield {"app": app, "client": _HTTPClient(
        f"http://127.0.0.1:{app.port}", app.token), "root": root}
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture(scope="module")
def imported_task(bench):
    status, data = bench["client"].post("/api/import", {"sample": 0})
    assert status == 200, data
    return data["task_id"]


def test_http_cancel_and_intent_decide_reachable_while_generate_waits(
        bench, imported_task):
    app = bench["app"]
    client = bench["client"]
    entered = threading.Event()
    release = threading.Event()
    captured: dict = {}

    def hook(prepared):                # 阶段②注入点：证明此处不持全局锁
        captured["request_id"] = prepared.request_id
        entered.set()
        assert release.wait(timeout=15), "测试未释放生成等待"
        return prepared

    app.runtime_hook = hook
    try:
        gen_out: dict = {}

        def _generate():
            try:
                gen_out["result"] = client.post(
                    "/api/explain/generate", {"task_id": imported_task})
            except Exception as exc:                       # noqa: BLE001
                gen_out["error"] = repr(exc)

        th = threading.Thread(target=_generate, daemon=True)
        th.start()
        assert entered.wait(timeout=15), "生成未进入无锁等待阶段"

        # 生成卡在等待中：cancel 必须快速可达（不排队等全局锁）
        t0 = __import__("time").monotonic()
        status, cancelled = client.post(
            "/api/explain/cancel",
            {"request_id": captured["request_id"], "reason": "测试取消"})
        elapsed = __import__("time").monotonic() - t0
        assert status == 200 and elapsed < 5.0
        assert cancelled.get("request_id") == captured["request_id"]
        assert cancelled.get("cancelled_at")

        # 意图入口同样可达：off 模式诚实 unknown，不经 _write
        status, intent = client.post(
            "/api/intent/decide",
            {"task_id": imported_task, "utterance": "解释一下收入变化",
             "allowed": ["explain"]})
        assert status == 200
        assert intent["status"] == "unknown"
        assert intent["mode"] == "off"
        assert intent["advisory"] is True

        release.set()
        th.join(timeout=30)
        assert not th.is_alive()
        status, view = gen_out["result"]
        assert status == 200
        assert view["status"] == "cancelled"
        assert (view.get("failure") or {}).get("status") == "cancelled"
    finally:
        app.runtime_hook = None
