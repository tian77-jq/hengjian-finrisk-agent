"""B2/HJ-03 + HJ-04 回归：FileStore.commit 的暂存清理与 Windows 替换加固。

HJ-03 修前：`store/files.py:93` 同内容第二次 commit（file_id 已 published）直接
`return existing`，`staging/{file_id}.part` 永远留在 staging；`recover()` 只隔离
file_id 不在库里的 .part，已登记的就永远留着。

HJ-04 修前：`store/files.py:110` 裸 `os.replace`，Windows 上目标被杀软/索引器短暂占用
（WinError 5 → PermissionError）时立即抛出，该行停留在 prepared，随后 recover() 把
完好的暂存文件标成 failed。项目里已有 `atomicfiles.replace_with_retry`。
本文件在修前跑会 fail，修后 pass。
"""
from __future__ import annotations

import os

import pytest

from finrisk import atomicfiles
from finrisk.errors import HashMismatch, InjectedCrash
from finrisk.store.files import Step

DATA = b"%PDF-1.7 fake-but-stable-sample-bytes"
OTHER = b"%PDF-1.7 another-stable-sample-bytes"


def _staging_parts(ws) -> list[str]:
    return sorted(p.name for p in ws.file_store.staging.glob("*.part"))


def test_hj03_second_commit_of_published_file_leaves_no_part(ws):
    fs = ws.file_store
    first = fs.commit(fs.stage_bytes(DATA, kind="document", task_id="TSK-1"),
                      kind="document", task_id="TSK-1")
    assert first["state"] == "published"
    assert _staging_parts(ws) == []

    second = fs.commit(fs.stage_bytes(DATA, kind="document", task_id="TSK-1"),
                       kind="document", task_id="TSK-1")
    assert second["file_id"] == first["file_id"]
    assert _staging_parts(ws) == [], "复用 existing 时把 .part 留在了 staging"
    report = fs.recover()
    assert report["orphan_staging"] == [], "已登记的 .part 本不该出现，更不该被当孤儿"


def test_hj03_hash_mismatch_after_stage_cleans_part(ws):
    """83/86 行抛出的路径同样不能留 .part。"""
    fs = ws.file_store
    staged = fs.stage_bytes(DATA, kind="document", task_id="TSK-1")
    staged.temp_path.write_bytes(b"tampered")
    with pytest.raises(HashMismatch):
        fs.commit(staged, kind="document", task_id="TSK-1")
    assert _staging_parts(ws) == []


def test_hj03_injected_crash_keeps_part_for_recover(ws):
    """注入崩溃模拟的是进程被杀：.part 必须留着给 recover() 演练，不能被 finally 清掉。"""
    fs = ws.file_store
    staged = fs.stage_bytes(OTHER, kind="document", task_id="TSK-2")
    with pytest.raises(InjectedCrash):
        fs.commit(staged, kind="document", task_id="TSK-2", crash_after=Step.AFTER_STAGE)
    assert _staging_parts(ws) == [f"{staged.file_id}.part"]
    assert fs.recover()["orphan_staging"]


def test_hj04_transient_permission_error_is_retried(ws, monkeypatch):
    fs = ws.file_store
    staged = fs.stage_bytes(DATA, kind="document", task_id="TSK-3")
    calls = {"n": 0}
    real_replace = os.replace

    def flaky_replace(src, dst):
        calls["n"] += 1
        if calls["n"] == 1:
            raise PermissionError(13, "The process cannot access the file because it is being used by another process")
        return real_replace(src, dst)

    monkeypatch.setattr(atomicfiles.os, "replace", flaky_replace)
    monkeypatch.setattr(atomicfiles.time, "sleep", lambda _s: None)
    rec = fs.commit(staged, kind="document", task_id="TSK-3")
    assert rec["state"] == "published"
    assert calls["n"] >= 2, "第一次 PermissionError 就直接抛出了，没有走 replace_with_retry"
    assert fs.read_bytes(staged.file_id) == DATA


def test_hj04_persistent_permission_error_still_raises(ws, monkeypatch):
    """对照组：重试到底仍失败必须抛出，不能吞。"""
    fs = ws.file_store
    staged = fs.stage_bytes(DATA, kind="document", task_id="TSK-4")
    monkeypatch.setattr(atomicfiles.os, "replace",
                        lambda *_: (_ for _ in ()).throw(PermissionError(13, "locked")))
    monkeypatch.setattr(atomicfiles.time, "sleep", lambda _s: None)
    with pytest.raises(PermissionError):
        fs.commit(staged, kind="document", task_id="TSK-4")
