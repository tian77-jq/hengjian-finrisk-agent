"""EVAL-052 变异反证：每条代码层修复都必须「撤掉就变红、还原就变绿」。

纪律（DEVELOPMENT_ACCEPTANCE_RULES）：
- 反证没触发 = 无法证明修复有效，不得写成有效；
- 还原按 **SHA256 字节还原**，不是再改一次字符串；
- 每步留回执（变异前后哈希、失败输出摘要）。

用法：python tools/countercheck_eval052.py
退出码：0 = 全部按预期；1 = 有一组不符合预期。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "var" / "eval052"
PY = ROOT / ".venv" / "Scripts" / "python.exe"

UNIT = "tests/unit/test_eval052_period_source_and_multi_measure_scope.py"

MUTATIONS = [
    {
        "id": "M1",
        "title": "期间分隔符缩回半角（破折号重新漏识别）",
        "file": "src/finrisk/periods.py",
        "old": '_DASH = r"[-~至到\\u2014\\u2013\\u2015\\uFF5E\\uFF0D\\uFE63]"',
        "new": '_DASH = r"[-~至到]"',
        "test": f"{UNIT}::test_period_variants_are_metadata_not_business_numbers",
    },
    {
        "id": "M2",
        "title": "撤销「无受信期间时仍做结构识别」",
        "file": "src/finrisk/numrefs.py",
        "old": "        work = sscan.masked_text",
        "new": "        work = text",
        "test": f"{UNIT}::test_ytd_quarter_phrase_is_a_period_not_an_amount",
    },
    {
        "id": "M3",
        "title": "撤销「多度量条目口径集合语义」",
        "file": "src/finrisk/measure_bindings.py",
        "old": "    return unit in {s.get(\"unit_code\") for s in scoped}",
        "new": "    return unit == scope.get(\"unit_code\")",
        "test": f"{UNIT}::test_one_item_two_measures_passes",
    },
    {
        "id": "M4",
        "title": "撤销 mention 级期间继承检查（串槽漏洞）",
        "file": "src/finrisk/measure_bindings.py",
        "old": "                or not (explicit_period or inherited_period)",
        "new": "                or False",
        "test": f"{UNIT}::test_multi_measure_period_crosstalk_still_fails",
    },
    {
        "id": "M5",
        "title": "撤销「非法日历不豁免」",
        "file": "src/finrisk/periods.py",
        "old": "    if span.status == INVALID or span.kind not in _STRUCTURAL_KINDS:",
        "new": "    if span.kind not in _STRUCTURAL_KINDS:",
        "test": f"{UNIT}::test_invalid_calendar_still_fails_after_unification",
    },
    {
        "id": "M6",
        "title": "撤销「裸年度标识识别」",
        "file": "src/finrisk/periods.py",
        "old": '    ("year", _P_YEAR),\n',
        "new": "",
        "test": f"{UNIT}::test_bare_year_label_is_a_period_not_an_amount",
    },
    {
        "id": "M7",
        "title": "撤销「模型照抄片段、代码定位」",
        "file": "src/finrisk/measure_bindings.py",
        "old": "    literal = mention.get(\"literal\")\n    if literal:",
        "new": "    literal = mention.get(\"literal\")\n    if False:",
        "test": f"{UNIT}::test_literal_locating_replaces_model_char_offsets",
    },
    {
        "id": "M8",
        "title": "撤销 literal 唯一性检查（定位歧义被静默接受）",
        "file": "src/finrisk/measure_bindings.py",
        "old": '            if text.find(literal, at + 1) >= 0:\n                return None, "literal 多次出现，需给 occurrence"',
        "new": "            pass",
        "test": f"{UNIT}::test_literal_must_be_unique_or_needs_occurrence",
    },
]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(test: str) -> tuple[bool, str]:
    env = dict(os.environ)
    env.pop("FINRISK_ROLE_JEV_PROXY", None)
    env["PYTHONIOENCODING"] = "utf-8"
    base = Path(os.environ.get("TEMP", "/tmp")) / "pt-eval052-mut"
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
        edits = m.get("edits") or [(m["old"], m["new"])]
        if any(old not in text for old, _ in edits):
            record = {"id": m["id"], "title": m["title"], "status": "ANCHOR_MISSED",
                      "file": m["file"]}
            ok_all = False
        else:
            mutated = text
            for old, new in edits:
                mutated = mutated.replace(old, new, 1)
            path.write_bytes(mutated.encode("utf-8"))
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
