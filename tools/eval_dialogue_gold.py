"""多轮对话基准运行器：跑 `tests/fixtures/dialogue_gold_v1.jsonl`。

判定的是**代码裁定**是否符合设计（继承/覆盖/澄清/切任务），不是模型好坏。
每个 case 独立建一次 `Dialogue`，逐轮比对；任一断言不满足即该 case FAIL。

用法：
    python tools/eval_dialogue_gold.py            # 跑全部
    python tools/eval_dialogue_gold.py --verbose  # 打印每轮裁定
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finrisk.capability.dialogue import CONTRACT, Dialogue, Slots  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "dialogue_gold_v1.jsonl"


def load(path: Path) -> list[dict]:
    cases: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            cases.append(json.loads(line))
    return cases


def _check_turn(expect: dict, got: dict) -> list[str]:
    problems: list[str] = []
    if "action" in expect and got["action"] != expect["action"]:
        problems.append(f"action 期望 {expect['action']}，实际 {got['action']}")
    for key, want in (expect.get("effective") or {}).items():
        actual = got["effective"].get(key)
        if actual != want:
            problems.append(f"effective.{key} 期望 {want}，实际 {actual}")
    for key in expect.get("effective_absent") or ():
        if got["effective"].get(key) not in (None, [], ""):
            problems.append(f"effective.{key} 应被清空，实际 {got['effective'].get(key)}")
    if "changed" in expect and list(got["changed"]) != list(expect["changed"]):
        problems.append(f"changed 期望 {expect['changed']}，实际 {got['changed']}")
    clar = got.get("clarification") or {}
    if "clarification_slot" in expect and clar.get("slot") != expect["clarification_slot"]:
        problems.append(f"澄清槽 期望 {expect['clarification_slot']}，"
                        f"实际 {clar.get('slot')}")
    if "candidates_at_least" in expect:
        if len(clar.get("candidates") or ()) < expect["candidates_at_least"]:
            problems.append(f"候选数不足：期望 ≥{expect['candidates_at_least']}，"
                            f"实际 {len(clar.get('candidates') or ())}")
    if "metric_hits_include" in expect and expect["metric_hits_include"] not in got["metric_hits"]:
        problems.append(f"metric_hits 未包含 {expect['metric_hits_include']}："
                        f"{got['metric_hits']}")
    return problems


def run_case(case: dict, *, verbose: bool = False) -> dict:
    dialogue = Dialogue(task_id=case.get("task_id"))
    rows: list[dict] = []
    problems: list[str] = []
    for i, item in enumerate(case["script"]):
        slots = Slots(**(item.get("slots") or {}))
        turn = dialogue.turn(str(item.get("utterance") or ""), slots)
        rows.append(turn.as_dict())
        expect = (case.get("expect") or [])[i] if i < len(case.get("expect") or []) else {}
        for msg in _check_turn(expect, turn.as_dict()):
            problems.append(f"第 {i + 1} 轮：{msg}")
    if case.get("carry_over") is True and dialogue.carry_over() is None:
        problems.append("期望产出 carry_over（长记忆锚点），实际为 None")
    if case.get("carry_over") is False and dialogue.carry_over() is not None:
        problems.append("期望不产出 carry_over，实际产出了")
    return {"case_id": case["case_id"], "category": case.get("category"),
            "ok": not problems, "problems": problems, "turns": rows}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--json", action="store_true", help="输出 JSON 汇总")
    args = ap.parse_args(argv)

    cases = load(FIXTURE)
    results = [run_case(c, verbose=args.verbose) for c in cases]
    passed = sum(1 for r in results if r["ok"])
    total_turns = sum(len(r["turns"]) for r in results)

    if args.json:
        print(json.dumps({"contract": CONTRACT, "cases": len(cases),
                          "passed": passed, "turns": total_turns,
                          "results": results}, ensure_ascii=False, indent=2))
    else:
        for r in results:
            mark = "PASS" if r["ok"] else "FAIL"
            print(f"[{mark}] {r['case_id']} ({r['category']})")
            for p in r["problems"]:
                print(f"       - {p}")
            if args.verbose:
                for t in r["turns"]:
                    print(f"       turn{t['seq']}: {t['action']} "
                          f"changed={t['changed']} effective={t['effective']}")
        print(f"\n{CONTRACT}: {passed}/{len(cases)} case 通过，{total_turns} 轮")
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    raise SystemExit(main())
