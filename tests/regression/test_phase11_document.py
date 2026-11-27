"""缺口 4：同一报告在不同任务中的文档身份冲突。

现状（修复前）：
- `doc_id` 只由 (listing, report_type, period, variant) 决定，不含任务；
- `document` 以 doc_id 为全局主键，同时绑定单个 task_id；
- 于是两个任务导入同一份 PDF 会主键冲突（或被迫改 variant_no 绕过隔离校验）。
"""
import pytest

from finrisk.errors import TaskIsolationViolation
from finrisk.service import FactRef

SHA = "a" * 64


def test_two_tasks_can_import_same_pdf(ws):
    t1 = ws.new_task(seed="task-1")
    t2 = ws.new_task(seed="task-2")
    d1 = ws.import_document(t1, file_sha256=SHA, page_count=24)
    d2 = ws.import_document(t2, file_sha256=SHA, page_count=24)

    assert d1.document.doc_id != d2.document.doc_id
    assert d1.reused is False and d2.reused is False
    assert d1.document.task_id == t1.task_id
    assert d2.document.task_id == t2.task_id
    assert ws.store.documents.get(t1.task_id, d1.document.doc_id).task_id == t1.task_id


def test_same_task_reimport_reuses_by_default(ws):
    t1 = ws.new_task(seed="task-1")
    first = ws.import_document(t1, file_sha256=SHA, page_count=24)
    second = ws.import_document(t1, file_sha256=SHA, page_count=24)
    assert second.reused is True
    assert second.document.doc_id == first.document.doc_id
    assert len(ws.store.documents.list(t1.task_id)) == 1


def test_explicit_reimport_makes_new_variant_without_overwrite(ws):
    t1 = ws.new_task(seed="task-1")
    first = ws.import_document(t1, file_sha256=SHA, page_count=24)
    again = ws.import_document(t1, file_sha256=SHA, page_count=24, reimport=True)
    assert again.reused is False
    assert again.document.variant_no == first.document.variant_no + 1
    assert again.document.supersedes_doc_id == first.document.doc_id
    # 旧文档仍在，未被覆盖
    assert ws.store.documents.get(t1.task_id, first.document.doc_id).variant_no == 1


def test_document_and_evidence_are_task_scoped(ws):
    t1 = ws.new_task(seed="task-1")
    t2 = ws.new_task(seed="task-2")
    d1 = ws.import_document(t1, file_sha256=SHA, page_count=24)
    ev = ws.add_evidence(t1, d1.document, page=12, quote="营业收入 215,653")
    with pytest.raises(TaskIsolationViolation):
        ws.store.documents.get(t2.task_id, d1.document.doc_id)
    with pytest.raises(TaskIsolationViolation):
        ws.store.evidence.get(t2.task_id, ev.evidence_id)


def test_facts_do_not_leak_between_tasks(ws):
    t1 = ws.new_task(seed="task-1")
    t2 = ws.new_task(seed="task-2")
    d1 = ws.import_document(t1, file_sha256=SHA, page_count=24)
    key = ws.fact_key(t1, field_code="revenue", period_start=t1.period_start,
                      period_end=t1.period_end, period_type=t1.period_type,
                      unit_code=__import__("finrisk.enums", fromlist=["UnitCode"]).UnitCode.CNY_MM)
    rev1 = ws.put_fact(t1, key, value=215653, doc=d1.document, evidence=None)
    # 同一个语义键在任务 2 里是另一条事实
    key2 = ws.fact_key(t2, field_code="revenue", period_start=t2.period_start,
                       period_end=t2.period_end, period_type=t2.period_type,
                       unit_code=__import__("finrisk.enums", fromlist=["UnitCode"]).UnitCode.CNY_MM)
    assert key2.fact_id(t2.task_id) != key.fact_id(t1.task_id)
    assert ws.store.facts.list_facts(t1.task_id) == [rev1.fact_id]
    assert ws.store.facts.list_facts(t2.task_id) == []
