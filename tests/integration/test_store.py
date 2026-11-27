"""存储层：schema、往返、约束、审计独立性。"""
import sqlite3

import pytest

from finrisk.service import FactRef
from finrisk.domain import Document, NewFactRevision, PatchSpec
from finrisk.enums import FactOrigin
from finrisk.errors import ScopeViolation
from finrisk.tx.patch import apply_patch


def test_schema_tables_and_version(ws):
    names = {r["name"] for r in ws.store.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"task", "fact", "fact_revision", "calculation", "calc_input", "claim",
            "review", "audit", "file_object", "idempotency", "patch",
            "report_snapshot", "fact_candidate", "assumption",
            "workspace_meta"} <= names
    assert ws.store.schema_version == "6"
    # 工作区模式是库的属性，不是请求参数
    assert ws.store.mode == "normal"
    assert ws.store.mode_origin == "created"


def test_task_roundtrip(ws, task):
    loaded = ws.store.tasks.get(task.task_id)
    assert loaded.task_id == task.task_id
    assert loaded.period_start == task.period_start
    assert loaded.version == 0


def test_document_roundtrip(ws, task, doc):
    loaded = ws.store.documents.get(task.task_id, doc.doc_id)
    assert loaded.file_sha256 == doc.file_sha256
    assert loaded.parse_status == "ok"


def test_ensure_fact_is_idempotent(ws, task, doc, sample):
    rev = sample["revenue_ytd_2026"]
    key = ws.store.facts.key_of(task.task_id, rev.fact_id)
    same = ws.store.facts.ensure(task.task_id, key)
    assert same == rev.fact_id
    assert ws.store.table_count("fact") == len(sample)


def test_calc_inputs_persist_revision_numbers(ws, task, sample, entity):
    calc = ws.run_calc(task, "SPEC-001", {
        "ocf": FactRef.of(sample["ocf_ytd_2026"]),
        "profit": FactRef.of(sample["profit_ytd_2026"])})
    rows = ws.store.conn.execute(
        "SELECT role, ref_id, revision_no FROM calc_input WHERE calc_id=? ORDER BY role",
        (calc.calc_id,)).fetchall()
    assert [r["role"] for r in rows] == ["ocf", "profit"]
    assert all(r["revision_no"] == 1 for r in rows)
    assert {r["ref_id"] for r in rows} == {sample["ocf_ytd_2026"].fact_id,
                                           sample["profit_ytd_2026"].fact_id}


def test_audit_survives_business_rollback(ws, task, sample):
    rev = sample["revenue_ytd_2026"]
    before = ws.audit.count("patch_rejected")
    spec = PatchSpec(task_id=task.task_id, reason="越界", payload_hash="h-audit",
                     changes=(NewFactRevision(fact_id=rev.fact_id,
                                              origin=FactOrigin.MANUAL_CORRECTION,
                                              normalized_value=1, unit_code=rev.unit_code,
                                              currency=rev.currency, doc_id=rev.doc_id),),
                     expected_version=ws.store.tasks.version(task.task_id),
                     changed_fields=("fact:OTHER",))
    with pytest.raises(ScopeViolation):
        apply_patch(ws.store, spec, audit=ws.audit)
    assert ws.audit.count("patch_rejected") == before + 1
    assert len(ws.store.facts.revisions(task.task_id, rev.fact_id)) == 1


def test_foreign_key_enforced(ws, task):
    with pytest.raises(sqlite3.IntegrityError):
        ws.store.conn.execute(
            "INSERT INTO document(doc_id,task_id,listing_id,report_type,period_start,"
            "period_end,variant_no,parse_status) VALUES('DOC-x','TSK-unknown','L','q3',"
            "'2026-01-01','2026-09-30',9,'ok')")


def test_decimal_stored_as_text(ws, task, sample):
    row = ws.store.conn.execute(
        "SELECT normalized_value FROM fact_revision WHERE fact_id=?",
        (sample["assets_end_2026"].fact_id,)).fetchone()
    assert row["normalized_value"] == "16476080"


# --------------------------------------------------------------------------- #
# schema v1 → v2：就地升级，不重建、不丢数据
# --------------------------------------------------------------------------- #
_V1_SQL = """
CREATE TABLE schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO schema_meta VALUES ('version','1');
CREATE TABLE task (
    task_id TEXT PRIMARY KEY, task_type TEXT NOT NULL, issuer_id TEXT NOT NULL,
    listing_id TEXT NOT NULL, period_start TEXT NOT NULL, period_end TEXT NOT NULL,
    period_type TEXT NOT NULL, report_type TEXT NOT NULL, focus TEXT NOT NULL,
    data_asof TEXT NOT NULL, state TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL);
INSERT INTO task VALUES ('TSK-V1','risk_review','ISS-SSE:601328','LST-SSE:601328',
    '2026-01-01','2026-09-30','duration_ytd','q3','[]','2026-10-31','created',0,
    '2026-11-06T00:00:00');
CREATE TABLE calculation (
    calc_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, spec_code TEXT NOT NULL,
    spec_version TEXT NOT NULL, formula TEXT NOT NULL, result TEXT, unit_code TEXT,
    precision INTEGER NOT NULL, rounding TEXT NOT NULL, status TEXT NOT NULL, reason TEXT,
    tolerance TEXT, code_version TEXT NOT NULL, created_at TEXT NOT NULL,
    invalidated INTEGER NOT NULL DEFAULT 0);
INSERT INTO calculation VALUES ('CAL-V1','TSK-V1','SPEC-001','1','ocf / profit','2.8633',
    'TIMES',4,'HALF_UP','applied',NULL,NULL,'0.1.0-phase1','2026-11-06T00:00:00',0);
CREATE TABLE calc_input (
    calc_id TEXT NOT NULL, role TEXT NOT NULL, kind TEXT NOT NULL, ref_id TEXT NOT NULL,
    revision_no INTEGER, snapshot_value TEXT NOT NULL, unit_code TEXT NOT NULL,
    PRIMARY KEY (calc_id, role));
INSERT INTO calc_input VALUES ('CAL-V1','ocf','fact','FCT-old-1',1,'212631','CNY_MM');
INSERT INTO calc_input VALUES ('CAL-V1','profit','fact','FCT-old-2',1,'74262','CNY_MM');
CREATE TABLE review (
    review_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, claim_id TEXT NOT NULL,
    claim_version INTEGER NOT NULL, review_basis_hash TEXT NOT NULL, decision TEXT NOT NULL,
    reviewer TEXT NOT NULL, note TEXT, created_at TEXT NOT NULL,
    stale INTEGER NOT NULL DEFAULT 0);
INSERT INTO review VALUES ('RVW-old','TSK-V1','CLM-old',1,'basis-old','accept',
    'rule:phase2a',NULL,'2026-11-06T00:00:00',0);
"""


def test_v1_database_upgrades_in_place(tmp_path):
    import sqlite3

    from finrisk.store.db import Store

    db = tmp_path / "v1.db"
    conn = sqlite3.connect(db)
    conn.executescript(_V1_SQL)
    conn.commit()
    conn.close()

    store = Store(db)
    try:
        assert store.schema_version == "6"
        cols = {r["name"] for r in store.conn.execute("PRAGMA table_info(calc_input)")}
        assert {"currency", "entity_id", "period_start", "period_end", "period_type",
                "source_value", "source_unit_code", "snapshot_complete"} <= cols
        # 旧行仍在：结果没被动过，但口径列缺失 → 显式标为不完整，而不是填 date.min
        calc = store.calcs.get("TSK-V1", "CAL-V1")
        assert str(calc.result) == "2.8633"
        assert calc.input_snapshot == "legacy_incomplete"
        assert calc.inputs == ()

        # v4：旧库没有工作区登记，按最严格的 normal 迁移，并留下来源说明
        assert store.mode == "normal"
        assert store.mode_origin == "migrated_v3"
        meta = store.conn.execute(
            "SELECT value FROM workspace_meta WHERE key='mode_note'").fetchone()
        assert meta is not None and meta["value"]
        # v3：历史复核事件保留，但来源被标成 rule —— 审计还在，资格不再放行
        row = store.conn.execute("SELECT reviewer, source FROM review"
                                 " WHERE review_id='RVW-old'").fetchone()
        assert row["reviewer"] == "rule:phase2a"
        assert row["source"] == "rule"
        claim_cols = {r["name"] for r in store.conn.execute("PRAGMA table_info(claim)")}
        assert "metric_code" in claim_cols
    finally:
        store.close()
