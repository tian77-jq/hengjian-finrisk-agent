"""feature23 B1：研究任务的文档身份登记契约（ResearchTaskContract.md §B1）。

- 同一研究任务两报告期 → 两份独立文档身份（不是同一报告的 v1/v2）；
- 同期间更正版 → reimport 新 variant，旧文档保留并写 supersedes；
- 同字节重复导入 → 复用，不降级已有身份状态；
- 研究任务缺身份 / 错主体 → 拒绝登记，不静默取任务期；
- risk_review 未传身份 → 既有行为不变（沿用任务期）。
"""
from __future__ import annotations

from datetime import date

import pytest

from finrisk.errors import InvalidInput
from finrisk.ids import issuer_id as mk_issuer
from finrisk.research import ReportIdentity
from finrisk.service import Workspace

SHA1 = "e" * 64
SHA2 = "f" * 64


def test_same_bytes_cannot_be_relabelled_as_another_report_period(tmp_path):
    with Workspace(tmp_path / "relabel.db") as w:
        t = w.new_task(task_type="invest_research", listing_market="SZ", listing_code="000001")
        w.import_document(t, file_sha256=SHA1, report_identity=_ident(t.issuer_id))
        with pytest.raises(InvalidInput):
            w.import_document(t, file_sha256=SHA1,
                              report_identity=_ident(t.issuer_id, pe=date(2025, 9, 30)))
        assert w.store.table_count("document") == 1


def test_extracted_report_period_must_match_document_identity_before_write(tmp_path):
    from finrisk.extract.pipeline import Report
    from finrisk.extract.persist import persist_report
    with Workspace(tmp_path / "period.db") as w:
        t = w.new_task(task_type="invest_research", listing_market="SZ", listing_code="000001")
        report = Report("test.pdf", SHA1, 1, 1, date(2025, 1, 1), date(2025, 9, 30))
        with pytest.raises(InvalidInput):
            persist_report(w, t, report, report_identity=_ident(t.issuer_id))
        assert w.store.table_count("document") == 0


def _ident(issuer: str, *, report_type: str = "q3",
           pe: date = date(2026, 9, 30), status: str = "confirmed_rule") -> ReportIdentity:
    ps = date(pe.year, 1, 1)   # YTD 累计口径：起始年随报告期
    return ReportIdentity(issuer_id=issuer, listing_id="LST-SZ:000001",
                          report_type=report_type, period_start=ps, period_end=pe,
                          source_identity_refs=("封面第1页", "合并利润表表头"),
                          status=status)


def _make_invest_task(w: Workspace, seed: str, issuer: str):
    return w.new_task(seed=seed, task_type="invest_research",
                      listing_market="SZ", listing_code="000001")


def test_two_report_periods_are_distinct_documents(tmp_path):
    iss = mk_issuer(market="SZ", code="000001")
    with Workspace(tmp_path / "two.db") as w:
        t = _make_invest_task(w, "b1-two", iss)
        d1 = w.import_document(t, file_sha256=SHA1, page_count=8,
                               report_identity=_ident(iss, report_type="q3")).document
        d2 = w.import_document(
            t, file_sha256=SHA2, page_count=8,
            report_identity=_ident(iss, report_type="q3",
                                   pe=date(2025, 9, 30))).document
        assert d1.doc_id != d2.doc_id
        assert (d1.period_start, d1.period_end) == (date(2026, 1, 1), date(2026, 9, 30))
        assert (d2.period_start, d2.period_end) == (date(2025, 1, 1), date(2025, 9, 30))
        assert d1.variant_no == 1 and d2.variant_no == 1  # 各自作用域内的第 1 份
        assert w.store.documents.identity(d1.doc_id)["status"] == "confirmed_rule"
        assert w.store.documents.identity(d2.doc_id)["status"] == "confirmed_rule"


def test_reimport_same_period_creates_variant_keeps_old(tmp_path):
    iss = mk_issuer(market="SZ", code="000001")
    with Workspace(tmp_path / "reimp.db") as w:
        t = _make_invest_task(w, "b1-reimp", iss)
        d1 = w.import_document(t, file_sha256=SHA1, report_identity=_ident(iss)).document
        d2 = w.import_document(t, file_sha256=SHA2, reimport=True,
                               report_identity=_ident(iss)).document
        assert d1.doc_id != d2.doc_id and d2.variant_no == 2
        assert d2.supersedes_doc_id == d1.doc_id
        docs = w.store.documents.list(t.task_id)
        assert len(docs) == 2  # 旧文档保留可回读


def test_same_bytes_reuse_keeps_identity_state(tmp_path):
    iss = mk_issuer(market="SZ", code="000001")
    with Workspace(tmp_path / "reuse.db") as w:
        t = _make_invest_task(w, "b1-reuse", iss)
        d1 = w.import_document(t, file_sha256=SHA1,
                               report_identity=_ident(iss, status="pending")).document
        assert w.store.documents.identity(d1.doc_id)["status"] == "pending"
        imp = w.import_document(t, file_sha256=SHA1, report_identity=_ident(iss))
        assert imp.reused is True
        assert imp.document.doc_id == d1.doc_id
        # 复用不覆盖也不降级既有状态；升级身份必须走显式确认入口
        assert w.store.documents.identity(d1.doc_id)["status"] == "pending"
        w.store.documents.set_identity(d1.doc_id, status="confirmed_rule",
                                       source_refs=("封面第1页",))
        imp2 = w.import_document(t, file_sha256=SHA1, report_identity=_ident(iss))
        assert imp2.reused and \
            w.store.documents.identity(d1.doc_id)["status"] == "confirmed_rule"


def test_research_import_requires_identity_and_matching_issuer(tmp_path):
    iss = mk_issuer(market="SZ", code="000001")
    other = mk_issuer(market="SSE", code="601328")
    with Workspace(tmp_path / "gate.db") as w:
        t = _make_invest_task(w, "b1-gate", iss)
        with pytest.raises(InvalidInput, match="必须提供文档报告身份"):
            w.import_document(t, file_sha256=SHA1)  # 缺身份拒绝，不静默取任务期
        with pytest.raises(InvalidInput, match="不一致"):
            w.import_document(t, file_sha256=SHA1, report_identity=_ident(other))
        assert w.store.documents.list(t.task_id) == []  # 未落任何登记
        # 类型不匹配的对象直接拒绝
        with pytest.raises(InvalidInput, match="ReportIdentity"):
            w.import_document(t, file_sha256=SHA1, report_identity={"issuer_id": iss})


def test_risk_review_without_identity_keeps_legacy_behavior(tmp_path):
    iss = mk_issuer(market="SSE", code="601328")
    with Workspace(tmp_path / "legacy.db") as w:
        t = w.new_task(seed="b1-legacy")   # risk_review 默认
        d = w.import_document(t, file_sha256=SHA1, page_count=3).document
        assert (d.period_start, d.period_end) == (date(2026, 1, 1), date(2026, 9, 30))
        assert w.store.documents.identity(d.doc_id)["status"] == "pending"
