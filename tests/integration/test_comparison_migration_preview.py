"""B2 acceptance: read-only V3 F01 identity-migration preview.

All statements are executed against brand-new isolated databases under a fresh
pytest --basetemp. No product write entry, no migration, no real model call.
Synthetic history rows are explicitly marked in the preview and are never
treated as real human decisions or real published reports.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import comparison_migration_preview as mp  # noqa: E402

from finrisk import gates, report  # noqa: E402
from finrisk.extract.persist import persist_report  # noqa: E402
from finrisk.service import Workspace  # noqa: E402


@pytest.fixture(scope="module")
def preview_run(tmp_path_factory):
    work = tmp_path_factory.mktemp("b2-isolated")
    return work, mp.run_all_cases(work)


@pytest.fixture(scope="module")
def valid_case(preview_run):
    work, result = preview_run
    return work, result["cases"]["valid"]


def test_valid_preview_is_stable_and_readonly(valid_case):
    _, c = valid_case
    p = c["full_preview"]
    assert c["status"] == "allowed" and c["reason_code"] is None
    assert p["proposed_fact_id"] != p["old_fact_id"]
    assert p["proposed_fact_id"].startswith("FCT-")
    assert "2026-09-30~2026-09-30" in p["proposed_semantic_key"]
    assert p["old_semantic_key"].split("|")[4] == "2025-12-31~2025-12-31"
    assert p["readonly"] is True and p["applied"] is False
    assert c["rerun_identical"] is True and c["preview_digest"]
    assert c["db_unchanged"] is True
    assert c["business_digest_before"] == c["business_digest_after"]
    assert c["legacy_revision_hash_unchanged"] is True
    assert c["legacy_comparison_json"] is None
    assert c["legacy_missing_comparison"] is True
    # source identity bound to the real public PDF, not to an example value
    src, cmp = p["source"], p["comparison"]
    assert src["file_sha256"] == hashlib.sha256(mp.PDF.read_bytes()).hexdigest()
    assert src["page"] == 2 and src["page"] <= src["page_count"]
    assert src["row_label"] == "资产总额"
    assert len(set(src["three_columns"]["positions"])) == 3
    assert cmp["comparison_base"] < cmp["current_period"]
    # proposed id is task-scoped: different fixture task => different id
    assert p["proposed_fact_id"] != "FCT-d59ee19322e1efe2"


def test_human_history_is_inventory_only(valid_case):
    _, c = valid_case
    p = c["full_preview"]
    h = p["human_history"]
    assert h["synthetic_history"] is True
    assert h["copied_as_qualification"] is False
    assert h["new_fact_qualification"] == "unconfirmed_requires_fresh_review"
    assert [x["decision"] for x in h["accepted"]] == ["accept"]
    assert [x["decision"] for x in h["questioned"]] == ["question"]
    assert [x["decision"] for x in h["rejected"]] == ["reject"]
    assert len(h["exported_snapshots"]) == 1
    assert h["exported_snapshots"][0]["status"] == "published"
    assert p["old_confirmation"] == "confirmed_human"
    assert p["new_fact_confirmation"] == "unconfirmed"
    assert p["requires_fresh_review"] is True
    assert p["candidate_authorizes_apply"] is False
    # The old human decision stays on the old revision and is not copied.
    assert p["old_revision_hash"] == h["legacy_revisions"][0]["revision_hash"]
    assert h["legacy_rejected_revisions"] == []      # 本夹具没有 rejected 修订，如实登记


def test_dependency_closure_independent_readback(valid_case):
    work, c = valid_case
    db = work / "valid.db"
    root = c["full_preview"]["old_fact_id"]
    closure = c["closure"]
    assert closure["calcs"] == ["CAL-b2-direct", "CAL-b2-nested"]
    assert closure["unrelated_calcs"] == ["CAL-b2-unrelated"]
    assert len(closure["claims"]) == 1
    assert set(closure["reviews"]) == {"RVW-b2-accept", "RVW-b2-question", "RVW-b2-reject"}
    # Independent readback with a separate sqlite3 connection, not the preview module.
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT calc_id,ref_id,kind FROM calc_input "
                        "WHERE calc_id=? ORDER BY role",
                        ("CAL-b2-unrelated",)).fetchall()
    assert rows and all(dict(r)["ref_id"] != root for r in rows)
    direct = [dict(r)["ref_id"] for r in conn.execute(
        "SELECT ref_id FROM calc_input WHERE calc_id='CAL-b2-direct'")]
    assert root in direct
    nested = [dict(r)["ref_id"] for r in conn.execute(
        "SELECT ref_id FROM calc_input WHERE calc_id='CAL-b2-nested'")]
    assert "CAL-b2-direct" in nested
    # No UPDATE was performed by the preview.
    assert conn.execute("SELECT COUNT(*) FROM calculation WHERE invalidated=1").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM review WHERE stale=1").fetchone()[0] == 0
    conn.close()


def test_product_gates_still_block_legacy_fact_on_safe_backup(valid_case, tmp_path):
    """Use sqlite3.backup() for a WAL-safe copy; never copy only the main file."""
    work, c = valid_case
    src = sqlite3.connect(work / "valid.db")
    dst_path = tmp_path / "gate-check.db"
    dst = sqlite3.connect(dst_path)
    src.backup(dst)
    src.close()
    dst.close()
    with Workspace(dst_path) as w:
        t = w.store.tasks.get(c["full_preview"]["task_id"])
        old = w.store.facts.effective(t.task_id, c["full_preview"]["old_fact_id"])
        assert old is not None
        reasons = list(gates.fact_semantic_reasons(w.store, old))
        assert any("comparison_basis_unverified" in x for x in reasons)
        plan = report.plan(w, t, "formal")
        assert plan.excluded, "引用旧事实的线索仍应被正式导出排除"
        assert all(any("comparison_basis_unverified" in r
                       for r in e["reasons"]) for e in plan.excluded)
    # Original run database is untouched by the gate check.
    assert mp.business_digest(work / "valid.db") == c["business_digest_after"]


@pytest.mark.parametrize("case,expected_reason", [
    ("other_task", "task_scope_mismatch"),
    ("other_entity", "entity_mismatch"),
    ("other_report_type", "report_basis_mismatch"),
    ("source_version_mismatch", "source_version_mismatch"),
    ("missing_page", "missing_or_out_of_range_page"),
    ("wrong_columns", "columns_not_distinct"),
    ("change_column_mismatch", "change_column_mismatch"),
    ("inverted_period", "observation_base_inverted"),
    ("observation_period_mismatch", "observation_period_mismatch"),
    ("ambiguous_candidates", "ambiguous_candidates"),
    ("target_id_occupied", "target_id_occupied"),
    ("competing_legacy_facts", "competing_legacy_facts"),
    ("old_basis_drift", "old_basis_drift"),
])
def test_blocked_cases(preview_run, case, expected_reason):
    _, result = preview_run
    c = result["cases"][case]
    assert c["status"] == "blocked"
    assert c["reason_code"] == expected_reason, c["reason"]
    assert c["proposed_fact_id"] is None
    assert c["preview_digest"] is None
    assert c["db_unchanged"] is True
    assert c["rerun_identical"] is True
    assert c["legacy_revision_hash_unchanged"] is True
    assert c["legacy_missing_comparison"] is True


def test_every_case_preserves_business_snapshot(preview_run):
    _, result = preview_run
    assert result["real_calls"] == 0
    assert len(result["cases"]) == len(mp.CASES)
    for name, c in result["cases"].items():
        assert c["db_unchanged"] is True, name
        assert c["legacy_revision_hash_unchanged"] is True, name
        assert c["business_digest_before"] == c["business_digest_after"], name
        assert c["business_digest_after"]["invalidation_counts"] == {
            "invalidated_calculations": 0, "stale_reviews": 0}, name
        assert c["wal_state"]["main_bytes"] > 0
        assert c["closure"]["unrelated_calcs"] == ["CAL-b2-unrelated"], name
        assert c["closure"]["calcs"] == ["CAL-b2-direct", "CAL-b2-nested"], name


@pytest.fixture
def identity_case(tmp_path):
    data = mp.PDF.read_bytes()
    disclosure = mp.extract_report(data, file_name="review.pdf",
                                   start=date(2026, 1, 1), end=date(2026, 9, 30))
    return mp.build_case_db(tmp_path, "review", disclosure, hashlib.sha256(data).hexdigest()), disclosure


def _preview(fixture, observed=None):
    with mp.ReadonlySnapshot(fixture["db"]) as snapshot:
        return mp.preview_comparison_identity_change(
            snapshot, fixture["task_id"], fixture["candidate_id"],
            observed or fixture["observed"], expected_old_revision_hash=fixture["expected_hash"])


def test_real_persist_report_collapses_candidate_but_preview_blocks(identity_case):
    fixture, disclosure = identity_case
    before = _preview(fixture)
    assert before["status"] == "allowed"
    field = disclosure.by_code("assets_yoy_disclosed")
    alternate = replace(field, comparison=replace(field.comparison,
                        base_at=date(2024, 12, 31), base_header="2024年12月31日"))
    changed = replace(disclosure, fields=[alternate if item is field else item
                                          for item in disclosure.fields])
    with Workspace(fixture["db"]) as ws:
        task = ws.store.tasks.get(fixture["task_id"])
        second = persist_report(ws, task, changed)
        assert second.conflicts[0].candidate_id == fixture["candidate_id"]
        candidates = ws.store.candidates.list(task.task_id)
        assert len(candidates) == 1
        assert candidates[0].reason != second.conflicts[0].reason
        evidence_ids = [r[0] for r in ws.store.conn.execute(
            "SELECT evidence_id FROM evidence WHERE doc_id=? AND section_title=?",
            (fixture["observed"].doc_id, field.column_label))]
        assert len(evidence_ids) == 2 and len(set(evidence_ids)) == 2
    blocked = _preview(fixture)
    assert blocked["status"] == "blocked"
    assert blocked["reason_code"] == "ambiguous_source_evidence"


def test_same_pdf_hash_does_not_authorize_forged_comparison(identity_case):
    fixture, _ = identity_case
    observed = fixture["observed"]
    comparison = dict(observed.comparison, comparison_base="2024-12-31",
                      base_header="2024年12月31日")
    result = _preview(fixture, observed.mutated(comparison=comparison))
    assert result["status"] == "blocked"
    assert result["reason_code"] == "source_evidence_unverified"


def test_resolved_candidate_cannot_produce_proposal(identity_case):
    fixture, _ = identity_case
    with Workspace(fixture["db"]) as ws:
        ws.store.candidates.resolve(fixture["candidate_id"], "rejected")
    result = _preview(fixture)
    assert result["reason_code"] == "candidate_not_pending"


def test_existing_work_dir_cannot_overwrite_database(identity_case):
    fixture, _ = identity_case
    original = fixture["db"].parent / "valid.db"
    original.write_bytes(b"existing file sentinel")
    with pytest.raises(FileExistsError):
        mp.run_all_cases(original.parent)
    assert original.read_bytes() == b"existing file sentinel"


def test_preview_is_pinned_and_backup_includes_nonempty_wal(identity_case, tmp_path):
    fixture, _ = identity_case
    path, task_id = fixture["db"], fixture["task_id"]
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        with mp.ReadonlySnapshot(path) as snapshot:
            before = snapshot.one("SELECT version FROM task WHERE task_id=?", (task_id,))
            writer.execute("UPDATE task SET version=version+1 WHERE task_id=?", (task_id,))
            writer.commit()
            assert Path(str(path) + "-wal").stat().st_size > 0
            assert snapshot.one("SELECT version FROM task WHERE task_id=?", (task_id,)) == before
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                snapshot.conn.execute("UPDATE task SET version=version+1")
        digest = mp.business_digest(path)
        target = tmp_path / "wal-safe.db"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as src:
            with closing(sqlite3.connect(target)) as dst:
                src.backup(dst)
                assert dst.execute("SELECT version FROM task WHERE task_id=?", (task_id,)).fetchone()[0] == before["version"] + 1
        assert mp.business_digest(path) == digest == mp.business_digest(target)
        assert _preview(fixture)["task_version"] == before["version"] + 1


def test_digest_recomputes_and_proposal_id_is_task_scoped(identity_case):
    left, disclosure = identity_case
    right = mp.build_case_db(left["db"].parent, "review-other", disclosure,
                             left["observed"].pdf_sha256)
    outputs = [_preview(left), _preview(right)]
    assert outputs[0]["proposed_semantic_key"] == outputs[1]["proposed_semantic_key"]
    assert outputs[0]["proposed_fact_id"] != outputs[1]["proposed_fact_id"]
    assert outputs[0]["preview_digest"] != outputs[1]["preview_digest"]
    from finrisk.ids import fact_id
    for fixture, result in zip((left, right), outputs):
        assert result["status"] == "allowed"
        assert result["proposed_fact_id"] == fact_id(fixture["task_id"], result["proposed_semantic_key"])
        body = {key: value for key, value in result.items() if key not in {
            "status", "reason_code", "reason", "preview_digest"}}
        canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, default=str)
        assert result["preview_digest"] == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
