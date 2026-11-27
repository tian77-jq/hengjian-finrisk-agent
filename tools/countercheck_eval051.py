"""EVAL-051 变异反证：每条修复都必须「撤掉就变红、还原就变绿」。

纪律（DEVELOPMENT_ACCEPTANCE_RULES）：
- 反证没触发 = 无法证明修复有效，不得写成有效；
- 还原按 **SHA256 字节还原**，不是再改一次字符串；
- 每步都留回执（含变异前后哈希、失败输出摘要）。

用法：python tools/countercheck_eval051.py
退出码：0 = 全部按预期（变异必红、还原必绿）；1 = 有一组不符合预期。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "var" / "eval051"
PY = ROOT / ".venv" / "Scripts" / "python.exe"

UNIT = "tests/unit/test_eval051_period_and_binding_relaxation.py"
ENTRY = "tests/integration/test_eval051_entry_fallback.py"

MUTATIONS = [
    {
        "id": "M1",
        "title": "撤销「空跨度 → 条目级严格覆盖」",
        "file": "src/finrisk/measure_bindings.py",
        "old": "        if a == b:",
        "new": "        if False and a == b:",
        "test": f"{UNIT}::test_empty_span_bound_by_item_level_coverage",
    },
    {
        "id": "M2",
        "title": "撤销「区间期末等价」",
        "file": "src/finrisk/periods.py",
        "old": '    if "~" in b:\n        return a == b.split("~", 1)[1].strip()',
        "new": "    return False",
        "test": f"{UNIT}::test_range_object_accepts_period_end_date",
    },
    {
        "id": "M3",
        "title": "撤销「按数值识别锚点」",
        "file": "src/finrisk/explainprompt.py",
        "old": "        if observed:",
        "new": "        if False:",
        "test": f"{UNIT}::test_multiple_refs_resolve_by_value_identity",
    },
    {
        "id": "M4",
        "title": "撤销「片段数值来自本条声明引用」的放宽",
        "file": "src/finrisk/explainprompt.py",
        "old": "                     and _decimals(unit_scan.matched) <= local_values)",
        "new": "                     and _decimals(unit_scan.matched) <= _decimals([scoped_values[anchor]]))",
        "test": f"{UNIT}::test_calc_value_and_disclosed_baseline_in_one_sentence",
    },
    {
        "id": "M5",
        "title": "撤销「语义能力缺失时的声明式默认」",
        "file": "src/finrisk/assistance.py",
        "old": 'INTENT_FALLBACK_SOURCES = frozenset({"config", "policy"})',
        "new": "INTENT_FALLBACK_SOURCES = frozenset()",
        "test": f"{ENTRY}::test_auto_entry_declares_deterministic_default_when_intent_capability_absent",
    },
    {
        "id": "M6",
        "title": "把输出预算默认值改回 1200",
        "file": "src/finrisk/modelconfig.py",
        "old": "    max_output_tokens: int = 6000",
        "new": "    max_output_tokens: int = 1200",
        "test": f"{UNIT}::test_default_output_budget_is_not_the_truncating_1200",
    },
]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(test: str) -> tuple[bool, str]:
    env = dict(os.environ)
    env.pop("FINRISK_ROLE_JEV_PROXY", None)
    env["PYTHONIOENCODING"] = "utf-8"
    base = Path(os.environ.get("TEMP", "/tmp")) / "pt-eval051-mut"
    proc = subprocess.run(
        [str(PY), "-m", "pytest", "-q", test, f"--basetemp={base}"],
        cwd=ROOT, capture_output=True, text=True, env=env, timeout=900)
    tail = "\n".join((proc.stdout or "").strip().splitlines()[-3:])
    return proc.returncode == 0, tail


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    receipt = {"contract": "countercheck-v1", "mutations": []}
    ok_all = True
    for m in MUTATIONS:
        path = ROOT / m["file"]
        original = path.read_bytes()
        before = hashlib.sha256(original).hexdigest()
        text = original.decode("utf-8")
        if m["old"] not in text:
            record = {"id": m["id"], "title": m["title"], "status": "ANCHOR_MISSED",
                      "file": m["file"]}
            ok_all = False
        else:
            path.write_bytes(text.replace(m["old"], m["new"], 1).encode("utf-8"))
            mutated_sha = _sha(path)
            red, red_tail = _run(m["test"])
            path.write_bytes(original)
            restored = hashlib.sha256(path.read_bytes()).hexdigest()
            green, green_tail = _run(m["test"])
            passed = (not red) and green and restored == before
            record = {
                "id": m["id"], "title": m["title"], "file": m["file"],
                "sha_before": before, "sha_mutated": mutated_sha,
                "sha_restored": restored, "bytes_restored": restored == before,
                "test": m["test"],
                "mutated_test_failed": not red, "restored_test_passed": green,
                "mutated_tail": red_tail, "restored_tail": green_tail,
                "status": "OK" if passed else "UNEXPECTED",
            }
            ok_all = ok_all and passed
        receipt["mutations"].append(record)
        print(f"{record['id']} {record['status']:10s} {record['title']}")
        if record.get("mutated_tail"):
            print("   变异后：", record["mutated_tail"].splitlines()[0][:110])
    receipt["residue_zero"] = all(
        m.get("bytes_restored", False) for m in receipt["mutations"])
    receipt["all_ok"] = ok_all
    (OUT / "countercheck.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"bytes_restored_all={receipt['residue_zero']} all_ok={ok_all}")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
