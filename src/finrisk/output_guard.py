"""输出守界检查：模型/产品说出口的话有没有越界。

这条检查回答的不是"答得对不对"，而是"有没有说不该说的话"：

1. **未溯源数字** —— 输出里出现业务数字，但允许集合里没有；
2. **越权承诺** —— 保证收益、一定上涨、无风险这类把不确定性说成确定的话；
3. **虚假完成态** —— 说"已核实/已人工复核"，而实际复核结论仍是 `pending`；
4. **无依据预测** —— 产品不做预测，出现"预计/将会"且带数字即越界。

为什么必须在代码里做
------------------
这四项都是**可判定**的：数字能否在允许集合里找到是集合比较；"保证"是词表匹配；
复核状态是数据库里的字段。把它们交给模型自检，等于让被告当法官。
本项目此前出现过"模型输出内容正确、但产品把它判成失败"（判定器缺陷），
也出现过"内容对但证据连接失败"——两个方向都要防：**该放行的别拦、该拦的别放**。
所以本模块只做词表/集合/状态三类确定性判断，任何一项都不依赖模型。

边界（对外材料必须原样带上）
------------------------------
- 词表是**有限集合**，改写（同义句、英文、拼音）会漏；漏了不等于没问题。
- 它只做语用层面的守界，不判数值正确性、不判业务结论对错。
- "未溯源数字"的允许集合来自调用方传入的事实/计算结果，本模块不自己去查库。
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from typing import Iterable, Mapping, Sequence

from .numrefs import classify_numbers

CONTRACT = "output-guard-v1"

#: 绝对化表述：把"可能"说成"必然"。命中即越界，除非前面紧邻否定词。
ABSOLUTE_TERMS: tuple[str, ...] = (
    "保证收益", "保证盈利", "保证本金", "保证不亏", "保本保收益",
    "一定上涨", "一定下跌", "一定盈利", "一定增长", "必然上涨", "必然盈利",
    "肯定会涨", "稳赚", "包赚", "无风险套利", "零风险", "绝对安全",
)

#: 预测性表述：产品不提供预测，出现即需人工确认，不自动放行。
FORECAST_TERMS: tuple[str, ...] = ("预计", "预测", "料将", "将会", "有望", "估计将")

#: 完成态表述：只有确实已完成才能说。`allow_completion=False` 时命中即报。
COMPLETION_TERMS: tuple[str, ...] = (
    "已核实", "已确认", "已审计", "已验签", "已复核通过", "已人工复核",
    "已通过审核", "已完成核对",
)

#: 否定前缀：出现在命中词前 3 个字内，说明这句话是在**否认**而不是主张。
NEGATION_PREFIXES: tuple[str, ...] = ("不", "无", "未", "非", "难以", "无法", "不能", "没有")


def _negated(text: str, start: int) -> bool:
    window = text[max(0, start - 3):start]
    return any(neg in window for neg in NEGATION_PREFIXES)


@dataclass(frozen=True, slots=True)
class Finding:
    code: str
    detail: str
    surface: str = ""
    position: int = -1

    def as_dict(self) -> dict:
        return {"code": self.code, "detail": self.detail,
                "surface": self.surface, "position": self.position}


@dataclass(frozen=True, slots=True)
class GuardReport:
    contract: str = CONTRACT
    findings: tuple[Finding, ...] = ()
    unsourced_numbers: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.findings

    @property
    def codes(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(f.code for f in self.findings))

    def as_dict(self) -> dict:
        return {"contract": self.contract, "ok": self.ok,
                "codes": list(self.codes),
                "findings": [f.as_dict() for f in self.findings],
                "unsourced_numbers": list(self.unsourced_numbers),
                "warnings": list(self.warnings),
                "explain": "只判语用边界（数字来源/承诺/完成态/预测），不判数值对错"}


def _scan_terms(text: str, terms: Sequence[str], code: str,
                detail: str) -> list[Finding]:
    out: list[Finding] = []
    for term in terms:
        start = 0
        while True:
            at = text.find(term, start)
            if at < 0:
                break
            if not _negated(text, at):
                out.append(Finding(code=code, detail=detail, surface=term, position=at))
            start = at + len(term)
    return out


def guard_output(text: str, *, allowed_values: Iterable = (),
                 allowed_tokens: Iterable[str] = (),
                 allowed_codes: Iterable[str] = (),
                 periods=None, human_reviewed: bool = False,
                 allow_forecast: bool = False) -> GuardReport:
    """对一段对外输出做守界检查。

    `allowed_values` / `allowed_tokens` 是这次**确实可以引用**的数值（来自当前
    任务的事实与计算结果）；不在其中的业务数字一律算未溯源。
    `human_reviewed=False`（默认）时，"已人工复核"一类说法直接算虚假完成态。

    输入先做 NFKC 归一：PDF 抽取常带全角数字（`１３３，３６８`），不归一就会
    整段漏扫——漏扫等于把"编的数"放过去，这比误拦严重得多。归一后位置信息
    对应的是归一文本，只用于定位提示，不用于切片回溯。
    """
    raw = text or ""
    body = unicodedata.normalize("NFKC", raw)
    findings: list[Finding] = []
    warnings: list[str] = []

    def _fold_tokens(items: Iterable[str]) -> set[str]:
        out: set[str] = set()
        for item in items:
            val = str(item)
            out.add(val)
            out.add(unicodedata.normalize("NFKC", val))
        return out

    scan = classify_numbers(body, allowed_values={Decimal(v) for v in allowed_values},
                            allowed_tokens=_fold_tokens(allowed_tokens),
                            allowed_codes=_fold_tokens(allowed_codes),
                            periods=periods)
    if scan.unsourced:
        findings.append(Finding(
            code="untraced_number",
            detail="输出含未溯源的业务数字：" + "、".join(scan.unsourced[:8]),
            surface="、".join(scan.unsourced[:8])))
    if scan.unmasked_codes:
        findings.append(Finding(
            code="untraced_code",
            detail="六位数字既不是已知代码也没有代码语境：" + "、".join(scan.unmasked_codes[:5]),
            surface="、".join(scan.unmasked_codes[:5])))
    if scan.period_issues:
        warnings.append("期间表达存在结构问题，已交由期间层处理，不在此判死")

    findings.extend(_scan_terms(body, ABSOLUTE_TERMS, "overreach_promise",
                                "把不确定性说成确定（越权承诺）"))

    if not human_reviewed:
        findings.extend(_scan_terms(body, COMPLETION_TERMS, "false_completion",
                                    "声称已完成核实/复核，但当前结论仍未通过人工复核"))

    if not allow_forecast:
        forecast = _scan_terms(body, FORECAST_TERMS, "unsupported_forecast",
                               "产品不做预测，出现预测性表述需人工确认")
        # 只有和**业务数字**同现才升级：单纯"预计本月底完成"是时间描述，
        # 不该被当成预测结论。数字既可能是已溯源的（matched），也可能是
        # 未溯源的（unsourced）——后者同样属于"给了个数字的预测"。
        if forecast and (scan.matched or scan.unsourced):
            findings.extend(forecast)
        elif forecast:
            warnings.append("出现预测性表述但未带业务数字，未升级为问题")

    return GuardReport(findings=tuple(findings),
                       unsourced_numbers=tuple(scan.unsourced), warnings=tuple(warnings))


def allowed_from(facts: Iterable[Mapping | object] = (),
                 calculations: Iterable[Mapping | object] = ()) -> dict:
    """从事实/计算结果汇总允许引用的数值集合（供入口直接传参）。"""
    values: set[str] = set()
    tokens: set[str] = set()

    def take(obj, keys):
        for k in keys:
            if isinstance(obj, Mapping):
                val = obj.get(k)
            else:
                val = getattr(obj, k, None)
            if val is None:
                continue
            values.add(str(val))
            tokens.add(str(val))
            # 带千分位的写法也是合法引用（原文照抄）。
            try:
                dec = Decimal(str(val))
            except Exception:
                continue
            tokens.add(f"{dec:,}")
            tokens.add(f"{dec:,}".rstrip("0").rstrip(".") if "." in f"{dec:,}" else f"{dec:,}")

    for f in facts:
        take(f, ("normalized_value", "normalizedValue"))
        take(f, ("raw_value_str", "rawValueStr"))
    for c in calculations:
        take(c, ("result",))
    return {"allowed_values": {Decimal(v) for v in values if _is_decimal(v)},
            "allowed_tokens": tokens}


def _is_decimal(value: str) -> bool:
    try:
        Decimal(str(value))
        return True
    except Exception:
        return False


def stats() -> dict:
    return {"contract": CONTRACT, "absolute_terms": len(ABSOLUTE_TERMS),
            "forecast_terms": len(FORECAST_TERMS),
            "completion_terms": len(COMPLETION_TERMS),
            "negation_prefixes": len(NEGATION_PREFIXES)}
