"""Structure verified text-layer evidence from the bytes uploaded to a conversation."""
from __future__ import annotations

from datetime import date
import re
from unicodedata import normalize

from ..enums import PeriodType
from ..extract.pipeline import extract_report
from ..extract.spec import WANTS, Want
from ..ids import issuer_id, listing_id
from ..pdf.tables import caption_unit, normalize_label, parse_period
from ..research import ReportIdentity


PDF_UPLOAD_LIMIT = 5_000_000
STRUCTURE_PAGE_LIMIT = 80
TEXT_PAGE_LIMIT = 40

_PERIOD = {
    "第一季度": ("q1", 3, 31), "半年度": ("semi", 6, 30),
    "第三季度": ("q3", 9, 30), "年度": ("annual", 12, 31),
}
_TITLE = re.compile(r"(20[0-9]{2})年(第一季度|半年度|第三季度|年度)报告")
_CODE = re.compile(r"(?:A股)?(?:证券|股票|公司)代码[:：]([036][0-9]{5})(?![0-9])")
_HEADINGS = (
    "主要会计数据和财务指标", "合并资产负债表和资产负债表", "合并现金流量表和现金流量表",
    "合并资产负债表", "合并财务状况表", "合并利润表", "合并现金流量表",
    "经营活动现金流量变动", "母公司资产负债表", "母公司利润表", "母公司现金流量表",
    "银行资产负债表", "银行利润表", "银行现金流量表",
    "非经常性损益项目和金额", "前十名股东持股情况",
)
_LABELS = {
    "revenue": {"营业收入", "营业总收入"},
    "revenue_yoy": {"营业收入", "营业总收入"},
    "net_profit_parent": {"净利润(归属于母公司股东)", "归属于母公司股东的净利润",
                          "归属于母公司所有者的净利润", "归属于上市公司股东的净利润"},
    "net_profit_parent_deducted": {"扣除非经常性损益的净利润(归属于母公司股东)",
                                 "归属于上市公司股东的扣除非经常性损益的净利润"},
    "ocf": {"经营活动产生的现金流量净额", "经营活动现金流量净额"},
    "total_assets": {"资产总额", "资产合计", "资产总计", "总资产"},
    "total_assets_yoy": {"资产总额", "资产合计", "总资产"},
    "total_liabilities": {"负债总额", "负债合计", "负债合计股东权益:"},
}
_EXTRA = (
    Want("profit_prior", "net_profit_parent", "归母净利润（上年同期）", "归母净利润", "prior_ytd"),
    Want("ocf_prior", "ocf", "经营现金流（上年同期）", "经营活动现金流量净额", "prior_ytd"),
    Want("liabilities_end", "total_liabilities", "负债总额（期末）", "负债合计", "current_end"),
    Want("liabilities_begin", "total_liabilities", "负债总额（上年末）", "负债合计", "prior_year_end"),
)
FINANCIAL_WANTS = WANTS + _EXTRA


def _clean(text: str) -> str:
    return "".join(normalize("NFKC", text).split())


def identify_report(cover: str) -> tuple[ReportIdentity, dict] | None:
    """Bind disclosure identity to an A-share listing and a formal cover title."""
    lines = [_clean(line) for line in cover.splitlines() if line.strip()][:16]
    codes = {m.group(1) for line in lines for m in _CODE.finditer(line)}
    titles = [(i, m) for i, line in enumerate(lines) if (m := _TITLE.fullmatch(line))]
    if len(codes) != 1 or len(titles) != 1:
        return None
    index, match = titles[0]
    name = lines[index - 1] if index else ""
    if not name.endswith("股份有限公司") or len(name) > 60 or index > 6:
        return None
    code = next(iter(codes))
    market = "SSE" if code.startswith("6") else "SZSE"
    kind, month, day = _PERIOD[match[2]]
    year = int(match[1])
    source = (f"第 1 页 · {name}", f"第 1 页 · {match[0]}", f"第 1 页 · 代码 {code}")
    identity = ReportIdentity(issuer_id(market=market, code=code), listing_id(market, code),
                              kind, date(year, 1, 1), date(year, month, day), source, "confirmed_rule")
    framework = None
    normalized = _clean(cover)
    if "中国会计准则" in normalized or "企业会计准则" in normalized:
        framework = "中国企业会计准则"
    elif "国际财务报告准则" in normalized:
        framework = "国际财务报告准则"
    return identity, {"company": name, "market": market, "code": code,
                      "accounting_framework": framework, **identity.as_dict()}


class ConsolidatedEvidencePolicy:
    def __init__(self, cover: str):
        normalized = _clean(cover)
        summary = normalized.rsplit("主要会计数据和财务指标", 2)
        self.cover_summary = (len(summary) == 3 and "本集团" in summary[1]
                              and "如下" in summary[-1])

    def table_title(self, table, page) -> str:
        for line in reversed([line for line in page.lines if line.y > table.y_top]):
            heading = _clean(line.text)
            for label in _HEADINGS:
                if heading.rstrip(":").endswith(label) or heading.endswith(label + "(续)"):
                    return label
        if table.page == 2 and self.cover_summary:
            return "主要会计数据和财务指标"
        return ""

    def accept_table(self, table, title: str) -> bool:
        if title in ("合并资产负债表和资产负债表", "合并现金流量表和现金流量表"):
            return table.basis_text == "本集团" and len(table.columns) == 2
        if title.startswith(("母公司", "银行")) or table.basis_text == "本行":
            return False
        if title in ("前十名股东持股情况", "非经常性损益项目和金额"):
            return False
        return (table.basis_text == "本集团" or title in (
                "合并资产负债表", "合并财务状况表", "合并利润表", "合并现金流量表")
                or table.page == 2 and title == "主要会计数据和财务指标" and self.cover_summary)

    def bind_columns(self, table, page, title: str) -> None:
        """Recover split headings only when each word aligns to one explicit group column."""
        if title not in ("合并资产负债表和资产负债表", "合并现金流量表和现金流量表"):
            return
        if len(table.columns) != 4:
            table.basis_text = None
            return
        above = sorted((line for line in page.lines if line.y > table.y_top), key=lambda line: -line.y)
        for index, line in enumerate(above[:-2]):
            markers = line.words()
            if [word.text for word in markers] != ["本集团", "本行"]:
                continue
            years, ends = above[index + 1].words(), above[index + 2].words()
            if len(years) != 4 or len(ends) != 4:
                continue
            if not all(abs(column.right - max(year.x1, end.x1)) <= 18
                       for column, year, end in zip(table.columns, years, ends)):
                continue
            if not all(abs(markers[i].x0 - table.columns[i * 2].right) <= 25 for i in range(2)):
                continue
            headers = [year.text + end.text for year, end in zip(years, ends)]
            try:
                periods = [parse_period(header) for header in headers]
            except ValueError:
                continue
            if None in periods or periods[:2] != periods[2:] or periods[0] == periods[1]:
                continue
            for column, header, period in zip(table.columns[:2], headers, periods):
                column.period, column.header, column.kind = period, (header,), "value"
            table.columns = table.columns[:2]
            table.basis_text = "本集团"
            for caption in reversed(above[:index]):
                if unit := caption_unit(caption.text):
                    table.unit, table.unit_text = unit, caption.text
                    break
            return

    def accept_row(self, want: Want, row) -> bool:
        label = _clean(normalize_label(row.label))
        if want.field_code == "basic_eps":
            return label == "基本每股收益" or label.startswith("基本每股收益(")
        return label in _LABELS[want.field_code]


def read_financial_report(data: bytes, name: str, cover: str):
    identified = identify_report(cover)
    if identified is None:
        return None, None, {
            "identity": None, "fields": [],
            "gaps": ["未从原件封面唯一确认上市公司、证券代码及报告期"],
        }
    identity, header = identified
    report = extract_report(data, file_name=name, start=identity.period_start,
                            end=identity.period_end, wants=FINANCIAL_WANTS,
                            evidence_policy=ConsolidatedEvidencePolicy(cover),
                            page_limit=STRUCTURE_PAGE_LIMIT)
    receipt = {"identity": header, "fields": [field.as_dict() for field in report.fields],
               "gaps": list(report.problems),
               "pages_scanned": min(STRUCTURE_PAGE_LIMIT, report.page_count), "pages_total": report.page_count}
    if not report.ok_fields:
        receipt["gaps"].append("封面可识别，但未找到主体、期间和单位都明确的财务单元格")
    return identity, report, receipt


def persist_for_chat(ws, cid: str, identity: ReportIdentity, report, header: dict):
    from ..api import ingest_report
    from ..ids import task_id

    seed = f"chat:financial:{cid}:{report.file_sha256}"
    try:
        task = ws.store.tasks.get(task_id(seed))
    except KeyError:
        task = ws.new_task(listing_market=header["market"], listing_code=header["code"],
                           period_start=identity.period_start, period_end=identity.period_end,
                           period_type=PeriodType.DURATION_YTD, report_type=identity.report_type,
                           data_asof=date.today(), seed=seed)
    result = ingest_report(ws, task, report, report_identity=identity)
    from ..risk_signals import build_risk_signals
    _, gaps = build_risk_signals(ws, task)
    return task, result, gaps
