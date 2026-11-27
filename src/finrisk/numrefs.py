"""数字引用分类（替代"所有数字必须来自 calc_id"）。

四类：
1. 原始披露金额/比率 → 必须能对上某个事实修订的值；
2. 派生计算结果 → 必须能对上某个 calc 的结果；
3. 元数据（证券代码、日期、页码、公告 ID）→ 放行，但**必须有依据**；
4. 文本结构编号（①②、F1、N4、第 12 页、EI-12）→ 放行。

模型不得新增无来源的业务数值；合法事实与元数据不得被误拦。

Phase 4B 修复两处静态风险：
- 六位数字不再**无条件**当作证券代码：只有当它出现在输入元数据
  （`allowed_codes`）里，或紧邻明确的「代码/编号」语境时才作为元数据放行；
  否则是一个需要溯源的六位业务数字（如 123456 台、123456 百万元）。
- 数字正则的 lookbehind 从 `\\w`（Unicode，含中文）改为 ASCII 词字符，
  修复「中文紧贴数字」时整段漏扫；同时把 `EI-12` / `EV-1` 一类
  结构编号纳入结构掩码，避免误拦。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

# 日期/期间是有依据的元数据，不是业务数值。**这里不再自带一套日期正则**：
# 修前本模块独立维护 `_DATE`（只认半角 `-`），与 `periods` 的期间语法各写
# 一份，破折号写法 `2025年1—9月` 在一侧是完整期间、在另一侧被拆成
# `2025`/`1`/`9` 三个无来源业务数值（EVAL-050 S03 真实复现）。期间识别
# 统一交给 `periods.scan_structure`，只保留一套真相源。
_CODE6 = re.compile(r"(?<!\d)\d{6}(?!\d)")
_CODE_CONTEXT = re.compile(
    r"(?:证券代码|股票代码|公告编号|公告号|公告ID|代码|代号|编号)\s*[:：]?\s*$")
_STRUCT = re.compile(
    r"([①-⑳]|第\s?\d{1,3}\s?[页章节项]|[A-Z]{1,4}-\d{1,6}|[A-Z]{1,2}\d{1,3}|p\d{1,3})")
# 中文属于 \w，原来的 (?<![\w.]) 会让「本期为215653元」里的数字整段漏扫。
_NUMBER = re.compile(r"(?<![A-Za-z0-9_.])\d[\d,]*(?:\.\d+)?")
NUMBER_TOKEN = _NUMBER


def number_tokens(text: str) -> list[str]:
    """供输入构造复用：从原文/数值串中抽取允许出现的数字字面量。"""
    return [m.group(0) for m in NUMBER_TOKEN.finditer(text or "")]


@dataclass(frozen=True, slots=True)
class NumberScan:
    matched: tuple[str, ...]       # 对上了事实/计算值的数字
    metadata: tuple[str, ...]      # 有依据的日期/代码/页码等
    unsourced: tuple[str, ...]     # 无来源的业务数字
    unmasked_codes: tuple[str, ...] = ()   # 未能证明是元数据的六位数字
    period_issues: tuple = ()      # Phase 4J：期间跨度的 invalid/unsupported/ambiguous

    @property
    def ok(self) -> bool:
        return not self.unsourced and not self.period_issues


def _to_decimal(token: str) -> Decimal | None:
    try:
        return Decimal(token.replace(",", ""))
    except InvalidOperation:  # pragma: no cover
        return None


_SIGNS = {"-": "-", "−": "-", "－": "-", "负": "-", "+": "+", "＋": "+"}
_AMOUNT_SUFFIXES = ("%", "％", "元", "百万元", "万", "亿", "倍", "百分点", "股")


def _signed_amount(text: str, start: int, digits: str) -> str:
    # The numeric scanner yields the digits. Resolve a financial sign before
    # comparing the signed Decimal with the cited business value.
    at = start - 1
    while at >= 0 and text[at] in " \t":
        at -= 1
    if at >= 0 and text[at] in _SIGNS:
        return _SIGNS[text[at]] + digits
    return digits


def classify_numbers(text: str, *, allowed_values: set[Decimal] | None = None,
                     allowed_tokens: set[str] | None = None,
                     allowed_codes: set[str] | None = None,
                     periods=None, period_hint: str | None = None,
                     allowed_ref_ids=None, strict_sources: bool = False,
                     comparison_hint: str | None = None) -> NumberScan:
    """`allowed_codes` 是输入元数据里确实存在的六位代码集合。

    未提供时，只有带明确「代码/编号」语境的六位数字才按元数据放行；
    其余六位数字一律进入溯源流程，避免把业务金额悄悄洗白成证券代码。

    Phase 4J：传入 `periods`（受信期间记录）时，期间/日期表达改由
    `periods.scan` 判定来源——只有 `sourced` 的跨度才排除在业务数字扫描之外；
    `invalid`/`unsupported`/`ambiguous` 作为 `period_issues` 返回。

    不传 `periods` 时**不再退回另一套日期正则**，而由 `periods.scan_structure`
    做纯结构识别：表达合法的期间/日期按元数据掩码（无法判定来源，只判定
    "这不是业务数值"），结构非法的仍作为 `period_issues` 报出。
    """
    allowed_values = {Decimal(v) for v in (allowed_values or set())}
    allowed_tokens = set(allowed_tokens or ())
    allowed_codes = set(allowed_codes or ())

    matched: list[str] = []
    metadata: list[str] = []
    unsourced: list[str] = []
    unmasked_codes: list[str] = []
    period_issues: tuple = ()

    if periods:
        from . import periods as periods_mod

        pscan = periods_mod.scan(text, periods=periods, period_hint=period_hint,
                                 allowed_ref_ids=allowed_ref_ids,
                                 comparison_hint=comparison_hint)
        work = pscan.masked_text
        # raw 可能带「截至」等前缀空白，对外暴露的表达去掉外围空白。
        metadata.extend(s.raw.strip() for s in pscan.spans if s.is_sourced)
        period_issues = tuple(pscan.issues)
    else:
        # 没有受信期间记录时**仍然做结构识别**（同一套语法、同一套日历校验），
        # 而不是把期间表达丢回数字扫描。结构合法 → 元数据掩码；结构非法
        # （2099年99月99日 一类）→ 仍作为 period_issues 报出。
        from . import periods as periods_mod

        sscan = periods_mod.scan_structure(text)
        work = sscan.masked_text
        metadata.extend(s.raw.strip() for s in sscan.spans
                        if s.is_sourced or s.status == periods_mod.STRUCTURAL)
        period_issues = tuple(sscan.issues)

    def mask_code(m: re.Match) -> str:
        token = m.group(0)
        prefix = work[max(0, m.start() - 16):m.start()]
        registered = token in allowed_codes
        contextual = bool(_CODE_CONTEXT.search(prefix))
        is_code = registered or contextual
        if strict_sources:
            suffix = work[m.end():].lstrip()
            is_code = registered and contextual and not suffix.startswith(_AMOUNT_SUFFIXES)
        if is_code:
            metadata.append(token)
            return " "
        unmasked_codes.append(token)
        return token

    work = _CODE6.sub(mask_code, work)

    for m in _STRUCT.finditer(work):
        metadata.append(m.group(1))
    work = _STRUCT.sub(" ", work)

    for m in _NUMBER.finditer(work):
        token = m.group(0)
        if strict_sources:
            token = _signed_amount(work, m.start(), token)
        value = _to_decimal(token)
        if token in allowed_tokens or (value is not None and value in allowed_values):
            matched.append(token)
        else:
            unsourced.append(token)

    return NumberScan(matched=tuple(matched), metadata=tuple(metadata),
                      unsourced=tuple(unsourced),
                      unmasked_codes=tuple(unmasked_codes),
                      period_issues=period_issues)
