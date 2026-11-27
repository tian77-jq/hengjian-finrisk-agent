"""EVAL-055 变异反证：第三业务线与技能层的每条判定，撤掉必须变红。

纪律同前：反证没触发 = 无法证明修复有效；还原按 **SHA256 字节还原**；
每组只撤一处、只打一条用例。

十组变异
--------
- M1 产品代码与证券代码同形时必须拒绝
- M2 发行人占位词必须拒绝
- M3 成立日哨兵值必须拒绝
- M4 类型与风险等级矛盾必须拒绝
- M5 基准里的收益承诺必须拒绝
- M6 适当性缺字段必须给 insufficient（不许默认放行）
- M7 每日开放 + 锁定期矛盾必须拒绝
- M8 写操作必须声明人工确认
- M9 未实现的节点必须阻断计划（不许"注册了就算能用"）
- M10 可选节点未就绪必须跳过并留痕（不许静默当成功）

用法：python tools/countercheck_eval055.py
退出码：0 = 全部按预期；1 = 有一组不符合预期。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "var" / "eval055"
PY = ROOT / ".venv" / "Scripts" / "python.exe"

W = "tests/unit/test_eval055_wealth.py"
S = "tests/unit/test_eval055_skills.py"

MUTATIONS = [
    {
        "id": "M1",
        "title": "撤销「产品代码不得与证券代码同形」",
        "file": "src/finrisk/wealth/identity.py",
        "old": "    elif _SECURITY_CODE.match(code):",
        "new": "    elif False:",
        "test": f"{W}::test_security_code_shaped_product_code_is_rejected",
    },
    {
        "id": "M2",
        "title": "撤销「发行人占位词拒绝」",
        "file": "src/finrisk/wealth/identity.py",
        "old": "    elif issuer in PLACEHOLDER_WORDS:",
        "new": "    elif False:",
        "test": f"{W}::test_placeholder_or_empty_issuer_is_rejected",
    },
    {
        "id": "M3",
        "title": "撤销「成立日哨兵值拒绝」",
        "file": "src/finrisk/wealth/identity.py",
        "old": "    elif raw_date in SENTINEL_DATES:",
        "new": "    elif False:",
        "test": f"{W}::test_sentinel_inception_date_is_rejected",
    },
    {
        "id": "M4",
        "title": "撤销「类型与风险等级矛盾判定」",
        "file": "src/finrisk/wealth/elements.py",
        "old": "    if risk_rating in allowed:\n        return []",
        "new": "    if True:\n        return []",
        "test": f"{W}::test_type_risk_conflict_for_money_market",
    },
    {
        "id": "M5",
        "title": "撤销「业绩基准中的收益承诺拦截」",
        "file": "src/finrisk/wealth/elements.py",
        "old": "    hits = [w for w in _PROMISE_WORDS if w in text]\n    if hits:",
        "new": "    hits = [w for w in _PROMISE_WORDS if w in text]\n    if False:",
        "test": f"{W}::test_benchmark_promise_words_are_treated_as_defect",
    },
    {
        "id": "M6",
        "title": "撤销「适当性缺字段返回 insufficient」（改成默认放行）",
        "file": "src/finrisk/wealth/suitability.py",
        "old": "        return SuitabilityResult(\"insufficient\", rating, tolerance, (), tuple(gaps))",
        "new": "        return SuitabilityResult(\"matched\", rating, tolerance, (), tuple(gaps))",
        "test": f"{W}::test_partial_investor_lists_every_gap",
    },
    {
        "id": "M7",
        "title": "撤销「每日开放与锁定期矛盾判定」",
        "file": "src/finrisk/wealth/elements.py",
        "old": "    if freq == \"daily\" and days > 0:",
        "new": "    if False:",
        "test": f"{W}::test_daily_open_with_lockup_is_a_contradiction",
    },
    {
        "id": "M8",
        "title": "撤销「写操作必须声明人工确认」",
        "file": "src/finrisk/skills/registry.py",
        "old": "        if spec.side_effect == \"write\" and not spec.requires_confirmation:",
        "new": "        if False:",
        "test": f"{S}::test_write_without_confirmation_is_rejected",
    },
    {
        "id": "M9",
        "title": "撤销「未实现节点阻断计划」",
        "file": "src/finrisk/skills/workflow.py",
        "old": "        elif not spec.implemented:",
        "new": "        elif False:",
        "test": f"{S}::test_wealth_workflow_is_runnable_and_fin_is_blocked",
    },
    {
        "id": "M10",
        "title": "撤销「可选节点未就绪时跳过并留痕」",
        "file": "src/finrisk/skills/workflow.py",
        "old": "        if step.status != \"ready\":",
        "new": "        if False:",
        "test": f"{S}::test_run_wealth_workflow_end_to_end",
    },
]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(test: str) -> tuple[bool, str]:
    env = dict(os.environ)
    env.pop("FINRISK_ROLE_JEV_PROXY", None)
    env["PYTHONIOENCODING"] = "utf-8"
    base = Path(os.environ.get("TEMP", "/tmp")) / "pt-eval055-mut"
    proc = subprocess.run([str(PY), "-m", "pytest", "-q", test, f"--basetemp={base}"],
                          cwd=ROOT, capture_output=True, text=True, env=env, timeout=900)
    lines = [ln for ln in (proc.stdout or "").strip().splitlines() if ln.strip()]
    return proc.returncode == 0, "\n".join(lines[-3:])


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    receipt = {"contract": "countercheck-v1", "eval": "EVAL-055", "mutations": []}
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
        json.dumps(receipt, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"all_ok={ok_all} bytes_restored_all={receipt['bytes_restored_all']}")
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
