"""EVAL-061 运行记录：用 run-record-v1 统一记录本轮测试与反证。

不是「写个 JSON 交差」：每条记录都由 run_command 真实执行命令或由
from_junit 解析真实 junitxml 得到，费用一律 cost_unobserved。
全量回归的**真实进程退出码**从 full-suite.exit 读取并与推导值并列，
不拿推导值冒充真实退出码。
"""
from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

from finrisk.runrecord import append_jsonl, from_junit, run_command, summarize

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "var" / "eval061"
PY = ROOT / ".venv" / "Scripts" / "python.exe"


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("FINRISK_ROLE_JEV_PROXY", None)
    env["PYTHONPATH"] = str(ROOT / "src")
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    target = OUT / "run-record.jsonl"
    # 本脚本是「生成」而非「追加到既有轮次」：重跑时先清掉自己的产物，
    # 避免同一轮记录重复。历史轮次的 run-record 在各自 var/evalNNN/ 下。
    if target.exists():
        target.unlink()
    env = _env()
    records = []

    records.append(run_command(
        [str(PY), "-m", "finrisk", "manifest", "--check"],
        cwd=ROOT, env=env, kind="manifest",
        artifacts=("build_manifest.json",),
        note="清单源码哈希与构建哈希一致性校验"))

    records.append(run_command(
        [str(PY), "-m", "pytest", "-q",
         "tests/unit/test_eval061_context.py",
         "tests/unit/test_eval061_runrecord.py",
         "tests/integration/test_eval061_robustness.py",
         "tests/unit/test_intent_contract.py",
         f"--basetemp={Path(os.environ.get('TEMP', '/tmp')) / 'pt-eval061-record'}"],
        cwd=ROOT, env=env, kind="pytest",
        artifacts=("tests/unit/test_eval061_context.py",
                   "tests/unit/test_eval061_runrecord.py",
                   "tests/integration/test_eval061_robustness.py"),
        note="EVAL-061 三组新测试 + 受影响契约测试"))

    records.append(run_command(
        [str(PY), "tools/countercheck_eval061.py"],
        cwd=ROOT, env=env, kind="countercheck",
        artifacts=("var/eval061/countercheck.json",),
        note="6 组变异反证：变异→变红→SHA256 字节还原→变绿"))

    xml = OUT / "full-suite.xml"
    if xml.is_file():
        rec = from_junit(
            xml,
            command=(str(PY), "-m", "pytest", "-q", "--junitxml=var/eval061/full-suite.xml"),
            artifacts=("var/eval061/full-suite.xml", "var/eval061/full-suite.exit",
                       "var/eval061/full-suite.log"),
            note="EVAL-061 定稿全量回归")
        exit_file = OUT / "full-suite.exit"
        real_rc = exit_file.read_text(encoding="utf-8").strip() if exit_file.is_file() else "missing"
        rec = replace(rec, note=rec.note + f"；配套 full-suite.exit 真实进程退出码={real_rc}")
        records.append(rec)

    append_jsonl(target, records)
    summary = summarize(records)
    (OUT / "run-record-summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
