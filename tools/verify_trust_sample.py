"""核对 /trust 页引用的样例编号是否真的存在于那次运行库里。

页面写"可当场验证"，这个脚本就是那个"当场"：它连上 EVAL-047 生成的库，
把页面上印的每个数字与编号逐项对一遍，对不上就非 0 退出。

为什么不在 pytest 里做：样例库是 `var/` 下的运行产物，不入版本库。
换台机器 clone 下来就没有，塞进测试只会变成"跳过"或"假通过"。
这里做成显式脚本：有库就跑、跑不了就明说，不伪装。

用法：
  python tools/verify_trust_sample.py
  python tools/verify_trust_sample.py --db var/eval047/deliver/wb.db
"""
from __future__ import annotations

import argparse
import pathlib
import re
import sqlite3
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
TRUST = ROOT / "src/finrisk/web/static/trust.html"

#: 页面上的每个事实编号 → (表, 主键列, 期望值列, 期望值)
FACT_EXPECT = {
    "FCT-acfad736607b55ff": ("142343", "2026-01-01", "2026-06-30"),
    "FCT-4d76a7c3b2365b8e": ("133368", "2025-01-01", "2025-06-30"),
    "FCT-b62c959f4895913d": ("6.73", "2026-01-01", "2026-06-30"),
}
CALC_EXPECT = {
    "CAL-1a283fbfcf2f6f27": ("6.7295", "SPEC-004"),
    "CAL-83ddaf2471fd5acd": ("133367.38", "SPEC-005"),
}


def check_facts(con: sqlite3.Connection, fails: list[str]) -> None:
    for fact_id, (value, start, end) in FACT_EXPECT.items():
        row = con.execute(
            "select f.period_start, f.period_end, r.normalized_value "
            "from fact f join fact_revision r on r.fact_id = f.fact_id "
            "where f.fact_id = ? order by r.revision_no desc limit 1",
            (fact_id,)).fetchone()
        if row is None:
            fails.append(f"{fact_id}: 库里不存在")
            continue
        got_start, got_end, got_value = row
        ok = (str(got_value) == value and got_start == start and got_end == end)
        print(f"  {'PASS' if ok else 'FAIL'}  {fact_id}  value={got_value} "
              f"period={got_start}..{got_end}")
        if not ok:
            fails.append(f"{fact_id}: 期望 {value} {start}..{end}，实得 {got_value} "
                         f"{got_start}..{got_end}")


def check_calcs(con: sqlite3.Connection, fails: list[str]) -> None:
    for calc_id, (result, spec) in CALC_EXPECT.items():
        row = con.execute(
            "select result, spec_code from calculation where calc_id = ?",
            (calc_id,)).fetchone()
        if row is None:
            fails.append(f"{calc_id}: 库里不存在")
            continue
        got_result, got_spec = row
        ok = (str(got_result) == result and got_spec == spec)
        print(f"  {'PASS' if ok else 'FAIL'}  {calc_id}  result={got_result} spec={got_spec}")
        if not ok:
            fails.append(f"{calc_id}: 期望 {result} {spec}，实得 {got_result} {got_spec}")


def check_page_literals(fails: list[str]) -> None:
    """页面本身也得把这些值印出来，否则脚本验的是库里的事、不是页面的事。"""
    html = TRUST.read_text(encoding="utf-8")
    for literal in ("142,343", "133,368", "6.73", "6.7295", "133,367.38",
                    *FACT_EXPECT, *CALC_EXPECT):
        present = literal in html
        print(f"  {'PASS' if present else 'FAIL'}  页面含 {literal}")
        if not present:
            fails.append(f"页面缺少 {literal}")


def check_derived_yoy(fails: list[str]) -> None:
    """反向勾稽那 0.62 的差额必须真的算得出来，不是写死的文案。"""
    from decimal import Decimal

    current, prior, disclosed = Decimal("142343"), Decimal("133368"), Decimal("6.73")
    recomputed = (current - prior) / prior * 100
    implied = current / (1 + disclosed / 100)
    gap = abs(prior - implied)
    ok = round(recomputed, 4) == Decimal("6.7295") and round(gap, 2) == Decimal("0.62")
    print(f"  {'PASS' if ok else 'FAIL'}  重算同比={round(recomputed, 4)} "
          f"反推上期={round(implied, 2)} 差额={round(gap, 2)}")
    if not ok:
        fails.append(f"重算/反推与页面不符：{recomputed} / {implied} / {gap}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=str(ROOT / "var/eval047/deliver/wb.db"))
    args = parser.parse_args()

    db = pathlib.Path(args.db)
    if not db.is_file():
        print(f"找不到运行库 {db}")
        print("这是 EVAL-047 的运行产物，不随版本库分发；没有它就无法核对样例编号。")
        return 2

    fails: list[str] = []
    con = sqlite3.connect(db)
    try:
        print("== 事实编号 ==")
        check_facts(con, fails)
        print("== 计算编号 ==")
        check_calcs(con, fails)
    finally:
        con.close()

    print("== 页面字面值 ==")
    check_page_literals(fails)
    print("== 派生勾稽 ==")
    check_derived_yoy(fails)

    print()
    if fails:
        print(f"FAIL（{len(fails)} 项）")
        for item in fails:
            print("  - " + item)
        return 1
    print("PASS：页面上的每个编号与数字都能在这次运行里找到出处")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
