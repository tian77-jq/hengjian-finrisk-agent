"""EVAL-047 变异反证：逐条撤掉本轮修复，验证对应用例真的会失败。

为什么要这个脚本：项目纪律要求"每个已解决的问题都要有有效变异反证"。
如果撤掉修复后测试仍然通过，说明那条断言根本没测到东西，修复等于没证明。

机制：改文件用**原始字节**写回，还原时也写原始字节，最后比对 SHA256，
确保工作树没有任何残留（no_MUTATED_residue）。

用法：
    python tools/countercheck_eval047.py            # 全量反证
    python tools/countercheck_eval047.py --list     # 只列变异点
"""
from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / ".venv" / "Scripts" / "python.exe"
if not PY.exists():                          # 非 venv 环境退回当前解释器
    PY = Path(sys.executable)

ENV = {**os.environ, "PYTHONPATH": str(ROOT / "src"),
       "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
ENV.pop("FINRISK_ROLE_JEV_PROXY", None)

E2E = "tests/integration/test_eval047_extraction_coverage.py"
UNIT_PERIOD = "tests/unit/test_report_period.py"
UNIT_TABLE = "tests/unit/test_table_period_parsing.py"


@dataclass(frozen=True)
class Mutation:
    mid: str
    bc: str
    title: str
    path: str
    old: str
    new: str
    test: tuple[str, ...]
    note: str


MUTATIONS: tuple[Mutation, ...] = (
    Mutation(
        "M1", "BC-010", "把报告期改回硬编码 2026Q3",
        "src/finrisk/cli.py",
        """    report = extract_report(data, file_name=pdf.name,
                            start=period.start, end=period.end)""",
        """    report = extract_report(data, file_name=pdf.name,
                            start=date(2026, 1, 1), end=date(2026, 9, 30))""",
        (E2E,),
        "期间来自常量而非标题时，2026H1 / 2025Q3 的期间断言必须失败",
    ),
    Mutation(
        "M2", "BC-011", "建任务时不传报告期（回到默认 2026Q3）",
        "src/finrisk/cli.py",
        """                task = ws.new_task(seed=args.seed, period_start=period.start,
                                   period_end=period.end,
                                   report_type=period.kind)""",
        """                task = ws.new_task(seed=args.seed)""",
        (E2E,),
        "任务期间与文档期间脱钩后，字段会落库但语义键对不上，结论数必须下降",
    ),
    Mutation(
        "M3", "BC-012", "去掉连字符月段解析（1-6月）",
        "src/finrisk/pdf/tables.py",
        """    rd = _RANGE_M_DASH.search(text)""",
        """    rd = None""",
        (UNIT_TABLE,),
        "半年报表头 '2026年1-6月' 解析不出期间，单测必须失败",
    ),
    Mutation(
        "M4", "BC-013", "标签边界退回 min(全部列)，被脚注伪列拉低",
        "src/finrisk/pdf/tables.py",
        """    solid = [c for c in table.columns if members.get(c.index, 0) >= 2]
    label_limit = min(c.x0 for c in (solid or table.columns)) - 8.0""",
        """    label_limit = min(c.x0 for c in table.columns) - 8.0""",
        (E2E, "-k", "2025Q3 and field_coverage"),
        "跨行标签首行被排除，2025Q3 的净利润/扣非净利润抽不到，字段数必须下降",
    ),
    Mutation(
        "M5", "BC-014", "同比列期间改回“左边最近”",
        "src/finrisk/pdf/tables.py",
        """            if col.kind == "yoy":
                base = _yoy_base(i)
                if base is not None:
                    col.period = base.period
                    col.note = f"yoy_base_col{base.index}"
                    continue""",
        """            if False:
                pass""",
        (E2E, "-k", "yoy_column_is_bound_to_current_period"),
        "同比列绑到上期列（2025H1），半年报主表的期间标注必须出错",
    ),
    Mutation(
        "M6", "BC-015", "跨表核对不排除分部表（回到旧口径）",
        "src/finrisk/extract/pipeline.py",
        """        same_period = [c for c in t.columns
                       if c.kind == "value" and c.period is not None
                       and c.period.key == ctx["current_ytd"].key]
        return len(same_period) <= 1""",
        """        return True""",
        (E2E, "-k", "2026H1 and field_coverage"),
        "分部表被当成另一种披露，营业收入被判冲突降级，2026H1 字段数必须下降",
    ),
    Mutation(
        "M7", "BC-016", "去掉“损益后→损益”的标签归一",
        "src/finrisk/pdf/tables.py",
        """    s = s.replace("损益后", "损益")""",
        """    s = s""",
        (E2E, "-k", "2026H1 and field_coverage"),
        "证监会口径的“损益后”写法匹配不上，2026H1 扣非净利润抽不到",
    ),
)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run_pytest(args: tuple[str, ...]) -> tuple[int, str]:
    proc = subprocess.run([str(PY), "-m", "pytest", *args, "-q", "--no-header",
                           "-p", "no:cacheprovider",
                           "--basetemp", str(ROOT / "var" / "pt-countercheck")],
                          cwd=str(ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=ENV, timeout=1200)
    tail = (proc.stdout or "")[-600:] + (proc.stderr or "")[-600:]
    return proc.returncode, tail


def check_no_residue(snapshot: dict[str, str]) -> list[str]:
    """用启动时的 SHA256 快照比当前工作树——比字符串 marker 更硬。"""
    bad = []
    for rel, before in snapshot.items():
        now = sha256((ROOT / rel).read_bytes())
        if now != before:
            bad.append(f"{rel}: {before[:12]} -> {now[:12]}")
    return bad


def locate(text: str, old: str) -> tuple[str, str | None]:
    """把锚点按目标文件的实际换行风格匹配。

    源码树里换行是混合的（多数 LF，部分 CRLF），多行锚点用 `\\n` 直接查找会
    全部落空，从而静默跳过变异——那种"反证通过"是假的。
    """
    for style in ("\n", "\r\n"):
        needle = old.replace("\n", style) if style != "\n" else old
        if needle in text:
            return needle, style
    return "", None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--only", default="")
    args = ap.parse_args()

    if args.list:
        for m in MUTATIONS:
            print(f"{m.mid}  {m.bc}  {m.title}")
        return 0

    todo = [m for m in MUTATIONS if not args.only or m.mid in args.only.split(",")]
    snapshot = {rel: sha256((ROOT / rel).read_bytes())
                for rel in sorted({m.path for m in MUTATIONS})}
    print("== 基线：变异前必须全绿 ==")
    rc, tail = run_pytest((E2E, UNIT_PERIOD, UNIT_TABLE))
    if rc != 0:
        print("基线不绿，反证无意义，中止：")
        print(tail)
        return 2
    print("基线 OK\n")

    touched: set[str] = set()
    rows: list[tuple[str, str, str, bool, str]] = []
    for m in todo:
        target = ROOT / m.path
        original = target.read_bytes()
        before = sha256(original)
        text = original.decode("utf-8")
        needle, style = locate(text, m.old)
        if style is None:
            rows.append((m.mid, m.bc, m.title, False, "锚点未命中（变异未生效）"))
            print(f"[{m.mid}] 锚点未命中，跳过")
            continue
        repl = m.new if style == "\n" else m.new.replace("\n", "\r\n")
        target.write_bytes(text.replace(needle, repl, 1).encode("utf-8"))
        touched.add(m.path)
        try:
            rc, tail = run_pytest(m.test)
        finally:
            target.write_bytes(original)
        after = sha256(target.read_bytes())
        restored = after == before
        effective = rc != 0
        rows.append((m.mid, m.bc, m.title, effective and restored,
                     f"rc={rc} 还原={'字节一致' if restored else '不一致!'}"))
        print(f"[{m.mid}] {m.bc} {m.title}: 测试退出码 {rc} "
              f"({'已变红 ✓' if effective else '仍绿 ✗'}), 还原 {after[:12]}")
        if not restored:
            print("  !!! 字节还原失败，立即中止")
            return 3

    print("\n== 汇总 ==")
    print(f"{'id':4} {'bc':8} {'有效':6} 说明")
    ok = True
    for mid, bc, title, good, detail in rows:
        print(f"{mid:4} {bc:8} {'是' if good else '否':6} {title} | {detail}")
        ok = ok and good

    residue = check_no_residue(snapshot)
    print("\nno_MUTATED_residue:", "PASS" if not residue else "FAIL")
    for r in residue:
        print("  ", r)

    rc, tail = run_pytest((E2E, UNIT_PERIOD, UNIT_TABLE))
    print("还原后基线:", "PASS" if rc == 0 else "FAIL")
    if rc != 0:
        print(tail)
    return 0 if (ok and not residue and rc == 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())
