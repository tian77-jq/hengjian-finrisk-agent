"""测试工艺门禁（TEST-CRAFT-v1）：一条命令判定"这轮测试算不算做完"。

四项机器判据（全部 exit 0 才算过）：
1. 三个基准集**逐条**通过（不是"跑了没报错"）；
2. 最近一次变异反证回执 `all_ok` 且 `bytes_restored_all`；
3. `cli manifest --check` 通过（改过 src/ 没重建清单 → 直接失败）；
4. 每个 `tests/fixtures/*.jsonl` 至少被一个测试或工具引用。

它**不**判：模型稳定性、意图准确率、语义等价、人工复核、上线就绪——
这些在 `Submission/04-Documentation/TEST-CRAFT-v1.md` 第六节明确列为"本工艺证不了"。

用法：
    python tools/test_craft_gate.py           # 人读
    python tools/test_craft_gate.py --json    # 机器读
退出码：0 = 四项全过；1 = 有项不过（逐项打印原因）。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

CONTRACT = "test-craft-gate-v1"
PY = ROOT / ".venv" / "Scripts" / "python.exe"


def latest_receipt() -> Path | None:
    """取**最新一轮**的反证回执（`var/evalNNN/` 按目录名排序取最大）。

    为什么不再写死 `eval054`：写死会让每轮都要改门禁本身，改门禁又得重跑门禁，
    等于"为了验证而验证"。按目录名排序取最新，既保持确定性，也不用动代码。
    """
    candidates = sorted((ROOT / "var").glob("eval*/countercheck.json"))
    return candidates[-1] if candidates else None


RECEIPT = latest_receipt() or (ROOT / "var" / "eval-missing" / "countercheck.json")

#: 本轮纳入门禁的基准集：`(名称, runner 模块名, fixture 名)`。
BENCHES: tuple[tuple[str, str, str], ...] = (
    ("dialogue", "eval_dialogue_gold", "dialogue_gold_v1.jsonl"),
    ("adversarial", "eval_adversarial_gold", "adversarial_gold_v1.jsonl"),
    # EVAL-068 起纳入：降级分档（空正文/超时/工具回答/工具次数）的裁定集。
    ("degradation", "eval_degradation_gold", "degradation_gold_v1.jsonl"),
)


def _bench_results() -> list[dict]:
    import importlib

    out: list[dict] = []
    for name, module_name, fixture in BENCHES:
        mod = importlib.import_module(module_name)
        cases = mod.load(mod.FIXTURE)
        rows = [mod.run_case(c) for c in cases]
        failed = [{"case_id": r["case_id"], "problems": r["problems"]}
                  for r in rows if not r["ok"]]
        out.append({"bench": name, "fixture": fixture, "cases": len(cases),
                    "passed": len(rows) - len(failed), "failed": failed})
    return out


def _countercheck() -> dict:
    if not RECEIPT.exists():
        return {"ok": False, "reason": f"缺少反证回执 {RECEIPT.relative_to(ROOT).as_posix()}"}
    try:
        data = json.loads(RECEIPT.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return {"ok": False, "reason": f"回执无法解析：{exc}"}
    ok = bool(data.get("all_ok")) and bool(data.get("bytes_restored_all"))
    bad = [m["id"] for m in data.get("mutations", [])
           if m.get("status") != "OK" or not m.get("bytes_restored")]
    return {"ok": ok, "mutations": len(data.get("mutations", [])),
            "unexpected": bad, "path": RECEIPT.relative_to(ROOT).as_posix(),
            "reason": "" if ok else "反证回执未全过（或字节未还原）"}


def _manifest() -> dict:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run([str(PY), "-m", "finrisk", "manifest", "--check"],
                          cwd=ROOT, capture_output=True, text=True, env=env, timeout=300)
    tail = "\n".join((proc.stdout or proc.stderr or "").strip().splitlines()[-4:])
    return {"ok": proc.returncode == 0, "exit": proc.returncode, "tail": tail}


def _fixtures_referenced() -> dict:
    fixtures = sorted((ROOT / "tests" / "fixtures").glob("*.jsonl"))
    sources = list((ROOT / "tests").rglob("*.py")) + list((ROOT / "tools").glob("*.py"))
    corpus = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in sources)
    missing = [f.name for f in fixtures if f.name not in corpus]
    return {"ok": not missing, "fixtures": len(fixtures), "unreferenced": missing}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    benches = _bench_results()
    bench_ok = all(b["passed"] == b["cases"] for b in benches)
    counter = _countercheck()
    manifest = _manifest()
    fixtures = _fixtures_referenced()

    checks = [
        {"name": "基准集逐条通过", "ok": bench_ok,
         "detail": "; ".join(f"{b['bench']} {b['passed']}/{b['cases']}" for b in benches)
                   + ("" if bench_ok else "；失败：" + json.dumps(
                       [b["failed"] for b in benches if b["failed"]], ensure_ascii=False))},
        {"name": "变异反证回执", "ok": counter["ok"],
         "detail": counter.get("reason") or
                   f"{counter.get('path')} 共 {counter.get('mutations')} 组全部有效"},
        {"name": "构建清单一致", "ok": manifest["ok"],
         "detail": manifest["tail"].replace("\n", " | ")},
        {"name": "基准集被引用", "ok": fixtures["ok"],
         "detail": f"{fixtures['fixtures']} 个 fixture"
                   + ("" if fixtures["ok"] else
                      f"；未被引用：{fixtures['unreferenced']}")},
    ]
    ok = all(c["ok"] for c in checks)

    if args.json:
        print(json.dumps({"contract": CONTRACT, "ok": ok, "checks": checks,
                          "benches": benches, "countercheck": counter},
                         ensure_ascii=False, indent=1))
    else:
        print(f"{CONTRACT}：{'PASS' if ok else 'FAIL'}")
        for c in checks:
            print(f"  [{'ok' if c['ok'] else 'NO'}] {c['name']} —— {c['detail']}")
        print("\n本门禁不判：模型稳定性 / 意图准确率 / 语义等价 / 人工复核 / 上线就绪。")
        print("这些在 TEST-CRAFT-v1 第六节列为「本工艺证不了」，不得据此写验收通过。")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
