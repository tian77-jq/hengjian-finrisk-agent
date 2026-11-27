"""Bounded web-search authority: original-text provenance, fail-closed permissions.

P2A-1 is a PURE module: no model call, no HTTP, no database, no product entry
change. It validates structure proposed by a model against the user's original
message. It never judges semantics (negation, intent) with keywords or regex:
the structured ``web_intent`` comes from the model, and code only checks field
shape, boundaries and self-consistency.

The ``digest`` below is a plain hash used ONLY as an internal consistency check
for accidental field edits. It is not cryptographic authentication: there is no
key, no signature and no network verification. The real binding to this turn is
the sha256 of the original text plus re-slicing that text on every call.
"""
from __future__ import annotations

import hashlib
import json
import re

from ..errors import InvalidInput

VERSION = "web-authority-v1"
PERMISSIONS = ("required", "allowed", "forbidden", "conditional", "unspecified")
OUTGOING = ("required", "allowed")
_DIGITS = re.compile(r"\d[\d,.]*\d|\d")
_WHITESPACE = re.compile(r"\s+")


class WebAuthorityError(InvalidInput):
    """A local reason code with a message that never carries original text."""

    def __init__(self, reason_code, message):
        super().__init__(message)
        self.reason_code = reason_code


def _hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _span(value, length):
    """Valid full slice (start, end) from a model field, else None.

    ``bool`` is explicitly rejected despite being an ``int`` subclass, and
    extra keys are rejected so a model cannot smuggle source parameters.
    """
    if not isinstance(value, dict) or set(value) - {"start", "end"}:
        return None
    start, end = value.get("start"), value.get("end")
    if (not isinstance(start, int) or isinstance(start, bool)
            or not isinstance(end, int) or isinstance(end, bool)):
        return None
    if not (0 <= start < end <= length):
        return None
    return start, end


def _digest(payload):
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _quote_span(question, quote):
    """Locate an exact, unique quotation, including its original whitespace."""
    if not isinstance(quote, str) or not quote.strip():
        raise WebAuthorityError("web_quote_invalid", "原话引文为空或类型错误，未外发。")
    start = question.find(quote)
    if start == -1:
        raise WebAuthorityError("web_quote_not_found", "引文未出现在本轮原话中，未外发。")
    if question.find(quote, start + 1) != -1:
        raise WebAuthorityError("web_quote_ambiguous", "引文在本轮原话中有多处，请引用更完整的片段。")
    return start, start + len(quote)


def bind_web_authority(plan, question):
    """Freeze this turn's web permission from the plan and the original text.

    Missing or invalid fields produce a NON-outgoing record; they never block
    ordinary non-web questions. A fragment is not permission: only a proper
    structured intent together with a valid span makes the record outgoing.
    """
    if not isinstance(plan, dict) or not isinstance(question, str):
        raise WebAuthorityError("bind_input_invalid", "联网授权绑定输入类型不正确，未外发。")

    declared = plan.get("web_intent", "unspecified")
    reason = None
    if declared in PERMISSIONS:
        intent = declared
    else:
        intent, reason = "unspecified", "web_intent_invalid"

    span, text = None, None
    raw = plan.get("web_authorization_span")
    if "web_authorization_quote" in plan:
        try:
            start, end = _quote_span(question, plan["web_authorization_quote"])
        except WebAuthorityError as exc:
            reason = reason or exc.reason_code
        else:
            span = {"start": start, "end": end}
            text = question[start:end]
    elif raw is None:
        reason = reason or "web_authorization_span_missing"
    else:
        valid = _span(raw, len(question))
        if valid is None:
            reason = reason or "web_authorization_span_invalid"
        else:
            span = {"start": valid[0], "end": valid[1]}
            text = question[valid[0]:valid[1]]
            if not text.strip():
                reason = reason or "web_authorization_span_blank"

    if intent == "forbidden":
        # Negation comes from the model's structured field, never keyword matching.
        reason = "web_forbidden"
    elif intent == "conditional":
        # Conditions need semantic judgement; this module does not evaluate them.
        reason = reason or "web_conditional_not_satisfied"
    elif intent in OUTGOING and reason is None:
        reason = None
    elif reason is None:
        reason = "web_intent_unspecified"

    record = {
        "version": VERSION,
        "question_sha256": _hash(question),
        "web_intent": intent,
        "authorization_span": span,
        "authorization_text": text,
        "outbound": intent in OUTGOING and reason is None,
        "reason_code": reason,
    }
    record["digest"] = _digest(record)
    return record


def _verify(authority, question):
    """Re-check server data on every use; never echo the original text on error."""
    if not isinstance(authority, dict) or not isinstance(question, str):
        raise WebAuthorityError("authority_invalid", "联网授权记录不可用，未外发。")
    digest = authority.get("digest")
    if _digest({key: value for key, value in authority.items() if key != "digest"}) != digest:
        raise WebAuthorityError("authority_tampered", "联网授权记录字段被改动，未外发。")
    if authority.get("version") != VERSION or authority.get("question_sha256") != _hash(question):
        raise WebAuthorityError("authority_question_changed", "本轮原话已变化，授权不可复用，未外发。")
    span = authority.get("authorization_span")
    if span is not None:
        valid = _span(span, len(question))
        if valid is None or question[valid[0]:valid[1]] != authority.get("authorization_text"):
            raise WebAuthorityError("authority_span_changed", "授权片段与原始内容不一致，未外发。")
    intent = authority.get("web_intent")
    if intent not in PERMISSIONS or authority.get("outbound") is not True:
        raise WebAuthorityError("authority_not_outgoing", "本轮没有可外发的联网授权，未外发。")
    # 防止「服务端记录被改坏」的 fail-open：digest 可被重算，因此不能只信
    # outbound 这个布尔位。forbidden/conditional/unspecified 与 outbound=True
    # 逻辑矛盾，必须与 bind 时同一口径交叉校验；reason_code 也必须为空。
    # 这是结构一致性，不是密码学认证——真正的绑定仍来自原话 hash 与片段重切。
    if intent not in OUTGOING or authority.get("reason_code") is not None:
        raise WebAuthorityError("authority_intent_conflict", "授权意图与可外发状态冲突，未外发。")
    if span is None or not authority["authorization_text"].strip():
        raise WebAuthorityError("authority_span_changed", "授权片段缺失或为空，未外发。")


def _split_number_atom(question, start, end):
    """True when a slice boundary cuts through a number such as 2025 or 12,345.67."""
    for atom in _DIGITS.finditer(question):
        if atom.start() < start < atom.end() or atom.start() < end < atom.end():
            return True
    return False


def build_search_query(plan, question, authority):
    """Rebuild the query from original-text spans; never use ``plan.web_query``.

    The model may provide display text, but only server-side slicing of the
    user's own message reaches the search service. Segments may be reordered;
    code joins them with exactly one space, never by concatenating characters.
    """
    _verify(authority, question)
    if not isinstance(plan, dict):
        raise WebAuthorityError("plan_invalid", "检索计划不可用，未外发。")
    declared = plan.get("web_intent")
    if declared is not None and declared != authority.get("web_intent"):
        raise WebAuthorityError("web_intent_conflict", "本轮联网意图与已冻结授权冲突，未外发。")

    quoted = "web_query_quotes" in plan
    fragments_input = plan.get("web_query_quotes" if quoted else "web_query_spans")
    if not isinstance(fragments_input, list) or not (1 <= len(fragments_input) <= 8):
        raise WebAuthorityError("web_query_spans_invalid", "检索片段数量不合法，未外发。")

    fragments, placed = [], []
    for item in fragments_input:
        valid = _quote_span(question, item) if quoted else _span(item, len(question))
        if valid is None:
            raise WebAuthorityError("web_query_span_invalid", "检索片段越界或格式错误，未外发。")
        start, end = valid
        if any(not (end <= left or start >= right) for left, right in placed):
            raise WebAuthorityError("web_query_overlap", "检索片段重叠或重复，未外发。")
        placed.append((start, end))
        if len(_WHITESPACE.sub("", question[start:end])) < 2:
            raise WebAuthorityError("web_query_span_too_short", "检索片段过短，未外发。")
        if _split_number_atom(question, start, end):
            raise WebAuthorityError("web_query_number_split", "检索片段截断了数字，未外发。")
        fragments.append(question[start:end])

    query = " ".join(fragments)
    if len(_WHITESPACE.sub("", query)) < 4 or len(query) > 128:
        raise WebAuthorityError("web_query_length", "检索词长度不合法，未外发。")
    return query


def require_fetch_authority(question, authority):
    """Same frozen permission governs a fetch; search_id/URL checks stay in _web."""
    _verify(authority, question)
    return None
