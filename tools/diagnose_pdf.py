"""只读诊断：把 PDF 每页抽到的文本与表格情况打印出来。

用途：定位"抽取失败"到底发生在哪一层——文字层没抽到、抽到但锚点不匹配、
还是表格结构没识别。**不修改任何数据、不写库、不产报告。**

用法：
    python tools/diagnose_pdf.py <pdf> [--pages 1-12] [--grep 营业收入]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finrisk.pdf.objects import PdfDocument          # noqa: E402
from finrisk.pdf.text import extract_page            # noqa: E402
from finrisk.pdf.tables import find_tables           # noqa: E402


def parse_pages(spec: str, total: int) -> list[int]:
    out: list[int] = []
    for chunk in spec.split(","):
        chunk = chunk.strip()
        if "-" in chunk:
            a, b = chunk.split("-", 1)
            out.extend(range(int(a), int(b) + 1))
        elif chunk:
            out.append(int(chunk))
    return [p for p in out if 1 <= p <= total]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("--pages", default="")
    ap.add_argument("--grep", default="")
    ap.add_argument("--show", action="store_true", help="打印每页文本")
    args = ap.parse_args()

    data = Path(args.pdf).read_bytes()
    doc = PdfDocument(data)
    total = len(doc.pages)
    print(f"file={Path(args.pdf).name} bytes={len(data)} pages={total}")

    pages = parse_pages(args.pages, total) if args.pages else list(range(1, total + 1))
    hit_pages: list[int] = []
    for pno in pages:
        page = extract_page(doc, pno - 1)
        text = page.text
        tables = find_tables(page)
        n_glyph = len(page.glyphs)
        n_line = len(page.lines)
        print(f"--- page {pno}: glyphs={n_glyph} lines={n_line} "
              f"tables={len(tables)} unmapped={page.unmapped} images={page.images} "
              f"chars={len(text)}")
        if args.grep and args.grep in text:
            hit_pages.append(pno)
        if args.show:
            print(text)
    if args.grep:
        print(f"\ngrep={args.grep!r} hit_pages={hit_pages}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
