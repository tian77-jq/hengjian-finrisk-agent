"""P3A：用户纪要/计划逐项核验纯模块（chat-document-review-v1）。

本模块没有模型调用、HTTP 请求或数据库写入，未运行任何测试，还需要本地独立复验。
外部假设（接线时核对）：
- ..errors.InvalidInput 接受单个字符串消息；本模块尽量附加 reason_code，消息以 "<code>: " 开头；
- chat-content-v1 的 heading、paragraph、table 使用现有文字片段和表头合同。

三层分开：
- 代码核对：确认文档身份（本会话附件 id、原始文件 sha256、text 的 UTF-8 sha256）；由服务器回切原文 span；
  把每个绑定维度与服务端披露值逐项比对；核对计划结构（顺序/依赖/无环）。
- 模型语义候选：断言切分、assertion_type、绑定维度抽取、model_semantic_advice。
  这些只作为候选身份标注，代码不把它们升级为结论。
- 人工复核：本模块不产生也不接受人工复核，固定输出 human_review_status='not_reviewed'。
不调用 assertion_advisory.request_advisory，不产生 advisory_id、record_review、正式 Claim、SUPPORTED 或 accepted。
数字相同不等于语义支持；planned 不等于已执行，产品也没有交易或购买工具。

输入契约
proposal = {document_attachment_id, document_sha256, document_text_sha256,
            kind: memo_review | plan_review, items: [1..32]}
公共 item 字段：id(str)、span{start,end}（Python Unicode 码点偏移，int 且非 bool）、
  可选 model_semantic_advice ∈ supported_candidate / unsupported_candidate / uncertain。
  模型回传的 quote、text 或数字证据一律不采信。
memo item：assertion_type ∈ numeric / comparison / semantic
  所有数值绑定另含 value_span，精确指向本条原文中的数值字面量，不能只回传数值。
  numeric：bindings[1..16]，每项为 {reference, entity, field_code, period{start,end,type},
           basis, currency, unit_code(UnitCode 值), value(Decimal 字符串)}
  comparison：relation='same_period_last_year'，bindings 恰好 2 项，每项为
           {role: current|prior, reference, entity, field_code, expected_period{start,end,type},
            basis, currency, unit_code, value}；expected_period 是断言声称该值所属的期间，
           必须与所引来源记录的期间一致（引用对位）。两期值比较只在代码中进行，不另算同比。
  semantic：bindings 可省略；如提供，只用 {reference} 定位，不给数值结论。
  缺维度判 insufficient_evidence；字段类型错误判 invalid_item，且只影响该项。
plan item：order(正整数，非 bool)、depends_on[str]、checks[str]、pending_constraints[str]，
  status 可省略或为 'planned'；其他状态（completed/executed 等）或未知字段判 invalid_plan。
attachments：本会话服务端列表 [{id, name, sha256, text, document_evidence}]，不从 proposal 补建。
observations：服务端 chat-observation-v1 投影。只有满足以下条件的记录可作数值证据：
  kind='披露值'，source_ref 在同一 observation.source_refs 中，且带 document/page/document_sha256。
  计算值只能用于定位；comparison_records、risk_review.claims 本批未适配，判 insufficient_evidence。

code_status 取值：
- matched_candidate：所有必需维度都有证据且一致，仍未人审；
- mismatch / insufficient_evidence；
- period_reversed：主体/指标/口径/币种/单位族一致、引用期间正确，而两期值恰好对调；
- semantic_pending / invalid_item / planned / invalid_plan。
"""
from __future__ import annotations

import hashlib
import re
from datetime import date
from decimal import Decimal, InvalidOperation

from ..enums import MONEY_UNITS, RATIO_UNITS, UnitCode
from ..errors import (AmbiguousNumber, EmptyNumber, InvalidInput, MissingValue,
                      NumberParseError, UnitMismatch, UnsupportedNumberForm)
from ..numfmt import UNIT_LABEL, convert, parse_disclosed, quantize
from .chat_observation import _FIELD  # 复用现有字段标签，未知标签不猜
from .chat_search import _split_number_atom

CONTRACT = "chat-document-review-v1"
OBSERVATION_VERSION = "chat-observation-v1"
KINDS = ("memo_review", "plan_review")
ASSERTION_TYPES = ("numeric", "comparison", "semantic")
ADVICE = ("supported_candidate", "unsupported_candidate", "uncertain")
RELATIONS = ("same_period_last_year",)
MAX_ITEMS = 32
MAX_BINDINGS = 16
MAX_PLAN_LIST = 16
MAX_TEXT = 500
MAX_ID = 64

CODE_SCOPE = ("document_identity_in_session", "file_and_text_sha256", "span_server_slice",
              "binding_dimensions_vs_disclosed_values", "plan_structure")
NOT_CHECKED = ("open_semantics", "causality_and_negation", "adjustment_and_revision",
               "disclosure_precision", "human_review")
NUMERIC_SCOPE = ("reference", "source_ref", "entity", "field_code", "period", "basis",
                 "currency", "unit_code", "value")
COMPARISON_SCOPE = NUMERIC_SCOPE + ("same_period_last_year", "evidence_pair_consistency")
SEMANTIC_SCOPE = ("reference_location_only",)
COMPARISON_NEXT_FIELDS = ("reference", "entity", "field_code", "period", "basis",
                          "currency", "unit", "value", "source_ref")

_HEX64 = re.compile(r"[0-9a-f]{64}")
_DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")
_LABEL_TO_FIELD = {label: code for code, label in _FIELD.items()}
_LABEL_TO_UNIT = {label: code for code, label in UNIT_LABEL.items()}
_PARSE_ERRORS = (AmbiguousNumber, EmptyNumber, MissingValue, NumberParseError,
                 UnitMismatch, UnsupportedNumberForm)
_ACCEPTED = frozenset({"match", "convertible", "not_applicable"})
_SETTLED = frozenset({"match", "precision_unverified"})
_MEMO_KEYS = frozenset({"id", "span", "assertion_type", "bindings", "relation",
                        "model_semantic_advice"})
_PLAN_KEYS = frozenset({"id", "span", "order", "depends_on", "checks",
                        "pending_constraints", "status", "model_semantic_advice"})


class _Defect(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _invalid(code: str, message: str) -> InvalidInput:
    error = InvalidInput(f"{code}: {message}")
    try:
        error.reason_code = code
    except AttributeError:
        pass
    return error


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _hex(value):
    if isinstance(value, str) and _HEX64.fullmatch(value.lower()):
        return value.lower()
    return None


def _plain(value):
    if _is_int(value):
        return str(value)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _parse_date(value):
    if type(value) is date:
        return value
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


# ---------------------------------------------------------------- 文档身份与跨度

def _document(proposal, attachments):
    attachment_id = proposal.get("document_attachment_id")
    if not isinstance(attachment_id, str) or not attachment_id:
        raise _invalid("document_attachment_id_invalid", "缺少本会话附件 id")
    file_sha = _hex(proposal.get("document_sha256"))
    text_sha = _hex(proposal.get("document_text_sha256"))
    if file_sha is None or text_sha is None:
        raise _invalid("document_hash_invalid", "文档 sha256 须为 64 位十六进制")
    if not isinstance(attachments, (list, tuple)):
        raise _invalid("attachments_invalid", "附件列表须由服务端提供")
    seen, found = set(), None
    for entry in attachments:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            raise _invalid("attachment_malformed", "服务端附件记录缺少 id")
        if entry["id"] in seen:
            raise _invalid("attachment_id_duplicate", "服务端附件 id 重复")
        seen.add(entry["id"])
        if entry["id"] == attachment_id:
            found = entry
    if found is None:
        raise _invalid("document_not_in_session", "文档不在本会话附件中")
    stored = _hex(found.get("sha256"))
    if stored is None or stored != file_sha:
        raise _invalid("document_version_mismatch", "原始文件 sha256 与本会话附件不一致")
    text = found.get("text")
    if not isinstance(text, str):
        raise _invalid("document_text_unavailable", "附件没有可核对的文本")
    try:
        actual = hashlib.sha256(text.encode("utf-8")).hexdigest()
    except UnicodeEncodeError:
        raise _invalid("document_text_unencodable", "附件文本无法按 UTF-8 编码") from None
    if actual != text_sha:
        raise _invalid("document_text_version_mismatch", "附件文本 sha256 与提案不一致")
    name = found.get("name") if isinstance(found.get("name"), str) else ""
    return {"attachment_id": attachment_id, "name": name, "document_sha256": file_sha,
            "document_text_sha256": text_sha, "text_length": len(text)}, text


def _span(item, text):
    span = item.get("span")
    if not isinstance(span, dict) or "start" not in span or "end" not in span:
        raise _Defect("span_missing")
    start, end = span["start"], span["end"]
    if not _is_int(start) or not _is_int(end):
        raise _Defect("span_not_integer")
    if start < 0 or end > len(text):
        raise _Defect("span_out_of_range")
    if start >= end:
        raise _Defect("span_empty_or_inverted")
    source = text[start:end]
    if not source.strip():
        raise _Defect("span_blank")
    return {"start": start, "end": end,
            "line_start": text.count("\n", 0, start) + 1,
            "line_end": text.count("\n", 0, end - 1) + 1}, source


def _duplicate_ids(items):
    counts = {}
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            counts[item["id"]] = counts.get(item["id"], 0) + 1
    return {key for key, count in counts.items() if count > 1}


def _base(index):
    return {"id": None, "index": index, "status": "invalid_item", "span": None,
            "source_text": None, "errors": [], "model_semantic_advice": None,
            "semantic_review_status": "unreviewed", "human_review_status": "not_reviewed"}


def _identify(entry, item, text, duplicates):
    value = item.get("id")
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_ID:
        raise _Defect("item_id_invalid")
    entry["id"] = value
    if value in duplicates:
        raise _Defect("item_id_not_unique")
    entry["span"], entry["source_text"] = _span(item, text)
    advice = item.get("model_semantic_advice")
    if advice is not None:
        if not isinstance(advice, str) or advice not in ADVICE:
            raise _Defect("model_semantic_advice_invalid")
        entry["model_semantic_advice"] = {"value": advice, "standing": "model_candidate"}


# ---------------------------------------------------------------- 服务端证据

def _evidence_index(observations):
    index = {"disclosure": {}, "calculation": set(), "comparison": set(),
             "defects": 0, "not_adapted": []}
    notes = set()
    for obs in observations:
        if not isinstance(obs, dict) or obs.get("version") != OBSERVATION_VERSION:
            index["defects"] += 1
            continue
        refs = obs.get("source_refs")
        refs = [ref for ref in refs if isinstance(ref, dict)] if isinstance(refs, list) else []
        records = obs.get("numeric_records")
        if records is not None and not isinstance(records, list):
            index["defects"] += 1
            records = None
        for record in records or []:
            if not isinstance(record, dict) or not isinstance(record.get("reference"), str):
                index["defects"] += 1
                continue
            if record.get("kind") == "披露值":
                index["disclosure"].setdefault(record["reference"], []).append((record, refs))
            elif record.get("kind") == "计算值":
                index["calculation"].add(record["reference"])
            else:
                index["defects"] += 1
        comparisons = obs.get("comparison_records")
        if isinstance(comparisons, list) and comparisons:
            for record in comparisons:
                if isinstance(record, dict) and isinstance(record.get("reference"), str):
                    index["comparison"].add(record["reference"])
            notes.add("comparison_records")
        review = obs.get("risk_review")
        if isinstance(review, dict) and review.get("claims"):
            notes.add("risk_review.claims")
    if "comparison_records" in notes:
        index["not_adapted"].append({"source": "comparison_records",
                                     "reason": "comparison_record_lacks_dimensions",
                                     "next_batch_fields": list(COMPARISON_NEXT_FIELDS)})
    if "risk_review.claims" in notes:
        index["not_adapted"].append({"source": "risk_review.claims",
                                     "reason": "risk_claims_not_adapted"})
    return index


def _resolve(index, reference):
    rows = index["disclosure"].get(reference)
    if not rows:
        if reference in index["calculation"]:
            return None, "calculation_reference_not_disclosure"
        if reference in index["comparison"]:
            return None, "comparison_record_lacks_dimensions"
        return None, "reference_not_found"
    if any(row[0] != rows[0][0] for row in rows[1:]):
        return None, "reference_ambiguous"
    record, refs = rows[0]
    source_ref = record.get("source_ref")
    if not isinstance(source_ref, str) or not source_ref:
        return None, "source_ref_missing"
    sources = [ref for ref in refs if ref.get("reference") == source_ref]
    if not sources:
        return None, "source_ref_not_in_observation"
    if any(ref != sources[0] for ref in sources[1:]):
        return None, "source_ref_ambiguous"
    source = sources[0]
    document = source.get("document")
    if not ((isinstance(document, str) and document) or _is_int(document)) \
            or not _is_int(source.get("page")) or source["page"] < 1 \
            or _hex(source.get("document_sha256")) is None:
        return None, "source_ref_incomplete"
    return _normalize(record, source), None


def _evidence_unit(value):
    if not isinstance(value, str):
        return None
    if value in _LABEL_TO_UNIT:
        return _LABEL_TO_UNIT[value]
    try:
        return UnitCode(value)
    except ValueError:
        return None


def _evidence_value(raw, unit):
    if unit is None:
        return None, "evidence_unit_unknown"
    if raw is None:
        return None, "evidence_value_missing"
    if isinstance(raw, (bool, float)):
        return None, "evidence_value_not_decimal"
    if isinstance(raw, Decimal):
        if not raw.is_finite():
            return None, "evidence_value_not_decimal"
        raw = format(raw, "f")
    elif isinstance(raw, int):
        raw = str(raw)
    elif not isinstance(raw, str):
        return None, "evidence_value_not_decimal"
    try:
        parsed = parse_disclosed(raw, default_unit=unit)
    except _PARSE_ERRORS:
        return None, "evidence_value_unparseable"
    if parsed.repaired:
        return None, "evidence_value_repaired_needs_review"
    if parsed.unit != unit:
        return None, "evidence_value_unit_conflict"
    return parsed.value, None


def _evidence_period(period):
    if not isinstance(period, dict):
        return None
    start, end = _parse_date(period.get("start")), _parse_date(period.get("end"))
    kind = _plain(period.get("type"))
    if start is None or end is None or kind is None:
        return None
    return {"start": start.isoformat(), "end": end.isoformat(), "type": kind}


def _normalize(record, source):
    field_code = record.get("field_code")
    if not isinstance(field_code, str) or not field_code:
        label = record.get("label")
        field_code = _LABEL_TO_FIELD.get(label) if isinstance(label, str) else None
    unit = _evidence_unit(record.get("unit"))
    value, value_reason = _evidence_value(record.get("value"), unit)
    return {
        "reference": record["reference"], "entity": _plain(record.get("entity")),
        "field_code": field_code, "basis": _plain(record.get("basis")),
        "currency": _plain(record.get("currency")),
        "period": _evidence_period(record.get("period")),
        "unit_code": unit, "value": value, "value_reason": value_reason,
        "source": {"reference": source["reference"], "document": source["document"],
                   "page": source["page"], "section": _plain(source.get("section")),
                   "location": _plain(source.get("location")),
                   "announcement": _plain(source.get("announcement")),
                   "document_sha256": _hex(source.get("document_sha256"))},
    }


def _evidence_view(evidence):
    view = {key: evidence[key] for key in
            ("reference", "entity", "field_code", "basis", "currency", "period", "source")}
    view["unit_code"] = str(evidence["unit_code"]) if evidence["unit_code"] is not None else None
    view["value"] = format(evidence["value"], "f") if evidence["value"] is not None else None
    return view


# ---------------------------------------------------------------- 模型绑定（候选）

def _text_field(binding, key):
    value = binding.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise _Defect(f"binding_{key}_invalid")
    return value.strip() or None


def _claim_period(binding, key):
    period = binding.get(key)
    if period is None:
        return None
    if not isinstance(period, dict):
        raise _Defect(f"binding_{key}_invalid")
    parts = [period.get(name) for name in ("start", "end", "type")]
    if any(part is None for part in parts):
        return None
    start, end = _parse_date(parts[0]), _parse_date(parts[1])
    if start is None or end is None or not isinstance(parts[2], str) \
            or not parts[2].strip() or start > end:
        raise _Defect(f"binding_{key}_invalid")
    return {"start": start.isoformat(), "end": end.isoformat(), "type": parts[2].strip()}


def _claim(binding, period_key):
    unit_code = unsupported = None
    unit = binding.get("unit_code")
    if unit is not None:
        if not isinstance(unit, str):
            raise _Defect("binding_unit_code_invalid")
        try:
            unit_code = UnitCode(unit)
        except ValueError:
            unsupported = unit[:32]
    value = None
    raw = binding.get("value")
    if raw is not None:
        if not isinstance(raw, str) or not _DECIMAL.fullmatch(raw.strip()):
            raise _Defect("binding_value_not_decimal_string")
        value = Decimal(raw.strip())
    return {"reference": _text_field(binding, "reference"),
            "entity": _text_field(binding, "entity"),
            "field_code": _text_field(binding, "field_code"),
            "basis": _text_field(binding, "basis"),
            "currency": _text_field(binding, "currency"),
            "period": _claim_period(binding, period_key),
            "unit_code": unit_code, "unit_unsupported": unsupported, "value": value}


def _claimed_view(claim):
    unit = str(claim["unit_code"]) if claim["unit_code"] is not None else claim["unit_unsupported"]
    return {"entity": claim["entity"], "field_code": claim["field_code"],
            "period": claim["period"], "basis": claim["basis"], "currency": claim["currency"],
            "unit_code": unit,
            "value": format(claim["value"], "f") if claim["value"] is not None else None}


def _binding_list(item, minimum, maximum):
    bindings = item.get("bindings")
    if bindings is None and minimum == 0:
        return []
    if not isinstance(bindings, list) or not minimum <= len(bindings) <= maximum:
        raise _Defect("bindings_invalid")
    if not all(isinstance(binding, dict) for binding in bindings):
        raise _Defect("binding_not_object")
    return bindings


# ---------------------------------------------------------------- 维度比较

def _cmp(claimed, evidence):
    if claimed is None:
        return "missing_in_binding"
    if evidence is None:
        return "missing_in_evidence"
    return "match" if claimed == evidence else "mismatch"


def _unit_status(claim, evidence):
    if claim["unit_unsupported"] is not None:
        return "unsupported_in_binding"
    if claim["unit_code"] is None:
        return "missing_in_binding"
    if evidence["unit_code"] is None:
        return "missing_in_evidence"
    if claim["unit_code"] == evidence["unit_code"]:
        return "match"
    if claim["unit_code"] in MONEY_UNITS and evidence["unit_code"] in MONEY_UNITS:
        return "convertible"
    return "mismatch"  # PCT 与 PP、比率与金额不等同


def _currency_status(claim, evidence):
    unit = claim["unit_code"] or evidence["unit_code"]
    if unit in RATIO_UNITS:
        return "not_applicable"
    return _cmp(claim["currency"], evidence["currency"])


def _value_relation(claim_value, claim_unit, evidence_value, evidence_unit):
    """精确 Decimal 比较；仅能由舍入解释的差异标 precision_unverified，不编容差。"""
    if claim_value is None:
        return "missing_in_binding"
    if evidence_value is None:
        return "missing_in_evidence"
    try:
        evidence_in_claim = convert(evidence_value, evidence_unit, claim_unit)
        claim_in_evidence = convert(claim_value, claim_unit, evidence_unit)
    except UnitMismatch:
        return "not_compared"
    if evidence_in_claim == claim_value:
        return "match"
    try:
        if quantize(evidence_in_claim, -claim_value.as_tuple().exponent) == claim_value \
                or quantize(claim_in_evidence, -evidence_value.as_tuple().exponent) == evidence_value:
            return "precision_unverified"
    except InvalidOperation:
        return "precision_unverified"
    return "mismatch"


def _dim_status(values):
    values = list(values)
    if "mismatch" in values:
        return "mismatch"
    if any(value not in _ACCEPTED for value in values):
        return "insufficient_evidence"
    return "matched_candidate"


def _aggregate(statuses):
    statuses = list(statuses)
    if "mismatch" in statuses:
        return "mismatch"
    if "insufficient_evidence" in statuses:
        return "insufficient_evidence"
    return "matched_candidate"


def _check_binding(binding, index, period_key, with_value):
    claim = _claim(binding, period_key)
    result = {"reference": claim["reference"], "claimed": _claimed_view(claim),
              "evidence": None, "dimensions": {}, "reasons": [],
              "status": "insufficient_evidence"}
    if claim["reference"] is None:
        result["reasons"].append("binding_reference_missing")
        return result, claim, None
    evidence, reason = _resolve(index, claim["reference"])
    if evidence is None:
        result["reasons"].append(reason)
        return result, claim, None
    result["evidence"] = _evidence_view(evidence)
    unit = _unit_status(claim, evidence)
    dims = {"entity": _cmp(claim["entity"], evidence["entity"]),
            "field_code": _cmp(claim["field_code"], evidence["field_code"]),
            "period": _cmp(claim["period"], evidence["period"]),
            "basis": _cmp(claim["basis"], evidence["basis"]),
            "currency": _currency_status(claim, evidence),
            "unit_code": unit}
    if with_value:
        dims["value"] = (_value_relation(claim["value"], claim["unit_code"],
                                         evidence["value"], evidence["unit_code"])
                         if unit in ("match", "convertible") else "not_compared")
    else:
        dims["value_presence"] = ("missing_in_binding" if claim["value"] is None else
                                  "missing_in_evidence" if evidence["value"] is None else "match")
    if evidence["value_reason"]:
        result["reasons"].append(evidence["value_reason"])
    result["dimensions"] = dims
    result["reasons"].extend(f"{key}:{value}" for key, value in dims.items()
                             if value not in _ACCEPTED)
    result["status"] = _dim_status(dims.values())
    return result, claim, evidence


# ---------------------------------------------------------------- memo 断言

def _numeric(item, index):
    bindings = _binding_list(item, 1, MAX_BINDINGS)
    results = [_check_binding(binding, index, "period", True)[0] for binding in bindings]
    return {"status": _aggregate(result["status"] for result in results),
            "bindings": results, "checked_scope": list(NUMERIC_SCOPE)}


def _minus_year(day):
    try:
        return day.replace(year=day.year - 1)
    except ValueError:
        return day.replace(year=day.year - 1, day=28)


def _prior_year(prior, current):
    return (prior["type"] == current["type"]
            and _minus_year(date.fromisoformat(current["start"])).isoformat() == prior["start"]
            and _minus_year(date.fromisoformat(current["end"])).isoformat() == prior["end"])


def _same_amount(left, left_unit, right, right_unit):
    try:
        return convert(right, right_unit, left_unit) == left
    except UnitMismatch:
        return False


def _comparison(item, index):
    if item.get("relation") not in RELATIONS:
        raise _Defect("relation_unsupported")
    bindings = _binding_list(item, 2, 2)
    roles = [binding.get("role") for binding in bindings]
    if not all(isinstance(role, str) for role in roles) or sorted(roles) != ["current", "prior"]:
        raise _Defect("comparison_roles_invalid")
    checked = {}
    for binding in bindings:
        result, claim, evidence = _check_binding(binding, index, "expected_period", False)
        result["role"] = binding["role"]
        checked[binding["role"]] = (result, claim, evidence)
    current, prior = checked["current"], checked["prior"]
    if current[1]["period"] is not None and prior[1]["period"] is not None \
            and not _prior_year(prior[1]["period"], current[1]["period"]):
        raise _Defect("comparison_periods_not_same_period_last_year")
    out = {"relation": "same_period_last_year", "bindings": [current[0], prior[0]],
           "pair_checks": {"reasons": []}, "checked_scope": list(COMPARISON_SCOPE)}
    pair = out["pair_checks"]
    statuses = {current[0]["status"], prior[0]["status"]}
    if "mismatch" in statuses:
        out["status"] = "mismatch"
        return out
    if "insufficient_evidence" in statuses:
        out["status"] = "insufficient_evidence"
        return out
    (_, cur_claim, cur_ev), (_, pri_claim, pri_ev) = current, prior
    if cur_ev["reference"] == pri_ev["reference"]:
        pair["reasons"].append("same_reference_twice")
        out["status"] = "insufficient_evidence"
        return out
    consistent = (all(cur_ev[key] == pri_ev[key]
                      for key in ("entity", "field_code", "basis", "currency"))
                  and (cur_ev["unit_code"] == pri_ev["unit_code"]
                       or {cur_ev["unit_code"], pri_ev["unit_code"]} <= MONEY_UNITS))
    pair["evidence_pair_consistent"] = consistent
    if not consistent:
        pair["reasons"].append("evidence_pair_dimension_inconsistent")
        out["status"] = "mismatch"
        return out
    straight = (_value_relation(cur_claim["value"], cur_claim["unit_code"], cur_ev["value"], cur_ev["unit_code"]),
                _value_relation(pri_claim["value"], pri_claim["unit_code"], pri_ev["value"], pri_ev["unit_code"]))
    swapped = (_value_relation(cur_claim["value"], cur_claim["unit_code"], pri_ev["value"], pri_ev["unit_code"]),
               _value_relation(pri_claim["value"], pri_claim["unit_code"], cur_ev["value"], cur_ev["unit_code"]))
    distinct = not _same_amount(cur_ev["value"], cur_ev["unit_code"], pri_ev["value"], pri_ev["unit_code"])
    pair["straight"], pair["swapped"] = list(straight), list(swapped)
    if straight == ("match", "match"):
        out["status"] = "matched_candidate"
    elif swapped == ("match", "match") and distinct:
        out["status"] = "period_reversed"
    elif all(value in _SETTLED for value in straight) \
            or (distinct and all(value in _SETTLED for value in swapped)):
        pair["reasons"].append("precision_unverified")
        out["status"] = "insufficient_evidence"
    else:
        out["status"] = "mismatch"
    return out


def _semantic(item, index):
    located = []
    for binding in _binding_list(item, 0, MAX_BINDINGS):
        reference = binding.get("reference")
        if not isinstance(reference, str) or not reference.strip():
            raise _Defect("binding_reference_invalid")
        evidence, reason = _resolve(index, reference.strip())
        located.append({"reference": reference.strip(), "located": evidence is not None,
                        "reasons": [reason] if reason else [],
                        "evidence": _evidence_view(evidence) if evidence else None})
    # 开放语义、因果与否定没有机械结论：一律待人工判断
    return {"status": "semantic_pending", "bindings": located,
            "checked_scope": list(SEMANTIC_SCOPE)}


def _value_anchor_errors(item, entry, text):
    """Compare numeric proposals against the memo's own literal before using evidence."""
    bindings = _binding_list(item, 1, MAX_BINDINGS)
    failures = []
    for index, binding in enumerate(bindings, 1):
        try:
            span, literal = _span({"span": binding.get("value_span")}, text)
        except _Defect:
            failures.append(f"value_span_invalid:{index}")
            continue
        if not entry["span"]["start"] <= span["start"] < span["end"] <= entry["span"]["end"]:
            failures.append(f"value_span_outside_item:{index}")
            continue
        if (_split_number_atom(text, span["start"], span["end"])
                or (span["start"] and text[span["start"] - 1] in "+-")):
            failures.append(f"value_span_splits_number:{index}")
            continue
        unit = _evidence_unit(binding.get("unit_code"))
        declared = binding.get("value")
        proposed, _ = _evidence_value(declared, unit)
        original, _ = _evidence_value(literal, unit)
        if not isinstance(declared, str) or proposed is None or original != proposed:
            failures.append(f"value_literal_mismatch:{index}")
    return failures


def _memo_item(position, item, text, duplicates, index):
    entry = _base(position)
    if not isinstance(item, dict):
        entry["errors"] = ["item_not_object"]
        return entry
    try:
        _identify(entry, item, text, duplicates)
        kind = item.get("assertion_type")
        if not isinstance(kind, str) or kind not in ASSERTION_TYPES:
            raise _Defect("assertion_type_invalid")
        entry["assertion_type"] = kind
        if kind != "semantic" and (failures := _value_anchor_errors(item, entry, text)):
            entry.update(status="insufficient_evidence", errors=failures)
            return entry
        handler = {"numeric": _numeric, "comparison": _comparison, "semantic": _semantic}[kind]
        result = handler(item, index)
    except _Defect as defect:
        entry["status"] = "invalid_item"
        entry["errors"] = [defect.code]
        return entry
    entry["ignored_model_fields"] = sorted(str(key) for key in item if key not in _MEMO_KEYS)
    entry.update(result)
    return entry


# ---------------------------------------------------------------- plan 计划

def _plan_list(item, key):
    value = item.get(key)
    if not isinstance(value, list) or len(value) > MAX_PLAN_LIST:
        raise _Defect(f"{key}_invalid")
    out = []
    for entry in value:
        if not isinstance(entry, str) or not entry.strip() or len(entry) > MAX_TEXT:
            raise _Defect(f"{key}_invalid")
        out.append(entry.strip())
    return out


def _plan_item(position, item, text, duplicates):
    entry = _base(position)
    entry.update(order=None, depends_on=[], checks=[], pending_constraints=[])
    if not isinstance(item, dict):
        entry["errors"] = ["item_not_object"]
        return entry
    try:
        _identify(entry, item, text, duplicates)
    except _Defect as defect:
        entry["errors"] = [defect.code]
        return entry
    errors = []
    extra = sorted(str(key) for key in item if key not in _PLAN_KEYS)
    if extra:
        errors.append("unexpected_fields")
        entry["unexpected_fields"] = extra
    if item.get("status", "planned") != "planned":
        errors.append("status_not_planned")  # completed/executed 等不修饰成已完成
    order = item.get("order")
    if _is_int(order) and order >= 1:
        entry["order"] = order
    else:
        errors.append("order_invalid")
    deps = item.get("depends_on")
    if isinstance(deps, list) and len(deps) <= MAX_PLAN_LIST \
            and all(isinstance(dep, str) and dep.strip() for dep in deps) \
            and len(set(deps)) == len(deps):
        entry["depends_on"] = list(deps)
    else:
        errors.append("depends_on_invalid")
    for key in ("checks", "pending_constraints"):
        try:
            entry[key] = _plan_list(item, key)
        except _Defect as defect:
            errors.append(defect.code)
    entry["errors"] = errors
    entry["status"] = "invalid_plan" if errors else "planned"
    return entry


def _plan_relations(entries):
    """依赖存在/无自身依赖/无环/order 唯一且与依赖一致；非法项及其下游单列 invalid_plan。"""
    by_id = {e["id"]: e for e in entries if e["status"] in ("planned", "invalid_plan")}
    planned = {key: e for key, e in by_id.items() if e["status"] == "planned"}
    flags = {key: [] for key in planned}
    orders = {}
    for key, e in planned.items():
        orders.setdefault(e["order"], []).append(key)
        if key in e["depends_on"]:
            flags[key].append("depends_on_self")
        if any(dep not in by_id for dep in e["depends_on"]):
            flags[key].append("depends_on_unknown")
    for keys in orders.values():
        if len(keys) > 1:
            for key in keys:
                flags[key].append("order_not_unique")

    def reaches(start, target):
        stack, seen = list(planned[start]["depends_on"]), set()
        while stack:
            node = stack.pop()
            if node == target:
                return True
            if node in planned and node not in seen:
                seen.add(node)
                stack.extend(planned[node]["depends_on"])
        return False

    for key, e in planned.items():
        if key not in e["depends_on"] and reaches(key, key):
            flags[key].append("dependency_cycle")
        if any(dep in planned and planned[dep]["order"] >= e["order"] for dep in e["depends_on"]):
            flags[key].append("order_conflicts_dependency")
    for key, codes in flags.items():
        if codes:
            planned[key]["errors"].extend(codes)
            planned[key]["status"] = "invalid_plan"
    changed = True
    while changed:
        changed = False
        for e in planned.values():
            if e["status"] == "planned" and any(
                    dep in by_id and by_id[dep]["status"] != "planned" for dep in e["depends_on"]):
                e["errors"].append("dependency_invalid")
                e["status"] = "invalid_plan"
                changed = True


def review_document(proposal, attachments, observations):
    if not isinstance(proposal, dict):
        raise _invalid("proposal_invalid", "提案须为对象")
    kind = proposal.get("kind")
    if not isinstance(kind, str) or kind not in KINDS:
        raise _invalid("kind_invalid", "kind 须为 memo_review 或 plan_review")
    items = proposal.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
        raise _invalid("items_invalid", f"items 须为 1..{MAX_ITEMS} 项列表")
    if not isinstance(observations, (list, tuple)):
        raise _invalid("observations_invalid", "观察列表须由服务端提供")
    document, text = _document(proposal, attachments)
    duplicates = _duplicate_ids(items)
    scope = {"code_checked": list(CODE_SCOPE), "not_checked": list(NOT_CHECKED)}
    if kind == "memo_review":
        index = _evidence_index(observations)
        entries = [_memo_item(i, item, text, duplicates, index) for i, item in enumerate(items)]
        scope["observation_defects"] = index["defects"]
        scope["not_adapted"] = index["not_adapted"]
    else:
        entries = [_plan_item(i, item, text, duplicates) for i, item in enumerate(items)]
        _plan_relations(entries)
    summary = {}
    for entry in entries:
        summary[entry["status"]] = summary.get(entry["status"], 0) + 1
    return {"contract": CONTRACT, "kind": kind, "document": document, "items": entries,
            "summary": summary, "scope": scope, "standing": "candidate_only",
            "semantic_review_status": "unreviewed", "human_review_status": "not_reviewed"}


_STATUS_LABEL = {
    "matched_candidate": "绑定值与披露值一致（候选，未人审）",
    "mismatch": "与披露值不一致", "insufficient_evidence": "证据不足，待核",
    "period_reversed": "疑似两期数值对调", "semantic_pending": "语义断言，待人工判断",
    "invalid_item": "结构缺损，未核对", "planned": "计划中（未执行）",
    "invalid_plan": "计划结构被拒绝（未执行）",
}
_ADVICE_LABEL = {"supported_candidate": "模型候选：可能支持",
                 "unsupported_candidate": "模型候选：可能不支持",
                 "uncertain": "模型候选：不确定"}
_HUMAN = "未人工复核"


def _para(text):
    return {"kind": "paragraph", "text": [{"text": str(text), "strong": False}]}


def _cell(value):
    return "" if value is None else str(value)


def _lines(entry):
    span = entry.get("span") if isinstance(entry.get("span"), dict) else {}
    return f"{_cell(span.get('line_start'))}-{_cell(span.get('line_end'))}" if span else ""


def review_blocks(review):
    """原文一律作字面文本；不输出 hash/内部字段；人审列固定为未人工复核，不随数据升级。"""
    if not isinstance(review, dict) or review.get("contract") != CONTRACT \
            or review.get("kind") not in KINDS or not isinstance(review.get("items"), list):
        raise _invalid("review_invalid", "不是 chat-document-review-v1 核验结果")
    entries = [e for e in review["items"] if isinstance(e, dict)]
    blocks = []
    if review["kind"] == "memo_review":
        blocks.append({"kind": "heading", "level": 3, "text": "纪要逐条核对"})
        blocks.append(_para("代码只核对引用、数值和已解析字段；语义建议来自模型候选，全部未经人工复核。"))
        rows, detail = [], []
        for e in entries:
            advice = e.get("model_semantic_advice")
            advice = _ADVICE_LABEL.get(advice.get("value"), "") if isinstance(advice, dict) else "无"
            errors = "；".join(_cell(code) for code in e.get("errors") or [])
            rows.append([_cell(e.get("id")), _lines(e), _cell(e.get("source_text")),
                         _STATUS_LABEL.get(e.get("status"), "未知状态") + (f"（{errors}）" if errors else ""),
                         advice, _HUMAN])
            for b in e.get("bindings") or []:
                if not isinstance(b, dict):
                    continue
                source = (b.get("evidence") or {}).get("source") or {}
                detail.append([_cell(e.get("id")), _cell(b.get("role")), _cell(b.get("reference")),
                               _STATUS_LABEL.get(b.get("status"), "仅定位" if "located" in b else ""),
                               "；".join(_cell(r) for r in b.get("reasons") or []),
                               _cell(source.get("page"))])
        blocks.append({"kind": "table", "columns": ["条目", "行", "原文", "代码核对", "模型建议", "人工复核"],
                       "rows": rows})
        if detail:
            blocks.append({"kind": "table", "columns": ["条目", "角色", "引用", "结论", "差异/缺口", "来源页"],
                           "rows": detail})
        blocks.append(_para("以上为代码核对与模型候选，不构成正式结论、舞弊认定或投资建议。"))
    else:
        blocks.append({"kind": "heading", "level": 3, "text": "计划结构核验"})
        ordered = sorted(entries, key=lambda e: (e.get("status") != "planned",
                                                 e.get("order") if _is_int(e.get("order")) else 0,
                                                 e.get("index") if _is_int(e.get("index")) else 0))
        rows = []
        for e in ordered:
            status = _STATUS_LABEL.get(e.get("status"), "未知状态")
            if e.get("status") != "planned" and e.get("errors"):
                status += "：" + "；".join(_cell(code) for code in e["errors"])
            rows.append([_cell(e.get("order")), _cell(e.get("id")), _lines(e), _cell(e.get("source_text")),
                         "、".join(_cell(d) for d in e.get("depends_on") or []),
                         "；".join(_cell(c) for c in e.get("checks") or []),
                         "；".join(_cell(c) for c in e.get("pending_constraints") or []),
                         status, _HUMAN])
        blocks.append({"kind": "table", "columns": ["顺序", "条目", "行", "原文", "依赖", "核验材料",
                                                    "待确认限制", "状态", "人工复核"], "rows": rows})
        blocks.append(_para("仅核验计划结构；产品没有交易或购买能力，所有步骤均未执行，未经人工复核。"))
    return [_content_block(block) for block in blocks]


def _content_block(raw):
    """Wrap literal content for the existing chat and HTML renderers."""
    def literal(value):
        return [{"text": str(value), "strong": False}]

    if raw["kind"] == "heading":
        return {"kind": "heading", "text": literal(raw["text"])}
    if raw["kind"] == "table":
        return {"kind": "table", "header": [literal(label) for label in raw["columns"]],
                "rows": [[literal(cell) for cell in row] for row in raw["rows"]]}
    return raw


# This is the proposal contract sent to the generation channel. review_document
# owns validation and uses only the server's attachment and observation records.
_SPAN_SCHEMA = {"type": "object", "properties": {"start": {"type": "integer"},
                "end": {"type": "integer"}}, "required": ["start", "end"]}
_PERIOD_SCHEMA = {"type": "object", "properties": {
    key: {"type": "string"} for key in ("start", "end", "type")}}
_STRING_LIST = {"type": "array", "items": {"type": "string"}}
_BINDING_SCHEMA = {"type": "object", "properties": {
    **{key: {"type": "string"} for key in
       ("reference", "entity", "field_code", "basis", "currency", "unit_code", "value")},
    "period": _PERIOD_SCHEMA,
    "expected_period": _PERIOD_SCHEMA,
    "value_span": _SPAN_SCHEMA,
    "role": {"type": "string", "enum": ["current", "prior"]},
}}
DOCUMENT_REVIEW_SCHEMA = {"type": "object", "properties": {
    "kind": {"type": "string", "enum": list(KINDS)},
    **{key: {"type": "string"} for key in
       ("document_attachment_id", "document_sha256", "document_text_sha256")},
    "items": {"type": "array", "minItems": 1, "maxItems": MAX_ITEMS, "items": {
        "type": "object", "properties": {
            "id": {"type": "string"}, "span": _SPAN_SCHEMA,
            "assertion_type": {"type": "string", "enum": list(ASSERTION_TYPES)},
            "model_semantic_advice": {"type": "string", "enum": list(ADVICE)},
            "relation": {"type": "string", "enum": list(RELATIONS)},
            "bindings": {"type": "array", "maxItems": MAX_BINDINGS, "items": _BINDING_SCHEMA},
            "order": {"type": "integer", "minimum": 1},
            "depends_on": _STRING_LIST, "checks": _STRING_LIST,
            "pending_constraints": _STRING_LIST,
            "status": {"type": "string", "enum": ["planned"]},
        }, "required": ["id", "span"],
    }},
}, "required": ["kind", "document_attachment_id", "document_sha256", "document_text_sha256", "items"]}
