"""数值规范化：解析、修复、单位、精度。"""
from decimal import Decimal

import pytest

from finrisk.enums import UnitCode
from finrisk.errors import (AmbiguousNumber, EmptyNumber, MissingValue,
                            NumberParseError, UnsupportedNumberForm, UnitMismatch)
from finrisk.numfmt import convert, format_amount, parse_disclosed, quantize, to_base


def test_plain_integer():
    p = parse_disclosed("215653", default_unit=UnitCode.CNY_MM)
    assert p.value == Decimal("215653")
    assert p.repaired is False


def test_thousands_separator():
    p = parse_disclosed("16,476,080", default_unit=UnitCode.CNY_MM)
    assert p.value == Decimal("16476080")


def test_parentheses_negative():
    p = parse_disclosed("(55,795)", default_unit=UnitCode.CNY_MM)
    assert p.value == Decimal("-55795")
    assert "parentheses_negative" in p.flags


def test_trailing_minus():
    p = parse_disclosed("55,795-", default_unit=UnitCode.CNY_MM)
    assert p.value == Decimal("-55795")


def test_percent_suffix_sets_unit():
    p = parse_disclosed("8.02%")
    assert p.value == Decimal("8.02")
    assert p.unit is UnitCode.PCT


def test_percentage_point_is_not_percent():
    p = parse_disclosed("0.59 个百分点")
    assert p.unit is UnitCode.PP
    assert p.value == Decimal("0.59")


def test_missing_marker_raises_missing_value():
    with pytest.raises(MissingValue):
        parse_disclosed("不适用")


def test_empty_raises():
    with pytest.raises(EmptyNumber):
        parse_disclosed("   ")


def test_float_rejected():
    with pytest.raises(UnsupportedNumberForm):
        parse_disclosed(215653.0)


def test_superscript_footnote_stripped():
    p = parse_disclosed("0.79 ²", default_unit=UnitCode.CNY_PER_SHARE)
    assert p.value == Decimal("0.79")
    assert "footnote_stripped" in p.flags


def test_repair_broken_thousands_from_table():
    """find_tables() 的真实产物：'73 310 ,' → 73310，且标记 repaired。"""
    p = parse_disclosed("73 310 ,", default_unit=UnitCode.CNY_MM)
    assert p.value == Decimal("73310")
    assert p.repaired is True
    assert "repaired_thousands" in p.flags


def test_repair_broken_decimal_from_table():
    p = parse_disclosed("10 61 .", default_unit=UnitCode.PCT)
    assert p.value == Decimal("10.61")
    assert "repaired_decimal" in p.flags


def test_ambiguous_grouping_rejected():
    with pytest.raises(AmbiguousNumber):
        parse_disclosed("1 2 3 4", default_unit=UnitCode.CNY_MM)


def test_non_numeric_rejected():
    with pytest.raises(NumberParseError):
        parse_disclosed("营业收入")


def test_money_conversion_roundtrip():
    v = Decimal("215653")
    assert convert(convert(v, UnitCode.CNY_MM, UnitCode.CNY), UnitCode.CNY, UnitCode.CNY_MM) == v


def test_money_to_base():
    assert to_base(Decimal("215653"), UnitCode.CNY_MM) == Decimal("215653000000")


def test_money_vs_per_share_incompatible():
    with pytest.raises(UnitMismatch):
        convert(Decimal("0.79"), UnitCode.CNY_PER_SHARE, UnitCode.CNY)


def test_pct_vs_pp_incompatible():
    with pytest.raises(UnitMismatch):
        convert(Decimal("8.02"), UnitCode.PCT, UnitCode.PP)


def test_quantize_half_up():
    assert quantize(Decimal("0.7685"), 3) == Decimal("0.769")
    assert quantize(Decimal("2.86325"), 4) == Decimal("2.8633")


def test_format_amount():
    assert format_amount(Decimal("215653"), UnitCode.CNY_MM) == "215,653.00 百万元"
    assert format_amount(Decimal("8.02"), UnitCode.PCT) == "8.02%"
