"""要抽哪些字段：只写"在哪儿、哪一列"，**不写金额**。

`Want.anchor` 是原文行标签；`period` 指向任务期间派生出的语义期间键；
`requires` 是"同一张表还必须有哪些列"，用来防止把单季和累计混在一起取。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from ..enums import PeriodType
from ..pdf.tables import Period


@dataclass(frozen=True)
class Want:
    code: str                       # 抽取结果里的标识
    field_code: str                 # 事实语义键里的 field_code
    label: str                      # 中文说明（报告用）
    anchor: str                     # 行标签锚点
    period: str                     # 期间键，见 period_context
    kind: str = "value"             # value | yoy
    requires: tuple[tuple[str, str], ...] = ()   # 同表必须存在的其它列


def _quarter_start(end: date) -> date:
    month = ((end.month - 1) // 3) * 3 + 1
    return date(end.year, month, 1)


def _shift_year(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:              # 2 月 29 日
        return d.replace(year=d.year + years, day=28)


def period_context(start: date, end: date) -> dict[str, Period]:
    """由任务期间派生语义期间；不写死任何年份。"""
    current_ytd = Period(start, end, PeriodType.DURATION_YTD)
    prior_ytd = Period(_shift_year(start, -1), _shift_year(end, -1), PeriodType.DURATION_YTD)
    return {
        "current_ytd": current_ytd,
        "prior_ytd": prior_ytd,
        "current_q": Period(_quarter_start(end), end, PeriodType.DURATION_Q),
        "prior_q": Period(_quarter_start(_shift_year(end, -1)),
                          _shift_year(end, -1), PeriodType.DURATION_Q),
        "current_end": Period(end, end, PeriodType.INSTANT),
        "prior_year_end": Period(date(end.year - 1, 12, 31), date(end.year - 1, 12, 31),
                                 PeriodType.INSTANT),
    }


# 九项核心输入 + 每股收益（独立单位，用来验证"单位不同不算冲突"）
# + 资产总额增减(%)（本期新增：把"是否与披露增幅一致"从重算成功里分出来）
#
# requires 的语义是"同表还必须有哪些列"，用来防串列。**不能**要求"必须有单季列"：
# 半年报天生只有"1-6月"累计列，没有单季列，那样做会把正常的半年报判成缺数据。
# 单季/累计的区分由 `Column.period` 的精确 key（含 period type）保证，
# requires 只负责"同表确有可对照的另一期间列"。
_PAIR_PRIOR = (("prior_ytd", "value"),)          # 本期累计列旁边要有上期累计列
_PAIR_CURRENT = (("current_ytd", "value"),)      # 上期累计列旁边要有本期累计列
_Q_NEEDS_YTD = (("current_ytd", "value"), ("prior_ytd", "value"))
# 单季必须与"本期累计 + 上期累计"同表：只要求累计同表时，会把只有本期列的
# 摘要表抢走单季值，导致单季和累计来自不同表（A/C 的三季报"主要会计数据"摘要
# 只有本期列，完整利润表才有上期列）。
_ASSET_TABLE = (("current_end", "value"), ("prior_year_end", "value"))
WANTS: tuple[Want, ...] = (
    Want("revenue_ytd_2026", "revenue", "营业收入（年初至期末累计）",
         "营业收入", "current_ytd", requires=_PAIR_PRIOR),
    Want("revenue_ytd_2025", "revenue", "营业收入（上年同期累计，原文直接披露）",
         "营业收入", "prior_ytd", requires=_PAIR_CURRENT),
    Want("revenue_q3_2026", "revenue", "营业收入（本报告期单季）",
         "营业收入", "current_q", requires=_Q_NEEDS_YTD),
    Want("revenue_yoy_disclosed", "revenue_yoy", "营业收入同比增减（披露值）",
         "营业收入", "current_ytd", kind="yoy"),
    Want("profit_ytd_2026", "net_profit_parent", "净利润（归属于母公司股东）",
         "净利润", "current_ytd"),
    Want("profit_deducted_ytd_2026", "net_profit_parent_deducted",
         "扣除非经常性损益的净利润（归属于母公司股东）",
         "扣除非经常性损益的净利润", "current_ytd"),
    Want("ocf_ytd_2026", "ocf", "经营活动产生的现金流量净额",
         "经营活动产生的现金流量净额", "current_ytd"),
    Want("assets_end_2026", "total_assets", "资产总额（期末）",
         "资产总额", "current_end"),
    Want("assets_begin_2026", "total_assets", "资产总额（上年末）",
         "资产总额", "prior_year_end"),
    Want("assets_yoy_disclosed", "total_assets_yoy", "资产总额增减（披露值）",
         "资产总额", "current_end", kind="yoy", requires=_ASSET_TABLE),
    Want("eps_ytd_2026", "basic_eps", "基本每股收益（归属于母公司普通股股东）",
         "基本每股收益", "current_ytd"),
)
