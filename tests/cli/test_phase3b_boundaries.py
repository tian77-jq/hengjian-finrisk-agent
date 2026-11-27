"""Phase 3B 边界一：交互导出必须绑定"用户实际看过的预览"。

任务书要求（§一.1）：工作台"按此预览导出"的请求里，缺失、空白或格式不合法的
`expect_digest / expect_version` 必须拒绝，不能替用户用最新状态补齐；
失败不得留下已发布产物。CLI 保留的 `preview → export` 两步就是"用户看过预览"
的授权语义——没有这一步就没有导出，没有第三条不经预览的旁路。
"""
from __future__ import annotations

from pathlib import Path

from .conftest import cli, export, preview


def _no_products(out: Path) -> bool:
    return not out.exists() or not list(out.glob("*.md"))


def test_export_without_any_preview_is_rejected(db):
    """缺 --expect-digest / --expect-version：拒绝，不用最新状态补齐。"""
    out = db.parent / "formal"
    r = cli("export", "--db", db, "--kind", "formal", "--out", out, "--json",
            expect=None)
    assert r.rc != 0
    assert "预览" in r.err
    assert _no_products(out), "失败不得留下已发布产物"


def test_export_with_blank_digest_is_rejected(db):
    out = db.parent / "formal"
    r = cli("export", "--db", db, "--kind", "formal", "--out", out, "--json",
            "--expect-digest", "   ", "--expect-version", "1", expect=None)
    assert r.rc != 0
    assert "预览摘要" in r.err
    assert _no_products(out)


def test_export_with_malformed_digest_is_rejected(db):
    """格式不合法的摘要（不是 64 位十六进制）同样拒绝。"""
    out = db.parent / "formal"
    r = cli("export", "--db", db, "--kind", "formal", "--out", out, "--json",
            "--expect-digest", "abc123", "--expect-version", "1", expect=None)
    assert r.rc != 0
    assert "64 位十六进制" in r.err
    assert _no_products(out)


def test_export_with_missing_version_only_is_rejected(db):
    """只带摘要不带版本：仍然拒绝——两者一起才构成一次完整的预览绑定。"""
    out = db.parent / "formal"
    r = cli("export", "--db", db, "--kind", "formal", "--out", out, "--json",
            "--expect-digest", "0" * 64, expect=None)
    assert r.rc != 0
    assert "预览版本" in r.err
    assert _no_products(out)


def test_prepare_only_also_requires_preview(db):
    """`--prepare-only` 冻结快照同样是导出动作，预览绑定不可省。"""
    r = cli("export", "--db", db, "--kind", "formal",
            "--out", db.parent / "s", "--prepare-only", "--json", expect=None)
    assert r.rc != 0
    assert "预览" in r.err


def test_preview_then_export_still_works(db):
    """正例：先 preview 拿摘要与版本，再带上它们导出——闭环不受影响。"""
    p = preview(db, "formal")
    out = db.parent / "formal"
    payload = export(db, "formal", name="formal", out=out,
                     digest=p["digest"], version=p["task_version"]).data
    assert payload["qualification"] == "drill"
    assert payload["digest"] == p["digest"]
    assert Path(payload["markdown"]).exists()
