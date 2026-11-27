"""EVAL-063 运行记录：用 run-record-v1 统一记录本轮的验证与反证。

记录原则（沿用 EVAL-061 的纪律）
------------------------------
- 每条要么由 `run_command` **真实执行**，要么由 `from_junit` 解析**真实 junitxml**；
  没有一条是手写出来的数字。
- 定稿全量的真实进程退出码从 `full-suite.exit` 读，并与 junit 推导值**并列**，
  不拿推导值冒充真实退出码。
- 费用一律 `cost_unobserved`：本轮无账单，不写 0 元。

真实外发的证据不在这份 jsonl 里，而在 `var/eval063/memory-prompt-live.json`
（含发出去的提示词 sha256、http 状态、usage、模型原文）与
`attempt-1-nonjson-prompt-400.json`（首次 400 的原始回执）。此处只记录
「重判这条命令」——它不发网络请求，可复现。
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finrisk.runrecord import append_jsonl, from_junit, run_command, summarize  # noqa: E402

OUT = ROOT / "var" / "eval063"
PY = ROOT / ".venv" / "Scripts" / "python.exe"
TEMP = Path(os.environ.get("TEMP", "/tmp"))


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
         "tests/unit/test_eval063_vector_profile.py",
         "tests/integration/test_eval063_memory_readpath.py",
         f"--basetemp={TEMP / 'pt-eval063-record'}"],
        cwd=ROOT, env=env, kind="pytest",
        artifacts=("tests/unit/test_eval063_vector_profile.py",
                   "tests/integration/test_eval063_memory_readpath.py"),
        note="EVAL-063 新增单元与真实 HTTP 集成用例"))

    records.append(run_command(
        [str(PY), "tools/countercheck_eval063.py"],
        cwd=ROOT, env=env, kind="countercheck",
        artifacts=("var/eval063/countercheck.json",),
        note="6 组变异反证：变异→变红→SHA256 字节还原→变绿"))

    records.append(run_command(
        [str(PY), "tools/eval063_live_memory_prompt.py", "--rejudge"],
        cwd=ROOT, env=env, kind="rejudge",
        artifacts=("var/eval063/memory-prompt-live-rejudged.json",),
        note="对已保存的同一份真实响应重判观测，不发新请求"))

    xml = OUT / "full-suite.xml"
    if xml.is_file():
        rec = from_junit(
            xml,
            command=(str(PY), "-m", "pytest", "-q", "--junitxml=var/eval063/full-suite.xml"),
            artifacts=("var/eval063/full-suite.xml", "var/eval063/full-suite.exit",
                       "var/eval063/full-suite.log"),
            note="EVAL-063 定稿全量回归")
        exit_file = OUT / "full-suite.exit"
        real_rc = (exit_file.read_text(encoding="utf-8").strip()
                   if exit_file.is_file() else "missing")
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
