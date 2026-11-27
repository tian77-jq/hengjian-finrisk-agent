"""只读探针：验证文本层能否把第 12 页还原成可读中文。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from finrisk.pdf.objects import PdfDocument  # noqa: E402
from finrisk.pdf.text import extract_page  # noqa: E402

PDF = Path(r"D:\Financial Agent\ECV2026-财报核验风险线索Agent\data\601328_2026Q3.pdf")


def main() -> int:
    doc = PdfDocument(PDF.read_bytes())
    for idx in (11,):
        page = extract_page(doc, idx)
        print(f"page {idx + 1}: {page.width}x{page.height} glyphs={len(page.glyphs)} "
              f"lines={len(page.lines)} unmapped={page.unmapped} unknown={page.unknown_ops}")
        for ln in page.lines[:70]:
            print(f"  y={ln.y:7.2f} x0={ln.x0:6.1f} size={ln.size:5.2f} | {ln.text}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
