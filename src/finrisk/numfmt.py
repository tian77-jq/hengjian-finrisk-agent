"""数值规范化：披露字面量 → Decimal + 单位。

设计约束（见 docs/CalcSpec.md §2）：
- 只用 Decimal，float 直接拒绝；
- 断列数字（表格抽取典型产物）**只在可唯一还原时**修复，并置 repaired 标记；
- 禁止"删掉所有空格"这类通用手段；
- 无法唯一还原 → AmbiguousNumber，交人工，不猜。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, getcontext

from .enums import MONEY_UNITS, UnitCode
from .errors import (AmbiguousNumber, EmptyNumber, MissingValue,
                     NumberParseError, UnitMismatch, UnsupportedNumberForm)

getcontext().prec = 28

UNIT_SCALE: dict[UnitCode, Decimal] = {
    UnitCode.CNY: Decimal(1),
    UnitCode.CNY_THOUSAND: Decimal(10) ** 3,
    UnitCode.CNY_MM: Decimal(10) ** 6,
    UnitCode.CNY_100MM: Decimal(10) ** 8,
}

UNIT_LABEL: dict[UnitCode, str] = {
    UnitCode.CNY: "元",
    UnitCode.CNY_THOUSAND: "千元",
    UnitCode.CNY_MM: "百万元",
    UnitCode.CNY_100MM: "亿元",
    UnitCode.CNY_PER_SHARE: "元/股",
    UnitCode.PCT: "%",
    UnitCode.PP: "个百分点",
    UnitCode.TIMES: "倍",
}

MISSING_MARKERS = frozenset({"-", "—", "–", "/", "不适用", "无", "N/A", "n/a", "NA"})
SUPERSCRIPT = "⁰¹²³⁴⁵⁶⁷⁸⁹"

_PLAIN = re.compile(r"^\d+(\.\d+)?$")
_GROUPED = re.compile(r"^\d{1,3}(,\d{3})+(\.\d+)?$")
_REPAIRABLE = re.compile(r"^[\d\s,.\-]+$")


@dataclass(frozen=True, slots=True)
class ParsedNumber:
    value: Decimal
    unit: UnitCode | None
    repaired: bool
    flags: tuple[str, ...] = ()

    @property
    def is_ratio(self) -> bool:
        return self.unit in (UnitCode.PCT, UnitCode.PP, UnitCode.TIMES)


def family(unit: UnitCode) -> str:
    if unit in MONEY_UNITS:
        return "money"
    if unit == UnitCode.CNY_PER_SHARE:
        return "per_share"
    return "ratio"


def parse_disclosed(text: str | None, *, default_unit: UnitCode | None = None) -> ParsedNumber:
    """解析披露字面量。调用方必须提供 default_unit 或让文本自带单位后缀。"""
    if isinstance(text, (float, bool)):
        raise UnsupportedNumberForm("禁止 float/bool 进入数值路径；请传原文或 Decimal 字符串")
    if text is None:
        raise EmptyNumber("空值")
    s = (text.replace("\u00a0", " ").replace("\u3000", " ")).strip()
    if not s:
        raise EmptyNumber("空值")
    if s in MISSING_MARKERS:
        raise MissingValue(f"披露为缺失标记：{s!r}")

    flags: list[str] = []
    unit: UnitCode | None = default_unit

    if s.endswith("%") or s.endswith("％"):
        unit = UnitCode.PCT
        s = s[:-1].strip()
        flags.append("unit_from_text")
    elif s.endswith("个百分点"):
        unit = UnitCode.PP
        s = s[: -len("个百分点")].strip()
        flags.append("unit_from_text")
    elif s.endswith("元/股"):
        unit = UnitCode.CNY_PER_SHARE
        s = s[: -len("元/股")].strip()
        flags.append("unit_from_text")
    elif s.endswith("倍"):
        unit = UnitCode.TIMES
        s = s[:-1].strip()
        flags.append("unit_from_text")

    # 脚注上标：允许剥离，但只认上标字符，不认普通数字
    if len(s) > 1 and s[-1] in SUPERSCRIPT:
        s = s[:-1].strip()
        flags.append("footnote_stripped")

    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative = True
        s = s[1:-1].strip()
        flags.append("parentheses_negative")
    elif s.endswith("-"):
        negative = True
        s = s[:-1].strip()
        flags.append("trailing_minus")
    elif s.startswith("-"):
        negative = True
        s = s[1:].strip()
        flags.append("leading_minus")

    repaired = False
    if _GROUPED.match(s) or _PLAIN.match(s):
        cleaned = s.replace(",", "")
    elif " " in s or s.endswith(",") or s.endswith("."):
        cleaned, repair_flags = _repair(s)
        repaired = True
        flags.extend(repair_flags)
    else:
        raise NumberParseError(f"无法解析的数值：{text!r}")

    try:
        value = Decimal(cleaned)
    except InvalidOperation as exc:  # pragma: no cover - 防御
        raise NumberParseError(f"无法解析的数值：{text!r}") from exc

    if negative:
        value = -abs(value)
    return ParsedNumber(value=value, unit=unit, repaired=repaired, flags=tuple(flags))


def _repair(s: str) -> tuple[str, list[str]]:
    """修复断列数字。仅接受可唯一还原的形态，否则抛 AmbiguousNumber。"""
    if not _REPAIRABLE.match(s):
        raise NumberParseError(f"含非数字字符：{s!r}")

    trailing = None
    if s.endswith(",") or s.endswith("."):
        trailing = s[-1]
        s = s[:-1].strip()

    groups = s.split()
    if len(groups) < 2 or not all(g.isdigit() for g in groups):
        raise AmbiguousNumber(f"分组不是纯数字，无法唯一还原：{s!r}")

    def thousand_like(gs: list[str]) -> bool:
        return (1 <= len(gs[0]) <= 3) and all(len(g) == 3 for g in gs[1:])

    if trailing == ",":
        if thousand_like(groups):
            return "".join(groups), ["repaired_thousands"]
        raise AmbiguousNumber(f"逗号结尾但分组不符千分位：{s!r}")

    if trailing == ".":
        # 末尾多余的小数点：可能是被打散的小数，也可能是被打散的千分位
        if len(groups) >= 2 and len(groups[-1]) in (1, 2) and len(groups) == 2 \
                and len(groups[0]) <= 3:
            return f"{groups[0]}.{groups[-1]}", ["repaired_decimal"]
        if thousand_like(groups) and len(groups[-1]) == 3:
            return "".join(groups), ["repaired_thousands"]
        raise AmbiguousNumber(f"小数点位置无法判定：{s!r}")

    if thousand_like(groups):
        return "".join(groups), ["repaired_thousands_inferred"]
    raise AmbiguousNumber(f"空格分组无法唯一还原：{s!r}")


def to_base(value: Decimal, unit: UnitCode) -> Decimal:
    """金额换算到元；非金额单位拒绝。"""
    if unit not in MONEY_UNITS:
        raise UnitMismatch(f"{unit} 不是金额单位，不能换算到元")
    return value * UNIT_SCALE[unit]


def convert(value: Decimal, frm: UnitCode, to: UnitCode) -> Decimal:
    if frm == to:
        return value
    if family(frm) != "money" or family(to) != "money":
        raise UnitMismatch(f"{frm} 与 {to} 不属于同类单位，禁止换算")
    return to_base(value, frm) / UNIT_SCALE[to]


def quantize(value: Decimal, decimals: int) -> Decimal:
    q = Decimal(1).scaleb(-decimals)
    return value.quantize(q, rounding=ROUND_HALF_UP)


def format_amount(value: Decimal, unit: UnitCode) -> str:
    if unit in MONEY_UNITS:
        return f"{value:,.2f} {UNIT_LABEL[unit]}"
    if unit == UnitCode.PCT:
        return f"{value}%"
    if unit == UnitCode.PP:
        return f"{value} 个百分点"
    if unit == UnitCode.TIMES:
        return f"{value} 倍"
    return f"{value} {UNIT_LABEL.get(unit, unit)}"
