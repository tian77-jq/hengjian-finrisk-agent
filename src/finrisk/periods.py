"""期间/日期元数据责任层（Phase 4J J2）。

问题（修前实测）：
- `2025年同期`、`2026年第三季度（7-9月）`、`1-9月` 这类常见期间表达不被
  识别，其数字被当成无来源业务金额拒掉；
- 反过来，`2099年9月30日`（与本期不符）和 `2099年99月99日`（日历非法）
  只要"长得像日期"就整体豁免，等于给任意年份/非法日历开口子。

本模块把期间表达做成**有来源的跨度**，而不是"命中即豁免"的正则：
1. 先识别可能的期间/日期表达（含中文季度、年内月段、同期、截至）；
2. 再做日历合法性、期间归一化；
3. 再与**受信期间记录**（来自事实/任务/披露证据）匹配；
4. 只有 `sourced` 的跨度才从业务数字扫描中排除；
   `invalid`/`unsupported`/`ambiguous` 一律产出可定位问题，不默默接受。

设计边界：
- 不从模型输出反推白名单；受信期间只由代码侧输入构造。
- 不把"金额 2026 元"当年份：所有模式都要求年月日/季度/月段的完整结构。
- 跨度精确到字符偏移，不做全局 replace，避免误伤同数字的业务用法。
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date

# 状态取值
SOURCED = "sourced"
AMBIGUOUS = "ambiguous"
UNSUPPORTED = "unsupported"
INVALID = "invalid"
# 仅结构识别（无受信期间可比）时使用：表达本身合法，按元数据掩码，不算 issue。
# 与 SOURCED 的区别是**没有来源**，只表示"这不是业务数值"。
STRUCTURAL = "structural"

# 期间分隔符：中文报告里 2025年1—9月 / 1–9月 / 1～9月 / 1－9月 都是常规写法。
# 修前只认半角 `-`、`~`、`至`、`到`，破折号（U+2014/U+2013/U+2015）、
# 全角波浪线（U+FF5E）、全角连字符（U+FF0D）整体漏识别，`2025`/`1`/`9`
# 被拆成三个无来源业务数值，把内容正确的整条解释误杀（EVAL-050 S03 实测）。
# 这里只扩充**分隔符字符类**，不改变期间结构要求，也不放宽任何数值来源。
_DASH = r"[-~至到\u2014\u2013\u2015\uFF5E\uFF0D\uFE63]"

_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
           "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12}

_MIN_YEAR, _MAX_YEAR = 1900, 2100


def same_period(item_period: str | None, trusted: str | None) -> bool:
    """条目期间标识是否等价于受信期间。

    「较年初/同比/环比」类计算的受信期间是**区间**（如
    `2025-12-31~2026-09-30`），模型用期末日期标识该条是会计惯例，不是串槽。
    这里只放宽**期间写法**：完全相等，或受限期间为区间且条目等于其**期末**。

    不放宽的部分：数值来源、主体、单位仍逐条核对；也不接受起始日，避免
    「去年同期」被标成本期起点后混入。调用方的比较方向固定为
    `same_period(条目写的期间, 受信期间)`。
    """
    a = str(item_period or "").strip()
    b = str(trusted or "").strip()
    if not a or not b:
        return False
    if a == b:
        return True
    if "~" in b:
        return a == b.split("~", 1)[1].strip()
    return False


@dataclass(frozen=True, slots=True)
class TrustedPeriod:
    """受信期间记录：来自事实修订 / 任务 / 已确认披露证据。"""
    start: date | None
    end: date
    period_type: str
    ref_ids: frozenset[str] = frozenset()
    evidence_ids: frozenset[str] = frozenset()
    label: str = ""

    def covers(self, start: date, end: date) -> bool:
        return self.start is not None and self.start <= start and end <= self.end

    def as_dict(self) -> dict:
        return {"start": self.start.isoformat() if self.start else None,
                "end": self.end.isoformat(), "period_type": self.period_type,
                "ref_ids": sorted(self.ref_ids), "label": self.label}


@dataclass(frozen=True, slots=True)
class MetadataSpan:
    """一个被识别出的期间/日期跨度及其核验状态。"""
    start_offset: int
    end_offset: int
    raw: str
    normalized: str | None
    status: str
    source_refs: tuple[str, ...] = ()
    reason: str = ""
    kind: str = ""

    @property
    def is_sourced(self) -> bool:
        return self.status == SOURCED

    def as_dict(self) -> dict:
        return {"raw": self.raw, "kind": self.kind, "start_offset": self.start_offset,
                "end_offset": self.end_offset, "normalized": self.normalized,
                "status": self.status, "source_refs": list(self.source_refs),
                "reason": self.reason}


# --------------------------------------------------------------------------- #
# 期间表达识别（按优先级，长结构优先，已占用区间不重复匹配）
# --------------------------------------------------------------------------- #
_P_DATE_CN = re.compile(
    r"(?:截至|截止)?\s*(?P<y>\d{4})\s*年\s*(?P<m>\d{1,2})\s*月\s*(?P<d>\d{1,2})\s*日?")
# 分隔符必须同类：不能把「2026年1-9月」的 `-9` 当成"日"。这是修前的实际错误。
_P_DATE_ISO = re.compile(
    r"(?:截至|截止)?\s*(?P<y>\d{4})(?P<sep>[-/.])(?P<m>\d{1,2})(?P=sep)(?P<d>\d{1,2})(?!\d)")
_P_YTD_Q3 = re.compile(r"(?<!\d)(?P<y>\d{4})\s*年\s*前\s*[三3]\s*季度")
_P_DAY_SPAN = re.compile(
    r"(?<![\d年])(?P<m1>\d{1,2})\s*月\s*(?P<d1>\d{1,2})\s*日\s*[至到]"
    r"\s*(?P<m2>\d{1,2})\s*月\s*(?P<d2>\d{1,2})\s*日"
    r"(?:\s*止\s*(?P<months>\d{1,2})\s*个月期间)?")
# 季度号先**全部**捕获、再在 `_interval_of` 里校验 1-4。
# 修前字符类只写 `[1-4一二三四]`，`2026年第五季度` 匹配不上季度，随后被
# `_P_YEAR` 当裸年度标识放行 → 非法季度静默判 sourced（EVAL-V3 H 类实测）。
_P_QUARTER = re.compile(
    r"(?P<y>\d{4})\s*年\s*第?\s*(?P<q>[0-9一二三四五六七八九十]{1,3})\s*季度"
    r"(?:\s*[（(]\s*(?P<m1>\d{1,2})\s*" + _DASH + r"\s*(?P<m2>\d{1,2})\s*月\s*[)）])?")
_P_YM_SPAN = re.compile(
    r"(?P<y>\d{4})\s*年\s*(?P<m1>\d{1,2})\s*" + _DASH + r"\s*(?P<m2>\d{1,2})\s*月")
_P_YM = re.compile(r"(?P<y>\d{4})\s*年\s*(?P<m>\d{1,2})\s*月")
# 裸年份标识（`2026年半年报` / `2026年度` / `2026年` 的对比表述）。
# `2026` 在这里是时间标识，不是业务金额；修前它落进数值扫描，被记成
# 「无来源业务数值」（EVAL-050 S09 第四轮实测 9 次）。负向断言把它与
# `2026年9月` 区分开，年份本身仍做范围校验。
_P_YEAR = re.compile(r"(?<!\d)(?P<y>\d{4})\s*年(?!\s*\d{1,2}\s*[月])")
_P_YOY_YEAR = re.compile(r"(?P<y>\d{4})\s*年\s*同期")
_P_PRIOR_YOY = re.compile(r"(?:上年|去年)\s*同期")
_P_M_SPAN = re.compile(
    r"(?<![\d年])(?P<m1>\d{1,2})\s*" + _DASH + r"\s*(?P<m2>\d{1,2})\s*月")

_ORDERED = (
    ("date", _P_DATE_CN),
    ("ytd_q3", _P_YTD_Q3),
    ("day_span", _P_DAY_SPAN),
    ("date", _P_DATE_ISO),
    ("quarter", _P_QUARTER),
    ("yoy_year", _P_YOY_YEAR),
    ("prior_yoy", _P_PRIOR_YOY),
    ("ym_span", _P_YM_SPAN),
    ("ym", _P_YM),
    ("year", _P_YEAR),
    ("m_span", _P_M_SPAN),
)


def _overlaps(span: tuple[int, int], taken: list[tuple[int, int]]) -> bool:
    start, end = span
    return any(start < t_end and t_start < end for t_start, t_end in taken)


def _month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _valid_ymd(year: int, month: int, day: int) -> bool:
    if not (_MIN_YEAR <= year <= _MAX_YEAR):
        return False
    if not (1 <= month <= 12) or not (1 <= day <= 31):
        return False
    try:
        date(year, month, day)
    except ValueError:
        return False
    return True


def _quarter_months(q: int) -> tuple[int, int]:
    return q * 3 - 2, q * 3


def parse_hint(hint: str | None) -> tuple[date, date] | None:
    """把 `YYYY-MM-DD~YYYY-MM-DD` 形式的期间提示解析成区间。"""
    if not hint or "~" not in hint:
        return None
    left, _, right = hint.partition("~")
    try:
        return date.fromisoformat(left.strip()), date.fromisoformat(right.strip())
    except ValueError:
        return None


def find_spans(text: str) -> list[tuple[str, re.Match]]:
    taken: list[tuple[int, int]] = []
    found: list[tuple[str, re.Match]] = []
    for kind, pattern in _ORDERED:
        for m in pattern.finditer(text):
            if _overlaps(m.span(), taken):
                continue
            taken.append(m.span())
            found.append((kind, m))
    found.sort(key=lambda item: item[1].start())
    return found


def _interval_of(kind: str, m: re.Match) -> tuple[date, date] | None:
    """把一次匹配归一化成闭区间；结构非法返回 None 并给出原因。"""
    if kind == "date":
        y, mo, d = int(m.group("y")), int(m.group("m")), int(m.group("d"))
        if not _valid_ymd(y, mo, d):
            return None
        point = date(y, mo, d)
        return point, point
    if kind == "ytd_q3":
        y = int(m.group("y"))
        return (date(y, 1, 1), date(y, 9, 30)) if _MIN_YEAR <= y <= _MAX_YEAR else None
    if kind == "quarter":
        y = int(m.group("y"))
        raw_q = m.group("q")
        q = int(raw_q) if raw_q.isdigit() else _CN_NUM.get(raw_q, 0)
        if not 1 <= q <= 4:
            return None
        m1, m2 = _quarter_months(q)
        if m.group("m1") and m.group("m2"):
            b1, b2 = int(m.group("m1")), int(m.group("m2"))
            if not (1 <= b1 <= 12 and 1 <= b2 <= 12) or b1 > b2:
                return None
            # 括号里的月段必须与该季度一致，不能 Q3 写成 1-9 月
            if (b1, b2) != (m1, m2):
                return None
        if not (_MIN_YEAR <= y <= _MAX_YEAR):
            return None
        return date(y, m1, 1), _month_end(y, m2)
    if kind == "ym_span":
        y, m1, m2 = int(m.group("y")), int(m.group("m1")), int(m.group("m2"))
        if not (_MIN_YEAR <= y <= _MAX_YEAR):
            return None
        if not (1 <= m1 <= 12 and 1 <= m2 <= 12) or m1 > m2:
            return None
        return date(y, m1, 1), _month_end(y, m2)
    if kind == "ym":
        y, mo = int(m.group("y")), int(m.group("m"))
        if not (_MIN_YEAR <= y <= _MAX_YEAR) or not 1 <= mo <= 12:
            return None
        return date(y, mo, 1), _month_end(y, mo)
    if kind == "year":
        y = int(m.group("y"))
        if not (_MIN_YEAR <= y <= _MAX_YEAR):
            return None
        return date(y, 1, 1), date(y, 12, 31)
    if kind == "m_span":
        m1, m2 = int(m.group("m1")), int(m.group("m2"))
        if not (1 <= m1 <= 12 and 1 <= m2 <= 12) or m1 > m2:
            return None
        return None, None          # 无年份，交由 hint 消歧
    return None, None              # yoy_year / prior_yoy 需要参照本期


def _same_period_previous_year(hint: tuple[date, date] | None,
                               years_back: int = 1) -> tuple[date, date] | None:
    if hint is None:
        return None
    start, end = hint
    try:
        return (start.replace(year=start.year - years_back),
                end.replace(year=end.year - years_back))
    except ValueError:          # 2 月 29 日等
        return None


def _candidates(periods, interval: tuple[date, date], allowed_ref_ids,
                mode: str = "cover") -> list:
    """按区间与受信期间比对。

    `mode`：
    - `cover`：跨度被某受信期间完全覆盖（时点/完整日期的自然语义）；
    - `exact`：必须与某受信期间**完全一致**。季度与年内月段用这个，
      否则"引用 1-9 月累计事实"会被当成"支持第三季度"。
    - `within`：受信期间必须落在被引用的这个月之内。月粒度引用不能反过来
      用"月被累计期间覆盖"通过——那等于允许单月数字冒充九个月累计
      （修前 `2026年9月` 在 `2026-01-01~2026-09-30` 下被判 sourced）。
    """
    start, end = interval
    out = []
    for p in periods:
        if p.start is None:
            continue
        # 条目级：优先用本条引用的对象限定；任务级记录（ref_ids 为空）始终可用
        if p.ref_ids and allowed_ref_ids is not None and not (p.ref_ids & allowed_ref_ids):
            continue
        if mode == "exact":
            ok = (p.start == start and p.end == end)
        elif mode == "within":
            ok = (start <= p.start and p.end <= end)
        else:
            ok = p.covers(start, end)
        if ok:
            out.append(p)
    return out


def _sources(picked: list) -> tuple[str, ...]:
    refs: set[str] = set()
    for p in picked:
        refs |= set(p.ref_ids)
        refs |= set(p.evidence_ids)
    return tuple(sorted(refs))


def classify_span(kind: str, m: re.Match, *, periods, period_hint=None,
                  allowed_ref_ids=None, comparison_hint=None) -> MetadataSpan:
    """把一次匹配判定成 sourced / ambiguous / unsupported / invalid。"""
    raw = m.group(0)
    hint = parse_hint(period_hint)
    interval = _interval_of(kind, m)

    if kind == "day_span":
        interval = None
        if hint is None:
            return MetadataSpan(m.start(), m.end(), raw, None, UNSUPPORTED, (),
                                "缺少本期期间，无法确定月日范围", kind)
        year = hint[1].year
        m1, d1, m2, d2 = (int(m.group(k)) for k in ("m1", "d1", "m2", "d2"))
        if _valid_ymd(year, m1, d1) and _valid_ymd(year, m2, d2):
            start, end = date(year, m1, d1), date(year, m2, d2)
            months = m.group("months")
            if start <= end and (months is None or (
                d1 == 1 and end == _month_end(year, m2)
                and int(months) == m2 - m1 + 1
            )):
                interval = start, end

    if kind in ("date", "quarter", "ytd_q3", "day_span", "ym_span", "ym", "year") and interval is None:
        return MetadataSpan(m.start(), m.end(), raw, None, INVALID, (), 
                            "日历或期间结构不合法", kind)
    if kind == "m_span" and interval is None and m.group("m1"):
        m1, m2 = int(m.group("m1")), int(m.group("m2"))
        if not (1 <= m1 <= 12 and 1 <= m2 <= 12) or m1 > m2:
            return MetadataSpan(m.start(), m.end(), raw, None, INVALID, (),
                                "月段区间不合法", kind)

    if kind == "yoy_year":
        year = int(m.group("y"))
        target = _same_period_previous_year(hint, hint[1].year - year) \
            if hint else None
        if target is None:
            candidates = [p for p in periods
                          if p.start and p.start.year == year
                          and p.end.year == year]
        else:
            candidates = _candidates(periods, target, allowed_ref_ids)
        if not candidates:
            return MetadataSpan(m.start(), m.end(), raw,
                                f"{year}年同期", UNSUPPORTED, (),
                                f"没有 {year} 年同期的受信期间记录", kind)
        return MetadataSpan(m.start(), m.end(), raw,
                            f"{candidates[0].start.isoformat()}~"
                            f"{candidates[0].end.isoformat()}",
                            SOURCED, _sources(candidates), "", kind)

    if kind == "prior_yoy":
        anchor = parse_hint(comparison_hint) or hint
        # The reporting year supplies the relative year. The cited item retains
        # its quarter/YTD shape, including when it already describes the prior year.
        target = _same_period_previous_year(
            hint or anchor, (hint[1].year - anchor[1].year + 1) if hint and anchor else 1)
        if target is None:
            return MetadataSpan(m.start(), m.end(), raw, "上年同期", UNSUPPORTED, (),
                                "缺少本期期间，无法确定上年同期", kind)
        candidates = _candidates(periods, target, allowed_ref_ids, mode="exact")
        if not candidates:
            return MetadataSpan(m.start(), m.end(), raw,
                                f"{target[0].isoformat()}~{target[1].isoformat()}",
                                UNSUPPORTED, (), "没有上年同期的受信期间记录", kind)
        return MetadataSpan(m.start(), m.end(), raw,
                            f"{target[0].isoformat()}~{target[1].isoformat()}",
                            SOURCED, _sources(candidates), "", kind)

    if kind == "m_span":
        m1, m2 = int(m.group("m1")), int(m.group("m2"))
        pool = [p for p in periods if p.start
                and p.start.month == m1 and p.end.month == m2]
        if hint is not None:
            narrowed = [p for p in pool if p.end.year == hint[1].year]
            if narrowed:
                pool = narrowed
        if allowed_ref_ids is not None:
            allowed = [p for p in pool
                       if not p.ref_ids or (p.ref_ids & allowed_ref_ids)]
            if allowed:
                pool = allowed
        if not pool:
            return MetadataSpan(m.start(), m.end(), raw, f"{m1}-{m2}月",
                                UNSUPPORTED, (), "没有对应月份的受信期间记录", kind)
        if len(pool) > 1:
            return MetadataSpan(m.start(), m.end(), raw, f"{m1}-{m2}月",
                                AMBIGUOUS, _sources(pool),
                                "多个年份都符合该月段，需明确年份", kind)
        return MetadataSpan(m.start(), m.end(), raw,
                            f"{pool[0].start.isoformat()}~{pool[0].end.isoformat()}",
                            SOURCED, _sources(pool), "", kind)

    if kind == "year":
        # 裸年度标识：只要受信期间落在该年内就是有来源的（不改数值来源判定）。
        year = interval[0].year
        pool = [p for p in periods if p.start
                and (p.end.year == year or p.start.year == year)]
        if allowed_ref_ids is not None:
            narrowed = [p for p in pool if not p.ref_ids or (p.ref_ids & allowed_ref_ids)]
            if narrowed:
                pool = narrowed
        if not pool:
            return MetadataSpan(m.start(), m.end(), raw, f"{year}",
                                UNSUPPORTED, (), "没有该年度的受信期间记录", kind)
        return MetadataSpan(m.start(), m.end(), raw,
                            f"{pool[0].start.isoformat()}~{pool[0].end.isoformat()}",
                            SOURCED, _sources(pool), "", kind)

    # date / quarter / ym_span / ym：有确定区间，直接与受信期间比对
    start, end = interval
    mode = {"quarter": "exact", "ytd_q3": "exact", "day_span": "exact",
            "ym_span": "exact", "ym": "within"}.get(kind, "cover")
    candidates = _candidates(periods, interval, allowed_ref_ids, mode=mode)
    if not candidates:
        return MetadataSpan(m.start(), m.end(), raw,
                            f"{start.isoformat()}~{end.isoformat()}",
                            UNSUPPORTED, (), "不在任何受信期间内", kind)
    return MetadataSpan(m.start(), m.end(), raw,
                        f"{start.isoformat()}~{end.isoformat()}",
                        SOURCED, _sources(candidates), "", kind)


@dataclass(frozen=True, slots=True)
class _ExplicitRange:
    start_offset: int
    end_offset: int
    start: tuple[int, int, int]
    end: tuple[int, int, int]


def _calendar_part(text: str, offset: int, suffix: str, widths: tuple[int, ...]):
    """Read one calendar component, with its unit, from the current position."""
    while offset < len(text) and text[offset] in " \t":
        offset += 1
    end = offset
    while end < len(text) and text[end].isdecimal() and end - offset < max(widths):
        end += 1
    if end - offset not in widths:
        return None
    value = int(text[offset:end])
    while end < len(text) and text[end] in " \t":
        end += 1
    return (value, end + 1) if text.startswith(suffix, end) else None


def _explicit_ranges(text: str):
    """Parse whole calendar ranges before processing independent date tokens."""
    for offset, first in enumerate(text):
        if not first.isdecimal() or (offset and text[offset - 1].isdecimal()):
            continue
        year = _calendar_part(text, offset, "年", (4,))
        if year is None:
            continue
        month = _calendar_part(text, year[1], "月", (1, 2))
        day = _calendar_part(text, month[1], "日", (1, 2)) if month else None
        if day is None:
            continue
        end_offset = day[1]
        while end_offset < len(text) and text[end_offset] in " \t":
            end_offset += 1
        if end_offset == len(text) or text[end_offset] not in "至到":
            continue
        end_year = _calendar_part(text, end_offset + 1, "年", (4,))
        end_month = _calendar_part(text, end_year[1] if end_year else end_offset + 1,
                                   "月", (1, 2))
        end_day = _calendar_part(text, end_month[1], "日", (1, 2)) if end_month else None
        if end_day is not None:
            yield _ExplicitRange(offset, end_day[1], (year[0], month[0], day[0]),
                                 (end_year[0] if end_year else year[0],
                                  end_month[0], end_day[0]))


def _classify_explicit_range(text, parsed: _ExplicitRange, periods, allowed_ref_ids):
    a, b = parsed.start_offset, parsed.end_offset
    raw = text[a:b]
    kind = "explicit_calendar_range"
    if not _valid_ymd(*parsed.start) or not _valid_ymd(*parsed.end) or parsed.start > parsed.end:
        return MetadataSpan(a, b, raw, None, INVALID, (), "日历或期间结构不合法", kind)
    start, end = date(*parsed.start), date(*parsed.end)
    candidates = _candidates(periods, (start, end), allowed_ref_ids, mode="exact")
    normalized = f"{start.isoformat()}~{end.isoformat()}"
    if not candidates:
        return MetadataSpan(a, b, raw, normalized, UNSUPPORTED, (),
                            "未匹配本条引用的完整受信期间", kind)
    return MetadataSpan(a, b, raw, normalized, SOURCED, _sources(candidates), "", kind)


@dataclass(frozen=True, slots=True)
class PeriodDuration:
    """An explicitly attached duration, checked by calendar arithmetic."""
    start_offset: int
    end_offset: int
    months: int


def _attached_duration(text: str, offset: int):
    # This is a typed suffix grammar, not a numeric allowlist or prose inference.
    start = offset
    while offset < len(text) and text[offset].isspace():
        offset += 1
    if not text.startswith("止", offset):
        return None
    offset += 1
    while offset < len(text) and text[offset].isspace():
        offset += 1
    end = offset
    while end < len(text) and (text[end].isdecimal() or text[end] in "一二三四五六七八九十"):
        end += 1
    token = text[offset:end]
    if not token or not text.startswith("个月期间", end):
        return None
    if token.isdecimal():
        value = int(token)
    elif token in _CN_NUM:
        value = _CN_NUM[token]
    else:
        value = -1
    return PeriodDuration(start, end + len("个月期间"), value)


def _duration_span(text, parsed, period_span):
    duration = _attached_duration(text, parsed.end_offset)
    if duration is None:
        return None
    valid = False
    if _valid_ymd(*parsed.start) and _valid_ymd(*parsed.end):
        start, end = date(*parsed.start), date(*parsed.end)
        months = (end.year - start.year) * 12 + end.month - start.month + 1
        valid = (start <= end and start.day == 1
                 and end.day == calendar.monthrange(end.year, end.month)[1]
                 and duration.months == months)
    return MetadataSpan(duration.start_offset, duration.end_offset,
                        text[duration.start_offset:duration.end_offset],
                        f"P{duration.months}M", period_span.status if valid else INVALID,
                        period_span.source_refs if valid else (),
                        period_span.reason if valid else "期间时长与日历边界不一致",
                        "period_duration")


@dataclass(frozen=True, slots=True)
class PeriodScan:
    spans: tuple[MetadataSpan, ...]
    masked_text: str

    @property
    def issues(self) -> tuple[MetadataSpan, ...]:
        return tuple(s for s in self.spans
                     if s.status in (AMBIGUOUS, UNSUPPORTED, INVALID))

    @property
    def ok(self) -> bool:
        return not self.issues


#: 结构确定（不与"本期"相对）的期间种类：无受信期间时也能定位。
_STRUCTURAL_KINDS = frozenset({"date", "quarter", "ytd_q3", "ym_span", "ym", "year",
                               "explicit_calendar_range"})


def _as_structural(span: MetadataSpan) -> MetadataSpan:
    """把一次结构合法的匹配降级为「仅结构」；非法结构原样保留为 issue。

    只降级**结构确定**的种类。`2025年同期` / `上年同期` / 裸月段这类相对本期
    的表达没有参照就无法定位，保持 unsupported，不会因为这次改动被放行。
    """
    if span.status == INVALID or span.kind not in _STRUCTURAL_KINDS:
        return span
    return MetadataSpan(span.start_offset, span.end_offset, span.raw, span.normalized,
                        STRUCTURAL, (), "", span.kind)


def scan_structure(text: str) -> PeriodScan:
    """没有受信期间记录时的**纯结构**识别。

    修前 `numrefs` 自带一套独立的日期正则（只认半角 `-`），与 `periods` 的
    期间语法各写一份、必然漂移：`2025年1—9月` 在 periods 侧被当成完整期间，
    在 numrefs 侧却拆成 `2025`/`1`/`9` 三个无来源业务数值，内容正确的整条
    解释被拒（EVAL-050 S03 实测）。这里让两处共用同一套模式与日历校验，
    结构合法的期间表达按元数据掩码；`2099年99月99日` 这类非法结构仍报
    issue —— 比修前"长得像日期就豁免"更严，不是放宽。
    """
    spans: list[MetadataSpan] = []
    taken: list[tuple[int, int]] = []
    for parsed in _explicit_ranges(text):
        bounds = (parsed.start_offset, parsed.end_offset)
        if _overlaps(bounds, taken):
            continue
        spans.append(_as_structural(
            _classify_explicit_range(text, parsed, (), None)))
        taken.append(bounds)
    for kind, m in find_spans(text):
        if _overlaps(m.span(), taken):
            continue
        spans.append(_as_structural(classify_span(
            kind, m, periods=(), period_hint=None,
            allowed_ref_ids=None, comparison_hint=None)))
    spans.sort(key=lambda span: span.start_offset)
    chars = list(text)
    for span in spans:
        for i in range(span.start_offset, min(span.end_offset, len(chars))):
            chars[i] = " "
    return PeriodScan(tuple(spans), "".join(chars))


def scan(text: str, *, periods, period_hint=None,
         allowed_ref_ids=None, comparison_hint=None) -> PeriodScan:
    """识别并核验文本中的期间/日期表达，返回掩码后的文本。

    只有 `sourced` 的跨度被掩去；其余跨度**同样掩去**但会作为 issue 返回，
    这样既不会重复报"无来源数字"，也不会因为它们而漏过整体失败。
    """
    if not periods:
        return PeriodScan((), text)

    spans = []
    taken = []
    for parsed in _explicit_ranges(text):
        bounds = (parsed.start_offset, parsed.end_offset)
        if not _overlaps(bounds, taken):
            period_span = _classify_explicit_range(text, parsed, periods, allowed_ref_ids)
            spans.append(period_span)
            taken.append(bounds)
            duration = _duration_span(text, parsed, period_span)
            if duration is not None:
                spans.append(duration)
                taken.append((duration.start_offset, duration.end_offset))
    spans.extend(classify_span(kind, m, periods=periods, period_hint=period_hint,
                               allowed_ref_ids=allowed_ref_ids,
                               comparison_hint=comparison_hint)
                 for kind, m in find_spans(text) if not _overlaps(m.span(), taken))
    spans.sort(key=lambda span: span.start_offset)

    chars = list(text)
    for span in spans:
        for i in range(span.start_offset, min(span.end_offset, len(chars))):
            chars[i] = " "
    return PeriodScan(tuple(spans), "".join(chars))
