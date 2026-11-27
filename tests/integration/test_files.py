"""文件提交协议：暂存 → 校验 → 预备 → 发布 → 登记，以及中断恢复。"""
import pytest

from finrisk.errors import FileMissing, HashMismatch, InjectedCrash
from finrisk.store.files import Step

DATA = b"%PDF-1.7 fake-but-stable-sample-bytes"


def test_stage_commit_and_read(ws):
    fs = ws.file_store
    staged = fs.stage_bytes(DATA, kind="document", task_id="TSK-1")
    rec = fs.commit(staged, kind="document", task_id="TSK-1")
    assert rec["state"] == "published"
    assert fs.read_bytes(staged.file_id) == DATA


def test_double_commit_is_idempotent(ws):
    fs = ws.file_store
    a = fs.commit(fs.stage_bytes(DATA, kind="document", task_id="TSK-1"),
                  kind="document", task_id="TSK-1")
    b = fs.commit(fs.stage_bytes(DATA, kind="document", task_id="TSK-1"),
                  kind="document", task_id="TSK-1")
    assert a["file_id"] == b["file_id"]
    assert ws.store.table_count("file_object") == 1


def test_hash_mismatch_refused(ws):
    fs = ws.file_store
    staged = fs.stage_bytes(DATA, kind="document", task_id="TSK-1")
    staged.temp_path.write_bytes(b"tampered")
    with pytest.raises(HashMismatch):
        fs.commit(staged, kind="document", task_id="TSK-1")
    assert ws.store.table_count("file_object") == 0


def test_crash_after_stage_leaves_orphan_quarantined(ws):
    fs = ws.file_store
    staged = fs.stage_bytes(DATA, kind="document", task_id="TSK-1")
    with pytest.raises(InjectedCrash):
        fs.commit(staged, kind="document", task_id="TSK-1", crash_after=Step.AFTER_STAGE)
    report = fs.recover()
    assert report["orphan_staging"]
    assert ws.store.table_count("file_object") == 0


def test_crash_after_prepare_marks_failed_then_retryable(ws):
    fs = ws.file_store
    staged = fs.stage_bytes(DATA, kind="document", task_id="TSK-1")
    with pytest.raises(InjectedCrash):
        fs.commit(staged, kind="document", task_id="TSK-1", crash_after=Step.AFTER_PREPARE)
    assert ws.store.table_count("file_object") == 1
    report = fs.recover()
    assert report["failed"] == [staged.file_id]
    assert ws.store.files.get(staged.file_id)["state"] == "failed"


def test_crash_after_publish_is_recovered(ws):
    fs = ws.file_store
    staged = fs.stage_bytes(DATA, kind="document", task_id="TSK-1")
    with pytest.raises(InjectedCrash):
        fs.commit(staged, kind="document", task_id="TSK-1", crash_after=Step.AFTER_PUBLISH)
    assert ws.store.files.get(staged.file_id)["state"] == "prepared"
    report = fs.recover()
    assert report["recovered"] == [staged.file_id]
    assert fs.read_bytes(staged.file_id) == DATA


def test_published_but_missing_marked(ws):
    fs = ws.file_store
    staged = fs.stage_bytes(DATA, kind="document", task_id="TSK-1")
    rec = fs.commit(staged, kind="document", task_id="TSK-1")
    fs.path_of(rec["rel_path"]).unlink()
    report = fs.recover()
    assert report["missing"] == [staged.file_id]
    assert ws.store.files.get(staged.file_id)["state"] == "missing"
    with pytest.raises(FileMissing):
        fs.read_bytes(staged.file_id)


def test_orphan_object_is_reported_not_registered(ws):
    fs = ws.file_store
    stray = fs.objects / "ff" / "stray"
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_bytes(b"stray")
    report = fs.recover()
    assert report["orphan_objects"]
    assert ws.store.table_count("file_object") == 0
