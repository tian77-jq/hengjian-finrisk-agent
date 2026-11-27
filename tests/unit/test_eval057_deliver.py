"""EVAL-057 交付闸门：该拒绝的必须拒绝，该带水印的必须带水印。

交付是唯一会产出"可以拿出去的东西"的动作，所以这一组用例主要验**拒绝**：
没有真实署名、决定不是 approve、结论被拦下、没有人工复核却要正式交付——
四种都必须在写盘之前失败。
"""
from __future__ import annotations

import json

import pytest

from finrisk.delivery import (DRAFT_WATERMARK, DeliveryRefused, check, parse_signoff,
                              render_markdown, to_bundle, write)

GOOD_SIGN = {"reviewer": "王审核", "decision": "approve",
             "signed_at": "2026-11-16T20:00:00"}

REVIEW = {
    "verdict": "passed", "headline": "要素自洽", "human_reviewed": False,
    "findings": [{"code": "product.fee", "level": "info", "field": "management_fee",
                  "message": "费率在常见区间"}],
    "elements": {"checked": ["type_risk", "fees"]},
    "suitability": {"verdict": "matched", "reasons": ["C3 不低于 R2"], "gaps": []},
    "boundary": ["只判断要素是否自洽", "不是合规审查"],
}


def test_draft_written_with_watermark_and_matching_digest(tmp_path):
    result = write(REVIEW, GOOD_SIGN, tmp_path, kind="draft")
    assert result["status"] == "written" and result["kind"] == "draft"
    md = next(p for p in result["paths"] if p.endswith(".md"))
    body = open(md, encoding="utf-8").read()
    assert DRAFT_WATERMARK in body
    assert result["digest"][:16] in body
    payload = json.loads(open(next(p for p in result["paths"] if p.endswith(".json")),
                              encoding="utf-8").read())
    assert payload["digest"] == result["digest"]
    assert payload["signoff"]["reviewer"] == "王审核"
    assert result["bytes"][md] == len(body.encode("utf-8"))
    assert result["sha256"]["md"] == __import__("hashlib").sha256(
        body.encode("utf-8")).hexdigest()


def test_reviewer_must_be_real_not_placeholder():
    for bad in ("", "   ", "TODO", "待填", "test"):
        with pytest.raises(DeliveryRefused) as exc:
            parse_signoff({**GOOD_SIGN, "reviewer": bad})
        assert any("reviewer" in reason for reason in exc.value.reasons)


def test_decision_must_be_approve():
    with pytest.raises(DeliveryRefused) as exc:
        parse_signoff({**GOOD_SIGN, "decision": "maybe"})
    assert any("approve" in reason for reason in exc.value.reasons)


def test_signed_at_must_be_readable_time():
    for bad in ("", "昨天", "2026/11/16"):
        with pytest.raises(DeliveryRefused):
            parse_signoff({**GOOD_SIGN, "signed_at": bad})


def test_missing_signoff_is_refused_outright():
    with pytest.raises(DeliveryRefused) as exc:
        parse_signoff(None)
    assert "不代签" in str(exc.value)


def test_blocked_verdict_is_never_packaged():
    with pytest.raises(DeliveryRefused) as exc:
        check({**REVIEW, "verdict": "blocked"}, GOOD_SIGN, kind="draft")
    assert any("被拦下的材料" in reason for reason in exc.value.reasons)


def test_formal_requires_human_review():
    with pytest.raises(DeliveryRefused) as exc:
        write(REVIEW, GOOD_SIGN, "/tmp/never", kind="formal")
    assert any("human_reviewed" in reason for reason in exc.value.reasons)
    # 真的有人逐条复核过，才允许出正式件，且不再带草稿水印
    formal = {**REVIEW, "human_reviewed": True}
    assert write(formal, GOOD_SIGN, __import__("tempfile").mkdtemp(), kind="formal")["status"] \
        == "written"


def test_formal_file_has_no_draft_watermark():
    body = render_markdown({**REVIEW, "human_reviewed": True},
                           parse_signoff(GOOD_SIGN), kind="formal",
                           digest="a" * 64, generated_at="2026-11-16T20:00:00")
    assert DRAFT_WATERMARK not in body
    assert "核对交付（正式）" in body
    assert "## 六、签署" in body


def test_existing_file_is_not_overwritten(tmp_path):
    def time_stub(fmt: str) -> str:
        return "20261116T200000"

    write(REVIEW, GOOD_SIGN, tmp_path, kind="draft", clock=time_stub)
    with pytest.raises(DeliveryRefused) as exc:
        write(REVIEW, GOOD_SIGN, tmp_path, kind="draft", clock=time_stub)
    assert any("不覆盖" in reason for reason in exc.value.reasons)


def test_preview_writes_nothing(tmp_path):
    before = list(tmp_path.iterdir())
    payload = to_bundle(REVIEW, GOOD_SIGN, kind="draft")
    assert payload["status"] == "ready" and "preview" in payload
    assert DRAFT_WATERMARK in payload["preview"]
    assert list(tmp_path.iterdir()) == before


def test_digest_depends_on_content_not_on_time():
    first = to_bundle(REVIEW, GOOD_SIGN)
    second = to_bundle({**REVIEW, "verdict": "needs_info"}, GOOD_SIGN)
    assert first["digest"] != second["digest"]
    assert first["digest"] == to_bundle(REVIEW, GOOD_SIGN)["digest"]


def test_unknown_kind_rejected():
    with pytest.raises(DeliveryRefused):
        check(REVIEW, GOOD_SIGN, kind="pdf")
