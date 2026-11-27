"""数字引用分类：合法放行、无来源拦截、不同格式语义一致。"""
from decimal import Decimal

import pytest

from finrisk.numrefs import classify_numbers


def test_allowed_fact_and_calc_numbers_pass():
    scan = classify_numbers("营业收入 215,653 百万元，经营现金流为净利润的 2.8633 倍",
                            allowed_values={Decimal("215653"), Decimal("2.8633")})
    assert scan.ok
    assert "215653" in {v.replace(",", "") for v in scan.matched}


def test_unsourced_business_number_flagged():
    scan = classify_numbers("毛利率为 45.3%，高于同业", allowed_values={Decimal("215653")})
    assert not scan.ok
    assert "45.3" in scan.unsourced


def test_metadata_and_codes_pass():
    # Phase 4B：六位代码必须有输入元数据依据，不再无条件当元数据放行。
    scan = classify_numbers("601328 于 2026-09-30 披露，见第 12 页",
                            allowed_values=set(), allowed_codes={"601328"})
    assert scan.ok
    assert "601328" in scan.metadata
    assert "2026-09-30" in scan.metadata


def test_bare_six_digit_number_is_not_silently_treated_as_a_code():
    scan = classify_numbers("无来源业务数值 123456", allowed_values=set())
    assert not scan.ok
    assert "123456" in scan.unsourced
    assert "123456" not in scan.metadata


def test_code_context_still_allows_a_six_digit_code():
    scan = classify_numbers("证券代码 600000 披露于本期", allowed_values=set())
    assert scan.ok
    assert "600000" in scan.metadata


def test_chinese_adjacent_number_is_no_longer_missed():
    scan = classify_numbers("本期为215653元，指标增长888.88个百分点",
                            allowed_values=set())
    assert "215653" in scan.unsourced
    assert "888.88" in scan.unsourced


def test_chinese_adjacent_number_with_source_passes():
    scan = classify_numbers("本期为215653元",
                            allowed_values={Decimal("215653")})
    assert scan.ok
    assert "215653" in scan.matched


def test_different_format_same_value_is_allowed():
    scan = classify_numbers("本期 215653 百万元", allowed_values={Decimal("215653")})
    assert scan.ok


def test_same_number_wrong_context_is_not_detectable_by_scanner():
    """扫描器只判"有没有来源"，不判"主体/期间是否对"——这是 L4 的职责。"""
    scan = classify_numbers("资产总额 16,476,080 百万元", allowed_values={Decimal("16476080")})
    assert scan.ok


def test_empty_text():
    scan = classify_numbers("", allowed_values=set())
    assert scan.ok and scan.matched == () and scan.unsourced == ()


# --------------------------------------------------------------------------- #
# 中文期间简写：真实季报草稿常用「2026年1-9月」，不应把 2026/1/9 逐个
# 判成无来源业务数值（2026-11-07 真实 HY4/DeepSeek 联调复现）。
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("phrase", [
    "2026年1-9月", "2026年1至9月", "2026年9月",
    "2026年1月1日至2026年9月30日",
])
def test_chinese_period_shorthand_is_metadata(phrase):
    scan = classify_numbers("本任务关注" + phrase + "的披露记录", allowed_values=set())
    assert scan.ok, (phrase, scan.unsourced)


def test_unsourced_business_number_next_to_date_shorthand_still_rejected():
    scan = classify_numbers("2026年1-9月毛利率为 45.3%", allowed_values=set())
    assert not scan.ok
    assert "45.3" in scan.unsourced
