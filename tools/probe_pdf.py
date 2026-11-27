"""只读探针：用真实季报验证 PDF 对象层与字体层是否够用。

不写库、不改文件，仅打印结构信息。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from finrisk.pdf.objects import PdfDocument, Ref, Stream  # noqa: E402

PDF = Path(r"D:\Financial Agent\ECV2026-财报核验风险线索Agent\data\601328_2026Q3.pdf")


def main() -> int:
    data = PDF.read_bytes()
    print(f"file={PDF.name} bytes={len(data)} head={data[:9]!r}")
    doc = PdfDocument(data)
    pages = doc.pages
    print(f"pages={len(pages)}")

    total_text = 0
    for i in range(len(pages)):
        raw = doc.page_text_bytes(i)
        total_text += len(raw)
        print(f"  page {i + 1}: content_bytes={len(raw)}")
    print(f"total_content_bytes={total_text}")

    res = doc.page_resources(11)  # 第 12 页
    fonts = res.get("Font") or {}
    print("page12 fonts:", {k: str(v) for k, v in fonts.items()})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
