"""EVAL-061 运行记录：统一的 run-record-v1 信封。

验证四类事实：真实命令回执、失败不隐藏、junit 逐用例解析、
以及「只追加 + 费用不写 0 元」的证据纪律。
"""
from __future__ import annotations

import json
import sys

import pytest

from finrisk.runrecord import (CONTRACT, RunRecord, append_jsonl, from_junit,
                               run_command, summarize)

JUNIT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" tests="3" failures="1" errors="0" skipped="1" time="1.250">
    <testcase classname="t" name="ok_case" time="0.100" />
    <testcase classname="t" name="bad_case" time="0.200">
      <failure message="assert 1 == 2" />
    </testcase>
    <testcase classname="t" name="skip_case" time="0.000">
      <skipped message="not applicable" />
    </testcase>
  </testsuite>
</testsuites>
"""


def _record(**kw) -> RunRecord:
    base = dict(run_id="r-1", kind="probe", command=("python", "-c", "pass"),
                returncode=0, elapsed_ms=12, status="ok")
    base.update(kw)
    return RunRecord(**base)


def test_run_command_records_real_exit_timing_and_cost_basis():
    rec = run_command([sys.executable, "-c", "print('hello')"], kind="probe")
    assert rec.returncode == 0
    assert rec.status == "ok"
    assert "hello" in rec.stdout_tail
    assert rec.elapsed_ms >= 0
    assert rec.cost_basis == "cost_unobserved"
    data = rec.as_dict()
    assert data["contract"] == CONTRACT
    assert data["run_id"] == rec.run_id


def test_run_command_keeps_failure_output_instead_of_hiding_it():
    rec = run_command([sys.executable, "-c",
                       "import sys; print('boom', file=sys.stderr); sys.exit(3)"])
    assert rec.returncode == 3
    assert rec.status == "failed"
    assert "boom" in rec.stderr_tail


def test_argv_is_redacted_and_never_leaks_into_the_record():
    rec = run_command([sys.executable, "-c", "print('ok')", "--api-key=SECRET123"])
    assert rec.returncode == 0
    assert rec.command[-1] == "--api-key=***"
    assert "SECRET123" not in json.dumps(rec.as_dict(), ensure_ascii=False)


def test_long_output_is_tailed_and_marked(tmp_path):
    rec = run_command([sys.executable, "-c", "print('x' * 6000)"])
    assert rec.stdout_truncated is True
    assert len(rec.stdout_tail) == 4000
    assert rec.stderr_truncated is False


def test_junit_record_contains_per_case_results_and_honest_returncode(tmp_path):
    xml = tmp_path / "full.xml"
    xml.write_text(JUNIT, encoding="utf-8")
    rec = from_junit(xml, command=("pytest", "-q"), artifacts=("full.xml",))

    assert rec.kind == "pytest"
    assert rec.status == "failed"             # 有 1 个 failure
    assert rec.returncode == 1
    assert rec.counts["tests"] == 3
    assert rec.counts["failures"] == 1
    assert rec.counts["skipped"] == 1
    assert len(rec.cases) == 3
    statuses = {case["name"]: case["status"] for case in rec.cases}
    assert statuses == {"ok_case": "passed", "bad_case": "failed",
                        "skip_case": "skipped"}
    # 推导出来的退出码必须注明来源，不能冒充真实进程退出码
    assert "非 pytest 真实进程退出码" in rec.note
    assert rec.cost_basis == "cost_unobserved"


def test_append_jsonl_only_appends(tmp_path):
    target = tmp_path / "runs.jsonl"
    append_jsonl(target, [_record(run_id="first")])
    append_jsonl(target, [_record(run_id="second")])
    lines = target.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    ids = [json.loads(line)["run_id"] for line in lines]
    assert ids == ["first", "second"]


def test_summarize_never_reports_zero_cost():
    summary = summarize([
        _record(status="ok"),
        _record(run_id="r-2", status="failed", returncode=2,
                cost_basis="cost_unobserved"),
    ])
    assert summary["runs"] == 2
    assert summary["ok"] == 1
    assert summary["failed"] == 1
    assert summary["cost_unobserved"] == 2
    assert "cost" not in {k for k in summary if k.endswith("amount")}
