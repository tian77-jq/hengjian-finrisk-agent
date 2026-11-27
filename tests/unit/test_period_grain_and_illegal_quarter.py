"""期间表达的两个「静默放行」回归：非法季度号、月粒度冒充累计期间。

两条都是**放过**型缺陷——错误表达不报错、反而判成 sourced，所以只测
"sourced 变 unsupported" 是不够的，必须同时钉住正例，防止修过头把合法
引用一起打死。

修前实测（构建 v3 期间口径数据集时的独立审计，见 D:/项目证据包/05-期间口径微调）：
- `2026年第五季度营业收入保持增长` → `[('2026年', 'sourced')]`
  `_P_QUARTER` 的季度号字符类只写 `[1-4一二三四]`，第五季度匹配不上季度，
  随后 `_P_YEAR` 把 `2026年` 当裸年度标识放行——非法季度被静默接受。
- `2026年9月` 在受信期间 `2026-01-01~2026-09-30` 下 → `sourced`
  月粒度走 `cover`，九月被九个月累计"覆盖"就算有来源，等于允许单月数字
  冒充累计口径。

修后口径：
- 季度号先全捕获、再校验 1-4，越界判 `invalid`，不得回退成裸年度；
- 月粒度引用要求受信期间**落在该月内**（`within`），不能被更长的期间覆盖。
"""
from __future__ import annotations

from datetime import date

import pytest

from finrisk.periods import TrustedPeriod, scan

P26 = TrustedPeriod(date(2026, 1, 1), date(2026, 9, 30), "task")
P26_HINT = "2026-01-01~2026-09-30"
PQ3 = TrustedPeriod(date(2026, 7, 1), date(2026, 9, 30), "task")
PQ3_HINT = "2026-07-01~2026-09-30"
PQ1 = TrustedPeriod(date(2026, 1, 1), date(2026, 3, 31), "task")
PQ1_HINT = "2026-01-01~2026-03-31"
PQ4 = TrustedPeriod(date(2026, 10, 1), date(2026, 12, 31), "task")
PQ4_HINT = "2026-10-01~2026-12-31"
SEP = TrustedPeriod(date(2026, 9, 1), date(2026, 9, 30), "task")
SEP_HINT = "2026-09-01~2026-09-30"


def _spans(text, periods, hint):
    return [(s.raw, s.status) for s in scan(text, periods=periods, period_hint=hint).spans]


# ---------------------------------------------------------------- 非法季度号 --

@pytest.mark.parametrize("text", [
    "2026年第五季度营业收入保持增长",
    "2026年第5季度营业收入保持增长",
    "2026年第九季度营业收入",
    "2026年第十三季度营业收入",
    "2026年第十季度营业收入",
])
def test_out_of_range_quarter_is_invalid_not_a_bare_year(text):
    """季度号越界必须判 invalid；关键是不能退化成 `2026年` 年度标识的 sourced。"""
    spans = _spans(text, [P26], P26_HINT)
    assert spans, text
    assert all(status == "invalid" for _, status in spans), spans
    # 跨度必须覆盖整个季度表达，而不是只剩「2026年」
    assert spans[0][0].startswith("2026年"), spans
    assert "季" in spans[0][0], spans


@pytest.mark.parametrize("text,periods,hint", [
    ("2026年第三季度（7-9月）经营情况见披露", [PQ3], PQ3_HINT),
    ("2026年第一季度营业收入保持增长", [PQ1], PQ1_HINT),
    ("2026年第4季度营业收入", [PQ4], PQ4_HINT),
])
def test_legal_quarter_still_matches(text, periods, hint):
    """正例：放宽季度号字符类后，1-4 的识别与判定不能改变。"""
    spans = _spans(text, periods, hint)
    assert [s for _, s in spans] == ["sourced"], spans


def test_quarter_months_mismatch_is_still_invalid():
    """括号里的月段与季度号矛盾，仍是 invalid（原有约束不能被改松）。"""
    spans = _spans("2026年第三季度（1-9月）经营情况", [PQ3], PQ3_HINT)
    assert [s for _, s in spans] == ["invalid"], spans


# -------------------------------------------------------------- 月粒度引用 --

@pytest.mark.parametrize("text", [
    "2026年9月营业收入为100万元",
    "2026年8月营业收入为100万元",
])
def test_month_quote_is_not_covered_by_a_longer_trusted_period(text):
    """月粒度引用不能被 1-9 月累计期间"覆盖"通过——那是在拿累计数充单月。"""
    spans = _spans(text, [P26], P26_HINT)
    assert [s for _, s in spans] == ["unsupported"], spans


def test_month_quote_sourced_when_trusted_period_is_that_month():
    """正例：受信期间本身就是该月时，引用该月必须 sourced。"""
    spans = _spans("2026年9月营业收入为100万元", [SEP], SEP_HINT)
    assert [s for _, s in spans] == ["sourced"], spans


def test_month_quote_inside_quarter_period_is_unsupported():
    """季度受信期间内的单月引用同样不成立：Q3 累计数不含单月分解。"""
    spans = _spans("2026年7月营业收入为100万元", [PQ3], PQ3_HINT)
    assert [s for _, s in spans] == ["unsupported"], spans


# ------------------------------------------------------------ 未受影响的路径 --

@pytest.mark.parametrize("text", [
    "2026年半年报口径说明",
    "2026年度经营情况",
])
def test_bare_year_identifier_still_sourced(text):
    """裸年度标识（无月、无季度）仍按年度放行，本次修复不触及这条路径。"""
    spans = _spans(text, [P26], P26_HINT)
    assert [s for _, s in spans] == ["sourced"], spans


def test_cumulative_month_span_still_sourced():
    """`2026年1-9月` 是月段（ym_span），与 `2026年9月` 是两条不同路径。"""
    spans = _spans("2026年1-9月累计收入", [P26], P26_HINT)
    assert [s for _, s in spans] == ["sourced"], spans
