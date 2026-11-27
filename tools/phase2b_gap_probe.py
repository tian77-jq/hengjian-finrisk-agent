"""Phase 2B 缺口复现（修复前）。**只读样例 PDF，只写临时库。**

跑法：
    .venv/Scripts/python.exe tools/phase2b_gap_probe.py > docs/phase2b_gap_probe_before.txt

五类缺口全部用**当前真实入口或被测规则原文**跑出来，不做任何"预期值"假设：
1. `extract` 自己写了一条 ACCEPT 复核，来源是 `rule:phase2a`，并因此允许导出；
2. 内核返回 blocked 的计算被适配层记成 applied；
3. 人工确认后重复 `extract`，确认状态被降回 confirmed_rule；
4. 单季值合法等于累计值会被判错；
5. 只有一处披露也报告"跨表核验通过"。
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PDF = Path(r"D:\Financial Agent\ECV2026-财报核验风险线索Agent\data\601328_2026Q3.pdf")
PY = sys.executable
ENV = {**os.environ, "PYTHONPATH": str(ROOT / "src")}


def head(n: int, title: str) -> None:
    print(f"\n{'=' * 78}\n缺口 {n}：{title}\n{'=' * 78}")


def cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([PY, "-m", "finrisk.cli", *args], cwd=str(ROOT),
                          capture_output=True, text=True, env=ENV, timeout=600)


def main() -> int:
    assert PDF.exists(), PDF
    tmp = Path(tempfile.mkdtemp(prefix="finrisk-2b-probe-"))
    db = tmp / "probe.db"
    try:
        head(1, "extract 自动写 ACCEPT 复核，并把它当人工复核")
        r = cli("extract", str(PDF), "--db", str(db), "--out", str(tmp / "out"))
        print("$ python -m finrisk.cli extract <pdf> --db probe.db --out out")
        print(f"exit={r.returncode}")
        print((r.stdout or "").strip()[-700:])
        con = sqlite3.connect(db)
        con.row_factory = sqlite3.Row
        rows = con.execute("SELECT reviewer, decision, note FROM review").fetchall()
        print(f"\nreview 表 {len(rows)} 行：")
        for row in rows:
            print(f"  reviewer={row['reviewer']!r} decision={row['decision']!r}")
        print("→ 复核由 extract 自己产生，reviewer 是规则标签；"
              "导出判定却按它放行：")

        sys.path.insert(0, str(ROOT / "src"))
        from finrisk.service import Workspace
        from finrisk.enums import ReviewDecision

        ws = Workspace(db)
        try:
            tasks = ws.store.conn.execute("SELECT task_id FROM task").fetchall()
            tid = tasks[0]["task_id"]
            task = ws.store.tasks.get(tid)
            decision = ws.export_decision(task)
            print(f"  export.allowed={decision.allowed} included={len(decision.included)}")
            print(f"  claims: {[c.text for c in ws.store.claims.list(tid)]}")
        finally:
            ws.close()

        head(2, "内核返回 blocked 的计算被适配层记成 applied")
        from finrisk.extract import extract_report
        from finrisk.extract.persist import persist_report
        from finrisk.extract.verify import run_plan

        data = PDF.read_bytes()
        report = extract_report(data, file_name=PDF.name,
                                start=date(2026, 1, 1), end=date(2026, 9, 30))
        # 模拟"解析把同比读错"：把披露同比改成与两个收入都不相容的值
        report.by_code("revenue_yoy_disclosed").value = __import__("decimal").Decimal("20.00")
        db2 = tmp / "probe2.db"
        ws2 = Workspace(db2)
        try:
            t2 = ws2.new_task(seed="probe-blocked")
            persisted = persist_report(ws2, t2, report)
            outcomes = run_plan(ws2, t2, persisted)
            for code, o in outcomes.items():
                if code != "SPEC-004":
                    continue
                calc = ws2.store.calcs.get(t2.task_id, o.calc_id)
                print(f"  内核实际状态：{calc.status.value}（reason={calc.reason}）")
                print(f"  适配层记录 ：{o.status}（detail={o.detail}）")
                print(f"  → {'BUG：' if o.status == 'applied' and calc.status.value != 'applied' else 'ok：'}"
                      "适配层状态与内核不一致")
            from finrisk.extract.verify import build_claim
            claim, why = build_claim(ws2, t2, outcomes)
            print(f"  build_claim → {claim.text if claim else why}")
            if claim is not None:
                refs = [r.ref_id for r in claim.refs]
                print(f"  线索引用的计算：{refs}")
                bad = [ws2.store.calcs.get(t2.task_id, r) for r in refs]
                print("  其中状态： " + ", ".join(c.status.value for c in bad))
        finally:
            ws2.close()

        head(3, "人工确认后重复 extract，确认状态被降回 confirmed_rule")
        db3 = tmp / "probe3.db"
        r3 = cli("extract", str(PDF), "--db", str(db3), "--out", str(tmp / "out3"))
        ws3 = Workspace(db3)
        try:
            tid3 = ws3.store.conn.execute("SELECT task_id FROM task").fetchone()["task_id"]
            t3 = ws3.store.tasks.get(tid3)
            code = "profit_ytd_2026"
            pf = ws3.store.conn.execute(
                "SELECT f.fact_id FROM fact f WHERE f.task_id=? AND f.field_code=?",
                (tid3, "net_profit_parent")).fetchone()
            fid = pf["fact_id"]
            rev = ws3.store.facts.effective(tid3, fid)
            print(f"  人工确认前：{rev.confirmation.value} (r{rev.revision_no})")
            ws3.confirm_fact(t3, rev, expected_version=ws3.store.tasks.version(tid3))
            rev2 = ws3.store.facts.effective(tid3, fid)
            print(f"  人工确认后：{rev2.confirmation.value} (r{rev2.revision_no})")
        finally:
            ws3.close()
        r3b = cli("extract", str(PDF), "--db", str(db3), "--out", str(tmp / "out3b"))
        ws3 = Workspace(db3)
        try:
            rev3 = ws3.store.facts.effective(tid3, fid)
            print(f"  重复 extract 后：{rev3.confirmation.value} (r{rev3.revision_no})")
            print(f"  → {'BUG：人工确认被规则确认覆盖' if rev3.confirmation.value != 'confirmed_human' else 'ok：保持人工确认'}")
            audit = ws3.store.conn.execute(
                "SELECT COUNT(*) FROM audit WHERE kind='fact_mutated'").fetchone()[0]
            print(f"  人工处理审计事件数：{audit}")
        finally:
            ws3.close()

        head(4, "单季值合法等于累计值被判错")
        from finrisk.extract import pipeline as P
        from finrisk.extract.spec import period_context
        ctx = period_context(date(2026, 1, 1), date(2026, 9, 30))
        q3 = report.by_code("revenue_q3_2026")
        ytd = report.by_code("revenue_ytd_2026")
        q3.value = ytd.value                      # 合法情形：两者恰好相等
        checks = P._cross_checks(report, [], ctx)
        for c in checks:
            if "单季" in c.name:
                print(f"  [{('PASS' if c.ok else 'FAIL')}] {c.name}：{c.detail}")
        bad = [c for c in checks if "单季值不等于累计值" in c.name and not c.ok]
        print(f"  → {'BUG：' if bad else 'ok：'}把「数值恰好不同」当成正确性的必要条件")

        head(5, "只有一处披露却报告跨表核验通过")
        from finrisk.pdf.objects import PdfDocument
        from finrisk.pdf.text import extract_page
        from finrisk.pdf.tables import find_tables
        doc = PdfDocument(data)
        p12 = find_tables(extract_page(doc, 11))
        checks = P._cross_checks(report, p12, ctx)
        for c in checks:
            if "跨表" in c.name:
                print(f"  [{('PASS' if c.ok else 'FAIL')}] {c.name}：{c.detail}")
        wide = [c for c in checks if "跨表一致" in c.name]
        print(f"  → {'BUG：只有第 12 页一处披露，仍判为跨表一致' if wide and wide[0].ok else 'ok：'}")
        print(f"  参与比较的表格：p12 共 {len(p12)} 张")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
