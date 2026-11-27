"""EVAL-061 变异反证：六道新防线撤掉后必须变红。

纪律同 EVAL-057：反证没触发 = 无法证明这道防线有效；
还原按 **SHA256 字节还原**；每组只撤一处、只打一条用例。

六组变异
--------
- M1 归档失败计数撤掉 → 不能再声称「失败可观测」
- M2 结构化上下文预算撤掉 → 截断只能靠中文文本猜
- M3 corpus-health 显式清单读失败改回 fail-open
- M4 复活用确证 0 引用的私有符号
- M5 运行记录的费用口径从 cost_unobserved 改成假数字
- M6 检索回执写失败改回静默吞

用法：python tools/countercheck_eval061.py
退出码：0 = 全部按预期；1 = 有一组不符合预期。
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "var" / "eval061"
PY = ROOT / ".venv" / "Scripts" / "python.exe"

CTX = "tests/unit/test_eval061_context.py"
RR = "tests/unit/test_eval061_runrecord.py"
RB = "tests/integration/test_eval061_robustness.py"

CONTEXT_BUDGET_BLOCK = '''            # 结构化上下文预算：把「发了多少轮、丢了多少轮」变成可断言的字段，
            # 而不是只写在 degraded 文本里。下游据此可判断指代是否可能落在被
            # 丢弃的轮次，从而选择澄清而非硬猜。fingerprint 覆盖本字段，保证
            # 「发出去的是什么」可事后证明。
            "context_budget": {
                "turns_total": len(self.recent_turns),
                "turns_sent": len(kept_turns),
                "turns_dropped": len(self.recent_turns) - len(kept_turns),
                "referable_total": len(self.referable),
                "referable_sent": len(visible),
                "referable_dropped": len(self.referable) - len(visible),
                "truncated": bool(log),
                "truncation_count": len(log),
            },
'''

MUTATIONS = [
    {
        "id": "M1",
        "title": "撤销归档失败计数（回到静默吞）",
        "file": "src/finrisk/capability/session.py",
        "old": "            self._archive_failures += 1",
        "new": "            pass",
        "test": f"{CTX}::test_archive_failure_is_counted_not_silently_swallowed",
    },
    {
        "id": "M2",
        "title": "撤销结构化上下文预算字段",
        "file": "src/finrisk/intent.py",
        "old": CONTEXT_BUDGET_BLOCK,
        "new": "",
        "test": f"{CTX}::test_context_budget_distinguishes_turn_drop_from_text_truncation",
    },
    {
        "id": "M3",
        "title": "corpus-health 显式清单失败改回 fail-open",
        "file": "src/finrisk/cli.py",
        "old": ('                "note": "显式传入的清单无法读取，拒绝给出可能失真的健康结论",\n'
                '            }, ensure_ascii=False, indent=2))\n'
                '            return EXIT_DOMAIN'),
        "new": ('                "note": "显式传入的清单无法读取，拒绝给出可能失真的健康结论",\n'
                '            }, ensure_ascii=False, indent=2))\n'
                '            return EXIT_OK'),
        "test": (f"{RB}::test_corpus_health_fails_closed_on_unreadable_explicit_manifest"),
    },
    {
        "id": "M4",
        "title": "复活确证 0 引用的私有符号 _is_sha256",
        "file": "src/finrisk/devcorpus.py",
        "old": "@dataclass(frozen=True)\nclass BuildInputFile:",
        "new": ("def _is_sha256(s: str) -> bool:\n"
                "    return isinstance(s, str) and len(s) == 64 "
                "and all(c in \"0123456789abcdef\" for c in s)\n\n\n"
                "@dataclass(frozen=True)\nclass BuildInputFile:"),
        "test": f"{RB}::test_confirmed_dead_private_symbols_are_removed",
    },
    {
        "id": "M5",
        "title": "运行记录费用口径改成假数字",
        "file": "src/finrisk/runrecord.py",
        "old": '    cost_basis: str = "cost_unobserved"',
        "new": '    cost_basis: str = "0.0"',
        "test": f"{RR}::test_run_command_records_real_exit_timing_and_cost_basis",
    },
    {
        "id": "M6",
        "title": "检索回执写失败改回静默吞",
        "file": "src/finrisk/devretrieval.py",
        "old": '            receipt["receipt_write_error"] = err',
        "new": "            pass",
        "test": f"{RB}::test_retrieval_receipt_failures_are_recorded_not_swallowed",
    },
]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(test: str) -> tuple[bool, str]:
    env = dict(os.environ)
    env.pop("FINRISK_ROLE_JEV_PROXY", None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = str(ROOT / "src")
    base = Path(os.environ.get("TEMP", "/tmp")) / "pt-eval061-mut"
    proc = subprocess.run(
        [str(PY), "-m", "pytest", "-q", test, f"--basetemp={base}"],
        cwd=ROOT, capture_output=True, text=True, env=env, timeout=900,
    )
    lines = [ln for ln in (proc.stdout or "").strip().splitlines() if ln.strip()]
    return proc.returncode == 0, "\n".join(lines[-3:])


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    receipt = {"contract": "countercheck-v1", "eval": "EVAL-061", "mutations": []}
    ok_all = True
    for mutation in MUTATIONS:
        path = ROOT / mutation["file"]
        original = path.read_bytes()
        before = _sha(path)
        text = original.decode("utf-8")
        # 工程里既有 LF 也有 CRLF 文件：锚点必须按目标文件的真实换行符归一化，
        # 否则多行锚点会在第一行末尾就失配（EVAL-061 首跑踩过这个坑）。
        newline = "\r\n" if "\r\n" in text else "\n"
        old = mutation["old"].replace("\n", newline)
        new = mutation["new"].replace("\n", newline)
        if old not in text:
            ok_all = False
            receipt["mutations"].append({"id": mutation["id"],
                                         "title": mutation["title"],
                                         "file": mutation["file"],
                                         "status": "ANCHOR_MISSED"})
            print(f"{mutation['id']} ANCHOR_MISSED {mutation['title']}")
            continue
        path.write_bytes(text.replace(old, new, 1).encode("utf-8"))
        mutated_sha = _sha(path)
        try:
            red, red_tail = _run(mutation["test"])
        finally:
            # 即使测试超时/崩溃也必须把源文件按原始字节写回，绝不留下变异态。
            path.write_bytes(original)
        restored = _sha(path)
        green, green_tail = _run(mutation["test"])
        passed = (not red) and green and restored == before
        ok_all = ok_all and passed
        record = {
            "id": mutation["id"], "title": mutation["title"],
            "file": mutation["file"],
            "sha_before": before, "sha_mutated": mutated_sha,
            "sha_restored": restored, "bytes_restored": restored == before,
            "test": mutation["test"], "mutated_test_failed": not red,
            "restored_test_passed": green,
            "mutated_tail": red_tail, "restored_tail": green_tail,
            "status": "OK" if passed else "UNEXPECTED",
        }
        receipt["mutations"].append(record)
        print(f"{record['id']:4s} {record['status']:10s} {record['title']}")

    receipt["all_ok"] = ok_all
    receipt["bytes_restored_all"] = all(
        item.get("bytes_restored") for item in receipt["mutations"])
    (OUT / "countercheck.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"all_ok={ok_all} bytes_restored_all={receipt['bytes_restored_all']}")
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
