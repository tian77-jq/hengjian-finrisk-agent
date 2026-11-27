"""Phase 4J J3：受控启动器支持当前产品入口，且不放宽参数边界。

要点：
- `assistant-run` 是当前产品编排入口（会带上对象清单与 q_target_*）；
- 旧 `intent-decide` 保持兼容，但**不**为它偷偷补注册表；
- `--scope` 原样透传，不替调用方补成 all；
- Key 只经子进程环境注入，不出现在 argv。
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[2] / "tools"


def _launcher():
    spec = importlib.util.spec_from_file_location(
        "run_with_key", TOOLS / "run_with_key.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


LWK = _launcher()


def test_assistant_run_entry_is_whitelisted():
    assert "assistant-run" in LWK.ENTRIES


def test_assistant_run_argv_carries_mode_and_utterance():
    argv = LWK.build_argv("jev", "assistant-run", task="TSK-1", mode="auto",
                          utterance="只看第二项", db="var/t.db")
    assert "assistant-run" in argv
    assert argv[argv.index("--mode") + 1] == "auto"
    assert argv[argv.index("--utterance") + 1] == "只看第二项"
    assert "--role" not in argv, "产品编排入口不应被启动器覆盖角色"


def test_assistant_run_does_not_invent_scope():
    argv = LWK.build_argv("jev", "assistant-run", task="TSK-1", mode="auto")
    assert "--scope" not in argv, "未指定范围时不得替调用方补成 all"
    argv2 = LWK.build_argv("jev", "assistant-run", task="TSK-1", mode="auto",
                           scope="refs:F1,F2")
    assert argv2[argv2.index("--scope") + 1] == "refs:F1,F2"


@pytest.mark.parametrize("bad", [
    {"task": None},
    {"task": "TSK-1", "mode": "bogus"},
])
def test_assistant_run_rejects_bad_arguments(bad):
    kwargs = {"mode": "auto", **bad}
    with pytest.raises(ValueError):
        LWK.build_argv("jev", "assistant-run", **kwargs)


def test_intent_decide_still_requires_jev_and_task():
    """legacy 入口保持原样：不因为新入口而放宽，也不偷偷加注册表。"""
    argv = LWK.build_argv("jev", "intent-decide", task="TSK-1", utterance="x")
    assert "intent-decide" in argv
    assert "--registry" not in " ".join(argv)
    with pytest.raises(ValueError):
        LWK.build_argv("deepseek", "intent-decide", task="TSK-1", utterance="x")


def test_key_never_appears_in_argv():
    argv = LWK.build_argv("jev", "assistant-run", task="TSK-1", mode="auto")
    joined = " ".join(argv)
    assert "sk-" not in joined
    assert "TYPESAFE" not in joined.upper().replace("TYPESAFE_API_KEY", "")


def test_child_env_keeps_config_but_not_other_secrets():
    environ = {
        "PATH": "/usr/bin",
        "FINRISK_ROLE_JEV_MODE": "real",
        "FINRISK_ROLE_DEEPSEEK_MODE": "off",
        "FINRISK_ROUTE_ALLOW_REAL": "true",
        "FINRISK_ROLE_HY4_API_KEY": "should-not-propagate",
        "TYPESAFE_API_KEY": "already-present",
    }
    child = LWK.build_child_env("TYPESAFE_API_KEY", "fresh-value", environ)
    assert child["FINRISK_ROLE_JEV_MODE"] == "real"
    assert child["FINRISK_ROLE_DEEPSEEK_MODE"] == "off"
    assert child["FINRISK_ROUTE_ALLOW_REAL"] == "true"
    assert child["TYPESAFE_API_KEY"] == "fresh-value"
    assert "FINRISK_ROLE_HY4_API_KEY" not in child
