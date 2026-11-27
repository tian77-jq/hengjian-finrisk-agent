"""报告期推断：从文档标题确定任务期间，**不默认、不猜**。

修前实测缺陷（BC-010）：
    `cli._extract` 把任务期间写死为 `2026-01-01..2026-09-30`。
    后果：只有恰好是 2026 年三季报的文档能抽全；同一发行人的 2026 半年报
    只能蒙中 `prior_year_end`(2025-12-31) 那一列，2025 年三季报一个字段都
    抽不到 → 端到端"完整抽取 1/3"。

设计边界（与项目纪律一致）：
- 只读文档标题区（前 `SCAN_PAGES` 页），不在正文里搜——正文会引用历史年份；
- 只接受**完整、明确**的期间表达（"2026年第三季度报告"），不接受"报告期"
  这类空指代，也不从文件名猜；
- 出现两个及以上**互相冲突**的期间 → 报错，不取"最常见"的那个；
- 一个都没找到 → 报错，不回退到硬编码默认值。

标题与内容的交叉校验留在调用方（`cli._extract`），本模块只负责"标题说了什么"。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Sequence

SCAN_PAGES = 3

# 长的写在前面，避免 "第三季度报告" 被 "三季度" 抢先匹配到错位
_KIND_PAT = r"(第一季度|第三季度|半年度|三季度|年度)"
_TITLE = re.compile(r"(20\d{2})\s*年\s*" + _KIND_PAT + r"\s*报告")

# kind → (归一化名, 期末月日)
_KINDS: dict[str, tuple[str, int, int]] = {
    "第一季度": ("q1", 3, 31),
    "三季度": ("q3", 9, 30),
    "第三季度": ("q3", 9, 30),
    "半年度": ("h1", 6, 30),
    "年度": ("annual", 12, 31),
}


class ReportPeriodError(Exception):
    """无法唯一确定报告期。调用方必须据此中止，不得使用默认期间。"""


@dataclass(frozen=True)
class ReportPeriod:
    year: int
    kind: str                 # q1 | h1 | q3 | annual
    start: date
    end: date
    evidence: str             # 命中的原文片段，写进报告留痕

    @property
    def label(self) -> str:
        return {"q1": "第一季度", "h1": "半年度",
                "q3": "第三季度", "annual": "年度"}[self.kind]

    def as_dict(self) -> dict:
        return {"year": self.year, "kind": self.kind, "label": self.label,
                "start": self.start.isoformat(), "end": self.end.isoformat(),
                "evidence": self.evidence}


def infer_report_period(page_texts: Sequence[str]) -> ReportPeriod:
    """从标题区文本推断报告期；唯一、明确才返回，否则抛 ReportPeriodError。"""
    found: dict[tuple[int, str], ReportPeriod] = {}
    scanned = list(page_texts)[:SCAN_PAGES]
    if not scanned:
        raise ReportPeriodError("文档没有可读页面，无法确定报告期")

    for text in scanned:
        for m in _TITLE.finditer(text or ""):
            year = int(m.group(1))
            kind, month, day = _KINDS[m.group(2)]
            key = (year, kind)
            if key in found:
                continue
            found[key] = ReportPeriod(
                year=year, kind=kind,
                start=date(year, 1, 1), end=date(year, month, day),
                evidence=m.group(0).replace("\n", " ").strip())

    if not found:
        raise ReportPeriodError(
            f"前 {len(scanned)} 页标题区未找到「YYYY年第X季度/半年度/年度报告」形式的"
            "期间表达，拒绝使用默认期间")
    if len(found) > 1:
        items = "；".join(f"{p.year}年{p.label}（{p.evidence}）"
                         for p in sorted(found.values(), key=lambda p: p.end))
        raise ReportPeriodError(f"标题区出现互相冲突的报告期：{items}")
    return next(iter(found.values()))


def cross_check(period: ReportPeriod, table_period_ends: Sequence[date]) -> str | None:
    """标题期必须被至少一个表列期间佐证。返回不一致原因，一致则 None。

    只要求"有一个列期间落在标题期末"，不要求全部一致——同一份财报会同时
    披露期末余额（instant）与年初至今累计（ytd），二者都应指向同一期末。
    """
    if not table_period_ends:
        return "未识别到任何带期间的表格列，标题期间缺少内容佐证"
    if period.end in set(table_period_ends):
        return None
    near = sorted({d.isoformat() for d in table_period_ends})[:6]
    return (f"标题推断期末 {period.end.isoformat()} 未出现在任何表列期间中"
            f"（表列期间样本：{near}）")
