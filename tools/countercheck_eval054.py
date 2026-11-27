"""EVAL-054 变异反证：本体 / 多轮上下文 / 守界三层的每条修复，撤掉必须变红。

纪律（DEVELOPMENT_ACCEPTANCE_RULES）：
- 反证没触发 = 无法证明修复有效，不得写成有效；
- 还原按 **SHA256 字节还原**，不是再改一次字符串；
- 每步留回执（变异前后哈希、失败输出摘要）。

本轮的九组变异，每组只撤一处、只打一条用例：
- M1 子类兼容（同一节点既是 DisclosedFact 又当 NumericFact）
- M2 术语最长优先（「归母净利润」不被「净利润」切走）
- M3 歧义排除（长指标内部的短词不重复报歧义）
- M4 空输入澄清（BC-023 的代码级修复）
- M5 变更未给值澄清（不沉默沿用旧值）
- M6 换任务清槽（不把上一任务的主体带过去）
- M7 守界侧 NFKC（全角数字不漏扫）
- M8 否定语境不误伤（「不能保证」不算承诺）
- M9 空输入轮的 ok 判定（不许被当成可继续）

用法：python tools/countercheck_eval054.py
退出码：0 = 全部按预期；1 = 有一组不符合预期。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "var" / "eval054"
PY = ROOT / ".venv" / "Scripts" / "python.exe"

ONT = "tests/unit/test_eval054_ontology.py"
DLG = "tests/unit/test_eval054_dialogue.py"
GRD = "tests/unit/test_eval054_output_guard.py"

MUTATIONS = [
    {
        "id": "M1",
        "title": "撤销「子类兼容登记」（同一节点父子类重复登记直接报错）",
        "file": "src/finrisk/ontology/instances.py",
        "old": "                if ONTOLOGY.is_a(old.concept, concept):\n"
               "                    concept = old.concept\n"
               "                elif ONTOLOGY.is_a(concept, old.concept):\n"
               "                    pass",
        "new": "                if False:\n"
               "                    concept = old.concept\n"
               "                elif False:\n"
               "                    pass",
        "test": f"{ONT}::test_graph_subclass_registration_is_compatible",
    },
    {
        "id": "M2",
        "title": "撤销「术语最长优先」（退回字典序，「归母净利润」被切走）",
        "file": "src/finrisk/ontology/terms.py",
        "old": "_SURFACES: tuple[str, ...] = tuple(sorted(_INDEX, key=lambda s: (-len(s), s)))",
        "new": "_SURFACES: tuple[str, ...] = tuple(sorted(_INDEX))",
        "test": f"{ONT}::test_longest_match_wins_across_metrics",
    },
    {
        "id": "M3",
        "title": "撤销「歧义位置排除」（长指标内部的短词重复报歧义）",
        "file": "src/finrisk/ontology/terms.py",
        "old": "            if any(not (end <= s or pos >= e) for s, e in covered):\n"
               "                start = pos + 1\n"
               "                continue\n"
               "            o_start, o_end = orig_index[pos], orig_index[end - 1] + 1",
        "new": "            if False:\n"
               "                start = pos + 1\n"
               "                continue\n"
               "            o_start, o_end = orig_index[pos], orig_index[end - 1] + 1",
        "test": f"{ONT}::test_ambiguous_not_reported_inside_longer_metric",
    },
    {
        "id": "M4",
        "title": "撤销「空输入澄清」（空消息重新直接往下走）",
        "file": "src/finrisk/capability/dialogue.py",
        "old": "        if not text and not given.non_empty():",
        "new": "        if False and not text and not given.non_empty():",
        "test": f"{DLG}::test_empty_input_clarifies_instead_of_explaining",
    },
    {
        "id": "M5",
        "title": "撤销「变更未给值必须澄清」（沉默沿用旧值）",
        "file": "src/finrisk/capability/dialogue.py",
        "old": "        if chg and not given.non_empty():",
        "new": "        if False and chg and not given.non_empty():",
        "test": f"{DLG}::test_change_marker_without_value_clarifies",
    },
    {
        "id": "M6",
        "title": "撤销「换任务清槽」（把上一任务的主体带过去）",
        "file": "src/finrisk/capability/dialogue.py",
        "old": "        if switched:",
        "new": "        if False and switched:",
        "test": f"{DLG}::test_switch_task_clears_task_scoped_slots",
    },
    {
        "id": "M7",
        "title": "撤销「守界侧 NFKC 归一」（全角数字整段漏扫）",
        "file": "src/finrisk/output_guard.py",
        "old": "    body = unicodedata.normalize(\"NFKC\", raw)",
        "new": "    body = raw",
        "test": f"{GRD}::test_fullwidth_number_is_normalized_before_scan",
    },
    {
        "id": "M8",
        "title": "撤销「否定语境排除」（「不能保证」被当成承诺）",
        "file": "src/finrisk/output_guard.py",
        "old": "    return any(neg in window for neg in NEGATION_PREFIXES)",
        "new": "    return False",
        "test": f"{GRD}::test_negated_promise_is_not_flagged",
    },
    {
        "id": "M9",
        "title": "撤销「空输入轮的 ok 判定」（空输入被当成可继续）",
        "file": "src/finrisk/capability/dialogue.py",
        "old": "        return self.action not in (\"clarify\", \"empty_input\")",
        "new": "        return self.action != \"clarify\"",
        "test": f"{DLG}::test_empty_input_clarifies_instead_of_explaining",
    },
]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(test: str) -> tuple[bool, str]:
    env = dict(os.environ)
    env.pop("FINRISK_ROLE_JEV_PROXY", None)
    env["PYTHONIOENCODING"] = "utf-8"
    base = Path(os.environ.get("TEMP", "/tmp")) / "pt-eval054-mut"
    proc = subprocess.run([str(PY), "-m", "pytest", "-q", test, f"--basetemp={base}"],
                          cwd=ROOT, capture_output=True, text=True, env=env, timeout=900)
    lines = [ln for ln in (proc.stdout or "").strip().splitlines() if ln.strip()]
    tail = "\n".join(lines[-3:])
    return proc.returncode == 0, tail


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    receipt = {"contract": "countercheck-v1", "eval": "EVAL-054", "mutations": []}
    ok_all = True
    for m in MUTATIONS:
        path = ROOT / m["file"]
        original = path.read_bytes()
        before = _sha(path)
        text = original.decode("utf-8")
        if m["old"] not in text:
            record = {"id": m["id"], "title": m["title"], "status": "ANCHOR_MISSED",
                      "file": m["file"]}
            ok_all = False
            receipt["mutations"].append(record)
            print(f"{m['id']} ANCHOR_MISSED {m['title']}")
            continue
        mutated = text.replace(m["old"], m["new"], 1)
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
