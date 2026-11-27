"""术语归一与表述一致性（`fin-terms-v1`）。

问题
----
两个模型解释同一份财报，一个写「营收」、一个写「营业额」、一个写「营业收入」，
人看得出是一回事，代码看不出。下游如果按字符串比较，就会把同一条结论判成
三条不同结论；如果按"包含关系"糊弄过去，「营业收入」和「营业外收入」又会被
混成一个。这不是提示词能解决的——必须在**词表层**有唯一真相源。

本模块提供三层，且只有三层：

1. **指标受控词表**（`METRICS`）：每个指标一个规范名，别名只是检索/识别入口；
2. **归一**：把任意写法映射到规范名，最长匹配优先，位置不重叠；
3. **歧义显式化**（`AMBIGUOUS`）：真正多义的短词（「利润」「现金流」）
   不猜，返回候选集合让上层澄清——宁可多问一句，不给一个错答案。

一致性口径（对外必须原样说）
------------------------------
- 这是**词表级**一致，不是语义等价判定：没有登记的写法一律 `unknown`，
  跨语言（英文/拼音）与长句改写仍会失败。
- 词表里每一条都是手工核对的财报常用名，规模小、可逐条审阅。
- 它不判断数值对错，也不把两个不同指标合并成一个。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Iterable, Mapping

CONTRACT = "fin-terms-v1"

#: 全角→半角、去首尾空白；不删内部字符，避免把「营业收入」粘成别的词。
_WS = re.compile(r"\s+")


def fold(text: str) -> str:
    return _WS.sub("", unicodedata.normalize("NFKC", text or ""))


@dataclass(frozen=True, slots=True)
class Metric:
    """一个受控指标。

    `code` 是稳定标识（不随中文名变化）；`label` 是**唯一规范中文名**，
    对外解释、导出、跨模型对齐都用它。
    """

    code: str
    label: str
    aliases: tuple[str, ...]
    statement: str          # 归属报表概念码
    unit_hint: str          # money / pct / pp / times / per_share

    def as_dict(self) -> dict:
        return {"code": self.code, "label": self.label, "aliases": list(self.aliases),
                "statement": self.statement, "unit_hint": self.unit_hint}


# --------------------------------------------------------------------------- #
# 受控指标词表
# --------------------------------------------------------------------------- #
METRICS: tuple[Metric, ...] = (
    # 利润表
    Metric("MTR-REVENUE", "营业收入", ("营收", "营业额", "营业总收入", "收入合计"),
           "FIN:IncomeStatement", "money"),
    Metric("MTR-COST", "营业成本", ("营业总成本", "主营业务成本"),
           "FIN:IncomeStatement", "money"),
    Metric("MTR-GROSS-PROFIT", "毛利", ("毛利润",), "FIN:IncomeStatement", "money"),
    Metric("MTR-OPERATING-PROFIT", "营业利润", ("经营利润",),
           "FIN:IncomeStatement", "money"),
    Metric("MTR-TOTAL-PROFIT", "利润总额", ("税前利润",), "FIN:IncomeStatement", "money"),
    Metric("MTR-NET-PROFIT", "净利润", ("净利", "税后利润"), "FIN:IncomeStatement", "money"),
    Metric("MTR-NET-PROFIT-PARENT", "归母净利润", ("归属于母公司股东的净利润", "归母净利"),
           "FIN:IncomeStatement", "money"),
    Metric("MTR-RD-EXPENSE", "研发费用", ("研发支出",), "FIN:IncomeStatement", "money"),
    Metric("MTR-SELLING-EXPENSE", "销售费用", ("销售开支",),
           "FIN:IncomeStatement", "money"),
    Metric("MTR-ADMIN-EXPENSE", "管理费用", (), "FIN:IncomeStatement", "money"),
    Metric("MTR-FIN-EXPENSE", "财务费用", (), "FIN:IncomeStatement", "money"),
    # 资产负债表
    Metric("MTR-TOTAL-ASSETS", "总资产", ("资产总计", "资产总额"),
           "FIN:BalanceSheet", "money"),
    Metric("MTR-TOTAL-LIABILITIES", "总负债", ("负债合计", "负债总额"),
           "FIN:BalanceSheet", "money"),
    Metric("MTR-EQUITY", "所有者权益", ("股东权益", "净资产", "所有者权益合计"),
           "FIN:BalanceSheet", "money"),
    Metric("MTR-CASH", "货币资金", ("现金及现金等价物", "库存现金"),
           "FIN:BalanceSheet", "money"),
    Metric("MTR-AR", "应收账款", ("应收帐款",), "FIN:BalanceSheet", "money"),
    Metric("MTR-INVENTORY", "存货", ("库存",), "FIN:BalanceSheet", "money"),
    Metric("MTR-GOODWILL", "商誉", (), "FIN:BalanceSheet", "money"),
    Metric("MTR-SHORT-DEBT", "短期借款", ("短期负债",), "FIN:BalanceSheet", "money"),
    Metric("MTR-LONG-DEBT", "长期借款", ("长期负债",), "FIN:BalanceSheet", "money"),
    # 现金流量表
    Metric("MTR-OCF", "经营活动现金流量净额", ("经营活动产生的现金流量净额", "经营现金流"),
           "FIN:CashFlowStatement", "money"),
    Metric("MTR-ICF", "投资活动现金流量净额", ("投资活动产生的现金流量净额",),
           "FIN:CashFlowStatement", "money"),
    Metric("MTR-FCF", "筹资活动现金流量净额", ("筹资活动产生的现金流量净额",),
           "FIN:CashFlowStatement", "money"),
    # 比率
    Metric("MTR-DEBT-RATIO", "资产负债率", ("负债率",), "FIN:BalanceSheet", "pct"),
    Metric("MTR-GROSS-MARGIN", "毛利率", (), "FIN:IncomeStatement", "pct"),
    Metric("MTR-NET-MARGIN", "净利率", ("销售净利率",), "FIN:IncomeStatement", "pct"),
    Metric("MTR-ROE", "净资产收益率", ("ROE", "加权平均净资产收益率"),
           "FIN:IncomeStatement", "pct"),
    Metric("MTR-EPS-BASIC", "基本每股收益", ("每股收益", "EPS"),
           "FIN:IncomeStatement", "per_share"),
    # 银行专项
    Metric("MTR-NPL-RATIO", "不良贷款率", ("不良率",), "FIN:BalanceSheet", "pct"),
    Metric("MTR-PROVISION-COVER", "拨备覆盖率", ("拨备覆盖",), "FIN:BalanceSheet", "pct"),
    Metric("MTR-CAR", "资本充足率", ("资本充足",), "FIN:BalanceSheet", "pct"),
    Metric("MTR-NIM", "净息差", ("息差", "NIM"), "FIN:IncomeStatement", "pct"),
    Metric("MTR-NII", "利息净收入", ("利息净收益",), "FIN:IncomeStatement", "money"),
    Metric("MTR-FEE-INCOME", "手续费及佣金净收入", ("中间业务收入",),
           "FIN:IncomeStatement", "money"),
)

#: 真歧义短词：命中后**不猜**，把候选交给上层澄清。
#:
#: 为什么不给默认值：「利润」在利润表里至少有营业利润/利润总额/净利润三个
#: 合法所指，任选一个都会让用户以为产品"听懂了"，而实际答的是另一件事。
AMBIGUOUS: Mapping[str, tuple[str, ...]] = {
    "利润": ("MTR-OPERATING-PROFIT", "MTR-TOTAL-PROFIT", "MTR-NET-PROFIT"),
    "现金流": ("MTR-OCF", "MTR-ICF", "MTR-FCF"),
    "负债": ("MTR-TOTAL-LIABILITIES", "MTR-SHORT-DEBT", "MTR-LONG-DEBT"),
    "收益": ("MTR-NET-PROFIT", "MTR-EPS-BASIC"),
    "资产": ("MTR-TOTAL-ASSETS", "MTR-CASH", "MTR-AR", "MTR-INVENTORY"),
}


def _build_index() -> dict[str, str]:
    """surface（折叠后） → metric code。同一 surface 指向两个指标即视为词表错误。"""
    index: dict[str, str] = {}
    clash: dict[str, set[str]] = {}
    for m in METRICS:
        for surface in (m.label, *m.aliases):
            key = fold(surface)
            if not key:
                continue
            if key in index and index[key] != m.code:
                clash.setdefault(key, {index[key]}).add(m.code)
                continue
            index[key] = m.code
    if clash:
        detail = "；".join(f"{k} → {sorted(v)}" for k, v in sorted(clash.items()))
        raise ValueError(f"指标词表存在跨指标重名（必须只保留一个规范归属）：{detail}")
    return index


_INDEX: dict[str, str] = _build_index()
_BY_CODE: dict[str, Metric] = {m.code: m for m in METRICS}
#: 最长优先：先匹配长的 surface，避免「资产」吃掉「总资产」这类前缀冲突。
_SURFACES: tuple[str, ...] = tuple(sorted(_INDEX, key=lambda s: (-len(s), s)))


@dataclass(frozen=True, slots=True)
class MetricHit:
    """一次归一结果。`surface` 是原文里实际出现的写法。"""

    metric: Metric
    surface: str
    start: int
    end: int
    matched_by: str          # label | alias

    def as_dict(self) -> dict:
        return {"code": self.metric.code, "label": self.metric.label,
                "surface": self.surface, "start": self.start, "end": self.end,
                "matched_by": self.matched_by}


@dataclass(frozen=True, slots=True)
class AmbiguousHit:
    """多义命中：候选是**并列**的，不排序、不默认取第一个。"""

    surface: str
    start: int
    end: int
    candidates: tuple[str, ...]

    def as_dict(self) -> dict:
        return {"surface": self.surface, "start": self.start, "end": self.end,
                "candidates": list(self.candidates),
                "labels": [_BY_CODE[c].label for c in self.candidates
                           if c in _BY_CODE]}


def metric(code: str) -> Metric | None:
    return _BY_CODE.get(code)


def canon(label_or_alias: str) -> str | None:
    """单个写法 → 规范名；未登记返回 None（不猜最近的词）。"""
    code = _INDEX.get(fold(label_or_alias))
    return _BY_CODE[code].label if code else None


def find_metrics(text: str) -> list[MetricHit]:
    """在文本里找指标提及，最长优先、位置不重叠。"""
    body = unicodedata.normalize("NFKC", text or "")
    taken: list[tuple[int, int]] = []
    hits: list[MetricHit] = []

    # 折叠空白会改变下标，先建"折叠串位置 → 原文位置"的映射，避免把命中的
    # 位置报错（报告里要用它去原文切片回溯）。
    compact_chars: list[str] = []
    orig_index: list[int] = []
    for i, ch in enumerate(body):
        if ch.isspace():
            continue
        compact_chars.append(ch)
        orig_index.append(i)
    compact = "".join(compact_chars)

    for surface in _SURFACES:
        start = 0
        while True:
            pos = compact.find(surface, start)
            if pos < 0:
                break
            end = pos + len(surface)
            if any(not (end <= s or pos >= e) for s, e in taken):
                start = pos + 1
                continue
            m = _BY_CODE[_INDEX[surface]]
            o_start = orig_index[pos]
            o_end = orig_index[end - 1] + 1
            hits.append(MetricHit(metric=m, surface=body[o_start:o_end],
                                  start=o_start, end=o_end,
                                  matched_by="label" if surface == fold(m.label) else "alias"))
            taken.append((pos, end))
            start = end

    hits.sort(key=lambda h: h.start)
    return hits


def find_ambiguous(text: str) -> list[AmbiguousHit]:
    """只返回歧义命中（未被更长指标名覆盖的那些），供上层发起澄清。"""
    body = unicodedata.normalize("NFKC", text or "")
    compact_chars: list[str] = []
    orig_index: list[int] = []
    for i, ch in enumerate(body):
        if ch.isspace():
            continue
        compact_chars.append(ch)
        orig_index.append(i)
    compact = "".join(compact_chars)

    covered: list[tuple[int, int]] = []
    for surface in _SURFACES:
        start = 0
        while True:
            pos = compact.find(surface, start)
            if pos < 0:
                break
            end = pos + len(surface)
            if any(not (end <= s or pos >= e) for s, e in covered):
                start = pos + 1
                continue
            covered.append((pos, end))
            start = end

    out: list[AmbiguousHit] = []
    for surface, candidates in AMBIGUOUS.items():
        key = fold(surface)
        start = 0
        while True:
            pos = compact.find(key, start)
            if pos < 0:
                break
            end = pos + len(key)
            if any(not (end <= s or pos >= e) for s, e in covered):
                start = pos + 1
                continue
            o_start, o_end = orig_index[pos], orig_index[end - 1] + 1
            out.append(AmbiguousHit(surface=body[o_start:o_end], start=o_start,
                                    end=o_end, candidates=candidates))
            covered.append((pos, end))
            start = end
    out.sort(key=lambda h: h.start)
    return out


def aliases_for_memory() -> tuple[tuple[str, tuple[str, ...]], ...]:
    """给记忆检索用的 `(简称, (全称,))` 表。

    为什么从这里取而不在记忆模块里再写一份：检索扩展与对外表述必须是
    同一张表，否则"产品说营业收入、检索认营收"就在两个地方各自漂移。
    """
    pairs: list[tuple[str, tuple[str, ...]]] = []
    for m in METRICS:
        for a in m.aliases:
            if fold(a) == fold(m.label):
                continue
            pairs.append((a, (m.label,)))
    return tuple(pairs)


#: 检索侧的额外扩展：**故意比表述侧宽松**。
#:
#: 为什么要分两层
#: --------------
#: 表述侧（`find_metrics`）遇到「利润」必须报歧义，因为它要写进对外文字，
#: 猜错就是给了错答案。检索侧只是"多捞几条候选"，排序还会再筛一遍；
#: 这里漏掉反而会让正确记忆召不回来。两层共用同一批规范名，只是严格度不同，
#: 所以不存在"两个地方各自定义一套同义词"的漂移。
SEARCH_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("收入", ("营业收入",)),
    ("利润", ("净利润", "营业利润", "利润总额")),
    ("现金流", ("经营活动现金流量净额", "投资活动现金流量净额",
                "筹资活动现金流量净额")),
    ("资产", ("总资产", "货币资金", "应收账款", "存货")),
    ("负债", ("总负债", "短期借款", "长期借款")),
)


def search_hints() -> tuple[tuple[str, tuple[str, ...]], ...]:
    """检索侧完整表 = 词表别名 + 宽松扩展；同一 surface 的扩展合并去重。

    合并而不是覆盖：词表里已有的别名（营收→营业收入）不能被宽松扩展冲掉。
    """
    merged: dict[str, list[str]] = {}
    for short, longs in (*aliases_for_memory(), *SEARCH_HINTS):
        bucket = merged.setdefault(short, [])
        for long in longs:
            if long not in bucket:
                bucket.append(long)
    return tuple((short, tuple(longs)) for short, longs in merged.items())




@dataclass(frozen=True, slots=True)
class ConsistencyRow:
    """一条表述的归一结果：规范名集合 + 歧义片段。"""

    text: str
    metrics: tuple[str, ...]
    ambiguous: tuple[dict, ...]

    def as_dict(self) -> dict:
        return {"text": self.text, "metrics": list(self.metrics),
                "ambiguous": [dict(a) for a in self.ambiguous]}


def consistency_report(texts: Iterable[str]) -> dict:
    """多模型表述一致性：同一批文本归一后，规范名集合是否收敛。

    **不判对错**，只回答"它们是不是在说同一批指标"。收敛不等于结论正确，
    不收敛也不等于结论错误——这里只做术语层的一致性检查。
    """
    rows: list[ConsistencyRow] = []
    for text in texts:
        labels = tuple(dict.fromkeys(h.metric.label for h in find_metrics(text)))
        rows.append(ConsistencyRow(text=text, metrics=labels,
                                   ambiguous=tuple(a.as_dict()
                                                   for a in find_ambiguous(text))))
    sets = [set(r.metrics) for r in rows if r.metrics]
    common = set.intersection(*sets) if sets else set()
    union = set.union(*sets) if sets else set()
    return {"contract": CONTRACT, "rows": [r.as_dict() for r in rows],
            "common_metrics": sorted(common), "all_metrics": sorted(union),
            "converged": bool(sets) and not (union - common),
            "explain": "术语层一致性：只看规范名集合是否收敛；不判数值与结论对错"}


def stats() -> dict:
    return {"contract": CONTRACT, "metrics": len(METRICS),
            "surfaces": len(_INDEX),
            "aliases": sum(len(m.aliases) for m in METRICS),
            "ambiguous_terms": len(AMBIGUOUS),
            "statements": sorted({m.statement for m in METRICS})}
