"""EVAL-057 变异反证：三条新防线撤掉后必须变红。

纪律同前：反证没触发 = 无法证明这道防线有效；还原按 **SHA256 字节还原**；
每组只撤一处、只打一条用例。

十组变异
--------
- M1 表格粘连数字不许照抄成一串（必须标"已略"并照录原文）
- M2 摘录截断点不许落在数字中间
- M3 主体不符必须拒绝，不许拿别家的报表答
- M4 用户自带数字在片段里找不到时必须说"不能据此判断"
- M5 写手编数必须整段作废
- M6 交付决定必须是 approve
- M7 正式交付必须有人工复核
- M8 已有文件不许覆盖
- M9 澄清轮不许偷偷作答
- M10 归档恢复必须把生效槽装回去

用法：python tools/countercheck_eval057.py
退出码：0 = 全部按预期；1 = 有一组不符合预期。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "var" / "eval057"
PY = ROOT / ".venv" / "Scripts" / "python.exe"

G = "tests/unit/test_eval057_grounded.py"
Q = "tests/unit/test_eval057_quality.py"
D = "tests/unit/test_eval057_deliver.py"
S = "tests/unit/test_eval057_session_archive.py"

MUTATIONS = [
    {
        "id": "M1",
        "title": "撤销「表格粘连数字标为已略」",
        "file": "src/finrisk/grounded.py",
        "old": "    return any(len(group) != 3 for group in groups[1:])",
        "new": "    return False",
        "test": f"{G}::test_glued_table_numbers_are_marked_not_guessed",
    },
    {
        "id": "M2",
        "title": "撤销「摘录不许切断数字」",
        "file": "src/finrisk/grounded.py",
        "old": """        if re.match(r"[\\d,.]", tail_char) and re.match(r"[\\d,.]", next_char):
            cut = re.sub(r"[\\d,.]*$", "", cut)
        elif re.search(r"\\d$", cut) and re.match(r"\\d", next_char):
            cut = re.sub(r"\\d*$", "", cut)""",
        "new": "        pass",
        "test": f"{G}::test_excerpt_never_cuts_a_number_in_half",
    },
    {
        "id": "M3",
        "title": "撤销「主体不符就拒绝」",
        "file": "src/finrisk/grounded.py",
        "old": "    keep = [c for c in citations if name in (c.title + c.snippet)]",
        "new": "    keep = list(citations)",
        "test": f"{G}::test_entity_mismatch_refuses_instead_of_answering_another_company",
    },
    {
        "id": "M4",
        "title": "撤销「问题里的数字查不到来源要说清」",
        "file": "src/finrisk/grounded.py",
        "old": "    if not missing:\n        return []",
        "new": "    if True:\n        return []",
        "test": f"{G}::test_question_number_not_in_evidence_is_flagged_not_converted",
    },
    {
        "id": "M5",
        "title": "撤销「写手输出过审计才采用」",
        "file": "src/finrisk/grounded.py",
        "old": '            if result["ok"]:',
        "new": "            if True:",
        "test": f"{G}::test_writer_numbers_must_come_from_citations",
    },
    {
        "id": "M6",
        "title": "撤销「交付决定必须 approve」",
        "file": "src/finrisk/delivery.py",
        "old": '    if decision != "approve":',
        "new": "    if False:",
        "test": f"{D}::test_decision_must_be_approve",
    },
    {
        "id": "M7",
        "title": "撤销「正式交付要求人工复核」",
        "file": "src/finrisk/delivery.py",
        "old": '    if kind == "formal" and review.get("human_reviewed") is not True:',
        "new": "    if False:",
        "test": f"{D}::test_formal_requires_human_review",
    },
    {
        "id": "M8",
        "title": "撤销「不覆盖已有交付物」",
        "file": "src/finrisk/delivery.py",
        "old": '            with open(target, "x", encoding="utf-8", newline="\\n") as fh:',
        "new": '            with open(target, "w", encoding="utf-8", newline="\\n") as fh:',
        "test": f"{D}::test_existing_file_is_not_overwritten",
    },
    {
        "id": "M9",
        "title": "撤销「澄清轮不许作答」",
        "file": "src/finrisk/capability/dialogue_quality.py",
        "old": "        answered_anyway = bool(answer and _claims_of(answer))",
        "new": "        answered_anyway = False",
        "test": f"{Q}::test_clarify_turn_must_not_answer",
    },
    {
        "id": "M10",
        "title": "撤销「归档恢复装回生效槽」",
        "file": "src/finrisk/capability/dialogue.py",
        "old": "        self._effective = effective\n        self._task_id = effective.task_id",
        "new": "        self._task_id = effective.task_id",
        "test": f"{S}::test_new_process_restores_slots_and_continues_turn_numbering",
    },
]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(test: str) -> tuple[bool, str]:
    env = dict(os.environ)
    env.pop("FINRISK_ROLE_JEV_PROXY", None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = str(ROOT / "src")
    base = Path(os.environ.get("TEMP", "/tmp")) / "pt-eval057-mut"
    proc = subprocess.run([str(PY), "-m", "pytest", "-q", test, f"--basetemp={base}"],
                          cwd=ROOT, capture_output=True, text=True, env=env, timeout=900)
    lines = [ln for ln in (proc.stdout or "").strip().splitlines() if ln.strip()]
    return proc.returncode == 0, "\n".join(lines[-3:])


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    receipt = {"contract": "countercheck-v1", "eval": "EVAL-057", "mutations": []}
    ok_all = True
    for m in MUTATIONS:
        path = ROOT / m["file"]
        original = path.read_bytes()
        before = _sha(path)
        text = original.decode("utf-8")
        if m["old"] not in text:
            ok_all = False
            receipt["mutations"].append({"id": m["id"], "title": m["title"],
                                         "file": m["file"], "status": "ANCHOR_MISSED"})
            print(f"{m['id']} ANCHOR_MISSED {m['title']}")
            continue
        path.write_bytes(text.replace(m["old"], m["new"], 1).encode("utf-8"))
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
        print(f"{record['id']:4s} {record['status']:10s} {record['title']}")

    receipt["all_ok"] = ok_all
    receipt["bytes_restored_all"] = all(r.get("bytes_restored") for r in receipt["mutations"])
    (OUT / "countercheck.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"all_ok={ok_all} bytes_restored_all={receipt['bytes_restored_all']}")
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
