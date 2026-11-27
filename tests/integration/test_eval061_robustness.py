"""EVAL-061 健壮性：显式清单读不了就 fail-closed；确证 0 引用的私有符号已清。

CLI 用例走真实子进程（与 tests/cli/ 同一约定），不绕过入口直接调服务函数。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENV = {**os.environ, "PYTHONPATH": str(ROOT / "src"),
       "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}


def test_corpus_health_fails_closed_on_unreadable_explicit_manifest():
    proc = subprocess.run(
        [sys.executable, "-m", "finrisk.cli", "corpus-health",
         "--manifest", "no-such-manifest.json"],
        cwd=ROOT, env=ENV, capture_output=True, text=True,
    )
    assert proc.returncode != 0, proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["contract"] == "corpus-health-v1"
    assert payload["status"] == "manifest_unreadable"
    assert "no-such-manifest.json" in payload["manifest"]
    assert "error" in payload


def test_corpus_health_still_works_with_default_manifest():
    proc = subprocess.run(
        [sys.executable, "-m", "finrisk.cli", "corpus-health"],
        cwd=ROOT, env=ENV, capture_output=True, text=True,
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    payload = json.loads(proc.stdout)
    assert payload["exists"] is True


def test_confirmed_dead_private_symbols_are_removed():
    """这三个符号经全仓 grep（src+tests+tools）确认 0 引用，删除后不许复活。"""
    import finrisk.devcorpus as devcorpus
    import finrisk.extract.spec as spec
    import finrisk.intent as intent

    assert not hasattr(devcorpus, "_is_sha256")
    assert not hasattr(intent, "_merge")
    assert not hasattr(spec, "_IN_TABLE")


def test_retrieval_receipt_failures_are_recorded_not_swallowed():
    """两处原静默失败已改为显式字段；源码级护栏防止回退到「假装已留证」。"""
    src = (ROOT / "src/finrisk/devretrieval.py").read_text(encoding="utf-8")
    assert 'receipt["manifest_parse_error"]' in src
    assert 'receipt["receipt_write_error"]' in src
    assert 'run.errors.append(f"retrieval_receipt_write_failed' in src


def test_usage_of_still_exists_in_both_classes():
    """反证护栏：_usage_of 在 _ChatCompletionsBase 与 JevStateProvider 各有一份，
    都被本类引用——探查报告曾误判为同类重复，这里锁死不许被「清理」掉。"""
    from finrisk.providers import JevStateProvider, _ChatCompletionsBase

    assert hasattr(_ChatCompletionsBase, "_usage_of")
    assert hasattr(JevStateProvider, "_usage_of")
    assert _ChatCompletionsBase._usage_of is not JevStateProvider._usage_of
