"""EVAL-062 运行记录：用 run-record-v1 记录 FashionMind 原型的真实外发执行。

每条记录来自 run_command 真实执行命令；费用一律 cost_unobserved。
重跑时先清本脚本产物，不污染历史轮次。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from finrisk.runrecord import append_jsonl, run_command, summarize

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "var" / "eval062"
PY = ROOT / ".venv" / "Scripts" / "python.exe"


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("FINRISK_ROLE_JEV_PROXY", None)  # 避免 Jev 公共代理干扰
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
        [str(PY), "tools/eval062_fashionmind_memory.py"],
        cwd=ROOT, env=env, kind="real_model_e2e",
        artifacts=("var/eval062/fashionmind-memory.json",),
        note=("FashionMind 三层记忆原型真实外发：DeepSeek 偏好提炼（真 HTTP, "
              "test_double=false, http=200, model 自报匹配）；Jev 门控探测 451 如实记录；"
              "费用 cost_unobserved")))

    append_jsonl(target, records)
    summary = summarize(records)
    (OUT / "run-record-summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
