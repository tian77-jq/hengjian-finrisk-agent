"""容差：公式、边界、符号。拒绝"固定 0.01"这类散落常量。"""
from decimal import Decimal

import pytest

from finrisk.calc.specs import UNDEFINED, half_unit, propagated
from finrisk.errors import InvalidInput


def test_half_unit_value_and_symbol():
    tol = half_unit(2)
    assert tol.value == Decimal("0.005")
    assert tol.comparison == "<"
    assert tol.kind == "half_unit"
    assert "0.5 × 10^(-2)" in tol.basis


def test_half_unit_boundary_is_not_accepted():
    tol = half_unit(2)
    assert tol.accepts(Decimal("0.0049")) is True
    assert tol.accepts(Decimal("0.005")) is False
    assert tol.accepts(Decimal("-0.0049")) is True


def test_propagated_magnitude_for_sample():
    tol = propagated(Decimal("215653"), Decimal("8.02"))
    assert tol.kind == "derived_propagated"
    assert round(tol.value, 2) == Decimal("9.24")


def test_propagated_at_minus_100_raises():
    with pytest.raises(InvalidInput):
        propagated(Decimal("100"), Decimal("-100"))


def test_undefined_never_accepts():
    assert UNDEFINED.accepts(Decimal("0")) is False
    assert UNDEFINED.value is None


def test_tolerance_serializes_basis():
    d = half_unit(2).to_dict()
    assert d["kind"] == "half_unit"
    assert d["value"] == "0.005"
    assert d["comparison"] == "<"
    assert d["decimals"] == 2


def test_relative_tolerance_not_used_for_sample_specs():
    """确认样例规格没有引入未定义的通用阈值。"""
    from finrisk.calc.specs import SPECS
    assert all(s.code != "SPEC-999" for s in SPECS.values())
