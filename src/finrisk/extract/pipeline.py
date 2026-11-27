"""抽取流水线：PDF 字节 → 页面文字 → 表格 → 字段 → 口径检查。

不做的事（明确）：
- 不读 `tests/fixtures`，不按文件名/哈希返回预存答案，不硬编码金额；
- 抽取失败、口径存疑、披露为"不适用"，一律留缺口并写清原因，不补、不猜；
- 计算与发布判定不在这里做，交给 `service.run_calc` / `gates.export_gate`。
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from ..enums import UnitCode
from ..comparison import ComparisonBasis
from ..errors import MissingValue, NumberParseError
from ..numfmt import parse_disclosed
from ..pdf.objects import PdfDocument
from ..pdf.tables import Column, Period, Row, Table, find_tables
from ..pdf.text import PageText, extract_page
from .spec import WANTS, Want, period_context

_PCT_HINT = re.compile(r"[（(]\s*%\s*[)）]|％|%")
_PP_HINT = re.compile(r"个百分点")


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str = ""


@dataclass
class Field:
    want: Want
    status: str = "missing"          # ok | missing | ambiguous | unit_conflict
    value: Decimal | None = None
    unit: UnitCode | None = None
    period: Period | None = None
    page: int | None = None
    table_no: int | None = None
    table_title: str = ""
    row_no: int | None = None
    column_no: int | None = None
    row_label: str = ""
    column_label: str = ""
    raw_value_str: str = ""
    quote: str = ""
    footnotes: tuple[str, ...] = ()
    audit: str | None = None
    basis_text: str | None = None
    comparison: ComparisonBasis | None = None
    checks: list[Check] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "ok" and self.value is not None

    def as_dict(self) -> dict:
        return {
            "code": self.want.code,
            "field_code": self.want.field_code,
            "label": self.want.label,
            "status": self.status,
            "value": str(self.value) if self.value is not None else None,
            "unit": self.unit.value if self.unit else None,
            "period": ({"start": self.period.start.isoformat(),
                        "end": self.period.end.isoformat(),
                        "type": self.period.type.value} if self.period else None),
            "page": self.page,
            "table_no": self.table_no,
            "table_title": self.table_title,
            "row_no": self.row_no,
            "column_no": self.column_no,
            "row_label": self.row_label,
            "column_label": self.column_label,
            "comparison": self.comparison.as_dict() if self.comparison else None,
            "raw_value_str": self.raw_value_str,
            "quote": self.quote,
            "footnotes": list(self.footnotes),
            "audit": self.audit,
            "basis": self.basis_text,
            "checks": [{"name": c.name, "ok": c.ok, "detail": c.detail} for c in self.checks],
            "gaps": list(self.gaps),
        }


@dataclass
class Report:
    file_name: str
    file_sha256: str
    byte_size: int
    page_count: int
    start: date
    end: date
    fields: list[Field] = field(default_factory=list)
    cross_checks: list[Check] = field(default_factory=list)
    probes: list[dict] = field(default_factory=list)
    tables: list[dict] = field(default_factory=list)
    unmapped: int = 0
    unknown_ops: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def by_code(self, code: str) -> Field | None:
        for f in self.fields:
            if f.want.code == code:
                return f
        return None

    @property
    def ok_fields(self) -> list[Field]:
        return [f for f in self.fields if f.ok]

    def as_dict(self) -> dict:
        return {
            "source": {"file": self.file_name, "sha256": self.file_sha256,
                       "byte_size": self.byte_size, "page_count": self.page_count},
            "task_period": {"start": self.start.isoformat(), "end": self.end.isoformat()},
            "fields": [f.as_dict() for f in self.fields],
            "cross_checks": [{"name": c.name, "ok": c.ok, "detail": c.detail}
                             for c in self.cross_checks],
            "probes": self.probes,
            "tables": self.tables,
            "pdf": {"unmapped_glyphs": self.unmapped, "unknown_ops": self.unknown_ops},
            "problems": self.problems,
        }


class _Pages:
    """按需解析页 + 缓存表格。"""

    def __init__(self, doc: PdfDocument):
        self.doc = doc
        self._text: dict[int, PageText] = {}
        self._tables: dict[int, list[Table]] = {}

    @property
    def count(self) -> int:
        return len(self.doc.pages)

    def text(self, i: int) -> PageText:
        if i not in self._text:
            self._text[i] = extract_page(self.doc, i)
        return self._text[i]

    def tables(self, i: int) -> list[Table]:
        if i not in self._tables:
            self._tables[i] = find_tables(self.text(i))
        return self._tables[i]


def _row_unit(row: Row, table: Table) -> tuple[UnitCode | None, str]:
    """字段级口径：先看行标签有没有独立声明，再退回表级单位说明。"""
    label = row.label
    if "每股" in label:
        if "人民币元" in label or "元/股" in label:
            return UnitCode.CNY_PER_SHARE, "label:每股…人民币元"
        return None, "label:每股但未声明币种"
    if _PP_HINT.search(label):
        return UnitCode.PP, "label:个百分点"
    if _PCT_HINT.search(label):
        return UnitCode.PCT, "label:%"
    if table.unit is not None:
        return table.unit, f"table:{table.unit_text or ''}".strip()
    return None, "缺失：没有单位说明"


def _find(tables: list[Table], anchor: str, period: Period, kind: str,
          requires: tuple[tuple[str, str], ...], ctx: dict[str, Period]) -> list[tuple]:
    """返回所有满足条件的 (表, 行, 列)，按页序。"""
    hits = []
    for t in tables:
        row = t.find_row(anchor)
        if row is None:
            continue
        col = t.column_for(period, kind)
        if col is None:
            continue
        if any(not t.has(ctx[key], k) for key, k in requires):
            continue
        if row.cell(col) is None:
            continue
        hits.append((t, row, col))
    return hits


def _quote(table: Table, row: Row) -> str:
    parts = [row.label]
    for col in table.columns:
        parts.append(row.cells.get(col.index, ""))
    return "|".join(parts)


def extract_report(data: bytes, *, file_name: str, start: date, end: date,
                   wants: tuple[Want, ...] | None = None, evidence_policy=None,
                   page_limit: int | None = None) -> Report:
    doc = PdfDocument(data)
    pages = _Pages(doc)
    ctx = period_context(start, end)

    report = Report(file_name=file_name, file_sha256=hashlib.sha256(data).hexdigest(),
                    byte_size=len(data), page_count=pages.count, start=start, end=end)

    all_tables: list[Table] = []
    locations = {}
    limit = min(pages.count, page_limit if page_limit is not None else pages.count)
    if limit < pages.count:
        report.problems.append(f"结构化扫描覆盖前 {limit}/{pages.count} 页")
    for i in range(limit):
        page = pages.text(i)
        report.unmapped += page.unmapped
        for op in page.unknown_ops:
            if op not in report.unknown_ops:
                report.unknown_ops.append(op)
        for ti, t in enumerate(pages.tables(i)):
            title = evidence_policy.table_title(t, page) if evidence_policy is not None else ""
            if evidence_policy is not None:
                evidence_policy.bind_columns(t, page, title)
            if evidence_policy is not None and not evidence_policy.accept_table(t, title):
                continue
            if evidence_policy is not None:
                locations[id(t)] = (ti + 1, title)
            all_tables.append(t)
            report.tables.append({
                "page": t.page, "index": ti,
                "unit": t.unit.value if t.unit else None,
                "unit_text": t.unit_text,
                "basis": t.basis_text,
                "columns": [{"index": c.index, "header": c.header_text,
                             "kind": c.kind,
                             "period": c.period.key if c.period else None,
                             "audit": c.audit, "note": c.note} for c in t.columns],
                "rows": len(t.rows),
                "problems": list(t.problems),
            })

    for want in (wants or WANTS):
        report.fields.append(_resolve(want, all_tables, ctx, locations, evidence_policy))

    report.cross_checks.extend(_cross_checks(report, all_tables, ctx))
    report.probes.append(_probe_parentheses(all_tables, ctx))
    _apply_cross_checks(report)
    return report


# 只有**真的出现两处披露且不一致**时，才把字段降级为"存疑"，不能带着冲突值继续算。
# 单处披露、披露缺失不算冲突，因此不在这里触发降级。
_DOWNGRADE = {"营业收入本年累计跨表一致": "revenue_ytd_2026"}


def _apply_cross_checks(report: Report) -> None:
    for check in report.cross_checks:
        if check.ok:
            continue
        code = _DOWNGRADE.get(check.name)
        if code is None:
            continue
        field = report.by_code(code)
        if field is None or not field.ok:
            continue
        field.status = "ambiguous"
        field.gaps.append(f"跨表核对失败：{check.detail}")
        field.checks.append(Check("跨表一致", False, check.detail))


def _resolve(want: Want, tables: list[Table], ctx: dict[str, Period],
             locations: dict | None = None, evidence_policy=None) -> Field:
    out = Field(want=want)
    period = ctx[want.period]
    if evidence_policy is None:
        hits = _find(tables, want.anchor, period, want.kind, want.requires, ctx)
    else:
        hits = []
        for table in tables:
            cols = [c for c in table.columns if c.kind == want.kind and c.period == period]
            if not cols or any(not table.has(ctx[key], kind) for key, kind in want.requires):
                continue
            rows = [r for r in table.rows if evidence_policy.accept_row(want, r)]
            if rows and (len(cols) != 1 or len(rows) != 1):
                out.status = "ambiguous"
                out.gaps.append(f"第 {table.page} 页有多个同口径行或列，需人工选择")
                return out
            if rows and rows[0].cell(cols[0]) is not None:
                hits.append((table, rows[0], cols[0]))
    if not hits:
        out.gaps.append(f"未找到「{want.anchor}」在期间 {period.key} 的「{want.kind}」列")
        return out

    selected = hits[0]
    if evidence_policy is not None and want.kind == "value":
        comparable = set()
        usable = []
        for candidate, candidate_row, candidate_col in hits:
            unit, _ = _row_unit(candidate_row, candidate)
            if unit is None:
                continue
            try:
                parsed = parse_disclosed(candidate_row.cell(candidate_col), default_unit=unit)
            except NumberParseError:
                continue
            if not parsed.repaired and parsed.unit == unit:
                comparable.add((unit, parsed.value))
                usable.append((candidate, candidate_row, candidate_col))
        if len(comparable) > 1:
            out.status = "ambiguous"
            out.gaps.append("同口径候选的披露值或单位不一致，未选择其中一个值")
            return out
        if usable:
            selected = usable[0]
            if len(usable) < len(hits):
                out.gaps.append("另有候选单元格无法读出有效值，采用定位明确的披露单元格")
    table, row, col = selected
    out.page = table.page
    if locations:
        out.table_no, out.table_title = locations[id(table)]
    out.row_no = table.rows.index(row) + 1
    out.column_no = col.index + 1
    out.row_label = row.label
    out.column_label = col.header_text
    out.period = col.period
    out.comparison = col.comparison
    out.footnotes = row.footnotes
    out.audit = col.audit
    out.basis_text = table.basis_text
    raw = row.cell(col) or ""
    out.raw_value_str = raw
    out.quote = _quote(table, row)

    unit, unit_src = _row_unit(row, table)
    if col.kind == "yoy":
        unit, unit_src = UnitCode.PCT, "column:同比增减"
    out.unit = unit

    out.checks.append(Check("行定位", True, f"第 {table.page} 页 y={row.y:.1f} 行块 {row.block_lines} 行"))
    out.checks.append(Check("列定位", True, f"{col.header_text!r} → {col.period.key if col.period else '?'}"))
    out.checks.append(Check("期间匹配", col.period is not None and col.period.key == period.key,
                            f"期望 {period.key}，取得 {col.period.key if col.period else 'None'}"))
    out.checks.append(Check("单位声明", unit is not None, unit_src))
    if want.field_code == "total_assets_yoy":
        out.checks.append(Check("比较基期", col.comparison is not None,
                                "须有两时点表头及百分比列的来源关系"))

    if unit is None:
        out.status = "unit_conflict"
        out.gaps.append("没有可用的单位说明，拒绝给出数值")
        return out

    declared_here = unit_src.startswith(("label:", "column:"))
    if unit != table.unit and table.unit is not None and not declared_here:
        out.checks.append(Check("单位一致性", False,
                                f"字段 {unit.value} ≠ 表 {table.unit.value}，且行/列未声明"))
        out.status = "unit_conflict"
        out.gaps.append("单位与表级说明冲突")
        return out
    if unit != table.unit:
        # 行标签/列表头自己声明了独立单位（每股收益"人民币元"、同比"%"），
        # 这是**已声明**的合法差异，不算冲突；报告里会原样列出来。
        out.checks.append(Check("单位一致性", True,
                                f"按{'行标签' if unit_src.startswith('label') else '列表头'}独立声明："
                                f"{unit.value}（表级为 {table.unit.value if table.unit else '无'}）"))

    try:
        parsed = parse_disclosed(raw, default_unit=unit)
    except MissingValue:
        out.status = "missing"
        out.checks.append(Check("数值解析", False, f"披露为缺失标记 {raw!r}"))
        out.gaps.append(f"原文披露为 {raw!r}，不填值")
        return out
    except Exception as exc:                       # noqa: BLE001 - 解析失败就是缺口
        out.status = "ambiguous"
        out.checks.append(Check("数值解析", False, f"{type(exc).__name__}: {exc}"))
        out.gaps.append(f"数值无法唯一还原：{raw!r}")
        return out

    if parsed.repaired:
        out.status = "ambiguous"
        out.checks.append(Check("数值解析", False, f"需要修复才能还原：{raw!r} {parsed.flags}"))
        out.gaps.append("数字被打散，只能靠修复猜测，交人工")
        return out
    if evidence_policy is not None and parsed.unit != unit:
        out.status = "unit_conflict"
        out.gaps.append("原值的单位后缀与行列声明冲突，未采用")
        return out

    out.value = parsed.value
    out.checks.append(Check("数值解析", True, f"{raw!r} → {parsed.value} {unit.value}"))
    if row.footnotes:
        out.checks.append(Check("脚注", True, f"行尾脚注 {row.footnotes}（不影响数值）"))
    out.status = "ok"
    return out


def _cross_checks(report: Report, tables: list[Table],
                  ctx: dict[str, Period]) -> list[Check]:
    """只有抽取层该管的检查留在抽取层。

    - 期间/单位/表格定位、行块结构：这里检查；
    - "重算值是否与披露值一致"这类业务判定交给 `verify`，复用 CalcSpec 的容差对象，
      **不在抽取层再写一套公式和阈值**。
    """
    checks: list[Check] = []

    # 1) 同一「营业收入·本年累计」在不同表格里是否一致。
    #    只有真的有两处可比披露才叫"跨表"；只有一处时如实说明，不算通过。
    #
    #    "可比"的口径必须收窄，否则会把不同口径的数字当成冲突（BC-015）：
    #    - 口径标注为"本行/母公司"的表不纳入；未标注（None）的仍纳入——
    #      摘要表往往就靠页首一句"本集团…编制"承载口径，表内不重复写；
    #    - 同一张表里同期间出现多个 value 列的是分部/分产品列示，不是单值口径，
    #      直接比较会把分部收入当成"另一种披露"。
    def _comparable(t: Table) -> bool:
        if t.basis_text not in (None, "本集团"):
            return False
        same_period = [c for c in t.columns
                       if c.kind == "value" and c.period is not None
                       and c.period.key == ctx["current_ytd"].key]
        return len(same_period) <= 1

    all_hits = _find(tables, "营业收入", ctx["current_ytd"], "value", (), ctx)
    same_basis = [h for h in all_hits if _comparable(h[0])]
    skipped = len({id(h[0]) for h in all_hits}) - len({id(h[0]) for h in same_basis})
    places = {id(t) for t, _row, _col in same_basis}
    if len(places) >= 2:
        values = {_norm_num(row.cell(col) or "") for _t, row, col in same_basis}
        detail = "；".join(f"{row.cell(col)}@p{t.page}" for t, row, col in same_basis)
        checks.append(Check("营业收入本年累计跨表一致", len(values) <= 1, detail))
    elif len(places) == 1:
        page = same_basis[0][0].page
        checks.append(Check(
            "营业收入本年累计跨表核对：单处披露", True,
            f"第 {page} 页一处可比披露，未取得第二处可比披露；本条不构成跨表核验"
            + (f"（另有 {skipped} 张表口径未标注或为分部列示，未纳入比较）" if skipped else "")))
    else:
        checks.append(Check("营业收入本年累计跨表核对", False,
                            f"未找到可比披露（排除 {skipped} 张口径不明或分部列示的表）"
                            if skipped else "未找到可比披露"))

    # 2) 单季与累计不能混：用**期间、列、位置**证明没有混列。
    #    数值恰好在两种口径下相等是合法情形，不能拿来当正确性条件。
    q3 = report.by_code("revenue_q3_2026")
    ytd = report.by_code("revenue_ytd_2026")
    if q3 and ytd and q3.ok and ytd.ok and q3.period is not None and ytd.period is not None:
        checks.append(Check("单季/累计同表同行", q3.page == ytd.page
                            and q3.row_label == ytd.row_label,
                            f"q3=p{q3.page} ytd=p{ytd.page}"))
        checks.append(Check("单季/累计期间不同", q3.period.key != ytd.period.key,
                            f"{q3.period.key} vs {ytd.period.key}"))
        checks.append(Check("单季/累计取自不同列",
                            q3.column_label != ytd.column_label,
                            f"{q3.column_label!r} vs {ytd.column_label!r}"))
    return checks


def _norm_num(text: str) -> str:
    try:
        return str(parse_disclosed(text).value)
    except Exception:                              # noqa: BLE001
        return text


def _probe_parentheses(tables: list[Table], ctx: dict[str, Period]) -> dict:
    """括号负数/千分位的现场校验（只做检查，不落事实）。"""
    hits = _find(tables, "利息支出", ctx["current_q"], "value", (), ctx)
    if not hits:
        return {"name": "括号负数", "found": False}
    t, row, col = hits[0]
    raw = row.cell(col) or ""
    try:
        parsed = parse_disclosed(raw, default_unit=t.unit or UnitCode.CNY_MM)
        value = str(parsed.value)
        flags = list(parsed.flags)
        ok = parsed.value < 0
    except Exception as exc:                       # noqa: BLE001
        value, flags, ok = None, [], False
        raw = f"{raw} ({type(exc).__name__})"
    return {"name": "括号负数/千分位", "found": True, "page": t.page,
            "row": row.label, "raw": row.cell(col), "value": value,
            "flags": flags, "ok": ok}
