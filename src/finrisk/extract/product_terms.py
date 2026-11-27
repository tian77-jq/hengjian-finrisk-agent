"""Locate product disclosures in a text-layer prospectus without merging share classes."""
from __future__ import annotations

from datetime import date
import re
from unicodedata import normalize

from ..wealth import OPEN_FREQUENCIES, PRODUCT_TYPES


CLAUSES = {
    "full_name": "产品名称", "product_code": "产品代码", "issuer": "产品管理人",
    "product_type": "产品类型", "risk_rating": "销售风险等级", "manager_rating": "管理人内部评级",
    "inception_date": "成立日期",
    "open_frequency": "开放与运作方式", "lockup_days": "锁定期",
    "management_fee": "固定管理费", "custody_fee": "托管费", "service_fee": "销售服务费",
    "subscription_fee": "认购费",
    "benchmark": "业绩比较基准", "term": "产品期限", "maturity": "产品到期日",
    "redemption": "申购、赎回及提前终止", "risk_disclosure": "风险揭示",
}
_EXACT = {
    "产品名称": "full_name", "产品代码": "product_code", "产品管理人": "issuer",
    "发行机构": "issuer", "产品类型": "product_type", "风险等级": "risk_rating",
    "销售风险等级": "risk_rating", "评级结果": "risk_rating", "产品成立日": "inception_date",
    "成立日期": "inception_date", "运作方式": "open_frequency", "开放频率": "open_frequency",
    "锁定期": "lockup_days", "固定管理费": "management_fee", "管理费": "management_fee",
    "托管费": "custody_fee", "销售服务费": "service_fee", "该类份额销售": "service_fee",
    "认购费": "subscription_fee",
    "业绩比较基准": "benchmark", "产品期限": "term", "产品到期日": "maturity",
}
_FEES = {"management_fee", "custody_fee", "service_fee", "subscription_fee"}
_DATE = re.compile(r"(?:(\d{4})年(\d{1,2})月(\d{1,2})日|(\d{4})-(\d{2})-(\d{2}))")
_RATING = re.compile(r"(?:产品代销机构.*?销售评级结果为)?(R[1-5])(?=$|[（(，。,\s])")
_FEE = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*(?:\(年化\)|/年)(?=$|[。；;，,\s])")
_BENCHMARK = re.compile(r"^(?:本)?理财产品(?:该类份额)?业绩比较基准\(年化\)为"
                        r"(\d+(?:\.\d+)?%\s*(?:[-–—至]\s*\d+(?:\.\d+)?%)?)(?=$|[，,。;(])")
_MANAGER_RATING = re.compile(r"^产品管理人对本理财产品的内部风险评级结果为(PR[1-5])(?=$|[，,。;(])")
_SECTION = re.compile(r"^[一二三四五六七八九十]+[、.]\s*(.{3,68})$")


def _date(raw: str) -> str | None:
    hit = _DATE.fullmatch(raw)
    if hit:
        groups = hit.groups()
        try:
            return date(*(int(value) for value in (groups[:3] if groups[0] else groups[3:]))).isoformat()
        except ValueError:
            pass
    return None


def _typed(key, raw):
    value = normalize("NFKC", raw).strip()
    if key in ("inception_date", "maturity"):
        return _date(value)
    if key == "product_code":
        return value if re.fullmatch(r"[A-Za-z0-9-]{3,36}", value) else None
    if key == "issuer":
        first = value.split("。", 1)[0]
        return first if first.endswith(("有限责任公司", "股份有限公司", "有限公司")) else None
    if key == "product_type":
        return next((code for code, label in PRODUCT_TYPES.items() if value in (code, label)), None)
    if key == "risk_rating":
        hit = _RATING.match(value)
        return hit[1] if hit else None
    if key == "open_frequency":
        return next((code for code, label in OPEN_FREQUENCIES.items()
                     if value in (code, label) or code == "closed" and value == "封闭式净值型"), None)
    if key in _FEES:
        if key == "subscription_fee" and value.split("。", 1)[0] in ("本产品不收取认购费", "免收认购费"):
            return "0"
        # Only an expressly annualized single rate. A tiered rate is retained verbatim.
        hit = _FEE.match(value)
        if hit and value.count("%") == 1:
            return hit[1]
        return None
    if key in ("lockup_days", "term"):
        hit = re.fullmatch(r"(\d+)天", value)
        return int(hit[1]) if hit else None
    if key == "benchmark":
        return value if value in ("无业绩比较基准", "不设基准") else None
    return value


def _entries(pages):
    for page, lines in pages:
        for line in lines:
            raw = line.text if not isinstance(line, str) else line
            normalized = normalize("NFKC", raw).strip()
            key = value = None
            left, sep, right = normalized.partition(":")
            if sep and left in _EXACT:
                key, value = _EXACT[left], raw.split("：", 1)[-1] if "：" in raw else raw.split(":", 1)[-1]
            elif not isinstance(line, str):
                words = line.words()
                if len(words) >= 2 and words[1].x0 - words[0].x1 >= 10:
                    label = normalize("NFKC", words[0].text)
                    key = _EXACT.get(label)
                    if label == "产品管理人(或":
                        key = "issuer"
                    value = "".join(word.text for word in words[1:])
            if key and value and key != "benchmark":
                yield key, page, value.strip(), _typed(key, value)
            if key == "benchmark" and value and _typed(key, value) is not None:
                yield key, page, value.strip(), _typed(key, value)
            if match := _BENCHMARK.match(normalized):
                yield "benchmark", page, raw, match[1]
            if match := _MANAGER_RATING.match(normalized):
                yield "manager_rating", page, raw, match[1]


def _sections(pages):
    lines = [(pg, line if isinstance(line, str) else line.text)
             for pg, page in pages for line in page]
    headings = [(idx, hit[1]) for idx, (_, raw) in enumerate(lines)
                if (hit := _SECTION.fullmatch(normalize("NFKC", raw).strip()))]
    bounds = [idx for idx, _ in headings] + [len(lines)]
    for pos, (idx, title) in enumerate(headings):
        if any(phrase in title for phrase in ("提前终止", "认购与到期", "开放和赎回")):
            key = "redemption"
        elif any(phrase in title for phrase in ("风险揭示", "风险提示")):
            key = "risk_disclosure"
        else:
            continue
        excerpts = {}
        for pg, line in lines[idx:bounds[pos + 1]]:
            excerpts.setdefault(pg, []).append(line)
        for pg, rows in excerpts.items():
            excerpt = "\n".join(rows)
            if len(excerpt) > 640:
                excerpt = excerpt[:640] + "（本页节选）"
            yield key, pg, excerpt, None


def locate_product_terms(pages, *, pages_total: int):
    """Each candidate has a verbatim snippet and a source page, even when unparsed."""
    indexed = {}
    for key, page, raw, value in (*_entries(pages), *_sections(pages)):
        entries = indexed.setdefault(key, [])
        candidate = {"page": page, "quote": raw, "value": value}
        if candidate not in entries:
            entries.append(candidate)
    if "product_code" not in indexed or "full_name" not in indexed:
        return None
    terms, product = [], {}
    for key, label in CLAUSES.items():
        candidates = indexed.get(key, [])
        values = {row["value"] for row in candidates if row["value"] is not None}
        if len(values) > 1:
            status = "conflict"
        elif len(values) == 1 and all(row["value"] is not None for row in candidates):
            status = "located"
            entry = next(iter(values))
            if key in _FEES:
                product.setdefault("fees", {})[key] = entry
            elif key not in ("term", "maturity", "manager_rating"):
                product[key] = entry
        else:
            status = "manual_check" if candidates else "missing"
        terms.append({"key": key, "label": label, "status": status, "sources": candidates[:12]})
    return {"clauses": terms, "product": product, "pages_total": pages_total, "pages_scanned": len(pages)}
