"""V3 F01 / task B2: TEST-SIDE read-only migration preview prototype.

This module is NOT a product entry point and does NOT perform a migration.

Scope:
  * build_case_db() creates a brand-new isolated SQLite fixture (test data only).
  * ReadonlySnapshot opens it with mode=ro; every preview query is a SELECT.
  * preview_comparison_identity_change() returns either a stable identity proposal
    or an explicit block reason. It never writes, never opens a Workspace on a
    user database, and never calls deps.invalidate() (which UPDATEs rows).
  * preview_dependency_closure() reproduces deps.invalidate()'s SELECT graph
    only, so the future apply step can reuse the real function unchanged.

Synthetic history rows (reviews / published snapshots / calculations) are
explicitly marked as fixtures. They are inventory material, never evidence of a
real human decision or a real exported report.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]          # dev/finrisk
sys.path.insert(0, str(ROOT / "src"))

from finrisk.comparison import ComparisonBasis                           # noqa: E402
from finrisk.domain import ClaimRef, FactKey                              # noqa: E402
from finrisk.enums import (Adjustment, Basis, CalcStatus, ClaimType,        # noqa: E402
                           Confirmation, PeriodType, RefKind, SupportStatus,
                           UnitCode)
from finrisk.errors import InvalidInput                                   # noqa: E402
from finrisk.extract import extract_report                                # noqa: E402
from finrisk.extract.persist import _candidate, persist_report             # noqa: E402
from finrisk.ids import evidence_id                                       # noqa: E402
from finrisk.service import Workspace                                      # noqa: E402

PDF = ROOT / ("var/sources/files/44/"
              "442abf9f2b92f22a66b645ee40661b6f356dfe5ec82ff227f7f4177ae29c0d1f.pdf")

PREVIEW_POLICY = "comparison-identity-preview-v2"

# Tables covered by the read-only business digest; used for before/after proof.
DIGEST_TABLES = ("fact", "fact_revision", "fact_candidate", "evidence", "document",
                 "calculation", "calc_input", "claim", "claim_ref", "review",
                 "report_snapshot", "task")


def _j(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)


def _sha(obj) -> str:
    return hashlib.sha256(_j(obj).encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# Source cell identity, derived from the versioned public PDF
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ObservedCell:
    task_id: str
    entity_id: str
    field_code: str
    report_type: str
    doc_id: str
    doc_sha256: str
    pdf_sha256: str
    doc_variant: int
    page: int | None
    page_count: int
    row_label: str
    column_label: str
    quote: str
    raw_value: str
    value: str
    period_start: str
    period_end: str
    period_type: str
    unit_code: str
    currency: str
    comparison: dict

    def mutated(self, **kw) -> "ObservedCell":
        return replace(self, **kw)


def observed_from(ws: Workspace, task, doc, field, pdf_sha256: str) -> ObservedCell:
    return ObservedCell(
        task_id=task.task_id, entity_id=ws.entity(task),
        field_code=field.want.field_code, report_type=task.report_type,
        doc_id=doc.doc_id, doc_sha256=doc.file_sha256 or "",
        pdf_sha256=pdf_sha256, doc_variant=doc.variant_no,
        page=field.page, page_count=doc.page_count,
        row_label=field.row_label, column_label=field.column_label,
        quote=field.quote, raw_value=field.raw_value_str, value=str(field.value),
        period_start=field.period.start.isoformat(),
        period_end=field.period.end.isoformat(),
        period_type=field.period.type.value, unit_code=field.unit.value,
        currency="CNY", comparison=field.comparison.as_dict())


# --------------------------------------------------------------------------- #
# Read-only snapshot
# --------------------------------------------------------------------------- #
class ReadonlySnapshot:
    """mode=ro connection. A live WAL database must be consolidated (or copied
    with sqlite3.Connection.backup()) before being trusted as a full snapshot;
    copying only the main file is never a complete snapshot."""

    def __init__(self, path: str | Path):
        self.path = Path(path).resolve()
        self.conn = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA query_only=ON")
        self.conn.execute("BEGIN")  # Pin one committed snapshot on the first read.

    def one(self, sql: str, args=()) -> dict | None:
        row = self.conn.execute(sql, args).fetchone()
        return None if row is None else dict(row)

    def all(self, sql: str, args=()) -> list[dict]:
        return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def close(self) -> None:
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def business_digest(db: str | Path) -> dict:
    """Deterministic read-only digest. Deliberately NOT a byte copy of a WAL db."""
    with ReadonlySnapshot(db) as s:
        out = {}
        for t in DIGEST_TABLES:
            rows = [list(r) for r in s.conn.execute(
                f"SELECT * FROM {t} ORDER BY rowid").fetchall()]
            out[t] = {"rows": len(rows), "sha256": _sha(rows)}
        out["invalidation_counts"] = {
            "invalidated_calculations": s.one("SELECT COUNT(*) AS n FROM calculation WHERE invalidated=1")["n"],
            "stale_reviews": s.one("SELECT COUNT(*) AS n FROM review WHERE stale=1")["n"],
        }
        out["journal_mode"] = s.conn.execute("PRAGMA journal_mode").fetchone()[0]
        return out


def wal_state(db: str | Path) -> dict:
    """Record WAL sidecars separately. A live WAL database cannot be snapshotted
    by copying only the main file; use sqlite3.Connection.backup() instead."""
    p = Path(db).resolve()
    return {"db": str(p), "main_bytes": p.stat().st_size,
            "sidecars": [{"name": x.name, "bytes": x.stat().st_size}
                         for x in sorted(p.parent.glob(p.name + "-*"))]}


# --------------------------------------------------------------------------- #
# Read-only dependency closure (SELECT-only replica of deps.invalidate)
# --------------------------------------------------------------------------- #
def _calcs_using(conn, task_id: str, kind: str, ref_ids) -> list[str]:
    ids = list(dict.fromkeys(ref_ids))
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    return [r["calc_id"] for r in conn.execute(
        "SELECT DISTINCT ci.calc_id FROM calc_input ci JOIN calculation cal"
        " ON cal.calc_id=ci.calc_id"
        f" WHERE cal.task_id=? AND ci.kind=? AND ci.ref_id IN ({marks})",
        (task_id, kind, *ids)).fetchall()]


def _claims_using(conn, task_id: str, kind: str, ref_ids) -> list[str]:
    ids = list(dict.fromkeys(ref_ids))
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    return [r["claim_id"] for r in conn.execute(
        "SELECT DISTINCT cr.claim_id FROM claim_ref cr JOIN claim cl"
        " ON cl.claim_id=cr.claim_id"
        f" WHERE cl.task_id=? AND cr.kind=? AND cr.ref_id IN ({marks})",
        (task_id, kind, *ids)).fetchall()]


def preview_dependency_closure(s: ReadonlySnapshot, task_id: str,
                               fact_id: str) -> dict:
    conn = s.conn
    fact_kind, calc_kind = RefKind.FACT.value, RefKind.CALC.value
    affected: list[str] = []
    frontier = _calcs_using(conn, task_id, fact_kind, [fact_id])
    while frontier:
        new = [c for c in dict.fromkeys(frontier) if c not in affected]
        if not new:
            break
        affected.extend(new)
        frontier = _calcs_using(conn, task_id, calc_kind, new)
    claims = list(dict.fromkeys(
        _claims_using(conn, task_id, fact_kind, [fact_id])
        + _claims_using(conn, task_id, calc_kind, affected)))
    reviews: list[str] = []
    if claims:
        marks = ",".join("?" * len(claims))
        reviews = [r["review_id"] for r in conn.execute(
            "SELECT review_id FROM review WHERE task_id=? AND stale=0 AND claim_id IN "
            f"({marks}) ORDER BY review_id", (task_id, *claims)).fetchall()]
    all_calcs = [r["calc_id"] for r in conn.execute(
        "SELECT calc_id FROM calculation WHERE task_id=? ORDER BY calc_id",
        (task_id,)).fetchall()]
    all_claims = [r["claim_id"] for r in conn.execute(
        "SELECT claim_id FROM claim WHERE task_id=? ORDER BY claim_id",
        (task_id,)).fetchall()]
    return {
        "root_fact_id": fact_id,
        "calcs": sorted(affected),
        "claims": sorted(claims),
        "reviews": reviews,
        "unrelated_calcs": sorted(set(all_calcs) - set(affected)),
        "unrelated_claims": sorted(set(all_claims) - set(claims)),
        "policy": "SELECT-only replica of deps.invalidate graph; no UPDATE performed",
    }


def inventory_human_history(s: ReadonlySnapshot, task_id: str,
                            fact_id: str, affected: dict) -> dict:
    reviews = s.all("SELECT review_id,claim_id,decision,source,stale,seq "
                    "FROM review WHERE task_id=? ORDER BY review_id", (task_id,))
    reviews = [r for r in reviews if r["claim_id"] in affected["claims"]]
    revisions = s.all("SELECT revision_no,status,confirmation,origin,revision_hash "
                      "FROM fact_revision WHERE task_id=? AND fact_id=? "
                      "ORDER BY revision_no", (task_id, fact_id))
    snaps = s.all("SELECT snapshot_id,kind,status,included,excluded "
                  "FROM report_snapshot WHERE task_id=? ORDER BY snapshot_id",
                  (task_id,))
    exported = [x for x in snaps if x["status"] == "published" and any(
        (ref.get("kind") == RefKind.FACT.value and ref.get("ref_id") == fact_id)
        or (ref.get("kind") == RefKind.CALC.value and ref.get("ref_id") in affected["calcs"])
        for entry in json.loads(x["included"] or "[]") for ref in entry.get("refs", []))]
    return {
        "synthetic_history": True,
        "note": ("隔离夹具合成的历史记录，仅用于盘点；不是真人复核或真实导出证据，"
                 "预览不会把任何人工结论复制为新事实的正式资格。"),
        "accepted": [r for r in reviews if r["decision"] == "accept"],
        "questioned": [r for r in reviews if r["decision"] == "question"],
        "rejected": [r for r in reviews if r["decision"] == "reject"],
        "legacy_rejected_revisions": [r for r in revisions if r["status"] == "rejected"],
        "legacy_revisions": revisions,
        "exported_snapshots": exported,
        "all_snapshots": snaps,
        "copied_as_qualification": False,
        "new_fact_qualification": "unconfirmed_requires_fresh_review",
    }


# --------------------------------------------------------------------------- #
# Read-only identity preview
# --------------------------------------------------------------------------- #
def _blocked(code: str, detail: str, **extra) -> dict:
    return {"status": "blocked", "reason_code": code, "reason": detail,
            "policy": PREVIEW_POLICY, "proposed_fact_id": None,
            "new_fact_confirmation": "not_applicable",
            "requires_fresh_review": True,
            "copied_as_qualification": False, **extra}


def _key_from_row(row: dict, *, start: date, end: date) -> FactKey:
    return FactKey(
        field_code=row["field_code"], entity_id=row["entity_id"],
        basis=Basis(row["basis"]), adjustment=Adjustment(row["adjustment"]),
        period_start=start, period_end=end,
        period_type=PeriodType(row["period_type"]),
        unit_code=UnitCode(row["unit_code"]), currency=row["currency"])


def preview_comparison_identity_change(
        s: ReadonlySnapshot, task_id: str, candidate_id: str,
        observed: ObservedCell, *, expected_old_revision_hash: str | None = None,
        ) -> dict:
    """Read-only proposal. Never writes, never infers identity from an example value."""
    # 1) resolve_current_revision
    cand = s.one("SELECT * FROM fact_candidate WHERE candidate_id=? AND task_id=?",
                 (candidate_id, task_id))
    if cand is None:
        return _blocked("candidate_not_found", "候选不存在或不属于该任务")
    if cand["status"] != "pending":
        return _blocked("candidate_not_pending", "只允许为待处理候选生成提案")
    old = s.one("SELECT * FROM fact WHERE fact_id=? AND task_id=?",
                (cand["fact_id"], task_id))
    if old is None:
        return _blocked("legacy_fact_missing", "候选指向的事实身份不存在")
    rev = s.one("SELECT * FROM fact_revision WHERE fact_id=? AND task_id=? "
                "AND status='active' ORDER BY revision_no DESC LIMIT 1",
                (old["fact_id"], task_id))
    if rev is None:
        return _blocked("legacy_active_revision_missing", "旧事实没有 active 修订")

    # 2) resolve_source_cell_from_versioned_pdf
    doc = s.one("SELECT * FROM document WHERE doc_id=? AND task_id=?",
                (cand["doc_id"], task_id))
    if doc is None:
        return _blocked("source_document_missing", "候选引用的来源文档未登记")
    if observed.doc_id != cand["doc_id"]:
        return _blocked("source_document_mismatch", "观测来源与候选登记文档不一致")
    if (doc["file_sha256"] != observed.doc_sha256
            or observed.doc_sha256 != observed.pdf_sha256
            or doc["file_sha256"] != observed.pdf_sha256):
        return _blocked("source_version_mismatch",
                        "文档内容哈希或 PDF 内容哈希不一致，不能用相同数字替代来源一致")
    if doc["variant_no"] != observed.doc_variant:
        return _blocked("source_version_mismatch", "文档版本序号不一致")
    if (str(cand["candidate_value"]) != observed.value
            or (cand["candidate_raw"] or "") != observed.raw_value):
        return _blocked("candidate_value_mismatch", "候选值与当前源单元格不一致")
    if rev["comparison_json"] is not None:
        return _blocked("legacy_already_has_comparison", "该事实已有比较元数据，不属于旧身份迁移")

    # 3) require_same_task_entity_report_and_metric
    task = s.one("SELECT * FROM task WHERE task_id=?", (task_id,))
    if task is None or old["task_id"] != task_id or observed.task_id != task_id:
        return _blocked("task_scope_mismatch", "任务作用域不一致，禁止跨任务迁移")
    if observed.entity_id != old["entity_id"]:
        return _blocked("entity_mismatch", "主体不一致")
    if (observed.report_type != task["report_type"]
            or any(doc[key] != task[key] for key in ("report_type", "listing_id", "period_start", "period_end"))
            or old["basis"] != Basis.CONSOLIDATED.value
            or old["adjustment"] != Adjustment.NOT_APPLICABLE.value):
        return _blocked("report_basis_mismatch", "报表口径不一致")
    if observed.field_code != old["field_code"] or old["field_code"] != "total_assets_yoy":
        return _blocked("metric_mismatch", "指标语义键不一致")

    # 4) require_verified_page_row_and_three_distinct_columns
    cmp = observed.comparison
    if (observed.page is None or observed.page < 1 or observed.page > doc["page_count"]
            or observed.page_count != doc["page_count"]):
        return _blocked("missing_or_out_of_range_page", "缺页或页码超出登记页数")
    if not observed.row_label or observed.row_label not in observed.quote:
        return _blocked("row_locator_unverified", "行标签未能在原文片段中定位")
    headers = (cmp.get("current_header"), cmp.get("base_header"), cmp.get("change_header"))
    if not all(isinstance(h, str) and h for h in headers):
        return _blocked("missing_column_header", "三列原始表头不完整")
    cols = (cmp.get("current_column"), cmp.get("base_column"), cmp.get("change_column"))
    if (any(type(x) is not int or x < 0 for x in cols) or len(set(cols)) != 3
            or len(set(headers)) != 3):
        return _blocked("columns_not_distinct", "三列位置或表头不能区分")
    if cmp["change_header"] != observed.column_label:
        return _blocked("change_column_mismatch", "增减列表头与抽取列标签不一致")
    if cmp.get("comparison_kind") != "change_since_base":
        return _blocked("comparison_kind_unsupported", "比较类型不受支持")

    # 5) observation / base period
    try:
        cur = date.fromisoformat(cmp["current_period"])
        base = date.fromisoformat(cmp["comparison_base"])
    except (KeyError, ValueError, TypeError) as exc:
        return _blocked("comparison_period_invalid", f"期间不可解析: {exc}")
    if base >= cur:
        return _blocked("observation_base_inverted", "比较基期不早于当前观察时点")
    if (observed.period_start != cur.isoformat()
            or observed.period_end != cur.isoformat()
            or doc["period_end"] != cur.isoformat()
            or observed.period_type != "instant"):
        return _blocked("observation_period_mismatch", "观察期间与三列证据不一致")

    # 6) derive_fact_key(old.key, observed.comparison.current_at)
    try:
        new_key = _key_from_row(old, start=cur, end=cur)
        observed_key = FactKey(
            field_code=observed.field_code, entity_id=observed.entity_id,
            basis=Basis(old["basis"]), adjustment=Adjustment(old["adjustment"]),
            period_start=cur, period_end=cur,
            period_type=PeriodType(observed.period_type),
            unit_code=UnitCode(observed.unit_code), currency=observed.currency)
    except (InvalidInput, ValueError) as exc:
        return _blocked("identity_derivation_invalid", f"新身份构造失败: {exc}")
    new_fid = new_key.fact_id(task_id)
    if observed_key.fact_id(task_id) != new_fid:
        return _blocked("identity_derivation_mismatch", "派生身份与真实抽取身份不一致")
    if new_fid == old["fact_id"]:
        return _blocked("identity_unchanged", "派生身份与旧身份相同，无需迁移")

    # 7) ambiguous_source_or_conflicting_identity
    pending = s.all("SELECT candidate_id,doc_id,reason FROM fact_candidate "
                    "WHERE task_id=? AND fact_id=? AND status='pending'",
                    (task_id, old["fact_id"]))
    if len(pending) > 1:
        return _blocked("ambiguous_candidates",
                        "同一旧事实存在多条待处理候选，当前候选表无法消歧")
    if s.one("SELECT 1 AS x FROM fact WHERE fact_id=?", (new_fid,)) is not None:
        return _blocked("target_id_occupied", "目标事实身份已被占用")
    peers = s.all("SELECT * FROM fact WHERE task_id=? AND field_code=? AND fact_id<>?",
                  (task_id, old["field_code"], old["fact_id"]))
    competing = []
    for p in peers:
        p_rev = s.one("SELECT comparison_json FROM fact_revision WHERE fact_id=? "
                      "AND task_id=? AND status='active' ORDER BY revision_no DESC LIMIT 1",
                      (p["fact_id"], task_id))
        if p_rev is not None and p_rev["comparison_json"] is None:
            try:
                if _key_from_row(p, start=cur, end=cur).fact_id(task_id) == new_fid:
                    competing.append(p["fact_id"])
            except (InvalidInput, ValueError):
                continue
    if competing:
        return _blocked("competing_legacy_facts", "多个旧事实竞争同一目标身份")
    if (expected_old_revision_hash is not None
            and expected_old_revision_hash != rev["revision_hash"]):
        return _blocked("old_basis_drift", "旧依据摘要已漂移，预览不再成立")

    # A legacy CND row can collapse two different extracted sources. Inspect all
    # persisted locators for this row/column, including the one that lost its CND.
    locator_prefix = f"row={observed.row_label};col={observed.column_label};"
    source_rows = s.all(
        "SELECT * FROM evidence WHERE task_id=? AND doc_id=? AND block_type='table_cell' "
        "AND instr(locator_hint, ?) = 1", (task_id, doc["doc_id"], locator_prefix))
    if len(source_rows) > 1:
        return _blocked("ambiguous_source_evidence", "同一文档与指标位置存在多个比较来源，旧候选可能已折叠")
    cmp = ComparisonBasis.from_dict(cmp).as_dict()
    source_id = evidence_id(doc["doc_id"], observed.page, "table_cell", observed.quote + "\0" + str(cmp))
    locator = locator_prefix + f"current={cmp['current_header']};base={cmp['base_header']}"
    quote_hash = hashlib.sha256(observed.quote.encode("utf-8")).hexdigest()
    if not source_rows or any(source_rows[0][key] != value for key, value in {
            "evidence_id": source_id, "page": observed.page, "quote": observed.quote,
            "quote_sha256": quote_hash, "section_title": observed.column_label,
            "locator_hint": locator}.items()):
        return _blocked("source_evidence_unverified", "比较关系与已保存的来源证据不一致")

    # 8) read-only closure + human-history inventory
    affected = preview_dependency_closure(s, task_id, old["fact_id"])
    human = inventory_human_history(s, task_id, old["fact_id"], affected)

    body = {
        "policy": PREVIEW_POLICY,
        "task_id": task_id,
        "task_version": task["version"],
        "candidate_id": candidate_id,
        "candidate_status": cand["status"],
        "old_fact_id": old["fact_id"],
        "old_semantic_key": old["semantic_key"],
        "old_revision_id": rev["revision_id"],
        "old_revision_no": rev["revision_no"],
        "old_revision_hash": rev["revision_hash"],
        "old_confirmation": rev["confirmation"],
        "old_status": rev["status"],
        "proposed_semantic_key": new_key.canonical(),
        "proposed_fact_id": new_fid,
        "comparison": cmp,
        "source": {
            "doc_id": doc["doc_id"], "file_sha256": doc["file_sha256"],
            "variant_no": doc["variant_no"], "evidence_id": source_id,
            "page": observed.page, "page_count": doc["page_count"],
            "row_label": observed.row_label,
            "column_label": observed.column_label,
            "quote_sha256": quote_hash,
            "raw_value": observed.raw_value, "normalized_value": observed.value,
            "three_columns": {"current": cmp["current_header"],
                              "base": cmp["base_header"],
                              "change": cmp["change_header"],
                              "positions": list(cols)},
        },
        "affected": affected,
        "human_history": human,
        "legacy_missing_comparison": True,
        "candidate_authorizes_apply": False,
        "new_fact_confirmation": "unconfirmed",
        "requires_fresh_review": True,
        "copied_as_qualification": False,
        "readonly": True,
        "applied": False,
    }
    return {
        "status": "allowed",
        "reason_code": None,
        "reason": "来源、三列、期间、任务/主体/指标一致且身份未冲突",
        "preview_digest": _sha(body),
        **body,
    }


# --------------------------------------------------------------------------- #
# Isolated fixture construction (writes ONLY to a brand-new isolated db)
# --------------------------------------------------------------------------- #
def _seed_history_rows(w: Workspace, t, old, claim_id: str) -> None:
    """Synthetic historical records, explicitly marked; not real human evidence."""
    c = w.store.conn
    basis = "synthetic-review-basis"
    for seq, decision in enumerate(("accept", "question", "reject"), start=1):
        c.execute(
            "INSERT INTO review(review_id,task_id,claim_id,claim_version,"
            "review_basis_hash,decision,reviewer,note,created_at,stale,seq,source)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"RVW-b2-{decision}", t.task_id, claim_id, 0, basis, decision,
             "synthetic-fixture", "隔离夹具合成，不是真人复核",
             "2026-11-09T00:00:00+00:00", 0, seq, "rule"))
    c.execute(
        "INSERT INTO report_snapshot(snapshot_id,task_id,kind,task_version,digest,"
        "included,excluded,documents,review_sources,status,file_path,created_at,"
        "published_at,workspace_mode) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("SNP-b2-published", t.task_id, "formal", 0, "synthetic-digest",
         _j([{"claim_id": claim_id, "refs": [{"kind": RefKind.FACT.value,
               "ref_id": old.fact_id, "revision_no": old.revision_no}]}]), "[]", "[]", "[]", "published",
         None, "2026-11-09T00:00:00+00:00", "2026-11-09T00:00:00+00:00", "normal"))


def _seed_calculation_graph(w: Workspace, t, old_fact_id: str,
                            old_revision_no: int) -> dict:
    """Synthetic direct / transitive / unrelated calculation graph."""
    c = w.store.conn
    calcs = ("CAL-b2-direct", "CAL-b2-nested", "CAL-b2-unrelated")
    for cid in calcs:
        c.execute(
            "INSERT INTO calculation(calc_id,task_id,spec_code,spec_version,formula,"
            "result,unit_code,precision,rounding,status,reason,tolerance,code_version,"
            "created_at,invalidated,historical) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, t.task_id, "SPEC-001", "v1", "synthetic", "0",
             UnitCode.PCT.value, 4, "ROUND_HALF_UP", CalcStatus.APPLIED.value,
             None, "0", "b2-preview", "2026-11-09T00:00:00+00:00", 0, 1))
    def inp(cid, role, kind, ref, rev):
        c.execute(
            "INSERT INTO calc_input(calc_id,role,kind,ref_id,revision_no,"
            "snapshot_value,unit_code,currency,entity_id,period_start,period_end,"
            "period_type,source_value,source_unit_code,snapshot_complete)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, role, kind, ref, rev, "5.97", "PCT", "CNY", "ENT-b2",
             "2025-12-31", "2025-12-31", "instant", "5.97", "PCT", 1))
    inp(calcs[0], "ocf", RefKind.FACT.value, old_fact_id, old_revision_no)
    inp(calcs[0], "profit", RefKind.FACT.value, "FCT-b2-other", 1)
    inp(calcs[1], "ocf", RefKind.CALC.value, calcs[0], None)
    inp(calcs[1], "profit", RefKind.FACT.value, "FCT-b2-other", 1)
    inp(calcs[2], "ocf", RefKind.FACT.value, "FCT-b2-other", 1)
    inp(calcs[2], "profit", RefKind.FACT.value, "FCT-b2-other2", 1)
    return {"direct": calcs[0], "nested": calcs[1], "unrelated": calcs[2]}


def build_case_db(work_dir: Path, case: str, disclosure, pdf_sha256: str,
                  *, mutation: str = "none") -> dict:
    """Build one isolated database for one case, then consolidate WAL."""
    db = work_dir / f"{case}.db"
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(db) + suffix)
        if path.exists():
            raise FileExistsError(path)
    with Workspace(db) as w:
        t = w.new_task(seed=f"b2-{case}")
        legacy_doc = w.add_document(t, file_sha256="a" * 64, page_count=1)
        legacy_ev = w.add_evidence(t, legacy_doc, page=2, quote="legacy comparison")
        old_key = w.fact_key(t, field_code="total_assets_yoy",
                             period_start=date(2025, 12, 31),
                             period_end=date(2025, 12, 31),
                             period_type=PeriodType.INSTANT, unit_code=UnitCode.PCT)
        old = w.put_fact(t, old_key, value=Decimal("5.97"), doc=legacy_doc,
                         evidence=legacy_ev, confirmation=Confirmation.CONFIRMED_HUMAN)
        result = persist_report(w, t, disclosure)
        field = disclosure.by_code("assets_yoy_disclosed")
        cands = w.store.candidates.list(t.task_id)
        if not cands or field is None or field.comparison is None:
            raise RuntimeError(f"{case}: 真实重抽未产生旧身份候选，停在首错")
        cand = cands[0]
        observed = observed_from(w, t, result.document, field, pdf_sha256)

        cl = w.add_claim(t, text="legacy comparison consumer",
                         claim_type=ClaimType.NUMERIC,
                         support=SupportStatus.SUPPORTED,
                         refs=(ClaimRef(kind=RefKind.FACT, ref_id=old.fact_id,
                                        revision_no=old.revision_no),))
        # claim -> nested calculation edge so the transitive chain reaches a claim
        w.store.conn.execute("INSERT INTO claim_ref(claim_id,kind,ref_id,revision_no) "
                             "VALUES(?,?,?,?)",
                             (cl.claim_id, RefKind.CALC.value, "CAL-b2-nested", -1))
        graph = _seed_calculation_graph(w, t, old.fact_id, old.revision_no)
        _seed_history_rows(w, t, old, cl.claim_id)

        expected_hash = old.revision_hash
        if mutation == "ambiguous_candidates":
            doc_v2 = w.add_document(t, file_sha256="b" * 64, page_count=1,
                                    variant_no=3)
            _candidate(w, t, old.fact_id, doc_v2, field,
                       reason="second competing source version")
        elif mutation == "target_id_occupied":
            new_key = replace(old_key, period_start=field.period.end,
                              period_end=field.period.end)
            w.store.conn.execute(
                "INSERT INTO fact(fact_id,task_id,field_code,entity_id,basis,adjustment,"
                "period_start,period_end,period_type,unit_code,currency,semantic_key,"
                "created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (new_key.fact_id(t.task_id), t.task_id, old_key.field_code,
                 old_key.entity_id, old_key.basis.value, old_key.adjustment.value,
                 new_key.period_start.isoformat(), new_key.period_end.isoformat(),
                 old_key.period_type.value, old_key.unit_code.value, old_key.currency,
                 new_key.canonical(), "2026-11-09T00:00:00+00:00"))
        elif mutation == "competing_legacy_facts":
            other_key = w.fact_key(t, field_code="total_assets_yoy",
                                   period_start=date(2024, 12, 31),
                                   period_end=date(2024, 12, 31),
                                   period_type=PeriodType.INSTANT,
                                   unit_code=UnitCode.PCT)
            w.put_fact(t, other_key, value=Decimal("5.97"), doc=legacy_doc,
                       evidence=legacy_ev, confirmation=Confirmation.CONFIRMED_HUMAN)
        elif mutation == "old_basis_drift":
            expected_hash = "0" * 64
        w.store.conn.commit()
        w.store.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return {
        "db": db, "task_id": t.task_id, "candidate_id": cand.candidate_id,
        "old_fact_id": old.fact_id, "old_revision_hash": old.revision_hash,
        "expected_hash": expected_hash, "observed": observed,
        "graph": graph, "claim_id": cl.claim_id,
    }


def mutate_observed(observed: ObservedCell, case: str) -> ObservedCell:
    """Source-side negative cases. Values are never used to decide identity."""
    if case == "other_task":
        return observed.mutated(task_id="TSK-other")
    if case == "other_entity":
        return observed.mutated(entity_id="ENT-ISS-SZSE:000001::consolidated")
    if case == "other_report_type":
        return observed.mutated(report_type="annual")
    if case == "source_version_mismatch":
        return observed.mutated(doc_sha256="f" * 64)
    if case == "missing_page":
        return observed.mutated(page=None)
    if case == "wrong_columns":
        cmp = dict(observed.comparison)
        cmp["base_column"] = cmp["current_column"]
        return observed.mutated(comparison=cmp)
    if case == "change_column_mismatch":
        cmp = dict(observed.comparison)
        cmp["change_header"] = "同比(%)"
        return observed.mutated(comparison=cmp)
    if case == "inverted_period":
        cmp = dict(observed.comparison)
        cmp["current_period"], cmp["comparison_base"] = (
            cmp["comparison_base"], cmp["current_period"])
        return observed.mutated(comparison=cmp)
    if case == "observation_period_mismatch":
        return observed.mutated(period_end="2026-10-31")
    return observed


CASES = (
    ("valid", "none"),
    ("other_task", "none"),
    ("other_entity", "none"),
    ("other_report_type", "none"),
    ("source_version_mismatch", "none"),
    ("missing_page", "none"),
    ("wrong_columns", "none"),
    ("change_column_mismatch", "none"),
    ("inverted_period", "none"),
    ("observation_period_mismatch", "none"),
    ("ambiguous_candidates", "ambiguous_candidates"),
    ("target_id_occupied", "target_id_occupied"),
    ("competing_legacy_facts", "competing_legacy_facts"),
    ("old_basis_drift", "old_basis_drift"),
)


def run_all_cases(work_dir: Path) -> dict:
    work_dir.mkdir(parents=True, exist_ok=True)
    if any(work_dir.iterdir()):
        raise FileExistsError(f"演练只接受空目录：{work_dir}")
    data = PDF.read_bytes()
    pdf_sha = hashlib.sha256(data).hexdigest()
    disclosure = extract_report(data, file_name="arbitrary.pdf",
                                start=date(2026, 1, 1), end=date(2026, 9, 30))
    out: dict = {
        "policy": PREVIEW_POLICY,
        "scope": "test-side read-only preview; no product write entry, no migration",
        "real_calls": 0,
        "inputs": {"pdf_path": str(PDF), "pdf_bytes": len(data),
                   "pdf_sha256": pdf_sha,
                   "extraction_sha256": disclosure.file_sha256,
                   "page_count": disclosure.page_count},
        "cases": {},
    }
    for case, mutation in CASES:
        fixture = build_case_db(work_dir, case, disclosure, pdf_sha,
                                mutation=mutation)
        db = fixture["db"]
        before = business_digest(db)
        with ReadonlySnapshot(db) as s:
            first = preview_comparison_identity_change(
                s, fixture["task_id"], fixture["candidate_id"],
                mutate_observed(fixture["observed"], case),
                expected_old_revision_hash=fixture["expected_hash"])
            second = preview_comparison_identity_change(
                s, fixture["task_id"], fixture["candidate_id"],
                mutate_observed(fixture["observed"], case),
                expected_old_revision_hash=fixture["expected_hash"])
            closure = preview_dependency_closure(s, fixture["task_id"],
                                                 fixture["old_fact_id"])
            legacy_rev = s.one("SELECT revision_hash,revision_id,comparison_json "
                               "FROM fact_revision WHERE fact_id=? AND task_id=? "
                               "ORDER BY revision_no DESC LIMIT 1",
                               (fixture["old_fact_id"], fixture["task_id"]))
        after = business_digest(db)
        out["cases"][case] = {
            "status": first["status"],
            "reason_code": first["reason_code"],
            "reason": first["reason"],
            "proposed_fact_id": first.get("proposed_fact_id"),
            "preview_digest": first.get("preview_digest"),
            "rerun_identical": _sha(first) == _sha(second),
            "db_unchanged": _sha(before) == _sha(after),
            "business_digest_before": before,
            "business_digest_after": after,
            "legacy_revision_hash": legacy_rev["revision_hash"],
            "legacy_revision_hash_unchanged":
                legacy_rev["revision_hash"] == fixture["old_revision_hash"],
            "legacy_comparison_json": legacy_rev["comparison_json"],
            "legacy_missing_comparison": legacy_rev["comparison_json"] is None,
            "wal_state": wal_state(db),
            "closure": closure,
            "human_history": first.get("human_history"),
            "full_preview": first if case == "valid" else None,
            "db": str(db),
        }
    return out


def main(argv=None) -> int:
    import argparse
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", required=True, help="migration-preview.json path")
    p.add_argument("--work-dir", required=True, help="isolated sqlite directory")
    a = p.parse_args(argv)
    out = Path(a.out)
    if out.exists():
        p.error(f"输出已存在：{out}")
    work = Path(a.work_dir)
    result = run_all_cases(work)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, default=str)
    print(json.dumps({"output": str(out),
                      "cases": {k: {"status": v["status"],
                                    "reason_code": v["reason_code"],
                                    "rerun_identical": v["rerun_identical"],
                                    "db_unchanged": v["db_unchanged"]}
                                for k, v in result["cases"].items()}},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
