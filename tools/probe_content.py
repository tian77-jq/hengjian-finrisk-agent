"""只读探针：看第 12 页内容流的操作符分布与字体映射覆盖度。"""
from __future__ import annotations

import collections
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from finrisk.pdf.fonts import load_font_map  # noqa: E402
from finrisk.pdf.objects import Name, PdfDocument, PdfString, Stream  # noqa: E402

PDF = Path(r"D:\Financial Agent\ECV2026-财报核验风险线索Agent\data\601328_2026Q3.pdf")

TOKEN = re.compile(rb"/([^\s/\[\]<>()%]+)|(\[)|(\])|(<<)|(>>)|<([0-9A-Fa-f\s]*)>|(\()|(\))|(-?\d*\.?\d+)|([A-Za-z'\"*][A-Za-z0-9'\"*]*)")


def main() -> int:
    data = PDF.read_bytes()
    doc = PdfDocument(data)
    res = doc.page_resources(11)
    fonts = doc.resolve(res.get("Font")) or {}
    for name, ref in fonts.items():
        fm = load_font_map(doc, ref)
        print(f"font {name} -> ref {ref} two_byte={fm.two_byte} cmap={len(fm.cmap)} base={fm.base_encoding}")

    raw = doc.page_text_bytes(11)
    ops = collections.Counter()
    for m in TOKEN.finditer(raw):
        if m.group(10):
            ops[m.group(10).decode("latin-1")] += 1
    print("ops:", dict(ops.most_common(30)))

    # 取一段原始内容看看
    print("---- first 1200 bytes of content ----")
    print(raw[:1200].decode("latin-1"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
