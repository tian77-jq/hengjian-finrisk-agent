"""表格结构还原：带坐标的文字行 → 列带 / 行 / 单元格。

只依赖这份季报的确定性排版事实，不做版面"猜图"：

1. **数据行** = 含 ≥2 个数值词的行；相邻数据行若右边界（右对齐基准）有一半以上对齐，
   判定为同一张表（`y` 间距同时受限）。
2. **列** = 数据行数值词右边界聚类；每列的范围取其所有词的横向包络。
3. **表头** = 首行数据行上方、紧邻的一段行；每个表头词按横向区间重叠归到列，
   跨列的词（合并表头）会同时进入多列，这是有意的。
4. **行** = 每个数据行向上下扩展"紧邻且缩进一致"的非数据行，拼成该行的标签
   （两行/三行换行标签也能拼对）。

识别不出的东西一律留空并进 `Table.problems`，由上层记缺口，不补、不猜。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from ..enums import PeriodType, UnitCode
from ..comparison import ComparisonBasis
from .text import Line, PageText, Word

# 数值字面量（含括号负数、千分位、百分号、缺失标记）
_NUMBER = re.compile(r"^[（(]?[-−]?\d[\d,]*\.?\d*[)）]?%?$")
_MISSING = frozenset({"-", "—", "–", "/", "无", "不适用", "N/A", "n/a", "NA"})
_YEAR = re.compile(r"(20\d\d)\s*年")
_RANGE_MD = re.compile(
    r"(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*至\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
_RANGE_M = re.compile(r"(\d{1,2})\s*(?:月)?\s*至\s*(\d{1,2})\s*月")
# "2026年1-6月"：半年报表头最常见的写法，连字符不是"至"
_RANGE_M_DASH = re.compile(r"(\d{1,2})\s*[-–—]\s*(\d{1,2})\s*月")
_DATE = re.compile(r"(\d{1,2})\s*月\s*(\d{1,2})\s*日")
_UNIT_TEXT = re.compile(r"人民币\s*(百万元|千元|亿元|元)")
_FOOTNOTE = re.compile(r"^\d{1,2}$")
_TITLE = re.compile(r"(合并|母公司)?\s*(利润表|资产负债表|现金流量表|主要会计数据|股东权益变动表)")

UNIT_BY_TEXT = {
    "元": UnitCode.CNY,
    "千元": UnitCode.CNY_THOUSAND,
    "百万元": UnitCode.CNY_MM,
    "亿元": UnitCode.CNY_100MM,
}

ROW_GAP_FACTOR = 1.8      # 标签行与数据行的最大间距 = 系数 × 全表中位行距
INDENT_TOL = 20.0         # 同一标签块内允许的缩进差异
COLUMN_TOL = 8.0          # 右边界聚类的容差
ALIGN_TOL = 4.5           # 判断两行是否同表时右边界对齐容差


@dataclass(frozen=True)
class Period:
    start: date
    end: date
    type: PeriodType

    @property
    def key(self) -> str:
        return f"{self.start.isoformat()}~{self.end.isoformat()}@{self.type.value}"


@dataclass
class Column:
    index: int
    x0: float
    x1: float
    right: float
    header: tuple[str, ...] = ()
    kind: str = "value"           # value | yoy | share
    period: Period | None = None
    audit: str | None = None
    note: str = ""
    comparison: ComparisonBasis | None = None

    @property
    def header_text(self) -> str:
        return " ".join(self.header)

    def covers(self, w: Word) -> float:
        """词区间与本列区间的重叠宽度（负值表示不相交）。"""
        return min(self.x1 + 2.0, w.x1) - max(self.x0 - 2.0, w.x0)


@dataclass
class Row:
    y: float
    label: str
    cells: dict[int, str] = field(default_factory=dict)
    footnotes: tuple[str, ...] = ()
    block_lines: int = 1

    def cell(self, col: Column) -> str | None:
        return self.cells.get(col.index)


@dataclass
class Table:
    page: int
    width: float
    height: float
    y_top: float
    y_bottom: float
    columns: list[Column] = field(default_factory=list)
    rows: list[Row] = field(default_factory=list)
    unit: UnitCode | None = None
    unit_text: str | None = None
    basis_text: str | None = None
    header_lines: tuple[str, ...] = ()
    problems: tuple[str, ...] = ()

    def find_row(self, anchor: str) -> Row | None:
        """按标签锚点找行（去序号/去空格后前缀匹配）。"""
        want = normalize_label(anchor)
        for row in self.rows:
            got = normalize_label(row.label)
            if got.startswith(want) or want.startswith(got) and got:
                return row
        return None

    def column_for(self, period: Period, kind: str = "value") -> Column | None:
        for col in self.columns:
            if col.kind == kind and col.period is not None and col.period.key == period.key:
                return col
        return None

    def has(self, period: Period, kind: str = "value") -> bool:
        return self.column_for(period, kind) is not None


# --------------------------------------------------------------------------- #
# 标签与期间
# --------------------------------------------------------------------------- #
_SEQ_PREFIX = re.compile(r"^[（(]?[一二三四五六七八九十]+[)）、.]\s*")
_SUB_PREFIX = re.compile(r"^(?:其中|加|减)[:：]\s*")


def normalize_label(text: str) -> str:
    s = text.replace(" ", "").replace("\u3000", "").strip()
    s = _SEQ_PREFIX.sub("", s)
    s = _SUB_PREFIX.sub("", s)
    # 同一行的两种法定写法：「扣除非经常性损益后归属于母公司股东的净利润」
    # （证监会口径）与「扣除非经常性损益的净利润」。「后」不改变科目含义，
    # 归一掉才能让同一锚点同时命中两种披露写法（BC-016）。
    s = s.replace("损益后", "损益")
    return s


def _is_number(text: str) -> bool:
    t = text.strip()
    if t in _MISSING:
        return True
    return bool(_NUMBER.match(t))


def _last_day(year: int, month: int) -> int:
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    return (nxt - timedelta(days=1)).day


def parse_period(text: str, year_hint: int | None = None) -> Period | None:
    """从表头文字还原期间。没有年份且无 year_hint 时返回 None（不外推）。"""
    m = _YEAR.search(text)
    year = int(m.group(1)) if m else year_hint
    if year is None:
        return None

    r = _RANGE_MD.search(text)
    if r:
        m1, d1, m2, d2 = (int(x) for x in r.groups())
        start, end = date(year, m1, d1), date(year, m2, d2)
        return Period(start, end, _duration_type(start, end))

    rm = _RANGE_M.search(text)
    if rm:
        m1, m2 = (int(x) for x in rm.groups())
        start = date(year, m1, 1)
        end = date(year, m2, _last_day(year, m2))
        return Period(start, end, _duration_type(start, end))

    rd = _RANGE_M_DASH.search(text)
    if rd:
        m1, m2 = (int(x) for x in rd.groups())
        if 1 <= m1 <= 12 and 1 <= m2 <= 12 and m1 <= m2:
            start, end = date(year, m1, 1), date(year, m2, _last_day(year, m2))
            return Period(start, end, _duration_type(start, end))
        return None

    d = _DATE.search(text)
    if d:
        mm, dd = (int(x) for x in d.groups())
        try:
            day = date(year, mm, dd)
        except ValueError:
            return None
        return Period(day, day, PeriodType.INSTANT)
    return None


def _duration_type(start: date, end: date) -> PeriodType:
    months = (end.year - start.year) * 12 + end.month - start.month + 1
    if start.month == 1 and start.day == 1:
        return PeriodType.DURATION_YTD
    if months <= 3:
        return PeriodType.DURATION_Q
    return PeriodType.DURATION_YTD


# --------------------------------------------------------------------------- #
# 表检测
# --------------------------------------------------------------------------- #
def _numeric_words(line: Line) -> list[Word]:
    return _split_line(line)[0]


def _split_line(line: Line) -> tuple[list[Word], list[Word]]:
    """把一行切成（数值词, 上标脚注词）。

    上标脚注 = 紧贴在**非数值词**右侧的 1–2 位纯数字（间距 ≤ 2pt）。
    这条规则把 `净利润…股东）¹` 里的 `1` 和数值列区分开——脚注不是单元格。
    """
    nums: list[Word] = []
    foots: list[Word] = []
    prev: Word | None = None
    for w in line.words():
        if (_FOOTNOTE.match(w.text) and prev is not None and not _is_number(prev.text)
                and (w.x0 - prev.x1) <= 2.0):
            foots.append(w)
        elif _is_number(w.text):
            nums.append(w)
        prev = w
    return nums, foots


def _aligned(a: list[float], b: list[float], tol: float = ALIGN_TOL) -> int:
    return sum(1 for x in b if any(abs(x - y) <= tol for y in a))


def find_tables(page: PageText, *, max_row_gap: float = 60.0) -> list[Table]:
    lines = page.lines
    data = [ln for ln in lines if len(_numeric_words(ln)) >= 2]
    if not data:
        return []

    groups: list[list[Line]] = []
    for ln in data:                                  # 已按 y 降序
        if groups:
            prev = groups[-1][-1]
            rights_prev = sorted(w.x1 for w in _numeric_words(prev))
            rights_now = sorted(w.x1 for w in _numeric_words(ln))
            same = (prev.y - ln.y) <= max_row_gap and \
                _aligned(rights_prev, rights_now) >= max(1, len(rights_now) // 2)
            if same:
                groups[-1].append(ln)
                continue
        groups.append([ln])

    tables = []
    data_ids = {id(ln) for ln in data}
    extents = [(g[0].y, g[-1].y) for g in groups]
    for i, group in enumerate(groups):
        blocked = [(top, bottom) for j, (top, bottom) in enumerate(extents) if j != i]
        table = _build_table(page, lines, group, data_ids, blocked)
        if table is not None:
            tables.append(table)
    return tables


def _build_table(page: PageText, lines: list[Line], group: list[Line],
                 data_ids: set[int], blocked: list[tuple[float, float]]) -> Table | None:
    problems: list[str] = []
    rights: list[float] = []
    for ln in group:
        rights.extend(w.x1 for w in _numeric_words(ln))
    rights.sort()
    clusters: list[list[float]] = []
    for r in rights:
        if clusters and abs(r - clusters[-1][-1]) <= COLUMN_TOL:
            clusters[-1].append(r)
        else:
            clusters.append([r])
    clusters = [c for c in clusters if len(c) >= 1]
    if len(clusters) < 2:
        return None
    if len(clusters) > 12:
        problems.append(f"列数异常({len(clusters)})，可能把正文数字当成表格")

    # 上标脚注会自成"伪列"：成员极少且横向包络只有一个窄字符。剔掉。
    counts = [len(c) for c in clusters]
    top = max(counts)
    keep: list[list[float]] = []
    for cluster in clusters:
        width = cluster[-1] - cluster[0]
        if top >= 4 and len(cluster) <= max(2.0, top * 0.4) and width <= 14.0:
            problems.append(f"忽略非列表格数字（疑似上标脚注）：{cluster[0]:.1f}")
            continue
        keep.append(cluster)
    clusters = keep
    if len(clusters) < 2:
        return None

    # 列的横向包络
    bands: list[list[float]] = [[1e9, -1e9] for _ in clusters]
    members: list[list[Word]] = [[] for _ in clusters]
    centers = [sum(c) / len(c) for c in clusters]
    for ln in group:
        for w in _numeric_words(ln):
            idx = min(range(len(centers)), key=lambda i: abs(centers[i] - w.x1))
            if abs(centers[idx] - w.x1) > COLUMN_TOL * 2:
                if w.x1 > min(centers) - 40.0:      # 表区内的漏列才是真问题
                    problems.append(f"第 {page.index + 1} 页有数值未归列：{w.text!r}")
                continue
            members[idx].append(w)
            bands[idx][0] = min(bands[idx][0], w.x0)
            bands[idx][1] = max(bands[idx][1], w.x1)

    columns = []
    for i, (lo, hi) in enumerate(bands):
        if hi < 0:
            continue
        columns.append(Column(index=len(columns), x0=lo, x1=hi, right=centers[i]))

    table = Table(page=page.index + 1, width=page.width, height=page.height,
                  y_top=group[0].y, y_bottom=group[-1].y, columns=columns,
                  problems=tuple(problems))

    _attach_header(table, page, lines, group, data_ids, blocked)
    _attach_rows(table, lines, group, data_ids)
    return table


def _attach_header(table: Table, page: PageText, lines: list[Line], group: list[Line],
                   data_ids: set[int], blocked: list[tuple[float, float]]) -> None:
    first = group[0]
    window = 80.0

    def in_other(y: float) -> bool:
        # 别张表的行块（含换行标签）不能被当成本表表头
        return any(bottom - 25.0 <= y <= top + 5.0 for top, bottom in blocked)

    header = [ln for ln in lines
              if first.y < ln.y <= first.y + window and id(ln) not in data_ids
              and not in_other(ln.y)]
    header.sort(key=lambda ln: -ln.y)
    table.header_lines = tuple(ln.text for ln in header)
    unit_lines = {id(ln) for ln in header
                  if _UNIT_TEXT.search(ln.text)
                  and ("单位" in ln.text or "除" in ln.text or len(ln.text) <= 18)}

    for col in table.columns:
        per_line = []
        for ln in header:
            if id(ln) in unit_lines:
                continue
            ws = [w for w in ln.words() if col.covers(w) > 0]
            if ws:
                per_line.append((ln, ws))
        words = [w for _, ws in per_line for w in ws]
        words.sort(key=lambda w: (-w.y, w.x0))
        col.header = tuple(w.text for w in words)
        text = "".join(col.header)
        if "同比" in text or "增减" in text or "变动" in text:
            col.kind = "yoy"
        elif "占比" in text or "比例" in text:
            col.kind = "share"
        col.audit = "未经审计" if "未经审计" in text else (
            "经审计" if "经审计" in text else None)
        # 期间逐行解析优先：表头区常混进"报告期末，本集团按照…如下："这类
        # 说明句，整串拼接会把说明句里的年份和自己带的期间搅在一起（BC-012）。
        # 单行都不成立时才退回整串，用于"2025年 / 7至9月"这种跨行拆分的表头。
        col.period = None
        for _, ws in reversed(per_line):
            found = parse_period("".join(w.text for w in ws))
            if found is not None:
                col.period = found
                break
        if col.period is None:
            col.period = parse_period(text)

    _bind_instant_comparisons(table)

    # 期间继承：非两时点的同比/占比列沿用已有期间规则
    # 同比列（"增减(%)"）描述的是"本期 vs 上期"，比较基础应是**它左侧期末最新的
    # value 列**：按"左边最近"会绑到上期列（半年报表头把"增减(%)"排在
    # 2025 年列之后），只按"全表最晚"又会在单季/累计同期时绑到单季列（BC-014）。
    def _yoy_base(idx: int):
        cands = [c for c in table.columns[:idx]
                 if c.kind == "value" and c.period is not None]
        if not cands:
            return None
        best_end = max(c.period.end for c in cands)
        return [c for c in cands if c.period.end == best_end][-1]

    for i, col in enumerate(table.columns):
        if col.period is None and i > 0 and col.note != "comparison_basis_unresolved":
            if col.kind == "yoy":
                base = _yoy_base(i)
                if base is not None:
                    col.period = base.period
                    col.note = f"yoy_base_col{base.index}"
                    continue
            for left in reversed(table.columns[:i]):
                if left.period is not None:
                    col.period = left.period
                    col.note = f"period_inherited_from_col{left.index}"
                    break

    for ln in header:
        unit = caption_unit(ln.text)
        if unit is not None:
            table.unit_text = ln.text
            table.unit = unit
            break
    # 口径（合并/母公司）：先看表头，再看表格上方最近的报表标题
    heads = " ".join(ln.text for ln in header)
    if "本行" in heads:
        table.basis_text = "本行"
    elif "本集团" in heads:
        table.basis_text = "本集团"
    else:
        for ln in sorted((l for l in lines if l.y > table.y_top), key=lambda l: l.y):
            if _TITLE.search(ln.text):
                parent = "母公司" in ln.text and "合并" not in ln.text
                table.basis_text = "本行" if parent else "本集团"
                break

    if table.unit is None:
        # 表头窗口外的单位说明（利润表常见：说明在表格上方很远），按页面取
        table.unit, table.unit_text = find_unit_caption(page)


def _bind_instant_comparisons(table: Table) -> None:
    # 明确两时点比较：只在恰有两列独立时点、百分比增减列时建立关系。
    instant_cols = [c for c in table.columns if c.kind == "value" and c.period
                    and c.period.type is PeriodType.INSTANT]
    if len(instant_cols) == 2:
        base, current = sorted(instant_cols, key=lambda c: c.period.end)
        if base.period.end < current.period.end:
            for change in table.columns:
                if change.kind == "yoy" and "%" in change.header_text:
                    change.comparison = ComparisonBasis(
                        current.period.end, base.period.end, current.header_text,
                        base.header_text, change.header_text, current.index, base.index, change.index)
                    change.period = current.period
                    change.note = "explicit_instant_comparison"

    if instant_cols:
        for col in table.columns:
            if col.kind == "yoy" and col.comparison is None:
                col.period = None
                col.note = "comparison_basis_unresolved"


def _attach_rows(table: Table, lines: list[Line], group: list[Line],
                 data_ids: set[int]) -> None:
    """把数据行扩成"行块"：向上/向下各吞并紧邻、缩进一致的非数据行。"""
    # 标签右边界 = 第一**实列**左边界 - 余量。上标脚注会自成窄列（整列只有
    # 一个"3"），用 min(列 x0) 会被它拉到数据区里，导致跨行标签的首行
    # （"净利润（归属于母公司股" 这类）因 x1 越过边界而被丢掉（BC-013）。
    members = {c.index: 0 for c in table.columns}
    for ln in group:
        for w in _numeric_words(ln):
            col = _column_for(table.columns, w)
            if col is not None:
                members[col.index] = members.get(col.index, 0) + 1
    solid = [c for c in table.columns if members.get(c.index, 0) >= 2]
    label_limit = min(c.x0 for c in (solid or table.columns)) - 8.0
    by_y = sorted(lines, key=lambda ln: -ln.y)
    pos = {id(ln): i for i, ln in enumerate(by_y)}

    region = [ln for ln in by_y if table.y_bottom - 6.0 <= ln.y <= table.y_top + 6.0]
    pitches = sorted(a.y - b.y for a, b in zip(region, region[1:]))
    pitch = pitches[0] if pitches else 16.0
    max_gap = max(pitch * 1.6, 8.0)

    for ln in group:
        label_own = [w for w in ln.words()
                     if w.x1 <= label_limit and not _FOOTNOTE.match(w.text)]
        block = [ln]
        indent = label_own[0].x0 if label_own else None
        cursor = {step: pos[id(ln)] for step in (-1, 1)}
        last_y = {step: ln.y for step in (-1, 1)}
        order = (-1, 1, -1)                     # 交替向上/向下，块最多 3 行
        for step in order:
            j = cursor[step] + step
            if not 0 <= j < len(by_y):
                continue
            cand = by_y[j]
            if id(cand) in data_ids:
                continue
            if abs(cand.y - last_y[step]) > max_gap:
                continue
            cw = [w for w in cand.words()
                  if w.x1 <= label_limit and not _FOOTNOTE.match(w.text)]
            if not cw:
                continue
            x0 = cw[0].x0
            if indent is None:
                indent = x0
            elif step < 0:
                if abs(x0 - indent) > INDENT_TOL:
                    continue
            elif x0 < indent - 2.0:             # 向下遇到更浅的缩进 = 下一项的开始
                continue
            block.append(cand)
            cursor[step] = j
            last_y[step] = cand.y

        block.sort(key=lambda b: -b.y)
        label_words = [w for b in block for w in b.words() if w.x1 <= label_limit]
        label_words.sort(key=lambda w: (-round(w.y, 1), w.x0))
        footnotes = tuple(w.text for w in label_words if _FOOTNOTE.match(w.text))
        label = "".join(w.text for w in label_words if not _FOOTNOTE.match(w.text))

        cells: dict[int, list[tuple[float, float, str]]] = {}
        for b in block:
            for w in b.words():
                if w.x1 <= label_limit:
                    continue
                col = _column_for(table.columns, w)
                if col is None:
                    table.problems = table.problems + (
                        f"第 {table.page} 页有单元格未归列：{w.text!r}",)
                    continue
                cells.setdefault(col.index, []).append((-w.y, w.x0, w.text))
        row = Row(y=ln.y, label=label, footnotes=footnotes, block_lines=len(block))
        for idx, parts in cells.items():
            parts.sort()
            row.cells[idx] = "".join(p[2] for p in parts)
        table.rows.append(row)


def _column_for(columns: list[Column], w: Word) -> Column | None:
    best, best_cover = None, 0.0
    for col in columns:
        cover = col.covers(w)
        if cover > best_cover:
            best, best_cover = col, cover
    if best is not None:
        return best
    # 无重叠时按中心就近，超过半列宽则放弃
    mid = (w.x0 + w.x1) / 2
    if not columns:
        return None
    near = min(columns, key=lambda c: abs((c.x0 + c.x1) / 2 - mid))
    width = max(near.x1 - near.x0, 20.0)
    return near if abs((near.x0 + near.x1) / 2 - mid) <= width else None


def caption_unit(text: str) -> UnitCode | None:
    """Read separately labelled scale/currency without assuming their word order.

    Unit and currency are independent fields. A scale alone cannot establish CNY.
    The original caption is retained by callers as the provenance of this parse.
    """
    compact = "".join(text.split()).replace("：", ":")
    if "单位:" in compact and "币种:" in compact:
        scale = compact.partition("单位:")[2]
        currency = compact.partition("币种:")[2]
        for label in ("单位:", "币种:", "审计类型:"):
            scale = scale.partition(label)[0]
            currency = currency.partition(label)[0]
        if currency != "人民币":
            return None
        return UNIT_BY_TEXT.get(scale)
    match = _UNIT_TEXT.search(text)
    return UNIT_BY_TEXT[match.group(1)] if match else None


def find_unit_caption(page: PageText) -> tuple[UnitCode | None, str | None]:
    for ln in page.lines:
        unit = caption_unit(ln.text)
        if unit is not None and ("单位" in ln.text or "除" in ln.text or "标明" in ln.text):
            return unit, ln.text
    return None, None
