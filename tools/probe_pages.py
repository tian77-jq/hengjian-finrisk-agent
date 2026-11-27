"""只读探针：全文档关键词定位（页号 + 行文本 + 分段坐标）。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from finrisk.pdf.objects import PdfDocument  # noqa: E402
from finrisk.pdf.text import extract_page  # noqa: E402

PDF = Path(r"D:\Financial Agent\ECV2026-财报核验风险线索Agent\data\601328_2026Q3.pdf")
KEYS = ["主要会计数据", "营业收入", "每股收益", "总资产", "归属于母公司股东",
        "经营活动产生的现金流量净额", "加权平均净资产收益率"]


def main() -> int:
    doc = PdfDocument(PDF.read_bytes())
    hits: dict[str, list[int]] = {k: [] for k in KEYS}
    for idx in range(len(doc.pages)):
        page = extract_page(doc, idx)
        for k in KEYS:
            if k in page.text:
                hits[k].append(idx + 1)
    for k, v in hits.items():
        print(f"{k}: pages {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
