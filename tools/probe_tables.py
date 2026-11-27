"""只读探针：看表格识别结果（列带、表头语义、行与单元格）。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from finrisk.pdf.objects import PdfDocument  # noqa: E402
from finrisk.pdf.tables import find_tables, find_unit_caption  # noqa: E402
from finrisk.pdf.text import extract_page  # noqa: E402

PDF = Path(r"D:\Financial Agent\ECV2026-财报核验风险线索Agent\data\601328_2026Q3.pdf")


def dump(idx: int) -> None:
    doc = PdfDocument(PDF.read_bytes())
    page = extract_page(doc, idx)
    cap_unit, cap_text = find_unit_caption(page)
    print(f"===== page {idx + 1} 单位说明={cap_text!r} -> {cap_unit} =====")
    tables = find_tables(page)
    print(f"tables={len(tables)}")
    for t in tables:
        print(f"-- 表 y={t.y_top:.1f}..{t.y_bottom:.1f} 列={len(t.columns)} "
              f"行={len(t.rows)} 单位={t.unit} 基准={t.basis_text}")
        for c in t.columns:
            print(f"   col{c.index} band=[{c.x0:.1f},{c.x1:.1f}] kind={c.kind} "
                  f"period={c.period.key if c.period else None} audit={c.audit} "
                  f"hdr={c.header_text[:46]!r}")
        for r in t.rows:
            cells = " | ".join(f"{c.index}:{r.cells.get(c.index, '')}" for c in t.columns)
            print(f"   y={r.y:7.2f} L={r.block_lines} {r.label[:26]!r:30s} {cells}")
        if t.problems:
            print("   problems:", t.problems)


if __name__ == "__main__":
    pages = [int(a) - 1 for a in sys.argv[1:]] or [1, 11]
    for idx in pages:
        dump(idx)
