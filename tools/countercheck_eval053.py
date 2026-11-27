"""EVAL-053 变异反证：稳定性/循环/记忆三处的每条修复，撤掉必须变红。

纪律（DEVELOPMENT_ACCEPTANCE_RULES）：
- 反证没触发 = 无法证明修复有效，不得写成有效；
- 还原按 **SHA256 字节还原**，不是再改一次字符串；
- 每步留回执（变异前后哈希、失败输出摘要）。

用法：python tools/countercheck_eval053.py
退出码：0 = 全部按预期；1 = 有一组不符合预期。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "var" / "eval053"
PY = ROOT / ".venv" / "Scripts" / "python.exe"

UNIT = "tests/unit/test_eval053_stability_and_memory.py"
TRUNC = "tests/integration/test_eval053_truncation_escalation.py"

MUTATIONS = [
    {
        "id": "M1",
        "title": "撤销「书写形式折叠」定位（全角/空格重新不认）",
        "file": "src/finrisk/measure_bindings.py",
        "old": "    folded_text, index_map = _fold(text)\n"
               "    folded_literal, _ = _fold(literal)\n"
               "    if not folded_literal:\n"
               "        return None, \"literal 折叠后为空\"",
        "new": "    return None, \"literal 不在该字段中\"\n"
               "    folded_text, index_map = _fold(text)\n"
               "    folded_literal, _ = _fold(literal)\n"
               "    if not folded_literal:\n"
               "        return None, \"literal 折叠后为空\"",
        "test": f"{UNIT}::test_locate_matches_full_width_digits",
    },
    {
        "id": "M2",
        "title": "撤销「解析前剥包装」（围栏响应重新整份作废）",
        "file": "src/finrisk/explainprompt.py",
        "old": "    body, salvage = jsonsalvage.extract(raw_text)",
        "new": "    body, salvage = raw_text, \"as_is\"",
        "test": f"{UNIT}::test_validate_output_parses_fenced_but_complete_json",
    },
    {
        "id": "M3",
        "title": "撤销「多候选不猜」（歧义时随便挑一个）",
        "file": "src/finrisk/jsonsalvage.py",
        "old": "        return None, \"ambiguous\"",
        "new": "        return stripped[outermost[0][0]:outermost[0][1]], \"embedded\"",
        "test": f"{UNIT}::test_salvage_does_not_guess_between_two_objects",
    },
    {
        "id": "M4",
        "title": "撤销「截断换更大预算」（截断重新直接判死）",
        "file": "src/finrisk/assistance.py",
        "old": "    if diag.get(\"finish_reason\") != \"length\":\n        return None",
        "new": "    if True:\n        return None",
        "test": f"{TRUNC}::test_truncated_output_retries_with_larger_budget",
    },
    {
        "id": "M5",
        "title": "撤销「记忆内容寻址去重」（同内容重新堆成多行）",
        "file": "src/finrisk/capability/memory.py",
        "old": "    raw = f\"{kind}\\x00{scope}\\x00{task_id or ''}\\x00{_dedupe_key(text)}\".encode()",
        "new": "    raw = f\"{kind}\\x00{scope}\\x00{task_id or ''}\\x00{text}\\x00{time.time()}\".encode()",
        "test": f"{UNIT}::test_memory_same_content_in_same_scope_is_one_row",
    },
    {
        "id": "M6",
        "title": "撤销「查询侧同义扩展」",
        "file": "src/finrisk/capability/memory.py",
        "old": "        expanded, expansions = expand_query(query) if expand else (query, [])",
        "new": "        expanded, expansions = query, []",
        "test": f"{UNIT}::test_memory_alias_expansion_helps_recall_and_is_disclosed",
    },
    {
        "id": "M7",
        "title": "撤销「作用域隔离」（同义扩展跨任务串味）",
        "file": "src/finrisk/capability/memory.py",
        "old": "            f\"   AND (m.scope='global' OR m.task_id = ?)\",",
        "new": "            f\"   AND (m.scope='global' OR m.task_id = ? OR 1=1)\",",
        "test": f"{UNIT}::test_memory_expansion_never_crosses_task_scope",
    },
    {
        "id": "M8",
        "title": "撤销「重复片段按未占用位置消歧」（重新整条拒绝）",
        "file": "src/finrisk/measure_bindings.py",
        "old": "    candidates = spans or [(at, at + width) for at in starts]\n"
               "    for span in candidates:",
        "new": "    return None, \"literal 多次出现，需给 occurrence\"\n"
               "    candidates = spans or [(at, at + width) for at in starts]\n"
               "    for span in candidates:",
        "test": f"{UNIT}::test_locate_auto_picks_first_unoccupied_occurrence",
    },
]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(test: str) -> tuple[bool, str]:
    env = dict(os.environ)
    env.pop("FINRISK_ROLE_JEV_PROXY", None)
    env["PYTHONIOENCODING"] = "utf-8"
    base = Path(os.environ.get("TEMP", "/tmp")) / "pt-eval053-mut"
    proc = subprocess.run([str(PY), "-m", "pytest", "-q", test, f"--basetemp={base}"],
                          cwd=ROOT, capture_output=True, text=True, env=env, timeout=900)
    tail = "\n".join((proc.stdout or "").strip().splitlines()[-3:])
    return proc.returncode == 0, tail


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    receipt = {"contract": "countercheck-v1", "eval": "EVAL-053", "mutations": []}
    ok_all = True
    for m in MUTATIONS:
        path = ROOT / m["file"]
        original = path.read_bytes()
        before = _sha(path)
        text = original.decode("utf-8")
        edits = m.get("edits") or [(m["old"], m["new"])]
        effective = [(old, new) for old, new in edits if old in text]
        if not effective:
            record = {"id": m["id"], "title": m["title"], "status": "ANCHOR_MISSED",
                      "file": m["file"]}
            ok_all = False
            receipt["mutations"].append(record)
            print(f"{m['id']} ANCHOR_MISSED {m['title']}")
            continue
        mutated = text
        for old, new in effective:
            mutated = mutated.replace(old, new, 1)
        path.write_bytes(mutated.encode("utf-8"))
        mutated_sha = _sha(path)
        red, red_tail = _run(m["test"])
        path.write_bytes(original)
        restored = _sha(path)
        green, green_tail = _run(m["test"])
        passed = (not red) and green and restored == before
        ok_all = ok_all and passed
        record = {"id": m["id"], "title": m["title"], "file": m["file"],
                  "sha_before": before, "sha_mutated": mutated_sha,
                  "sha_restored": restored, "bytes_restored": restored == before,
                  "test": m["test"], "mutated_test_failed": not red,
                  "restored_test_passed": green,
                  "mutated_tail": red_tail, "restored_tail": green_tail,
                  "status": "OK" if passed else "UNEXPECTED"}
        receipt["mutations"].append(record)
        print(f"{record['id']} {record['status']:10s} {record['title']}")

    receipt["all_ok"] = ok_all
    receipt["bytes_restored_all"] = all(r.get("bytes_restored") for r in receipt["mutations"])
    (OUT / "countercheck.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"all_ok={ok_all} bytes_restored_all={receipt['bytes_restored_all']}")
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
