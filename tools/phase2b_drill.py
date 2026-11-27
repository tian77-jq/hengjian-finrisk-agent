"""Phase 2B 演练：**从空的隔离库开始**，只用 CLI 走完复核与导出闭环。

跑法：
    .venv/Scripts/python.exe tools/phase2b_drill.py --keep

说明（必须原样引用，不要简称）：

- 人审动作由**自动化脚本**驱动，来源一律 `--source test`；
  报告里会标注"含测试事件，不构成真实人工验收"，演练不声称真实人工独立复核。
- 只读样例 PDF；只写临时目录（`--keep` 时保留并打印路径）。
- 不给任何"预期数值"：所有值都来自这一次抽取。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PDF = Path(r"D:\Financial Agent\ECV2026-财报核验风险线索Agent\data\601328_2026Q3.pdf")
ENV = {**os.environ, "PYTHONPATH": str(ROOT / "src"),
       "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}


def cli(*args) -> dict | list:
    proc = subprocess.run([sys.executable, "-m", "finrisk.cli", *[str(a) for a in args]],
                          cwd=str(ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=ENV, timeout=600)
    if proc.returncode != 0:
        raise SystemExit(f"命令失败({' '.join(map(str, args))}) rc={proc.returncode}\n"
                         f"{proc.stdout}\n{proc.stderr}")
    return json.loads(proc.stdout)


def step(n: int, title: str) -> None:
    print(f"\n{'=' * 76}\n第 {n} 步：{title}\n{'=' * 76}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true", help="保留工作目录")
    ap.add_argument("--out", default=None, help="把 md/json 另存到该目录")
    args = ap.parse_args()

    assert PDF.exists(), PDF
    work = Path(tempfile.mkdtemp(prefix="finrisk-2b-drill-"))
    db = work / "finrisk.db"
    print(f"隔离工作目录：{work}")
    print("任务只写在这个目录里；样例 PDF 只读。")

    try:
        step(1, "抽取 → 落库 → 规则检查 → 计算 → 待复核草稿")
        s = cli("extract", PDF, "--db", db, "--out", work / "out", "--json")
        print(f"  task_id={s['task_id']}  字段 {len(s['fields'])} 项，"
              f"全部 ok={all(f['status'] == 'ok' for f in s['fields'])}")
        calcs = {c["code"]: c["status"] for c in s["calculations"]}
        print(f"  6 个规格状态：{calcs}")
        print(f"  结论 {len(s['claims'])} 条，全部待复核；"
              f"本次产生人工复核事件 {s['review_events_created']} 条")

        step(2, "查看事实与证据（只读，不改状态）")
        facts = cli("facts", "--db", db, "--json")
        print(f"  事实 {len(facts)} 条；每条都带证据页码与原文片段")
        for f in facts[:3]:
            print(f"    {f['field_code']:<24}{f['period']['type']:<14}"
                  f"原文 `{f['raw_value_str']}` ← 第 {f['evidence']['page']} 页")

        step(3, "人工处理：确认 1 条、覆盖 1 条（演示原文保留）、拒绝 1 条")
        ver = cli("tasks", "--db", db, "--json")[0]["version"]
        rev_fact = next(f for f in facts if f["field_code"] == "revenue"
                        and f["period"]["type"] == "duration_ytd")
        cli("fact-confirm", "--db", db, "--fact", rev_fact["fact_id"],
            "--revision", rev_fact["current_revision"], "--confirm", "human",
            "--expect-version", ver, "--reviewer", "drill-script", "--json")
        print(f"  确认 {rev_fact['fact_id']} r{rev_fact['current_revision']} → confirmed_human")

        profit = next(f for f in facts if f["field_code"] == "net_profit_parent")
        ver = cli("tasks", "--db", db, "--json")[0]["version"]
        out = cli("fact-revise", "--db", db, "--fact", profit["fact_id"],
                  "--revision", profit["current_revision"], "--value", "90000",
                  "--reason", "演练：演示“人工写入一个原文没有的数”",
                  "--kind", "correction", "--expect-version", ver,
                  "--reviewer", "drill-script", "--json")
        print(f"  覆盖 → r{out['revision_no']} = {out['value']}；"
              f"原文仍为 {out['raw_value_str']}；标记 {out['flags']}")
        print(f"    失效计算 {len(out['invalidated_calcs'])} 个，"
              f"失效复核 {len(out['stale_reviews'])} 条")
        print("    → 该值原文里没有，因此这条链上的结论不能作为“原文已验证值”进正式报告")

        ver = cli("tasks", "--db", db, "--json")[0]["version"]
        q3 = next(f for f in facts if f["field_code"] == "revenue"
                  and f["period"]["type"] == "duration_q")
        cli("fact-reject", "--db", db, "--fact", q3["fact_id"],
            "--revision", q3["current_revision"], "--reason",
            "演练：该单元格口径存疑，本次不使用", "--expect-version", ver,
            "--reviewer", "drill-script", "--json")
        print(f"  拒绝 {q3['fact_id']}：保留修订与理由，下游计算与结论失效")

        step(4, "重算（按当前有效事实，不重新解析 PDF）")
        recalc = cli("recalc", "--db", db, "--json")
        print("  " + "；".join(f"{k}={v['status']}"
                              for k, v in ((c["code"], c) for c in recalc["calculations"])))
        for note in recalc["notes"]:
            print(f"  未生成：{note}")
        print(f"  {recalc['review_state_hint']}")

        step(5, "对结论作出复核（演练：来源标 test）")
        claims = cli("claims", "--db", db, "--json")["claims"]
        # 只接受"仅缺复核"的结论；带原文不一致等硬缺口的，接受也不该放行
        targets = [c for c in claims if c["review_state"] == "pending"
                   and all("复核" in r for r in c["publish_reasons"])]
        for claim in targets:
            ver = cli("tasks", "--db", db, "--json")[0]["version"]
            rv = cli("review", "--db", db, "--claim", claim["claim_id"],
                     "--decision", "accept", "--expect-version", ver,
                     "--expect-basis", claim["basis"], "--reviewer", "drill-script",
                     "--source", "test", "--note",
                     "演练脚本驱动，不是真实人工验收", "--json")
            print(f"  接受 {claim['metric_code']}：事件 {rv['review_id']} #{rv['seq']}，"
                  f"来源 {rv['source']}（测试事件）")
        skipped = [c["metric_code"] for c in claims
                   if c["review_state"] == "pending" and c not in targets]
        if skipped:
            print(f"  不接受（存在结构性缺口）：{skipped}")

        step(6, "导出诊断草稿（含待复核/排除项，明确非正式）")
        draft = cli("export", "--db", db, "--kind", "draft",
                    "--out", work / "reports", "--json")
        print(f"  草稿：纳入 {draft['included']} 条、排除 {draft['excluded']} 条")
        print(f"  {draft['markdown']}")

        step(7, "导出正式报告（只含通过统一门禁的结论）")
        formal = cli("export", "--db", db, "--kind", "formal",
                     "--out", work / "reports", "--json")
        print(f"  正式：纳入 {formal['included']} 条、排除 {formal['excluded']} 条；"
              f"复核来源 {formal['review_sources']}")
        print(f"  快照 {formal['snapshot_id']} v{formal['task_version']} "
              f"摘要 {formal['digest'][:16]}")
        print(f"  {formal['markdown']}")

        step(8, "历史产物与当前有效性")
        for row in cli("reports", "--db", db, "--json"):
            print(f"  {row['snapshot_id']}  {row['kind']:<7}{row['status']:<11}"
                  f"current={row['current']}  {row['why']}")

        payload = json.loads(Path(formal["json"]).read_text(encoding="utf-8"))
        print(f"\n  JSON 里的证据索引 {len(payload['evidence_index'])} 条；"
              f"计算明细 {len(payload['calculations'])} 条；"
              f"能力限制 {len(payload['capability_limits'])} 条")

        if args.out:
            dump = Path(args.out)
            dump.mkdir(parents=True, exist_ok=True)
            for src in (Path(draft["markdown"]), Path(draft["json"]),
                        Path(formal["markdown"]), Path(formal["json"])):
                shutil.copyfile(src, dump / f"sample_{src.name}")
            print(f"\n样例已另存：{dump}")
        print("\n结论：本地样例“抽取 → 人工处理 → 重算 → 复核 → 草稿/正式报告”闭环跑通；"
              "复核事件由脚本驱动（source=test），不构成真实人工验收。")
        return 0
    finally:
        if args.keep:
            print(f"\n保留工作目录：{work}")
        else:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
