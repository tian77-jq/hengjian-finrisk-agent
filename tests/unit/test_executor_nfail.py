"""Section 一：复现并修正 N-fail 布尔优先级缺陷（不依赖浏览器）。

旧执行器把整条判定写成一条布尔表达式，因 `and` 优先级高于 `or`：
    (status==409 and no_new and unchanged and "摘要" in msg) or ("预览" in msg)
只要拒绝报文含"预览"，状态/快照/字节所有条件被短路为真——一条表达式掩盖首错。

本测试用 4 个最低反例证明：
- 旧的 legacy_buggy 在前三种反例上"假通过"（复现缺陷）；
- 新的 ExportRejectCheck 把每项拆成独立断言，前三种失败、第四种通过。
"""
from __future__ import annotations

import pytest

from finrisk.exportcheck import ExportRejectCheck


# 四种场景：(status, no_new_snapshot, bytes_unchanged, message)
CASE_PREVIEW_NOT_409 = (200, True, True, "预览已失效，请重新生成预览")
CASE_409_BUT_NEW_SNAPSHOT = (409, False, True, "预览已失效，请重新生成预览")
CASE_409_BUT_BYTES_CHANGED = (409, True, False, "预览已失效，请重新生成预览")
CASE_ALL_OK = (409, True, True, "预览摘要已失效，请重新预览后再导出")


def _check(status, no_new, unchanged, msg):
    return ExportRejectCheck(status_code=status, no_new_snapshot=no_new,
                             bytes_unchanged=unchanged, message=msg)


# ---- 复现旧缺陷：前三种反例在 legacy 表达式下"假通过" -------------------
def test_legacy_bug_reproduced_on_three_counterexamples() -> None:
    # 旧表达式对"含预览"短路为真，缺陷可复现。
    assert ExportRejectCheck.legacy_buggy(*CASE_PREVIEW_NOT_409) is True
    assert ExportRejectCheck.legacy_buggy(*CASE_409_BUT_NEW_SNAPSHOT) is True
    assert ExportRejectCheck.legacy_buggy(*CASE_409_BUT_BYTES_CHANGED) is True


# ---- 修复后：四项独立断言，前三种必须失败 --------------------------------
def test_fix_rejects_preview_without_409() -> None:
    c = _check(*CASE_PREVIEW_NOT_409)
    assert c.checks()["status_is_409"] is False
    assert c.ok() is False


def test_fix_rejects_409_with_extra_snapshot() -> None:
    c = _check(*CASE_409_BUT_NEW_SNAPSHOT)
    assert c.checks()["status_is_409"] is True
    assert c.checks()["no_new_snapshot"] is False
    assert c.ok() is False


def test_fix_rejects_409_with_changed_bytes() -> None:
    c = _check(*CASE_409_BUT_BYTES_CHANGED)
    assert c.checks()["status_is_409"] is True
    assert c.checks()["bytes_unchanged"] is False
    assert c.ok() is False


def test_fix_accepts_full_expected_case() -> None:
    c = _check(*CASE_ALL_OK)
    checks = c.checks()
    assert checks["status_is_409"] is True
    assert checks["no_new_snapshot"] is True
    assert checks["bytes_unchanged"] is True
    assert checks["message_has_keyword"] is True
    assert c.ok() is True


def test_combined_equals_all_independent_checks() -> None:
    for case in (CASE_PREVIEW_NOT_409, CASE_409_BUT_NEW_SNAPSHOT,
                 CASE_409_BUT_BYTES_CHANGED, CASE_ALL_OK):
        c = _check(*case)
        assert c.ok() == all(c.checks().values())


def test_snapshot_identity_recorded() -> None:
    c = _check(*CASE_409_BUT_NEW_SNAPSHOT)
    c = ExportRejectCheck(status_code=409, no_new_snapshot=False,
                          bytes_unchanged=True, message="x",
                          snapshot_identity="SNAP-NEW-1")
    assert c.snapshot_identity == "SNAP-NEW-1"
