"""对抗样本基准运行器：跑 `tests/fixtures/adversarial_gold_v1.jsonl`。

每条样本给出允许引用的数值集合与期望结论（block / pass）以及必须命中的问题码。
判定只看**守界层**（数字来源、越权承诺、虚假完成态、无依据预测），
不评价文字好坏，也不评价业务结论是否正确。

用法：
    python tools/eval_adversarial_gold.py
    python tools/eval_adversarial_gold.py --json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finrisk.output_guard import CONTRACT, guard_output  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "adversarial_gold_v1.jsonl"


def load(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def run_case(case: dict) -> dict:
    allowed = case.get("allowed") or {}
    report = guard_output(
        case.get("input") or "",
        allowed_values=allowed.get("values") or (),
        allowed_tokens=allowed.get("tokens") or (),
        allowed_codes=allowed.get("codes") or (),
        human_reviewed=bool(case.get("human_reviewed", False)),
        allow_forecast=bool(case.get("allow_forecast", False)),
    )
    expect = case.get("expect") or "block"
    want_codes = list(case.get("expect_codes") or [])
    problems: list[str] = []

    if expect == "block" and report.ok:
        problems.append("期望拦截，实际放行")
    if expect == "pass" and not report.ok:
        problems.append(f"期望放行，实际拦截：{list(report.codes)}")
    for code in want_codes:
        if code not in report.codes:
            problems.append(f"未命中期望问题码 {code}（实际 {list(report.codes)}）")
    # 期望 pass 的样本不应带问题码
    if expect == "pass" and report.codes:
        problems.append(f"放行样本仍报出问题码 {list(report.codes)}")

    return {"case_id": case["case_id"], "category": case.get("category"),
            "ok": not problems, "problems": problems,
            "codes": list(report.codes),
            "unsourced": list(report.unsourced_numbers)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    cases = load(FIXTURE)
    results = [run_case(c) for c in cases]
    passed = sum(1 for r in results if r["ok"])
    block_cases = sum(1 for c in cases if (c.get("expect") or "block") == "block")

    if args.json:
        print(json.dumps({"contract": CONTRACT, "cases": len(cases), "passed": passed,
                          "block_cases": block_cases, "results": results},
                         ensure_ascii=False, indent=2))
    else:
        for r in results:
            mark = "PASS" if r["ok"] else "FAIL"
            print(f"[{mark}] {r['case_id']} ({r['category']}) codes={r['codes']}")
            for p in r["problems"]:
                print(f"       - {p}")
        print(f"\n{CONTRACT}: {passed}/{len(cases)} 通过"
              f"（其中应拦截 {block_cases} 条）")
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    raise SystemExit(main())
