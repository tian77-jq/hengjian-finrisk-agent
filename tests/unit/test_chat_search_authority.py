"""P2A-1 搜索来源授权纯模块测试。

只用纯函数与替身，不调用模型、HTTP、数据库或产品入口。
覆盖 P2A1-PURE-AUTHORITY-MODULE.txt 要求的全部合法与拒绝反例。
"""
import pytest

from finrisk.web.chat_search import (
    WebAuthorityError,
    bind_web_authority,
    build_search_query,
    require_fetch_authority,
)

QUESTION = "请检索交通银行2025年年报和招商银行2026年季报的公开资料"


def _span_of(question, fragment, offset=0):
    index = question.index(fragment, offset)
    return {"start": index, "end": index + len(fragment)}


def _authorized(question=QUESTION, intent="required"):
    plan = {"web_intent": intent,
            "web_authorization_span": {"start": 0, "end": len(question)}}
    return bind_web_authority(plan, question)


def test_normal_non_web_bind_does_not_raise():
    record = bind_web_authority({"web_intent": "unspecified"}, QUESTION)
    assert record["version"] == "web-authority-v1"
    assert record["outbound"] is False
    assert record["reason_code"] is not None
    assert record["question_sha256"]


@pytest.mark.parametrize(("quote", "reason"), [
    (None, "web_quote_invalid"),
    ("乙银行", "web_quote_not_found"),
    ("甲银行", "web_quote_ambiguous"),
    ("２０２", "web_query_number_split"),
])
def test_invalid_explicit_quotes_do_not_fall_back_to_legacy_offsets(quote, reason):
    question = "📄请搜索甲银行　２０２５ 年报告，甲银行"
    auth = bind_web_authority({"web_intent": "required", "web_authorization_quote": "请搜索"}, question)
    assert auth["authorization_span"] == {"start": 1, "end": 4}
    with pytest.raises(WebAuthorityError) as error:
        build_search_query({"web_query_quotes": [quote],
                            "web_query_spans": [_span_of(question, "甲银行　２０２５ 年报告")]}, question, auth)
    assert error.value.reason_code == reason


def test_explicit_invalid_authorization_cannot_use_legacy_offsets():
    auth = bind_web_authority({"web_intent": "required", "web_authorization_quote": "附件中的授权",
                              "web_authorization_span": {"start": 0, "end": 3}}, QUESTION)
    assert not auth["outbound"] and auth["reason_code"] == "web_quote_not_found"
    with pytest.raises(WebAuthorityError) as error:
        build_search_query({"web_intent": "required", "web_query_quotes": ["交通银行2025年年报"]}, QUESTION, auth)
    assert error.value.reason_code == "authority_not_outgoing"


def test_legal_years_2025_and_2026_preserved():
    authority = _authorized()
    spans = [_span_of(QUESTION, "交通银行2025年年报"),
             _span_of(QUESTION, "招商银行2026年季报")]
    query = build_search_query({"web_query_spans": spans}, QUESTION, authority)
    assert "2025" in query and "2026" in query
    assert query == "交通银行2025年年报 招商银行2026年季报"


def test_segments_can_be_reordered_with_single_space():
    authority = _authorized()
    spans = [_span_of(QUESTION, "招商银行2026年季报"),
             _span_of(QUESTION, "交通银行2025年年报")]
    query = build_search_query({"web_query_spans": spans}, QUESTION, authority)
    assert query == "招商银行2026年季报 交通银行2025年年报"


@pytest.mark.parametrize("fragments", [
    ["交通银行2025年年报"],
    ["交通银行", "2025年年报"],
    ["交通银行", "2025", "年年报"],
    ["交通银行", "2025", "年年报", "公开资料"],
])
def test_one_to_four_segments(fragments):
    authority = _authorized()
    spans = [_span_of(QUESTION, frag) for frag in fragments]
    query = build_search_query({"web_query_spans": spans}, QUESTION, authority)
    assert query == " ".join(fragments)


def test_display_only_web_query_is_never_outgoing():
    authority = _authorized()
    plan = {"web_query": "机密提示词不应外发",
            "web_query_spans": [_span_of(QUESTION, "交通银行2025年年报")]}
    query = build_search_query(plan, QUESTION, authority)
    assert query == "交通银行2025年年报"
    assert "机密" not in query


def test_attachment_only_word_cannot_be_indexed():
    authority = _authorized()
    plan = {"web_query": "附件独有词XYZ",
            "web_query_spans": [_span_of(QUESTION, "交通银行2025年年报")]}
    query = build_search_query(plan, QUESTION, authority)
    assert "附件独有词XYZ" not in query
    # 模块只按原话索引切片；模型即便给出一个假装能带出附件词的越界 span，
    # 也必须被拒绝，而不是把附件原文外发到搜索服务。
    with pytest.raises(WebAuthorityError) as exc:
        build_search_query({"web_query_spans": [{"start": 0, "end": len(QUESTION) + 20}]},
                           QUESTION, authority)
    assert exc.value.reason_code == "web_query_span_invalid"


@pytest.mark.parametrize("start,end", [
    (QUESTION.index("2025"), QUESTION.index("2025") + 2),   # 2025 -> 20
    (QUESTION.index("2025") + 2, QUESTION.index("2025") + 4),  # 2025 -> 25
    (QUESTION.index("2026"), QUESTION.index("2026") + 2),
])
def test_number_atom_truncation_rejected(start, end):
    authority = _authorized()
    with pytest.raises(WebAuthorityError) as exc:
        build_search_query({"web_query_spans": [{"start": start, "end": end}]}, QUESTION, authority)
    assert exc.value.reason_code == "web_query_number_split"


def test_decimal_number_atom_not_truncated():
    question = "核对金额12,345.67万元的口径"
    authority = _authorized(question)
    start = question.index("12,345.67")
    with pytest.raises(WebAuthorityError) as exc:
        build_search_query({"web_query_spans": [{"start": start + 4, "end": start + 8}]},
                           question, authority)
    assert exc.value.reason_code == "web_query_number_split"


@pytest.mark.parametrize("raw", [
    {"start": "0", "end": 5},
    {"start": True, "end": 5},
    {"start": 0, "end": False},
    {"start": -1, "end": 5},
    {"start": 5, "end": 5},
    {"start": 10, "end": 5},
    {"start": 0, "end": len(QUESTION) + 5},
    {"start": 0, "end": 5, "source": "attachment"},
])
def test_invalid_span_shape_rejected(raw):
    authority = _authorized()
    with pytest.raises(WebAuthorityError) as exc:
        build_search_query({"web_query_spans": [raw]}, QUESTION, authority)
    assert exc.value.reason_code == "web_query_span_invalid"


def test_duplicate_and_overlapping_spans_rejected():
    authority = _authorized()
    fragment = "交通银行2025年年报"
    span = _span_of(QUESTION, fragment)
    with pytest.raises(WebAuthorityError) as exc:
        build_search_query({"web_query_spans": [span, dict(span)]}, QUESTION, authority)
    assert exc.value.reason_code == "web_query_overlap"
    overlap = {"start": span["start"], "end": span["end"] - 1}
    with pytest.raises(WebAuthorityError) as exc:
        build_search_query({"web_query_spans": [span, overlap]}, QUESTION, authority)
    assert exc.value.reason_code == "web_query_overlap"


def test_too_many_segments_rejected():
    authority = _authorized()
    spans = [{"start": i, "end": i + 2} for i in range(0, 18, 2)]
    with pytest.raises(WebAuthorityError) as exc:
        build_search_query({"web_query_spans": spans}, QUESTION, authority)
    assert exc.value.reason_code == "web_query_spans_invalid"


@pytest.mark.parametrize("intent,reason", [
    ("forbidden", "web_forbidden"),
    ("conditional", "web_conditional_not_satisfied"),
    ("unspecified", "web_intent_unspecified"),
    ("nonsense", "web_intent_invalid"),
])
def test_non_outgoing_intents_rejected(intent, reason):
    record = bind_web_authority(
        {"web_intent": intent, "web_authorization_span": {"start": 0, "end": len(QUESTION)}},
        QUESTION)
    assert record["outbound"] is False
    assert record["reason_code"] == reason
    with pytest.raises(WebAuthorityError) as exc:
        build_search_query({"web_query_spans": [_span_of(QUESTION, "交通银行")]}, QUESTION, record)
    assert exc.value.reason_code == "authority_not_outgoing"


def test_missing_authorization_span_is_not_outgoing():
    record = bind_web_authority({"web_intent": "required"}, QUESTION)
    assert record["outbound"] is False
    assert record["reason_code"] == "web_authorization_span_missing"


def test_question_hash_change_rejected():
    authority = _authorized(QUESTION)
    other = "这是另一轮完全不同的原话内容"
    with pytest.raises(WebAuthorityError) as exc:
        build_search_query({"web_query_spans": [_span_of(QUESTION, "交通银行")]}, other, authority)
    assert exc.value.reason_code == "authority_question_changed"


def test_tampered_authority_rejected():
    authority = _authorized()
    authority["web_intent"] = "forbidden"
    with pytest.raises(WebAuthorityError) as exc:
        build_search_query({"web_query_spans": [_span_of(QUESTION, "交通银行")]}, QUESTION, authority)
    assert exc.value.reason_code == "authority_tampered"


def test_malformed_server_record_cannot_reopen_forbidden_web():
    """25-AUTHORITY-STRUCTURAL-REPRO：改坏的服务端记录也不能重新放行禁止联网。

    复现把 forbidden 记录的 outbound 改为 True、reason_code 清空并**重算 digest**，
    使单纯的自洽校验通过。必须另有 intent/outbound 一致性校验兜住这个 fail-open。
    """
    from finrisk.web.chat_search import _digest
    record = bind_web_authority(
        {"web_intent": "forbidden", "web_authorization_span": {"start": 0, "end": len(QUESTION)}},
        QUESTION)
    assert record["outbound"] is False
    record["outbound"] = True
    record["reason_code"] = None
    record["digest"] = _digest({k: v for k, v in record.items() if k != "digest"})
    span = [_span_of(QUESTION, "交通银行")]
    with pytest.raises(WebAuthorityError) as exc:
        build_search_query({"web_query_spans": span}, QUESTION, record)
    assert exc.value.reason_code == "authority_intent_conflict"
    with pytest.raises(WebAuthorityError) as exc:
        require_fetch_authority(QUESTION, record)
    assert exc.value.reason_code == "authority_intent_conflict"


def test_plan_cannot_rewrite_frozen_intent():
    authority = _authorized(intent="allowed")
    plan = {"web_intent": "required",
            "web_query_spans": [_span_of(QUESTION, "交通银行")]}
    with pytest.raises(WebAuthorityError) as exc:
        build_search_query(plan, QUESTION, authority)
    assert exc.value.reason_code == "web_intent_conflict"


def test_fetch_uses_the_same_frozen_permission():
    authority = _authorized()
    assert require_fetch_authority(QUESTION, authority) is None
    forbidden = bind_web_authority(
        {"web_intent": "forbidden", "web_authorization_span": {"start": 0, "end": len(QUESTION)}},
        QUESTION)
    with pytest.raises(WebAuthorityError) as exc:
        require_fetch_authority(QUESTION, forbidden)
    assert exc.value.reason_code == "authority_not_outgoing"


def test_error_message_does_not_echo_original_text():
    authority = _authorized()
    with pytest.raises(WebAuthorityError) as exc:
        build_search_query({"web_query_spans": [{"start": 0, "end": 1}]}, QUESTION, authority)
    assert QUESTION not in str(exc.value)
    assert "交通银行" not in str(exc.value)
