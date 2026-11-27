"""EVAL-057 有据回答：数字可追溯、主体不串、写手不许编数。

这一组用例只打 `grounded` 这一层，用构造的片段，不跑真检索——
真检索的核验在集成用例里，两者分开，免得"网络慢"和"逻辑错"混在一起。
"""
from __future__ import annotations

import pytest

from finrisk.evidence import EvidenceBundle, SourceResult
from finrisk.grounded import (BOUNDARY, _excerpt, audit, build_citations, cn_to_int,
                              compose, numbers_in)


def hit(text, *, page=28, title="交通银行2026年半年度报告", doc="2026h1"):
    return {"document_title": title, "page": page, "snippet": text,
            "evidence_status": "candidate", "semantic_support": "unreviewed",
            "source_file": f"{doc}.pdf", "score": 1.0}


def bundle(*sources) -> EvidenceBundle:
    return EvidenceBundle(query="q", sources=tuple(sources))


def local(*hits) -> SourceResult:
    return SourceResult(name="local", status="ok", dispatched=True, hits=hits)


def web(*hits) -> SourceResult:
    return SourceResult(name="web", status="ok", dispatched=True, hits=hits)


CLEAN = "2026年1-6月，本集团实现营业收入 142,343 百万元，同比增长 6.73%。"


# --------------------------------------------------------------------------- #
# 引用与作答
# --------------------------------------------------------------------------- #
def test_citations_carry_channel_locator_and_status():
    cites = build_citations([local(hit(CLEAN)), web(hit("官网新闻", page=None))])
    assert [c.cid for c in cites] == ["C1", "C2"]
    assert cites[0].label == "本地知识库" and cites[0].locator == "第 28 页"
    assert cites[1].label == "公开网页"
    assert all(c.evidence_status == "candidate" for c in cites)
    assert all(c.semantic_support == "unreviewed" for c in cites)


def test_deterministic_answer_quotes_verbatim_and_passes_audit():
    answer = compose("营业收入是多少", bundle(local(hit(CLEAN))))
    assert answer.status == "answered"
    assert answer.writer == "deterministic"
    assert answer.citations and answer.citations[0].cid in answer.claims[0].citations
    assert "142,343" in answer.claims[0].text
    assert answer.audit["ok"] is True and answer.audit["checked"] >= 2
    assert answer.as_dict()["semantic_support"] == "unreviewed"


def test_excerpt_never_cuts_a_number_in_half():
    text = "营业收入142,343,000元，同比增长6.73%，其中利息净收入92,592百万元。"
    # 截断点刻意落在数字中间（第 10 个字是 "4"），不设防就会露出 "142,34"
    cut = _excerpt(text, limit=10)
    assert "142,34" not in cut
    source_values = {value for _, value in numbers_in(text)}
    for _, value in numbers_in(cut):
        assert value in source_values
    assert cut.endswith("完整内容见引用）")


def test_excerpt_centres_on_question_keyword():
    text = "（除另有标明外，人民币百万元） 2026年1-6月 2025年1-6月 增减 营业收入 142,343"
    cut = _excerpt(text, limit=40, focus=["营业收入"])
    assert "营业收入" in cut


def test_glued_table_numbers_are_marked_not_guessed():
    glued = "营业收入142,343133,3686.73 / 利息净收入92,59285,2478.62"
    answer = compose("营业收入是多少", bundle(local(hit(glued))))
    assert "〔表格多列数字粘连，已略〕" in answer.claims[0].text
    assert answer.verbatim and answer.verbatim[0]["split"] is False
    assert answer.verbatim[0]["line"].startswith("营业收入142,343133,3686")
    assert any("列间没有分隔符" in gap for gap in answer.gaps)
    # 粘连数字不进 claims，所以审计里不应出现 ambiguous
    assert answer.audit["ambiguous"] == []


def test_question_number_not_in_evidence_is_flagged_not_converted():
    answer = compose("营业收入 1423.43 亿元 对不对", bundle(local(hit(CLEAN))))
    joined = " ".join(answer.gaps)
    assert "1423.43" in joined
    assert "不做单位换算" in joined
    assert answer.status in ("partial", "answered")


def test_no_hits_refuses_and_names_the_channel():
    answer = compose("营业收入是多少", bundle(SourceResult(
        name="local", status="empty", dispatched=True, hits=(), reason="没有命中")))
    assert answer.status == "refused"
    assert answer.claims == []
    assert any("没有命中" in gap for gap in answer.gaps)
    assert answer.as_dict()["publish_eligible"] is False


# --------------------------------------------------------------------------- #
# 主体绑定
# --------------------------------------------------------------------------- #
def test_entity_mismatch_refuses_instead_of_answering_another_company():
    answer = compose("工商银行营业收入是多少", bundle(local(hit(CLEAN))),
                     expect_entity="工商银行")
    assert answer.status == "refused"
    assert answer.claims == [] and answer.citations == []
    assert "「工商银行」" in answer.gaps[0]
    assert "交通银行2026年半年度报告" in answer.gaps[0]


def test_entity_present_keeps_citations():
    answer = compose("交通银行营业收入", bundle(local(hit(CLEAN))), expect_entity="交通银行")
    assert answer.citations and answer.status != "refused"


# --------------------------------------------------------------------------- #
# 写手（模型）输出：过不了审计就整段作废
# --------------------------------------------------------------------------- #
def test_writer_numbers_must_come_from_citations():
    answer = compose("营业收入是多少", bundle(local(hit(CLEAN))),
                     writer=lambda ctx: "根据[C1]，营业收入 999,999 百万元。")
    assert answer.status == "blocked"
    assert answer.writer == "writer_rejected"
    assert {u["surface"] for u in answer.audit["unbacked"]} >= {"999,999"}
    assert answer.audit["rejected_text"].startswith("根据[C1]")
    # 回落到确定性作答，页面仍有可读的一版
    assert "142,343" in answer.claims[0].text


def test_writer_quoting_source_is_accepted():
    def writer(ctx):
        return "原文写道：营业收入 142,343 百万元[C1]。"
    answer = compose("营业收入是多少", bundle(local(hit(CLEAN))), writer=writer)
    assert answer.writer == "writer"
    assert answer.status in ("answered", "partial")
    assert answer.claims[0].citations == ("C1",)


def test_writer_splitting_glued_columns_is_unverifiable_not_fabricated():
    """模型把粘连列拆开写出来：数字确实来自原文，但拆法无法验证。

    这种情况必须单独报，不能混进"编数"——否则复盘时会得出"模型爱编数"的
    错误结论，而真实原因是片段里列间没有分隔符。
    """
    glued = "营业收入142,343133,3686.73"
    answer = compose("营业收入是多少", bundle(local(hit(glued))),
                     writer=lambda ctx: "营业收入为 142,343 百万元[C1]。")
    assert answer.status == "blocked"
    assert answer.audit["unbacked"] == []
    assert answer.audit["unverifiable_split"][0]["surface"] == "142,343"
    assert any("列间没有分隔符" in gap for gap in answer.gaps)


def test_writer_gets_glued_rows_in_context():
    seen = {}

    def writer(ctx):
        seen.update(ctx)
        return ""
    compose("营业收入是多少", bundle(local(hit("营业收入142,343133,3686.73"))), writer=writer)
    assert seen["verbatim"] and seen["verbatim"][0]["split"] is False


def test_writer_output_with_glued_number_is_rejected():
    answer = compose("营业收入是多少", bundle(local(hit(CLEAN))),
                     writer=lambda ctx: "营业收入142,343133,3686.73[C1]。")
    assert answer.status == "blocked"
    assert answer.audit["ambiguous"]


def test_writer_output_without_citation_is_dropped():
    answer = compose("营业收入是多少", bundle(local(hit(CLEAN))),
                     writer=lambda ctx: "营业收入 142,343 百万元。")
    assert answer.writer == "writer"
    assert answer.claims[0].citations == ()      # 没有引用号，质量判据会判它 weak


# --------------------------------------------------------------------------- #
# 数字识别
# --------------------------------------------------------------------------- #
def test_chinese_numerals_are_normalised():
    assert cn_to_int("七万三千三百一十") == 73310
    assert cn_to_int("十三") == 13
    assert cn_to_int("三千百") == 3100     # 结构不合规时按分段相加，不做语义猜测
    assert cn_to_int("") is None


def test_audit_accepts_chinese_numeral_equal_to_source():
    result = audit("合计七万三千三百一十元", [type("C", (), {
        "snippet": "合计 73,310 元"})()], question="")
    assert result["ok"] is True


def test_audit_reports_unbacked_and_keeps_counts():
    result = audit("营业收入 142,343；净利润 88,888", [], question="营业收入 142,343")
    assert result["ok"] is False
    assert [u["surface"] for u in result["unbacked"]] == ["88,888"]
    assert result["checked"] == 2


def test_empty_question_rejected():
    with pytest.raises(ValueError):
        compose("   ", bundle(local(hit(CLEAN))))


def test_boundary_text_is_fixed():
    answer = compose("营业收入是多少", bundle(local(hit(CLEAN))))
    assert answer.boundary == BOUNDARY
    assert "不构成结论" in BOUNDARY
    assert "不做单位换算" in BOUNDARY
