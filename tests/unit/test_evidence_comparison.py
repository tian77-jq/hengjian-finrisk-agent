"""Submission v0.3 §三：两处"弱比较冒充强验证"的正反例与组合测试（不依赖浏览器）。

修复前（见 var/submission-v03/reproduce-weak-comparisons-v2.txt）：
- 原文追溯只比规范化片段前 40 字符 → "前 40 相同、后文被篡改"与"空片段"假通过；
- 浏览器 N3 只查 UI 摘要前缀 + 长度 → "前缀相同、后半段不同"假通过。

本文件把两个比较器提取为纯函数后逐项锁定：正例必须通过，反例必须失败。
语义支持与来源定位分开（R11），完整摘要与 UI 展示前缀分开（R09/R15）。
"""
from __future__ import annotations

import pytest

from finrisk.devretrieval import (WS_NORMALIZATION_RULE, SnippetLocationCheck,
                                  _norm_ws, trace_hit_to_source)
from finrisk.exportcheck import (FULL_DIGEST_LENGTH, SnapshotIdentityCheck,
                                 is_full_digest)


PAGE_TEXT = ("营业收入 215653 百万元，同比增长 8.0182%，上年同期 199573 百万元，"
             "本期累计与上年同期口径一致，单位均为百万元。")
PAGE_N = _norm_ws(PAGE_TEXT)
BASE40 = PAGE_N[:40]

FULL_DIGEST = "74df9bc6e8cfc982b514e161680ecf513059222f07e34dc6b5ffc80f78e205b4"
TASK_ID = "TSK-e4dc3d67d88e9247"
SNAP_ID = "SNP-f6b673618987156e"


def _snippet_check(snippet: str, page_text: str = PAGE_TEXT) -> SnippetLocationCheck:
    return SnippetLocationCheck(_norm_ws(snippet), _norm_ws(page_text))


def _identity(**over) -> SnapshotIdentityCheck:
    base = dict(expected_task_id=TASK_ID, expected_snapshot_id=SNAP_ID,
                expected_version="1", expected_digest=FULL_DIGEST,
                observed_task_id=TASK_ID, observed_snapshot_id=SNAP_ID,
                observed_version="1", observed_digest=FULL_DIGEST,
                ui_digest_prefix=FULL_DIGEST[:16],
                report_text=f"内容摘要 `{FULL_DIGEST[:16]}` 任务版本 v1")
    base.update(over)
    return SnapshotIdentityCheck(**base)


# ---- ① 原文完整片段追溯 --------------------------------------------------
def test_full_snippet_matches_page_text() -> None:
    c = _snippet_check(BASE40 + PAGE_N[40:70])
    assert c.checks()["full_snippet_in_page"] is True
    assert c.ok() is True


def test_prefix40_same_but_tail_tampered_must_fail() -> None:
    """关键反例：规范化后前 40 字符相同，其后被篡改 → 必须失败。"""
    tampered = BASE40 + "【后文被篡改：金额改为999999万元】"
    c = _snippet_check(tampered)
    assert c.checks()["full_snippet_in_page"] is False
    assert c.ok() is False


def test_empty_snippet_cannot_pass() -> None:
    c = _snippet_check("   \n\t  ")
    assert c.checks()["snippet_nonempty"] is False
    assert c.ok() is False


def test_empty_page_text_cannot_pass() -> None:
    c = SnippetLocationCheck(_norm_ws(BASE40), "")
    assert c.checks()["page_text_nonempty"] is False
    assert c.ok() is False


def test_normalization_rule_strips_whitespace_only() -> None:
    """规则 v1：只去空白；换行/全角空格差异不影响，字符本身不变。"""
    with_ws = BASE40[:10] + "\n　 " + BASE40[10:40]
    assert _norm_ws(with_ws) == BASE40
    assert WS_NORMALIZATION_RULE == "strip-all-unicode-whitespace-v1"
    assert _snippet_check(with_ws).ok() is True
    # 不做大小写折叠/字符替换：改一个字就不该匹配
    assert _snippet_check(BASE40.replace("营业收入", "营业收入X")).ok() is False


def test_trace_reports_location_only_not_semantic_support() -> None:
    """R11：片段能回原文 ≠ 支持待发布结论。"""
    t = trace_hit_to_source("0" * 64, 1, "任意片段")
    assert t.semantic_support == "unverified"
    assert t.page_text_found is False
    assert t.normalization_rule == WS_NORMALIZATION_RULE


# ---- ② 浏览器完整摘要核对 ------------------------------------------------
def test_full_digest_helper_rejects_prefix() -> None:
    assert is_full_digest(FULL_DIGEST) is True
    assert is_full_digest(FULL_DIGEST[:16]) is False
    assert FULL_DIGEST_LENGTH == 64


def test_snapshot_identity_ok_with_full_digest() -> None:
    c = _identity()
    assert c.checks()["digest_full_equal"] is True
    assert c.ok() is True


def test_snapshot_identity_prefix_same_tail_different_fails() -> None:
    """关键反例：前 16 前缀相同、后半段不同 → 必须失败。"""
    forged = FULL_DIGEST[:16] + "a" * 48
    c = _identity(observed_digest=forged)
    assert c.checks()["observed_digest_complete"] is True
    assert c.checks()["digest_full_equal"] is False
    assert c.ok() is False


def test_snapshot_identity_rejects_ui_prefix_as_full_digest() -> None:
    """UI 的 16 字符前缀不能冒充完整值。"""
    c = _identity(observed_digest=FULL_DIGEST[:16])
    assert c.checks()["observed_digest_complete"] is False
    assert c.ok() is False


@pytest.mark.parametrize("field,value", [
    ("observed_task_id", "TSK-OTHER"),
    ("observed_snapshot_id", "SNP-OTHER"),
    ("observed_version", "2"),
])
def test_snapshot_identity_detects_each_identity_mismatch(field: str, value: str) -> None:
    c = _identity(**{field: value})
    assert c.ok() is False


def test_snapshot_identity_ui_prefix_mismatch_fails() -> None:
    c = _identity(ui_digest_prefix="0000000000000000")
    assert c.checks()["ui_prefix_matches_full"] is False
    assert c.ok() is False


def test_combined_equals_all_independent_checks() -> None:
    for c in (_snippet_check(BASE40), _snippet_check(BASE40 + "篡改"),
              _identity(), _identity(observed_digest=FULL_DIGEST[:16] + "b" * 48)):
        assert c.ok() == all(c.checks().values())
