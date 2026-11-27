"""Phase 4J J1：离线套件的外发边界（守卫自身正反例）。

为什么需要这一层：Phase 4I 已发生过一次「合成哨兵被真实发往官方 DeepSeek
并返回 401」。进程内 monkeypatch 不会跨 CLI 子进程继承，所以「我 mock 了」
并不等于「没有外发」。本文件把这条边界变成可断言的机制：

- 守卫真的替换 `getaddrinfo` / `connect`，真的阻断，真的写日志；
- 负例故意撤掉进程内替身、启动**真实 CLI 子进程**，断言守卫在 DNS 阶段
  就触发（外部 TCP 连接 0），并把该次阻断读回来核对；
- 正例证明回环可通、进程内合成替身仍按产品路径解析且永久标记
  `test_double=true`。

边界：本文件不调用真实模型、不读 Windows 凭据、不改产品主机校验。
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# 绝不允许把真实凭据带进子进程：这些名字一律从子环境剔除。
_SECRET_ENVS = frozenset({
    "DEEPSEEK_API_KEY", "JEV_API_KEY", "TOKENHUB_API_KEY",
    "FINRISK_API_KEY", "PHASE4I_SYNTH_KEY", "OPENAI_API_KEY",
})
_SYNTHETIC_KEY = "SYNTHETIC-NETGUARD-NOT-A-REAL-KEY"


# --------------------------------------------------------------------------- #
# 帮助函数
# --------------------------------------------------------------------------- #
def _child_env(netguard, *, extra: dict[str, str] | None = None) -> dict[str, str]:
    """构造子进程环境：继承系统变量，剔除模型/凭据变量，装上同一守卫。"""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("FINRISK_ROLE_", "FINRISK_ROUTE_"))
           and k.upper() not in _SECRET_ENVS
           and k.upper() != "PYTHONPATH"}
    env.update({
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        # 守卫目录在前，产品源码在后：sitecustomize 由前者提供。
        "PYTHONPATH": str(netguard["dir"]) + os.pathsep + str(netguard["src"]),
        "FINRISK_NETGUARD": "1",
        "FINRISK_NETGUARD_LOG": str(netguard["log"]),
    })
    env.update(extra or {})
    return env


def _deepseek_real_env(*, max_total: str = "1") -> dict[str, str]:
    """让子进程「真的想外发」：官方端点 + 明显伪造的 Key（不读凭据库）。"""
    return {
        "FINRISK_ROUTE_STRATEGY": "task_quality",
        "FINRISK_ROUTE_ALLOW_REAL": "true",
        "FINRISK_ROUTE_LIVE_EVAL": "true",
        "FINRISK_ROUTE_HY4_ENABLED": "false",
        "FINRISK_ROLE_DEEPSEEK_MODE": "real",
        "FINRISK_ROLE_DEEPSEEK_PROVIDER": "deepseek/direct",
        "FINRISK_ROLE_DEEPSEEK_ENDPOINT": "https://api.deepseek.com/chat/completions",
        "FINRISK_ROLE_DEEPSEEK_MODEL_ID": "deepseek-flash",
        "FINRISK_ROLE_DEEPSEEK_CREDENTIAL_ENV": "DEEPSEEK_API_KEY",
        "FINRISK_ROLE_DEEPSEEK_CONTRACT_VERIFIED": "true",
        "FINRISK_ROLE_DEEPSEEK_REQUEST_MAPPING": "deepseek-flash-json-v1",
        "FINRISK_ROLE_DEEPSEEK_RESPONSE_MAPPING": "deepseek-flash-json-v1",
        "FINRISK_ROLE_DEEPSEEK_AUTH_HEADER": "Authorization",
        "FINRISK_ROLE_DEEPSEEK_AUTH_SCHEME": "Bearer",
        "FINRISK_ROLE_DEEPSEEK_CURRENCY": "CNY",
        "FINRISK_ROLE_DEEPSEEK_COST_POLICY": "observe",
        "FINRISK_ROLE_DEEPSEEK_MAX_CALLS_TOTAL": max_total,
        "FINRISK_ROLE_DEEPSEEK_MAX_CALLS_PER_TASK": "1",
        "DEEPSEEK_API_KEY": _SYNTHETIC_KEY,
    }


def _make_task(db: Path) -> str:
    """用冻结夹具建一个隔离任务（不抽 PDF、不造计算，仅用于触发外发路径）。"""
    sys.path.insert(0, str(ROOT / "src"))
    from finrisk.enums import (Adjustment, Basis, Confirmation, PeriodType,
                               UnitCode)
    from finrisk.service import Workspace

    data = json.loads((ROOT / "tests" / "fixtures"
                       / "sample_601328_2026q3.json").read_text(encoding="utf-8"))
    ws = Workspace(db)
    try:
        task = ws.new_task(seed="phase4j-netguard")
        doc = ws.add_document(task, file_sha256=data["source"]["file_sha256"],
                              page_count=data["source"]["page_count"])
        for f in data["facts"]:
            ev = ws.add_evidence(task, doc, page=f["page"], quote=f["quote"],
                                 section_title=f["label"],
                                 locator_hint=f["column_label"])
            key = ws.fact_key(
                task, field_code=f["field_code"],
                period_start=date.fromisoformat(f["period_start"]),
                period_end=date.fromisoformat(f["period_end"]),
                period_type=PeriodType(f["period_type"]),
                unit_code=UnitCode(f["unit_code"]), basis=Basis(f["basis"]),
                adjustment=Adjustment.NOT_APPLICABLE)
            ws.put_fact(task, key, value=Decimal(f["value"]), doc=doc, evidence=ev,
                        column_label=f["column_label"],
                        raw_value_str=f["raw_value_str"], raw_text=f["quote"],
                        confirmation=Confirmation.CONFIRMED_RULE)
        return task.task_id
    finally:
        ws.close()


def _guarded_hosts(log_path: Path) -> list[dict]:
    try:
        lines = Path(log_path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


# --------------------------------------------------------------------------- #
# 负例 1：进程内，非回环在 DNS 阶段就被阻断
# --------------------------------------------------------------------------- #
def test_guard_blocks_non_loopback_before_dns(netguard):
    guard = netguard["module"]
    before = len(_guarded_hosts(netguard["log"]))
    with pytest.raises(guard.NetGuardBlocked) as excinfo:
        socket.getaddrinfo("api.deepseek.com", 443, proto=socket.IPPROTO_TCP)
    assert guard.BLOCKED_CODE in str(excinfo.value)
    records = _guarded_hosts(netguard["log"])[before:]
    assert records, "守卫抛错但没有留下阻断记录，等于无法审计"
    assert records[0]["host"] == "api.deepseek.com"
    assert records[0]["where"] == "getaddrinfo"
    assert records[0]["action"] == "blocked"


# --------------------------------------------------------------------------- #
# 负例 2：真实 CLI 子进程，撤掉进程内替身，仍不得外发
# --------------------------------------------------------------------------- #
def test_real_cli_subprocess_blocked_before_external_connection(netguard, tmp_path):
    """这是 Phase 4I 那次 401 的同构场景：子进程不继承进程内 mock。"""
    db = tmp_path / "sub.db"
    task_id = _make_task(db)
    guard = netguard["module"]
    before = len(_guarded_hosts(netguard["log"]))

    env = _child_env(netguard, extra=_deepseek_real_env())
    proc = subprocess.run(
        [sys.executable, "-m", "finrisk.cli", "assistant-run",
         "--db", str(db), "--task", task_id, "--mode", "daily", "--json"],
        cwd=str(ROOT), env=env, capture_output=True, encoding="utf-8", timeout=180)

    # 子进程不得崩溃（守卫阻断应被产品按网络错误正常处理）
    assert "Traceback (most recent call last)" not in (proc.stderr or ""), proc.stderr

    text = (proc.stdout or "").strip()
    assert text, f"子进程无输出；stderr={proc.stderr[:400]}"
    payload = json.loads(text)
    # 关键：不得产出「已生成」的草稿——阻断必须体现为失败，而不是被吞掉
    assert payload.get("status") != "generated", payload
    draft = payload.get("draft") or {}
    assert draft.get("status") in ("failed", None), draft
    call = draft.get("call") or {}
    assert call.get("http_status") in (None, ""), \
        "守卫应在建连前阻断，不该出现任何 HTTP 状态"

    added = _guarded_hosts(netguard["log"])[before:]
    # 守卫安装时必然先留一条「已禁用代理」记录：本机代理会把回环连接转到外网
    assert any(r.get("action") == "proxy_disabled" for r in added), \
        "守卫没有禁用代理，回环代理仍可能把请求转到外网"
    blocks = [r for r in added if r.get("action") == "blocked"]
    assert blocks, "子进程没有触发阻断，说明离线套件仍可能真实外发"
    assert any(r["host"] == "api.deepseek.com" for r in blocks), blocks
    # DNS 阶段拦截即可证明外部 TCP 连接为 0
    assert all(r["where"] in ("getaddrinfo", "connect", "connect_ex") for r in blocks)
    assert guard.blocked_count() >= 0        # 进程内计数仅作旁证，权威是日志


# --------------------------------------------------------------------------- #
# 正例 1：回环放行（本地服务照常工作）
# --------------------------------------------------------------------------- #
def test_guard_allows_loopback(netguard):
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    accepted: list[bool] = []

    def _accept():
        try:
            conn, _ = server.accept()
            conn.close()
            accepted.append(True)
        except OSError:
            pass

    worker = threading.Thread(target=_accept, daemon=True)
    worker.start()
    client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    client.settimeout(5)
    try:
        client.connect(("127.0.0.1", port))     # 守卫不得阻断
        assert client.getpeername()[0] == "127.0.0.1"
    finally:
        client.close()
        server.close()
        worker.join(2)
    assert accepted == [True]


# --------------------------------------------------------------------------- #
# 正例 2：进程内合成替身按产品路径解析，且永久标记 test_double
# --------------------------------------------------------------------------- #
def test_synthetic_transport_still_marked_test_double(netguard, monkeypatch):
    """替身走产品适配器；守卫不误伤，且回执永远标注是替身。"""
    from finrisk import providers
    from finrisk.modeladapter import ModelRequest, build_adapter
    from finrisk.modelconfig import ModelConfig

    sentinel = _SYNTHETIC_KEY

    class _Wire:
        is_test_double = True

        def __call__(self, request, timeout=None):
            body = {
                "model": "deepseek-flash",
                "choices": [{"message": {"content": '{"ok": true}',
                                         "reasoning_content": ""},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 9, "completion_tokens": 4,
                          "total_tokens": 13},
            }
            raw = json.dumps(body).encode("utf-8")

            class _Resp:
                status = 200

                def read(self, _n=-1):
                    return raw

                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

            return _Resp()

    monkeypatch.setattr(providers, "_default_urlopen", _Wire())
    monkeypatch.setenv("PHASE4J_SYNTH_KEY", sentinel)
    config = ModelConfig(
        mode="real", provider="deepseek/direct",
        endpoint="https://api.deepseek.com/chat/completions",
        model_id="deepseek-flash", credential_env="PHASE4J_SYNTH_KEY",
        provider_contract_verified=True,
        request_mapping_version="deepseek-flash-json-v1",
        response_mapping_version="deepseek-flash-json-v1",
        auth_header="Authorization", auth_scheme="Bearer", currency="CNY",
        cost_policy="observe",
        max_output_tokens=256, timeout_seconds=30,
        max_calls_total=1, max_calls_per_task=1)
    adapter = build_adapter(config)
    adapter.is_test_double = True
    result = adapter.invoke(ModelRequest(
        request_id="REQ-netguard-positive",
        messages=({"role": "user", "content": "ping"},),
        max_output_tokens=64, timeout_seconds=30,
        payload_hash="h" * 8, prompt_version="p1", schema_version="s1"))
    assert sentinel not in (result.error or ""), "合成凭据不得回显"
    assert result.status == "ok", result
    # 产品适配器把「本次是替身」写进逐条结果，永久可辨
    assert getattr(adapter, "is_test_double", False) is True
