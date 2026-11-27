"""feature23 A2：研究上下文 / 比较关系 / 文档身份确认的存储与迁移契约。

覆盖（ResearchTaskContract.md §存储与旧库兼容）：
- fresh DB 直接是 v6；v5 旧库副本升级后旧行保留、身份如实落 pending；
- 迁移重复运行幂等；
- 研究上下文按版本追加、同版本重复保存拒绝、旧任务读取为空；
- 比较关系引用必须存在且属于本任务（不存在 / 跨任务拒绝）；
- 文档身份确认门禁：默认 pending；确认必须带来源定位；人工确认必须记录确认方式。
"""
from __future__ import annotations

import sqlite3
from datetime import date
from decimal import Decimal

import pytest

from finrisk.domain import Task
from finrisk.enums import Confirmation, PeriodType, UnitCode
from finrisk.errors import InvalidInput, TaskIsolationViolation
from finrisk.ids import issuer_id as mk_issuer, task_id as mk_task_id
from finrisk.research import (ReportIdentity, ResearchContext, ResearchPair)
from finrisk.service import Workspace

IDENTITY_COLS = {"identity_status", "identity_confirmed_by", "identity_source_refs_json"}


def _ident(issuer: str) -> ReportIdentity:
    return ReportIdentity(issuer_id=issuer, listing_id="LST-SZ:000001", report_type="q3",
                          period_start=date(2026, 1, 1), period_end=date(2026, 9, 30),
                          source_identity_refs=("封面第1页",))


def _make_task(w: Workspace, *, seed: str, issuer: str) -> Task:
    t = Task(task_id=mk_task_id(seed), task_type="invest_research", issuer_id=issuer,
             listing_id="LST-SZ:000001", period_start=date(2026, 1, 1),
             period_end=date(2026, 9, 30), period_type=PeriodType.DURATION_YTD,
             report_type="q3", focus=("revenue_ytd",), data_asof=date(2026, 10, 31),
             state="created")
    w.store.tasks.create(t)
    return t


# --------------------------------------------------------------------------- #
def test_fresh_db_is_v6_with_identity_columns(tmp_path):
    with Workspace(tmp_path / "fresh.db") as w:
        assert w.store.schema_version == "6"
        cols = {r["name"] for r in w.store.conn.execute("PRAGMA table_info(document)")}
        assert IDENTITY_COLS <= cols
        tabs = {r["name"] for r in w.store.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"research_context", "research_pair"} <= tabs


def test_v5_legacy_copy_upgrades_and_keeps_rows_pending(tmp_path):
    """旧库用「先建 v6 再降版本号」的方式模拟 v5 存量副本；迁移必须保留旧行。"""
    path = tmp_path / "legacy.db"
    with Workspace(path) as w:
        t = w.new_task(seed="legacy-v5")
        d = w.add_document(t, file_sha256="b" * 64, page_count=1)
        w.store.conn.execute("UPDATE schema_meta SET value='5' WHERE key='version'")
        doc_count = w.store.table_count("document")
    with Workspace(path) as w:
        assert w.store.schema_version == "6"
        assert w.store.table_count("document") == doc_count
        info = w.store.documents.identity(d.doc_id)
        assert info["status"] == "pending"          # 不迁移时伪造确认
        assert info["source_identity_refs"] == []
        assert w.store.research.latest_context(t.task_id) is None
        assert w.store.research.list_pairs(t.task_id) == []


def test_migrate_is_idempotent(tmp_path):
    path = tmp_path / "idem.db"
    with Workspace(path) as w:
        assert w.store.schema_version == "6"
    for _ in range(3):
        conn = sqlite3.connect(str(path))
        conn.row_factory = sqlite3.Row   # Store.connect 的常规路径；直接 migrate 也要求同一约定
        from finrisk.store.db import migrate
        assert migrate(conn) == "6"
        conn.close()
    with Workspace(path) as w:
        assert w.store.schema_version == "6"


# --------------------------------------------------------------------------- #
def test_context_versioned_append_and_duplicate_rejected(tmp_path):
    iss = mk_issuer(market="SZ", code="000001")
    with Workspace(tmp_path / "ctx.db") as w:
        t = _make_task(w, seed="ctx-v", issuer=iss)
        v1 = ResearchContext(task_id=t.task_id, version=1, question="营业收入同比",
                             issuer_id=iss, report_identities=(_ident(iss),),
                             selected_metric_codes=("revenue_ytd",),
                             data_asof=date(2026, 10, 31))
        w.store.research.save_context(v1)
        assert w.store.research.latest_context(t.task_id) == v1
        # 内容变更 → 新版本追加；旧版本保留可回读
        v2 = ResearchContext(task_id=t.task_id, version=2, question="营业收入同比及口径说明",
                             issuer_id=iss, report_identities=(_ident(iss),),
                             selected_metric_codes=("revenue_ytd",),
                             data_asof=date(2026, 10, 31))
        w.store.research.save_context(v2)
        got = w.store.research.list_contexts(t.task_id)
        assert [c.version for c in got] == [1, 2]
        assert w.store.research.latest_context(t.task_id) == v2
        # 同版本重复保存拒绝：不覆盖
        with pytest.raises(InvalidInput, match="已存在"):
            w.store.research.save_context(
                ResearchContext(task_id=t.task_id, version=1, question="改写旧版本",
                                issuer_id=iss, report_identities=(_ident(iss),),
                                selected_metric_codes=("revenue_ytd",),
                                data_asof=date(2026, 10, 31)))
        assert w.store.research.latest_context(t.task_id) == v2


def test_identity_issuer_mismatch_rejected(tmp_path):
    iss = mk_issuer(market="SZ", code="000001")
    other = mk_issuer(market="SZ", code="600000")
    with Workspace(tmp_path / "issuer.db") as w:
        t = _make_task(w, seed="ctx-iss", issuer=iss)
        with pytest.raises(InvalidInput, match="不一致"):
            ResearchContext(task_id=t.task_id, version=1, question="q",
                            issuer_id=iss, report_identities=(
                                ReportIdentity(issuer_id=other, listing_id="LST-SZ:600000",
                                               report_type="q3",
                                               period_start=date(2026, 1, 1),
                                               period_end=date(2026, 9, 30),
                                               source_identity_refs=("封面",)),),
                            selected_metric_codes=("revenue_ytd",),
                            data_asof=date(2026, 10, 31))


# --------------------------------------------------------------------------- #
def _put_two_facts(w: Workspace, t: Task):
    """本期 2026YTD 与基期 2025YTD 各落一条事实，返回 (fact_id, rev_no) 对。"""
    d = w.add_document(t, file_sha256="c" * 64, page_count=1)
    e = w.add_evidence(t, d, page=1, quote="营业收入")
    refs = []
    for ps, pe, value in ((date(2026, 1, 1), date(2026, 9, 30), Decimal("215653")),
                          (date(2025, 1, 1), date(2025, 9, 30), Decimal("199645"))):
        k = w.fact_key(t, field_code="revenue_ytd", period_start=ps, period_end=pe,
                       period_type=PeriodType.DURATION_YTD, unit_code=UnitCode.CNY_MM)
        r = w.put_fact(t, k, value=value, doc=d, evidence=e,
                       confirmation=Confirmation.CONFIRMED_HUMAN)
        refs.append((r.fact_id, r.revision_no))
    return refs


def test_pair_requires_existing_in_task_fact_refs(tmp_path):
    iss = mk_issuer(market="SZ", code="000001")
    with Workspace(tmp_path / "pair.db") as w:
        t = _make_task(w, seed="pair-a", issuer=iss)
        v1 = ResearchContext(task_id=t.task_id, version=1, question="营业收入同比",
                             issuer_id=iss, report_identities=(_ident(iss),),
                             selected_metric_codes=("revenue_ytd",),
                             data_asof=date(2026, 10, 31))
        w.store.research.save_context(v1)
        # 不存在的事实引用拒绝
        ghost = ResearchPair(task_id=t.task_id, pair_id="RPAIR-ghost",
                             metric_code="revenue_ytd", relation="same_period_last_year",
                             current_ref=("FCT-ghost00000001", 1),
                             base_ref=("FCT-ghost00000002", 1),
                             basis_hash="x", comparability="pending")
        with pytest.raises(InvalidInput, match="不存在"):
            w.store.research.save_pair(ghost, context_version=1)
        # 真实引用可以保存
        (cur, base) = _put_two_facts(w, t)
        pair = ResearchPair(task_id=t.task_id, pair_id="RPAIR-rev",
                            metric_code="revenue_ytd", relation="same_period_last_year",
                            current_ref=cur, base_ref=base,
                            basis_hash="abc123", comparability="comparable")
        w.store.research.save_pair(pair, context_version=1)
        got = w.store.research.list_pairs(t.task_id, context_version=1)
        assert len(got) == 1 and got[0].current_ref == cur and got[0].base_ref == base


def test_pair_rejects_cross_task_fact_refs(tmp_path):
    iss = mk_issuer(market="SZ", code="000001")
    with Workspace(tmp_path / "cross.db") as w:
        t1 = _make_task(w, seed="cross-a", issuer=iss)
        t2 = _make_task(w, seed="cross-b", issuer=iss)
        v1 = ResearchContext(task_id=t2.task_id, version=1, question="q",
                             issuer_id=iss, report_identities=(_ident(iss),),
                             selected_metric_codes=("revenue_ytd",),
                             data_asof=date(2026, 10, 31))
        w.store.research.save_context(v1)
        (cur, _base) = _put_two_facts(w, t1)   # 事实属于任务 t1
        pair = ResearchPair(task_id=t2.task_id, pair_id="RPAIR-cross",
                            metric_code="revenue_ytd", relation="same_period_last_year",
                            current_ref=cur, base_ref=cur,
                            basis_hash="x", comparability="pending")
        with pytest.raises(TaskIsolationViolation, match="不能进入任务"):
            w.store.research.save_pair(pair, context_version=1)


# --------------------------------------------------------------------------- #
def test_document_identity_gate(tmp_path):
    iss = mk_issuer(market="SZ", code="000001")
    with Workspace(tmp_path / "ident.db") as w:
        t = _make_task(w, seed="ident-a", issuer=iss)
        d = w.add_document(t, file_sha256="d" * 64, page_count=1)
        info = w.store.documents.identity(d.doc_id)
        assert info["status"] == "pending"
        assert info["source_identity_refs"] == []
        # 无来源定位不能确认（文件哈希不顶替身份来源）
        with pytest.raises(InvalidInput, match="来源定位"):
            w.store.documents.set_identity(d.doc_id, status="confirmed_rule")
        with pytest.raises(InvalidInput, match="来源定位"):
            w.store.documents.set_identity(d.doc_id, status="confirmed_human",
                                     confirmed_by="human-1")
        # 规则确认
        w.store.documents.set_identity(d.doc_id, status="confirmed_rule",
                                 source_refs=("封面第1页", "合并利润表表头"))
        info = w.store.documents.identity(d.doc_id)
        assert info["status"] == "confirmed_rule"
        assert info["source_identity_refs"] == ["封面第1页", "合并利润表表头"]
        # 人工确认必须记录确认方式
        with pytest.raises(InvalidInput, match="确认方式"):
            w.store.documents.set_identity(d.doc_id, status="confirmed_human",
                                     source_refs=("封面第1页",))
        w.store.documents.set_identity(d.doc_id, status="confirmed_human",
                                 confirmed_by="reviewer-2026-11-12",
                                 source_refs=("封面第1页",))
        info = w.store.documents.identity(d.doc_id)
        assert info["status"] == "confirmed_human" and info["confirmed_by"]
        # 未知状态拒绝
        with pytest.raises(InvalidInput, match="未知身份确认状态"):
            w.store.documents.set_identity(d.doc_id, status="confirmed_by_filename")
