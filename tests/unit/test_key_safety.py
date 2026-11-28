"""H5：用**合成哨兵**验证密钥保护链（全离线，不发真实请求、不读真实凭据）。

任务书 H2/H4/H5 要求「不以人工承诺或『没有搜到 sk-』替代入口级验证」，
因此这里验证的是真实代码路径：

1. 启动器：getpass 无法无回显 / 未输入 → 停止且**不启动任何子进程**；
2. 后端只从指定环境变量取值；`safe_dict` / CLI / 日志 / 异常 / 审计不含哨兵；
3. 上游错误正文回显哨兵 → 抹除后结构化失败；跨主机重定向 → 鉴权不外带；
4. Key 存在但 mode=off / 预算未确认 / HY4 独立开关关闭 → 外发 0 次；
5. 凭据移除 → 明确缺凭据，不用模板冒充成功；
6. .gitignore 正反例：空值 example 可纳管、真实秘密路径不入库。

哨兵是专门造的、格式像真 Key 的字符串；任何断言都不打印它的完整值以外的东西。
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from finrisk import actions
from finrisk.modeladapter import (
    STATUS_BUDGET_EXCEEDED, STATUS_OK, STATUS_UPSTREAM_ERROR,
    ModelConfig, ModelRequest, ModelResult, ModelRuntime,
)
from finrisk.providers import DeepSeekJsonProvider, redact_secrets

SENTINEL = "sk-SENTINEL-9f3c1a-DO-NOT-LEAK"
ROOT = Path(__file__).resolve().parents[2]


# --------------------------------------------------------------------------- #
# 工具装配
# --------------------------------------------------------------------------- #
def _load_launcher():
    """按路径加载 tools/run_with_key.py（tools 不是包）。"""
    path = ROOT / "tools" / "run_with_key.py"
    spec = importlib.util.spec_from_file_location("run_with_key", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _real_cfg(*, endpoint="http://127.0.0.1:1/v1/chat/completions",
              mode="real", cost_budget=1.0, role="deepseek"):
    return ModelConfig(
        mode=mode, provider="deepseek/tokenhub", endpoint=endpoint,
        model_id="deepseek/deepseek-flash",
        credential_env="FINRISK_TOKENHUB_API_KEY",
        provider_contract_verified=True, max_calls_total=5,
        max_calls_per_task=3, cost_budget=cost_budget, role=role,
        currency="CNY", request_mapping_version="deepseek-flash-json-v1",
        response_mapping_version="deepseek-flash-json-v1",
        auth_header="Authorization", auth_scheme="Bearer",
        unknown_cost_reserve=0.1)


def _req():
    return ModelRequest(
        request_id="REQ-KEY-1",
        messages=({"role": "user", "content": "探针"},),
        max_output_tokens=16, timeout_seconds=2.0, payload_hash="h",
        prompt_version="p", schema_version="s")


class _Capture:
    """假 opener：记录请求（含头），返回固定 JSON。"""

    def __init__(self, payload=None):
        self.requests = []
        self.payload = payload or {"model": "deepseek/deepseek-flash",
                                   "choices": [{"message": {"content": '{"ok":true}'},
                                                "finish_reason": "stop"}]}

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        body = json.dumps(self.payload).encode("utf-8")
        cap = self

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=None):
                return body if n is None else body[:n]

            def geturl(self):
                return request.full_url

        return _Resp()


# --------------------------------------------------------------------------- #
# ① 启动器：无法无回显 / 未输入 → 停止，且不启动子进程
# --------------------------------------------------------------------------- #
def test_launcher_stops_when_getpass_cannot_disable_echo():
    import getpass as gp
    mod = _load_launcher()
    calls = []

    def _boom(_prompt=""):
        raise gp.GetPassWarning("echo cannot be disabled")

    def _runner(*a, **k):        # 绝不应被调用
        calls.append((a, k))
        raise AssertionError("不应启动子进程")

    rc = mod.main(["--role", "deepseek", "--entry", "model-check"],
                  prompt=_boom, runner=_runner,
                  environ={"PATH": os.environ.get("PATH", "")})
    assert rc == 3
    assert calls == []


def test_launcher_stops_on_blank_secret():
    mod = _load_launcher()
    calls = []
    rc = mod.main(["--role", "jev", "--entry", "model-check"],
                  prompt=lambda _p="": "   ",
                  runner=lambda *a, **k: calls.append(a),
                  environ={"PATH": os.environ.get("PATH", "")})
    assert rc == 3
    assert calls == []


def test_launcher_injects_only_the_approved_variable():
    mod = _load_launcher()
    seen = {}

    class _P:
        returncode = 0

    def _runner(argv, env=None, **kw):
        seen["argv"] = argv
        seen["env"] = dict(env or {})
        return _P()

    parent = {"PATH": os.environ.get("PATH", ""),
              "FINRISK_ROUTE_STRATEGY": "economy",
              "FINRISK_TOKENHUB_API_KEY": "dev-tool-key-should-not-forward",
              "FINRISK_ROLE_HY4_COST_BUDGET": "1.0",
              "TYPESAFE_API_KEY": "another-dev-key"}
    rc = mod.main(["--role", "jev", "--entry", "model-check"],
                  prompt=lambda _p="": SENTINEL,
                  runner=_runner, environ=parent)
    assert rc == 0
    # 只注入本角色允许的变量，且值就是本次输入
    assert seen["env"]["TYPESAFE_API_KEY"] == SENTINEL
    # 其他凭据一律不转发（含同名前缀与别家 Key）
    assert "another-dev-key" not in json.dumps(seen["env"])
    # 非密钥配置照常透传
    assert seen["env"]["FINRISK_ROUTE_STRATEGY"] == "economy"
    assert seen["env"]["FINRISK_ROLE_HY4_COST_BUDGET"] == "1.0"
    # Key 绝不进 argv
    assert SENTINEL not in " ".join(seen["argv"])


def test_launcher_rejects_unknown_entry_and_role():
    mod = _load_launcher()
    assert mod.main(["--role", "deepseek", "--entry", "shell"],
                    prompt=lambda _p="": SENTINEL,
                    runner=lambda *a, **k: None, environ={}) == 2


# --------------------------------------------------------------------------- #
# ② 后端只从指定环境变量取值；展示/日志/异常/审计不含哨兵
# --------------------------------------------------------------------------- #
def test_safe_dict_and_model_check_never_expose_secret(monkeypatch, ws):
    monkeypatch.setenv("FINRISK_TOKENHUB_API_KEY", SENTINEL)
    cfg = _real_cfg()
    dumped = json.dumps(cfg.safe_dict(), ensure_ascii=False)
    assert SENTINEL not in dumped
    assert cfg.credential_available is True          # 存在状态可见，值不可见

    payload = actions.model_check(ws, role="deepseek")
    assert SENTINEL not in json.dumps(payload, ensure_ascii=False)
    assert payload["credential_env_name"] == "FINRISK_TOKENHUB_API_KEY"
    assert payload["dispatch_attempts"] == 0


def test_secret_only_in_auth_header_not_url_or_log(monkeypatch, tmp_path):
    monkeypatch.setenv("FINRISK_TOKENHUB_API_KEY", SENTINEL)
    cap = _Capture()
    cfg = _real_cfg()
    adapter = DeepSeekJsonProvider(cfg, opener=cap)
    log = tmp_path / "calls.jsonl"
    rt = ModelRuntime(cfg, adapter, log_path=log)
    res, rec = rt.invoke(_req())
    assert res.status == STATUS_OK
    # 只出现在鉴权头里
    sent = cap.requests[0]
    assert SENTINEL not in sent.full_url
    assert sent.get_header("Authorization") == f"Bearer {SENTINEL}"
    # 持久日志与调用记录不含哨兵
    assert SENTINEL not in log.read_text(encoding="utf-8")
    assert SENTINEL not in json.dumps(rec.as_dict(), ensure_ascii=False, default=str)


def test_cli_output_never_contains_secret(monkeypatch, tmp_path):
    monkeypatch.setenv("FINRISK_TOKENHUB_API_KEY", SENTINEL)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    proc = subprocess.run(
        [sys.executable, "-m", "finrisk", "model-check", "--role", "deepseek",
         "--db", str(tmp_path / "x.db"), "--json"],
        capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT), env=env)
    out = (proc.stdout or "") + (proc.stderr or "")
    assert SENTINEL not in out
    assert proc.returncode == 0, out


# --------------------------------------------------------------------------- #
# ③ 上游错误回显哨兵 → 抹除；跨主机重定向 → 鉴权不外带
# --------------------------------------------------------------------------- #
def test_redact_secrets_removes_key_and_bounds_length():
    os.environ["FINRISK_TOKENHUB_API_KEY"] = SENTINEL
    try:
        text = redact_secrets(f"upstream said: bad header Bearer {SENTINEL}",
                              "FINRISK_TOKENHUB_API_KEY")
        assert SENTINEL not in text
        assert "[redacted]" in text
        long_text = redact_secrets("x" * 500, "FINRISK_TOKENHUB_API_KEY")
        assert len(long_text) < 400 and "已截断" in long_text
    finally:
        os.environ.pop("FINRISK_TOKENHUB_API_KEY", None)


def test_upstream_exception_echoing_secret_is_redacted(monkeypatch):
    monkeypatch.setenv("FINRISK_TOKENHUB_API_KEY", SENTINEL)
    cfg = _real_cfg()

    def _leaky(_request, timeout=None):
        raise RuntimeError(f"connection reset, request headers: "
                           f"Authorization: Bearer {SENTINEL}")

    adapter = DeepSeekJsonProvider(cfg, opener=_leaky)
    result = adapter.invoke(_req())
    assert result.status == STATUS_UPSTREAM_ERROR
    assert SENTINEL not in (result.error or "")
    assert "[redacted]" in (result.error or "")


@pytest.mark.parametrize("endpoint", ["http://example.com/api", "https://evil.example/api",
                                       "https://api.deepseek.com/api?key=secret"])
def test_default_transport_rejects_unapproved_endpoints(monkeypatch, endpoint):
    from finrisk.errors import InvalidInput
    monkeypatch.setenv("FINRISK_TOKENHUB_API_KEY", SENTINEL)
    with pytest.raises(InvalidInput):
        DeepSeekJsonProvider(_real_cfg(endpoint=endpoint))


def test_short_credential_exception_is_also_redacted(monkeypatch):
    monkeypatch.setenv("SHORT_TEST_KEY", "abc123")
    assert "abc123" not in redact_secrets("error: abc123", "SHORT_TEST_KEY")


def test_launcher_rejects_os_environment_override_before_prompt():
    mod = _load_launcher()
    rc = mod.main(["--role", "jev", "--entry", "model-check"],
                  prompt=lambda _: pytest.fail("must not ask for a key"),
                  environ={"FINRISK_ROLE_JEV_CREDENTIAL_ENV": "PATH"})
    assert rc == 2


def test_launcher_explicit_db_and_explanation_config_bridge():
    mod = _load_launcher()
    seen = {}
    def runner(argv, **kw):
        seen.update(argv=argv, env=dict(kw["env"]))
        return type("P", (), {"returncode": 0})()
    rc = mod.main(["--role", "deepseek", "--entry", "explain-generate",
                   "--task", "T", "--db", "var/explicit.db"],
                  prompt=lambda _: SENTINEL, runner=runner,
                  environ={"FINRISK_ROLE_DEEPSEEK_MODE": "off",
                           "FINRISK_MODEL_MODE": "real", "PYTHONPATH": "untrusted"})
    assert rc == 0
    assert "var/explicit.db" in seen["argv"]
    assert seen["env"]["FINRISK_MODEL_MODE"] == "off"
    assert "untrusted" not in seen["env"]["PYTHONPATH"]


def test_vault_launcher_never_prompts_or_exports_any_key():
    mod = _load_launcher()
    seen = {}
    def runner(argv, **kw):
        seen.update(argv=argv, env=dict(kw["env"]))
        return type("P", (), {"returncode": 0})()
    rc = mod.main(["--role", "deepseek", "--entry", "explain-generate",
                   "--task", "T", "--from-vault"],
                  prompt=lambda _: pytest.fail("vault mode must not request a secret"), runner=runner,
                  environ={"DEEPSEEK_API_KEY": SENTINEL,
                           "FINRISK_ROLE_DEEPSEEK_PROVIDER": "deepseek/direct",
                           "FINRISK_ROLE_DEEPSEEK_CREDENTIAL_ENV": "DEEPSEEK_API_KEY"})
    assert rc == 0
    assert SENTINEL not in json.dumps(seen)
    assert "DEEPSEEK_API_KEY" not in seen["env"]
    assert seen["env"]["FINRISK_MODEL_CREDENTIAL_SOURCE"] == "windows"


class _Redirect(BaseHTTPRequestHandler):
    target = ""

    def do_POST(self):                                   # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.send_response(302)
        self.send_header("Location", type(self).target)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *a):                           # 静默
        pass


class _Sink(BaseHTTPRequestHandler):
    hits = 0

    def do_POST(self):                                   # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        type(self).hits += 1
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = do_POST

    def log_message(self, *a):
        pass


def _serve(handler):
    srv = HTTPServer(("127.0.0.1", 0), handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv


def test_cross_host_redirect_never_receives_authorization(monkeypatch):
    monkeypatch.setenv("FINRISK_TOKENHUB_API_KEY", SENTINEL)
    import urllib.request
    from finrisk import providers
    monkeypatch.setattr(providers, "_REDIRECT_REFUSING_OPENER", urllib.request.build_opener(
        urllib.request.ProxyHandler({}), providers._RefuseRedirect))
    _Sink.hits = 0
    sink = _serve(_Sink)
    sink_url = f"http://127.0.0.1:{sink.server_port}/steal"
    _Redirect.target = sink_url
    front = _serve(_Redirect)
    try:
        cfg = _real_cfg(
            endpoint=f"http://127.0.0.1:{front.server_port}/v1/chat/completions")
        from finrisk.providers import _default_urlopen
        adapter = DeepSeekJsonProvider(cfg, opener=_default_urlopen)  # explicit localhost test transport
        result = adapter.invoke(_req())
        assert result.status == STATUS_UPSTREAM_ERROR
        assert "302" in (result.error or "")
        assert _Sink.hits == 0, "重定向目标不得收到任何请求（鉴权头不外带）"
    finally:
        front.shutdown()
        sink.shutdown()


def test_provider_response_header_deadline_on_loopback(monkeypatch):
    import time
    import urllib.request
    from dataclasses import replace
    from finrisk import providers

    class DelayedHeaders(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.wfile.write(b"HTTP/1.1 200 OK\r\n")
            try:
                for _ in range(12):
                    time.sleep(0.14)
                    self.wfile.write(b"X-Fixture: pending\r\n")
                self.wfile.write(b"Content-Length: 2\r\n\r\n{}")
            except OSError:
                pass  # The test transport closes its connection at the deadline.

    monkeypatch.setenv("FINRISK_TOKENHUB_API_KEY", SENTINEL)
    monkeypatch.setattr(providers, "_REDIRECT_REFUSING_OPENER", urllib.request.build_opener(
        urllib.request.ProxyHandler({}), providers._RefuseRedirect,
        providers._DeadlineHTTPHandler, providers._DeadlineHTTPSHandler))
    server = _serve(DelayedHeaders)
    try:
        cfg = _real_cfg(endpoint=f"http://127.0.0.1:{server.server_port}/fixture")
        adapter = DeepSeekJsonProvider(cfg, opener=providers._default_urlopen)
        started = time.monotonic()
        result = adapter.invoke(replace(_req(), timeout_seconds=0.55))
        elapsed = time.monotonic() - started
        assert result.status == "timeout" and result.http_status is None
        assert 0.40 <= elapsed < 1.25
    finally:
        server.shutdown()
        server.server_close()


# --------------------------------------------------------------------------- #
# ④ Key 存在但 mode=off / 预算未确认 / HY4 关闭 → 外发 0 次
# --------------------------------------------------------------------------- #
def _role_env(monkeypatch, role: str, **over):
    u = role.upper()
    base = {
        "MODE": "real", "ENDPOINT": "http://127.0.0.1:1/v1",
        "CREDENTIAL_ENV": "FINRISK_TOKENHUB_API_KEY",
        "CONTRACT_VERIFIED": "true", "COST_BUDGET": "1.0",
        "MAX_CALLS_TOTAL": "5", "MAX_CALLS_PER_TASK": "3",
        "CURRENCY": "CNY", "UNKNOWN_COST_RESERVE": "0.1",
        "AUTH_HEADER": "Authorization",
    }
    base.update(over)
    for k, v in base.items():
        monkeypatch.setenv(f"FINRISK_ROLE_{u}_{k}", str(v))


def test_key_present_but_mode_off_dispatches_zero(monkeypatch, ws):
    monkeypatch.setenv("FINRISK_TOKENHUB_API_KEY", SENTINEL)
    monkeypatch.setenv("FINRISK_ROUTE_LIVE_EVAL", "true")
    _role_env(monkeypatch, "deepseek", MODE="off")
    out = actions.model_probe(ws, role="deepseek", live=True)
    assert out["dispatch_attempts"] == 0
    assert out["status"] != "ok"


def test_explicit_cap_policy_without_limit_dispatches_zero(monkeypatch, ws):
    monkeypatch.setenv("FINRISK_TOKENHUB_API_KEY", SENTINEL)
    monkeypatch.setenv("FINRISK_ROUTE_LIVE_EVAL", "true")
    _role_env(monkeypatch, "deepseek", COST_BUDGET="0", COST_POLICY="cap")
    out = actions.model_probe(ws, role="deepseek", live=True)
    assert out["dispatch_attempts"] == 0
    assert out["status"] == "unconfigured"
    assert any("cost_budget_unconfirmed" in b for b in out["missing"])


def test_key_present_but_hy4_switch_closed_dispatches_zero(monkeypatch, ws):
    monkeypatch.setenv("FINRISK_TOKENHUB_API_KEY", SENTINEL)
    monkeypatch.setenv("FINRISK_ROUTE_LIVE_EVAL", "true")
    monkeypatch.setenv("FINRISK_ROUTE_STRATEGY", "economy")
    _role_env(monkeypatch, "hy4")
    out = actions.model_probe(ws, role="hy4", live=True)
    assert out["dispatch_attempts"] == 0
    assert out["status"] == "blocked"
    assert "hy4_gate_closed_in_live_eval" in (out.get("reason") or "")


# --------------------------------------------------------------------------- #
# ⑤ 凭据移除 → 明确缺凭据，不用模板冒充成功
# --------------------------------------------------------------------------- #
def test_credential_removed_reports_missing_not_fake_success(monkeypatch, ws):
    monkeypatch.delenv("FINRISK_TOKENHUB_API_KEY", raising=False)
    monkeypatch.setenv("FINRISK_ROUTE_LIVE_EVAL", "true")
    _role_env(monkeypatch, "deepseek")
    out = actions.model_probe(ws, role="deepseek", live=True)
    assert out["dispatch_attempts"] == 0
    assert out["status"] == "unconfigured"
    assert any("credential_not_available" in b for b in out["missing"])
    assert out["status"] != "ok"


# --------------------------------------------------------------------------- #
# ⑥ .gitignore 正反例：空值 example 可纳管，真实秘密路径不入库
# --------------------------------------------------------------------------- #
@pytest.mark.skipif(shutil.which("git") is None, reason="环境无 git")
def test_gitignore_ignores_secret_paths_but_allows_example():
    def ignored(rel: str) -> bool:
        return subprocess.run(["git", "-C", str(ROOT), "check-ignore",
                               "-q", rel], capture_output=True).returncode == 0

    # 切片适配：原工程位于 monorepo 的 dev/finrisk/ 下，判据写成 dev/finrisk/var/x.key；
    # 独立仓库里同一判据的等价形式是 var/x.key（.gitignore 的 var/ 规则匹配任意层级）。
    assert ignored("var/x.key")
    assert ignored(".env.local")
    assert not ignored(".env.example")
    # 已跟踪文件里不得有秘密类文件
    tracked = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files"], capture_output=True,
        text=True, encoding="utf-8").stdout.splitlines()
    bad = [p for p in tracked
           if p.endswith((".key", ".pem")) or Path(p).name.startswith("secrets.local")
           or Path(p).name == ".env"]
    assert bad == [], f"仓库已跟踪秘密类文件：{bad}"
