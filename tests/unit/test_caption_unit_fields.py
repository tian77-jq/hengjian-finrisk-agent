import pytest
from finrisk.enums import UnitCode
from finrisk.pdf.tables import caption_unit


@pytest.mark.parametrize("text", [
    "单位:百万元 币种:人民币 审计类型：未经审计",
    "币种：人民币 单位：百万元",
    "单位：人民币百万元",
])
def test_explicit_currency_and_scale(text):
    assert caption_unit(text) == UnitCode.CNY_MM


@pytest.mark.parametrize("text", ["单位:百万元 币种:美元", "单位:百万元", "百万元"])
def test_scale_does_not_imply_cny(text):
    assert caption_unit(text) is None
