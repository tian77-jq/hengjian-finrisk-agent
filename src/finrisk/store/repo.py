"""仓储层：所有读写都强制带 task_id（首版单用户，但逻辑隔离不省略）。

事实内容不可变：只允许更新 `status` 与 `confirmation` 两个元数据字段。
"""
from __future__ import annotations

import json
from contextlib import nullcontext
from datetime import date, datetime
from decimal import Decimal

from ..comparison import ComparisonBasis
from ..domain import (Assumption, Calculation, Claim, ClaimRef, Document, Evidence, FactCandidate,
                      FactKey, FactRevision, ModelMeta, ReportSnapshot, Review, Task,
                      ToolExecution, utcnow)
from ..enums import (Adjustment, Basis, CalcReason, CalcStatus, ClaimType, Confirmation,
                     FactOrigin, FactStatus, ModelMode, PeriodType, RefKind, ReviewState,
                     RunStatus, SupportStatus, UnitCode)
from ..errors import InvalidInput, SnapshotIncomplete, TaskIsolationViolation
from ..ids import revision_id as make_revision_id
from .db import Store, dumps


def _dt(x: str | None) -> datetime | None:
    return datetime.fromisoformat(x) if x else None


def _d(x: str) -> date:
    return date.fromisoformat(x)


def _dec(x: str | None) -> Decimal | None:
    return Decimal(x) if x is not None else None


class _Base:
    def __init__(self, store: Store):
        self.store = store
        self.conn = store.conn


# --------------------------------------------------------------------------- #
class TaskRepo(_Base):
    def create(self, task: Task, *, research_context=None) -> None:
        with self.store.tx() as c:
            c.execute(
                "INSERT INTO task(task_id,task_type,issuer_id,listing_id,period_start,"
                "period_end,period_type,report_type,focus,data_asof,state,version,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (task.task_id, task.task_type, task.issuer_id, task.listing_id,
                 task.period_start.isoformat(), task.period_end.isoformat(),
                 task.period_type.value, task.report_type, dumps(list(task.focus)),
                 task.data_asof.isoformat(), task.state, task.version,
                 task.created_at.isoformat()))
            if research_context is not None:
                if research_context.task_id != task.task_id:
                    raise InvalidInput("研究上下文与新任务不一致")
                self.store.research.save_context(research_context, connection=c)

    def get(self, task_id: str) -> Task:
        row = self.conn.execute("SELECT * FROM task WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(f"任务不存在：{task_id}")
        return Task(
            task_id=row["task_id"], task_type=row["task_type"], issuer_id=row["issuer_id"],
            listing_id=row["listing_id"], period_start=_d(row["period_start"]),
            period_end=_d(row["period_end"]), period_type=PeriodType(row["period_type"]),
            report_type=row["report_type"], focus=tuple(json.loads(row["focus"])),
            data_asof=_d(row["data_asof"]), state=row["state"], version=row["version"],
            created_at=datetime.fromisoformat(row["created_at"]))

    def version(self, task_id: str) -> int:
        row = self.conn.execute("SELECT version FROM task WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(f"任务不存在：{task_id}")
        return int(row["version"])

    def bump(self, task_id: str, expected_version: int) -> int:
        cur = self.conn.execute(
            "UPDATE task SET version=version+1 WHERE task_id=? AND version=?",
            (task_id, expected_version))
        if cur.rowcount != 1:
            from ..errors import VersionConflict
            raise VersionConflict(f"任务 {task_id} 版本冲突：期望 {expected_version}")
        return expected_version + 1

    def set_state(self, task_id: str, state: str) -> None:
        self.conn.execute("UPDATE task SET state=? WHERE task_id=?", (state, task_id))

    def update_focus(self, task_id: str, focus: list[str]) -> None:
        self.conn.execute("UPDATE task SET focus=? WHERE task_id=?", (dumps(focus), task_id))


# --------------------------------------------------------------------------- #
class DocumentRepo(_Base):
    def add(self, doc: Document) -> None:
        with self.store.tx() as c:
            c.execute(
                "INSERT INTO document(doc_id,task_id,listing_id,report_type,period_start,"
                "period_end,variant_no,file_id,file_sha256,byte_size,page_count,source_url,"
                "announcement_id,disclosure_ts,audit_status,parse_status,parser_name,"
                "parser_version,obtained_at,supersedes_doc_id)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (doc.doc_id, doc.task_id, doc.listing_id, doc.report_type,
                 doc.period_start.isoformat(), doc.period_end.isoformat(), doc.variant_no,
                 doc.file_id, doc.file_sha256, doc.byte_size, doc.page_count, doc.source_url,
                 doc.announcement_id, doc.disclosure_ts.isoformat() if doc.disclosure_ts else None,
                 doc.audit_status, doc.parse_status, doc.parser_name, doc.parser_version,
                 doc.obtained_at.isoformat() if doc.obtained_at else None,
                 doc.supersedes_doc_id))

    def get(self, task_id: str, doc_id: str) -> Document:
        row = self.conn.execute("SELECT * FROM document WHERE doc_id=?", (doc_id,)).fetchone()
        if row is None:
            raise KeyError(doc_id)
        if row["task_id"] != task_id:
            raise TaskIsolationViolation(f"文档 {doc_id} 不属于任务 {task_id}")
        return self._row(row)

    def list(self, task_id: str) -> list[Document]:
        rows = self.conn.execute(
            "SELECT * FROM document WHERE task_id=? ORDER BY variant_no", (task_id,))
        return [self._row(r) for r in rows]

    def find_by_sha(self, task_id: str, file_sha256: str) -> Document | None:
        row = self.conn.execute(
            "SELECT * FROM document WHERE task_id=? AND file_sha256=?"
            " ORDER BY variant_no DESC LIMIT 1", (task_id, file_sha256)).fetchone()
        return self._row(row) if row else None

    def max_variant(self, task_id: str, listing_id: str, report_type: str,
                    period_start: str, period_end: str) -> int:
        row = self.conn.execute(
            "SELECT COALESCE(MAX(variant_no),0) AS n FROM document WHERE task_id=?"
            " AND listing_id=? AND report_type=? AND period_start=? AND period_end=?",
            (task_id, listing_id, report_type, period_start, period_end)).fetchone()
        return int(row["n"])

    # -- 文档身份确认（v6）---------------------------------------------------
    # 「这份文件是什么」的判定独立于文件哈希：哈希只证明字节身份。
    # 状态与语义见 research.IDENTITY_STATUSES；未确认的身份可以存在，
    # 但不得作为有效登记参与比较（保存 ≠ 使用，由调用方核对）。
    def set_identity(self, doc_id: str, *, status: str, confirmed_by: str | None = None,
                     source_refs: tuple[str, ...] = ()) -> None:
        from ..errors import InvalidInput
        from ..research import IDENTITY_STATUSES
        if status not in IDENTITY_STATUSES:
            raise InvalidInput(
                f"未知身份确认状态：{status}；可选：{IDENTITY_STATUSES}")
        if status in ("confirmed_rule", "confirmed_human") and not source_refs:
            raise InvalidInput("确认报告身份必须保留来源定位（不用文件哈希顶替）")
        if status == "confirmed_human" and not confirmed_by:
            raise InvalidInput("人工确认的报告身份必须记录确认方式")
        with self.store.tx() as c:
            row = c.execute("SELECT task_id FROM document WHERE doc_id=?",
                            (doc_id,)).fetchone()
            if row is None:
                raise KeyError(doc_id)
            c.execute(
                "UPDATE document SET identity_status=?, identity_confirmed_by=?,"
                " identity_source_refs_json=? WHERE doc_id=?",
                (status, confirmed_by, dumps(list(source_refs)) if source_refs else None,
                 doc_id))

    def identity(self, doc_id: str) -> dict:
        row = self.conn.execute(
            "SELECT identity_status, identity_confirmed_by, identity_source_refs_json"
            " FROM document WHERE doc_id=?", (doc_id,)).fetchone()
        if row is None:
            raise KeyError(doc_id)
        return {
            "doc_id": doc_id,
            "status": row["identity_status"] or "pending",
            "confirmed_by": row["identity_confirmed_by"],
            "source_identity_refs": (json.loads(row["identity_source_refs_json"])
                                     if row["identity_source_refs_json"] else []),
        }

    @staticmethod
    def _row(row) -> Document:
        return Document(
            doc_id=row["doc_id"], task_id=row["task_id"], listing_id=row["listing_id"],
            report_type=row["report_type"], period_start=_d(row["period_start"]),
            period_end=_d(row["period_end"]), variant_no=row["variant_no"],
            file_id=row["file_id"], file_sha256=row["file_sha256"], byte_size=row["byte_size"],
            page_count=row["page_count"], source_url=row["source_url"],
            announcement_id=row["announcement_id"], disclosure_ts=_dt(row["disclosure_ts"]),
            audit_status=row["audit_status"], parse_status=row["parse_status"],
            parser_name=row["parser_name"], parser_version=row["parser_version"],
            obtained_at=_dt(row["obtained_at"]), supersedes_doc_id=row["supersedes_doc_id"])


# --------------------------------------------------------------------------- #
class EvidenceRepo(_Base):
    def add(self, ev: Evidence) -> None:
        """保留已登记定位。同一引文中的不同单元格可有各自的证据身份。"""
        with self.store.tx() as c:
            c.execute(
                "INSERT OR IGNORE INTO evidence(evidence_id,task_id,doc_id,page,block_type,"
                "bbox,quote,quote_sha256,section_title,locator_hint,obtained_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (ev.evidence_id, ev.task_id, ev.doc_id, ev.page, ev.block_type,
                 dumps(list(ev.bbox)) if ev.bbox else None, ev.quote, ev.quote_sha256,
                 ev.section_title, ev.locator_hint, ev.obtained_at.isoformat()))

    def get(self, task_id: str, evidence_id: str) -> Evidence:
        row = self.conn.execute("SELECT * FROM evidence WHERE evidence_id=?",
                                (evidence_id,)).fetchone()
        if row is None:
            raise KeyError(evidence_id)
        if row["task_id"] != task_id:
            raise TaskIsolationViolation(f"证据 {evidence_id} 不属于任务 {task_id}")
        return Evidence(
            evidence_id=row["evidence_id"], task_id=row["task_id"], doc_id=row["doc_id"],
            page=row["page"], block_type=row["block_type"],
            quote=row["quote"], quote_sha256=row["quote_sha256"],
            bbox=tuple(json.loads(row["bbox"])) if row["bbox"] else None,
            section_title=row["section_title"], locator_hint=row["locator_hint"],
            obtained_at=datetime.fromisoformat(row["obtained_at"]))

    def count(self, task_id: str) -> int:
        return int(self.conn.execute(
            "SELECT COUNT(*) AS n FROM evidence WHERE task_id=?", (task_id,)).fetchone()["n"])

    def list(self, task_id: str) -> list[Evidence]:
        rows = self.conn.execute(
            "SELECT evidence_id FROM evidence WHERE task_id=? ORDER BY page, evidence_id",
            (task_id,))
        return [self.get(task_id, r["evidence_id"]) for r in rows]


# --------------------------------------------------------------------------- #
class FactRepo(_Base):
    def ensure(self, task_id: str, key: FactKey) -> str:
        with self.store.tx() as c:
            return self.ensure_in(c, task_id, key)

    def ensure_in(self, c, task_id: str, key: FactKey) -> str:
        """在调用方的事务内建事实身份（幂等）。"""
        fid = key.fact_id(task_id)
        c.execute(
            "INSERT OR IGNORE INTO fact(fact_id,task_id,field_code,entity_id,basis,adjustment,"
            "period_start,period_end,period_type,unit_code,currency,semantic_key,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (fid, task_id, key.field_code, key.entity_id, key.basis.value,
             key.adjustment.value, key.period_start.isoformat(), key.period_end.isoformat(),
             key.period_type.value, key.unit_code.value, key.currency,
             key.canonical(), utcnow().isoformat()))
        return fid

    def key_of(self, task_id: str, fact_id: str) -> FactKey:
        row = self.conn.execute("SELECT * FROM fact WHERE fact_id=?", (fact_id,)).fetchone()
        if row is None:
            raise KeyError(fact_id)
        if row["task_id"] != task_id:
            raise TaskIsolationViolation(f"事实 {fact_id} 不属于任务 {task_id}")
        return FactKey(
            field_code=row["field_code"], entity_id=row["entity_id"],
            basis=Basis(row["basis"]), adjustment=Adjustment(row["adjustment"]),
            period_start=_d(row["period_start"]), period_end=_d(row["period_end"]),
            period_type=PeriodType(row["period_type"]), unit_code=UnitCode(row["unit_code"]),
            currency=row["currency"])

    def add_revision(self, task_id: str, fact_id: str, **kw) -> FactRevision:
        with self.store.tx() as c:
            return self._add_revision(c, task_id, fact_id, **kw)

    def _add_revision(self, c, task_id: str, fact_id: str, *, origin: FactOrigin,
                      unit_code: UnitCode, currency: str,
                      normalized_value: Decimal | None = None,
                      raw_text: str | None = None, raw_value_str: str | None = None,
                      doc_id: str | None = None, column_label: str | None = None,
                      evidence_id: str | None = None,
                      confirmation: Confirmation = Confirmation.UNCONFIRMED,
                      ambiguity_flags: tuple[str, ...] = (),
                      derived_from_calc: str | None = None,
                      note: str | None = None,
                      comparison: ComparisonBasis | None = None) -> FactRevision:
        """追加修订；把此前 active 修订置为 superseded（内容不改，只改状态）。

        由 Patch 在**自己的事务内**调用时走 `_add_revision`，避免嵌套 BEGIN。
        """
        self.key_of(task_id, fact_id)  # 任务归属校验
        row = c.execute(
            "SELECT COALESCE(MAX(revision_no),0) AS n FROM fact_revision WHERE fact_id=?",
            (fact_id,)).fetchone()
        no = int(row["n"]) + 1
        prev = c.execute(
            "SELECT revision_id FROM fact_revision WHERE fact_id=? AND status='active'"
            " ORDER BY revision_no DESC LIMIT 1", (fact_id,)).fetchone()
        prev_id = prev["revision_id"] if prev else None
        rev = FactRevision(
            revision_id=make_revision_id(fact_id, no), fact_id=fact_id, task_id=task_id,
            revision_no=no, origin=origin, raw_text=raw_text, raw_value_str=raw_value_str,
            normalized_value=normalized_value, unit_code=unit_code, currency=currency,
            doc_id=doc_id, column_label=column_label, evidence_id=evidence_id,
            status=FactStatus.ACTIVE, confirmation=confirmation,
            ambiguity_flags=tuple(ambiguity_flags), derived_from_calc=derived_from_calc,
            note=note, supersedes=prev_id, comparison=comparison)
        c.execute(
            "INSERT INTO fact_revision(revision_id,fact_id,task_id,revision_no,origin,"
            "doc_id,column_label,raw_text,raw_value_str,normalized_value,unit_code,currency,"
            "evidence_id,status,confirmation,ambiguity_flags,derived_from_calc,note,"
            "revision_hash,supersedes,created_at,comparison_json)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rev.revision_id, fact_id, task_id, no, origin.value, doc_id, column_label,
             raw_text, raw_value_str,
             str(normalized_value) if normalized_value is not None else None,
             unit_code.value, currency, evidence_id, FactStatus.ACTIVE.value,
             confirmation.value, dumps(list(rev.ambiguity_flags)), derived_from_calc,
             note, rev.revision_hash, prev_id, rev.created_at.isoformat(),
             dumps(comparison.as_dict()) if comparison else None))
        if prev_id:
            c.execute("UPDATE fact_revision SET status='superseded' WHERE revision_id=?",
                      (prev_id,))
        return rev

    def effective(self, task_id: str, fact_id: str) -> FactRevision | None:
        row = self.conn.execute(
            "SELECT * FROM fact_revision WHERE fact_id=? AND task_id=? AND status='active'"
            " ORDER BY revision_no DESC LIMIT 1", (fact_id, task_id)).fetchone()
        return self._row(row) if row else None

    def get_revision(self, task_id: str, fact_id: str, revision_no: int) -> FactRevision:
        row = self.conn.execute(
            "SELECT * FROM fact_revision WHERE fact_id=? AND revision_no=?",
            (fact_id, revision_no)).fetchone()
        if row is None:
            raise KeyError(f"{fact_id} r{revision_no}")
        if row["task_id"] != task_id:
            raise TaskIsolationViolation(f"修订 {fact_id}#{revision_no} 不属于任务 {task_id}")
        return self._row(row)

    def revisions(self, task_id: str, fact_id: str) -> list[FactRevision]:
        rows = self.conn.execute(
            "SELECT * FROM fact_revision WHERE fact_id=? AND task_id=? ORDER BY revision_no",
            (fact_id, task_id))
        return [self._row(r) for r in rows]

    def confirm(self, task_id: str, fact_id: str, revision_no: int,
                confirmation: Confirmation) -> str:
        """改确认状态；返回改之前的值（调用方据此判断是否真的发生了变化）。"""
        row = self.conn.execute(
            "SELECT confirmation FROM fact_revision WHERE fact_id=? AND revision_no=?"
            " AND task_id=?", (fact_id, revision_no, task_id)).fetchone()
        if row is None:
            raise KeyError(f"{fact_id} r{revision_no}")
        before = row["confirmation"]
        with self.store.tx() as c:
            cur = c.execute(
                "UPDATE fact_revision SET confirmation=? WHERE fact_id=? AND revision_no=?"
                " AND task_id=?", (confirmation.value, fact_id, revision_no, task_id))
            if cur.rowcount != 1:
                raise KeyError(f"{fact_id} r{revision_no}")
        return before

    def set_status(self, task_id: str, fact_id: str, revision_no: int,
                   status: FactStatus) -> str:
        """改修订状态（active / superseded / rejected）；返回改之前的值。"""
        row = self.conn.execute(
            "SELECT status FROM fact_revision WHERE fact_id=? AND revision_no=?"
            " AND task_id=?", (fact_id, revision_no, task_id)).fetchone()
        if row is None:
            raise KeyError(f"{fact_id} r{revision_no}")
        before = row["status"]
        with self.store.tx() as c:
            c.execute(
                "UPDATE fact_revision SET status=? WHERE fact_id=? AND revision_no=?"
                " AND task_id=?", (status.value, fact_id, revision_no, task_id))
        return before

    def list_facts(self, task_id: str) -> list[str]:
        rows = self.conn.execute("SELECT fact_id FROM fact WHERE task_id=? ORDER BY fact_id",
                                 (task_id,))
        return [r["fact_id"] for r in rows]

    def find_by_field(self, task_id: str, field_code: str) -> list[str]:
        """按字段名找事实身份（同名字段可能有多个期间，因此返回列表）。"""
        rows = self.conn.execute(
            "SELECT fact_id FROM fact WHERE task_id=? AND field_code=? ORDER BY fact_id",
            (task_id, field_code))
        return [r["fact_id"] for r in rows]

    def find_one(self, task_id: str, field_code: str, *, period_start: date,
                 period_end: date, period_type: PeriodType) -> str | None:
        rows = self.conn.execute(
            "SELECT fact_id FROM fact WHERE task_id=? AND field_code=? AND period_start=?"
            " AND period_end=? AND period_type=?",
            (task_id, field_code, period_start.isoformat(), period_end.isoformat(),
             period_type.value)).fetchall()
        if len(rows) > 1:
            raise TaskIsolationViolation(
                f"{field_code} 在 {period_start}~{period_end} 上有多条事实身份，无法择一")
        return rows[0]["fact_id"] if rows else None

    @staticmethod
    def _row(row) -> FactRevision:
        return FactRevision(
            revision_id=row["revision_id"], fact_id=row["fact_id"], task_id=row["task_id"],
            revision_no=row["revision_no"], origin=FactOrigin(row["origin"]),
            raw_text=row["raw_text"], raw_value_str=row["raw_value_str"],
            normalized_value=_dec(row["normalized_value"]), unit_code=UnitCode(row["unit_code"]),
            currency=row["currency"], doc_id=row["doc_id"], column_label=row["column_label"],
            evidence_id=row["evidence_id"], status=FactStatus(row["status"]),
            confirmation=Confirmation(row["confirmation"]),
            ambiguity_flags=tuple(json.loads(row["ambiguity_flags"])),
            derived_from_calc=row["derived_from_calc"], note=row["note"],
            comparison=ComparisonBasis.from_dict(json.loads(row["comparison_json"]))
                if row["comparison_json"] else None,
            supersedes=row["supersedes"],
            created_at=datetime.fromisoformat(row["created_at"]))


# --------------------------------------------------------------------------- #
class CalcRepo(_Base):
    def save(self, calc: Calculation) -> None:
        """整条计算 + 全部输入快照一起落库（UPSERT，不依赖 INSERT OR REPLACE 的删除语义）。"""
        with self.store.tx() as c:
            c.execute(
                "INSERT INTO calculation(calc_id,task_id,spec_code,spec_version,"
                "formula,result,unit_code,precision,rounding,status,reason,tolerance,"
                "code_version,created_at,invalidated,historical)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(calc_id) DO UPDATE SET"
                " spec_code=excluded.spec_code, spec_version=excluded.spec_version,"
                " formula=excluded.formula, result=excluded.result,"
                " unit_code=excluded.unit_code, precision=excluded.precision,"
                " rounding=excluded.rounding, status=excluded.status,"
                " reason=excluded.reason, tolerance=excluded.tolerance,"
                " code_version=excluded.code_version, invalidated=excluded.invalidated,"
                " historical=excluded.historical",
                (calc.calc_id, calc.task_id, calc.spec_code, calc.spec_version, calc.formula,
                 str(calc.result) if calc.result is not None else None,
                 calc.unit_code.value if calc.unit_code else None,
                 calc.precision, calc.rounding, calc.status.value,
                 calc.reason.value if calc.reason else None,
                 dumps(calc.tolerance) if calc.tolerance else None,
                 calc.code_version, calc.created_at.isoformat(), int(calc.invalidated),
                 int(calc.historical)))
            c.execute("DELETE FROM calc_input WHERE calc_id=?", (calc.calc_id,))
            for i in calc.inputs:
                c.execute(
                    "INSERT INTO calc_input(calc_id,role,kind,ref_id,revision_no,"
                    "snapshot_value,unit_code,currency,entity_id,period_start,period_end,"
                    "period_type,source_value,source_unit_code,snapshot_complete)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
                    (calc.calc_id, i.role, i.kind.value, i.ref_id, i.revision_no,
                     str(i.value), i.unit_code.value, i.currency, i.entity_id,
                     i.period_start.isoformat(), i.period_end.isoformat(),
                     i.period_type.value,
                     str(i.source_value) if i.source_value is not None else None,
                     i.source_unit_code.value if i.source_unit_code else None))

    def get(self, task_id: str, calc_id: str, *, strict_snapshot: bool = False) -> Calculation:
        row = self.conn.execute("SELECT * FROM calculation WHERE calc_id=?",
                                (calc_id,)).fetchone()
        if row is None:
            raise KeyError(calc_id)
        if row["task_id"] != task_id:
            raise TaskIsolationViolation(f"计算 {calc_id} 不属于任务 {task_id}")
        calc = self._row(row)
        if strict_snapshot and calc.input_snapshot != "complete":
            raise SnapshotIncomplete(
                f"计算 {calc_id} 的输入快照不完整（{calc.input_snapshot}），"
                "不能当作计算时的口径解释")
        return calc

    def list(self, task_id: str) -> list[Calculation]:
        rows = self.conn.execute(
            "SELECT * FROM calculation WHERE task_id=? ORDER BY created_at, calc_id", (task_id,))
        return [self._row(r) for r in rows]

    def invalidate_referencing(self, task_id: str, fact_id: str) -> list[str]:
        """把引用了该事实（任意修订）的计算标为失效。"""
        rows = self.conn.execute(
            "SELECT DISTINCT ci.calc_id FROM calc_input ci JOIN calculation c"
            " ON c.calc_id=ci.calc_id WHERE c.task_id=? AND ci.ref_id=? AND c.invalidated=0",
            (task_id, fact_id)).fetchall()
        ids = [r["calc_id"] for r in rows]
        if ids:
            with self.store.tx() as c:
                c.executemany("UPDATE calculation SET invalidated=1 WHERE calc_id=?",
                              [(i,) for i in ids])
        return ids

    def _row(self, row) -> Calculation:
        ins = self.conn.execute("SELECT * FROM calc_input WHERE calc_id=? ORDER BY role",
                                (row["calc_id"],)).fetchall()
        from ..domain import CalcInput
        complete = bool(ins) and all(
            int(r["snapshot_complete"]) == 1
            and r["currency"] is not None and r["entity_id"] is not None
            and r["period_start"] is not None and r["period_end"] is not None
            and r["period_type"] is not None
            for r in ins)
        inputs: tuple[CalcInput, ...]
        if complete:
            inputs = tuple(
                CalcInput(role=r["role"], kind=RefKind(r["kind"]), ref_id=r["ref_id"],
                          revision_no=r["revision_no"], value=Decimal(r["snapshot_value"]),
                          unit_code=UnitCode(r["unit_code"]), currency=r["currency"],
                          entity_id=r["entity_id"], period_start=_d(r["period_start"]),
                          period_end=_d(r["period_end"]),
                          period_type=PeriodType(r["period_type"]),
                          source_value=_dec(r["source_value"]),
                          source_unit_code=(UnitCode(r["source_unit_code"])
                                            if r["source_unit_code"] else None))
                for r in ins)
        else:
            # 旧库行缺口径列：不猜、不填 date.min，显式标为不完整并交出空输入
            inputs = ()
        return Calculation(
            calc_id=row["calc_id"], task_id=row["task_id"], spec_code=row["spec_code"],
            spec_version=row["spec_version"], formula=row["formula"],
            result=_dec(row["result"]),
            unit_code=UnitCode(row["unit_code"]) if row["unit_code"] else None,
            precision=row["precision"], rounding=row["rounding"],
            status=CalcStatus(row["status"]),
            reason=CalcReason(row["reason"]) if row["reason"] else None,
            inputs=inputs,
            tolerance=json.loads(row["tolerance"]) if row["tolerance"] else None,
            code_version=row["code_version"],
            created_at=datetime.fromisoformat(row["created_at"]),
            invalidated=bool(row["invalidated"]),
            historical=bool(row["historical"]),
            input_snapshot="complete" if complete else "legacy_incomplete")


# --------------------------------------------------------------------------- #
class ClaimRepo(_Base):
    def save(self, claim: Claim) -> None:
        with self.store.tx() as c:
            self._insert(c, claim)

    def _insert(self, c, claim: Claim) -> None:
        c.execute(
            "INSERT OR REPLACE INTO claim(claim_id,task_id,claim_type,text,seq,"
            "support_status,review_state,model_meta,created_at,superseded_by,metric_code)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (claim.claim_id, claim.task_id, claim.claim_type.value, claim.text, claim.seq,
             claim.support_status.value, claim.review_state.value,
             dumps({"provider": claim.model_meta.provider,
                    "model_id": claim.model_meta.model_id,
                    "mode": claim.model_meta.mode.value,
                    "prompt_version": claim.model_meta.prompt_version}),
             claim.created_at.isoformat(), claim.superseded_by, claim.metric_code))
        c.execute("DELETE FROM claim_ref WHERE claim_id=?", (claim.claim_id,))
        for ref in claim.refs:
            c.execute("INSERT INTO claim_ref(claim_id,kind,ref_id,revision_no)"
                      " VALUES(?,?,?,?)",
                      (claim.claim_id, ref.kind.value, ref.ref_id,
                       ref.revision_no if ref.revision_no is not None else -1))

    def upsert_preserving_review(self, claim: Claim) -> tuple[Claim, bool]:
        """重复抽取时的写入：**不重置既有复核状态**。

        返回 (当前行, 是否已存在)。若引用集合发生变化而该线索此前已被接受，
        把状态显式降为 stale——依据变了，旧接受不能继续放行。
        """
        with self.store.tx() as c:
            row = c.execute("SELECT * FROM claim WHERE claim_id=?",
                            (claim.claim_id,)).fetchone()
            if row is None:
                self._insert(c, claim)
                return claim, False
            old_refs = {(r["kind"], r["ref_id"], r["revision_no"]) for r in c.execute(
                "SELECT kind,ref_id,revision_no FROM claim_ref WHERE claim_id=?",
                (claim.claim_id,))}
            new_refs = {(r.kind.value, r.ref_id,
                         r.revision_no if r.revision_no is not None else -1) for r in claim.refs}
            state = row["review_state"]
            if old_refs != new_refs:
                c.execute("DELETE FROM claim_ref WHERE claim_id=?", (claim.claim_id,))
                for ref in claim.refs:
                    c.execute("INSERT INTO claim_ref(claim_id,kind,ref_id,revision_no)"
                              " VALUES(?,?,?,?)",
                              (claim.claim_id, ref.kind.value, ref.ref_id,
                               ref.revision_no if ref.revision_no is not None else -1))
                if state in ("accepted", "questioned"):
                    state = "stale"
                    c.execute("UPDATE claim SET review_state='stale' WHERE claim_id=?",
                              (claim.claim_id,))
            if claim.metric_code is not None:
                c.execute("UPDATE claim SET metric_code=? WHERE claim_id=?",
                          (claim.metric_code, claim.claim_id))
            if row["support_status"] != claim.support_status.value:
                c.execute("UPDATE claim SET support_status=? WHERE claim_id=?",
                          (claim.support_status.value, claim.claim_id))
            if row["superseded_by"] != claim.superseded_by:
                c.execute("UPDATE claim SET superseded_by=? WHERE claim_id=?",
                          (claim.superseded_by, claim.claim_id))
        return self.get(claim.task_id, claim.claim_id), True

    def get(self, task_id: str, claim_id: str) -> Claim:
        row = self.conn.execute("SELECT * FROM claim WHERE claim_id=?", (claim_id,)).fetchone()
        if row is None:
            raise KeyError(claim_id)
        if row["task_id"] != task_id:
            raise TaskIsolationViolation(f"线索 {claim_id} 不属于任务 {task_id}")
        refs = self.conn.execute("SELECT * FROM claim_ref WHERE claim_id=?",
                                 (claim_id,)).fetchall()
        meta = json.loads(row["model_meta"])
        return Claim(
            claim_id=row["claim_id"], task_id=row["task_id"],
            claim_type=ClaimType(row["claim_type"]), text=row["text"],
            refs=tuple(ClaimRef(kind=RefKind(r["kind"]), ref_id=r["ref_id"],
                                revision_no=(None if r["revision_no"] == -1 else r["revision_no"]))
                       for r in refs),
            support_status=SupportStatus(row["support_status"]),
            review_state=ReviewState(row["review_state"]),
            model_meta=ModelMeta(
                provider=meta.get("provider"), model_id=meta.get("model_id"),
                mode=ModelMode(meta.get("mode", "none")),
                prompt_version=meta.get("prompt_version")),
            seq=row["seq"], created_at=datetime.fromisoformat(row["created_at"]),
            superseded_by=row["superseded_by"],
            metric_code=(row["metric_code"] if "metric_code" in row.keys() else None))

    def list(self, task_id: str) -> list[Claim]:
        rows = self.conn.execute("SELECT claim_id FROM claim WHERE task_id=? ORDER BY seq",
                                 (task_id,))
        return [self.get(task_id, r["claim_id"]) for r in rows]

    def list_by_metric(self, task_id: str, metric_code: str) -> list[Claim]:
        rows = self.conn.execute(
            "SELECT claim_id FROM claim WHERE task_id=? AND metric_code=? ORDER BY seq",
            (task_id, metric_code))
        return [self.get(task_id, r["claim_id"]) for r in rows]

    def supersede(self, task_id: str, claim_id: str, by: str) -> None:
        with self.store.tx() as c:
            c.execute("UPDATE claim SET superseded_by=? WHERE claim_id=? AND task_id=?",
                      (by, claim_id, task_id))

    def set_review_state(self, task_id: str, claim_id: str, state: ReviewState) -> None:
        with self.store.tx() as c:
            c.execute("UPDATE claim SET review_state=? WHERE claim_id=? AND task_id=?",
                      (state.value, claim_id, task_id))

    def referencing(self, task_id: str, kind: RefKind, ref_ids) -> list[str]:
        """哪些线索引用了这些对象（按 kind 区分 fact / calc / evidence / document）。"""
        ids = list(dict.fromkeys(ref_ids))
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        rows = self.conn.execute(
            f"SELECT DISTINCT cr.claim_id FROM claim_ref cr JOIN claim c"
            f" ON c.claim_id=cr.claim_id"
            f" WHERE c.task_id=? AND cr.kind=? AND cr.ref_id IN ({marks})",
            (task_id, kind.value, *ids)).fetchall()
        return [r["claim_id"] for r in rows]

    def mark_stale_for_calcs(self, task_id: str, calc_ids: list[str]) -> list[str]:
        if not calc_ids:
            return []
        marks = ",".join("?" * len(calc_ids))
        rows = self.conn.execute(
            f"SELECT DISTINCT cr.claim_id FROM claim_ref cr JOIN claim c ON c.claim_id=cr.claim_id"
            f" WHERE c.task_id=? AND cr.kind='calc' AND cr.ref_id IN ({marks})",
            (task_id, *calc_ids)).fetchall()
        ids = [r["claim_id"] for r in rows]
        if ids:
            with self.store.tx() as c:
                for cid in ids:
                    c.execute("UPDATE claim SET review_state='stale' WHERE claim_id=? AND task_id=?",
                              (cid, task_id))
                    c.execute("UPDATE review SET stale=1 WHERE claim_id=? AND task_id=?",
                              (cid, task_id))
        return ids


# --------------------------------------------------------------------------- #
class ReviewRepo(_Base):
    def add(self, review: Review) -> None:
        with self.store.tx() as c:
            self._add(c, review)

    def _add(self, c, review: Review) -> None:
        c.execute(
            "INSERT INTO review(review_id,task_id,claim_id,claim_version,review_basis_hash,"
            "decision,reviewer,note,created_at,stale,seq,source)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (review.review_id, review.task_id, review.claim_id, review.claim_version,
             review.review_basis_hash, review.decision, review.reviewer, review.note,
             review.created_at.isoformat(), int(review.stale), review.seq, review.source))

    def next_seq(self, c, task_id: str, claim_id: str) -> int:
        row = c.execute("SELECT COALESCE(MAX(seq),0) AS n FROM review"
                        " WHERE task_id=? AND claim_id=?", (task_id, claim_id)).fetchone()
        return int(row["n"]) + 1

    def max_seq(self, task_id: str, claim_id: str) -> int:
        row = self.conn.execute("SELECT COALESCE(MAX(seq),0) AS n FROM review"
                                " WHERE task_id=? AND claim_id=?",
                                (task_id, claim_id)).fetchone()
        return int(row["n"])

    def list_for_claim(self, task_id: str, claim_id: str) -> list[Review]:
        rows = self.conn.execute(
            "SELECT * FROM review WHERE task_id=? AND claim_id=? ORDER BY seq, rowid",
            (task_id, claim_id))
        return [Review(review_id=r["review_id"], task_id=r["task_id"], claim_id=r["claim_id"],
                       claim_version=r["claim_version"],
                       review_basis_hash=r["review_basis_hash"], decision=r["decision"],
                       reviewer=r["reviewer"], note=r["note"],
                       created_at=datetime.fromisoformat(r["created_at"]),
                       stale=bool(r["stale"]), seq=r["seq"],
                       source=r["source"]) for r in rows]

    def list_for_task(self, task_id: str) -> list[Review]:
        rows = self.conn.execute(
            "SELECT * FROM review WHERE task_id=? ORDER BY created_at, rowid", (task_id,))
        return [Review(review_id=r["review_id"], task_id=r["task_id"], claim_id=r["claim_id"],
                       claim_version=r["claim_version"],
                       review_basis_hash=r["review_basis_hash"], decision=r["decision"],
                       reviewer=r["reviewer"], note=r["note"],
                       created_at=datetime.fromisoformat(r["created_at"]),
                       stale=bool(r["stale"]), seq=r["seq"],
                       source=r["source"]) for r in rows]

    def latest(self, task_id: str, claim_id: str) -> Review | None:
        """**当前适用的最新决定**（按 seq，不按时间戳），已失效的复核不算。"""
        rows = [r for r in self.list_for_claim(task_id, claim_id) if not r.stale]
        return rows[-1] if rows else None

    def latest_accept(self, task_id: str, claim_id: str) -> Review | None:
        """历史兼容：曾经有过 accept。**导出判定不再使用这个函数**。"""
        rows = self.list_for_claim(task_id, claim_id)
        accepts = [r for r in rows if r.decision == "accept" and not r.stale]
        return accepts[-1] if accepts else None


# --------------------------------------------------------------------------- #
class RunRepo(_Base):
    def create(self, task_id: str, run_id: str) -> None:
        with self.store.tx() as c:
            c.execute("INSERT INTO run(run_id,task_id,status,cancel_requested,started_at)"
                      " VALUES(?,?,'running',0,?)", (run_id, task_id, utcnow().isoformat()))

    def request_cancel(self, run_id: str) -> None:
        with self.store.tx() as c:
            c.execute("UPDATE run SET cancel_requested=1 WHERE run_id=?", (run_id,))

    def finish(self, run_id: str, status: str) -> None:
        with self.store.tx() as c:
            c.execute("UPDATE run SET status=?, ended_at=? WHERE run_id=?",
                      (status, utcnow().isoformat(), run_id))

    def get(self, run_id: str) -> dict:
        row = self.conn.execute("SELECT * FROM run WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError(run_id)
        return dict(row)


# --------------------------------------------------------------------------- #
class IdemRepo(_Base):
    def lookup(self, task_id: str, operation: str, key: str) -> tuple[str, str] | None:
        row = self.conn.execute(
            "SELECT payload_hash,result_ref FROM idempotency"
            " WHERE task_id=? AND operation=? AND idem_key=?", (task_id, operation, key)).fetchone()
        return (row["payload_hash"], row["result_ref"]) if row else None

    def put(self, task_id: str, operation: str, key: str, payload_hash: str,
            result_ref: str) -> None:
        self.conn.execute(
            "INSERT INTO idempotency(task_id,operation,idem_key,payload_hash,result_ref,created_at)"
            " VALUES(?,?,?,?,?,?)",
            (task_id, operation, key, payload_hash, result_ref, utcnow().isoformat()))


# --------------------------------------------------------------------------- #
class FileRepo(_Base):
    def insert_prepared(self, file_id: str, task_id: str | None, kind: str, sha256: str,
                        byte_size: int, rel_path: str) -> None:
        with self.store.tx() as c:
            c.execute(
                "INSERT INTO file_object(file_id,task_id,kind,sha256,byte_size,rel_path,state,"
                "created_at) VALUES(?,?,?,?,?,?, 'prepared', ?)",
                (file_id, task_id, kind, sha256, byte_size, rel_path, utcnow().isoformat()))

    def mark_published(self, file_id: str) -> None:
        with self.store.tx() as c:
            c.execute("UPDATE file_object SET state='published', published_at=? WHERE file_id=?",
                      (utcnow().isoformat(), file_id))

    def mark(self, file_id: str, state: str) -> None:
        with self.store.tx() as c:
            c.execute("UPDATE file_object SET state=? WHERE file_id=?", (state, file_id))

    def get(self, file_id: str) -> dict:
        row = self.conn.execute("SELECT * FROM file_object WHERE file_id=?", (file_id,)).fetchone()
        if row is None:
            raise KeyError(file_id)
        return dict(row)

    def by_state(self, state: str) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM file_object WHERE state=?", (state,))]

    def all(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM file_object")]


# --------------------------------------------------------------------------- #
class ToolExecRepo(_Base):
    def add(self, ex: ToolExecution, *, finish_run: RunStatus | None = None) -> None:
        ended_at = ex.ended_at.isoformat() if ex.ended_at else None
        if finish_run is not None and ended_at is None:
            raise ValueError("结束运行必须提供执行结束时间")
        with self.store.tx() as c:
            c.execute(
                "INSERT INTO tool_execution(exec_id,run_id,task_id,node,tool_id,params_redacted,"
                "started_at,ended_at,status,error_class,retry_of,result_ref)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (ex.exec_id, ex.run_id, ex.task_id, ex.node, ex.tool_id,
                 dumps(ex.params_redacted), ex.started_at.isoformat(), ended_at, ex.status,
                 ex.error_class, ex.retry_of, ex.result_ref))
            if finish_run is not None:
                updated = c.execute(
                    "UPDATE run SET status=?, ended_at=? "
                    "WHERE run_id=? AND task_id=? AND status='running' AND cancel_requested=0",
                    (finish_run.value, ended_at, ex.run_id, ex.task_id),
                ).rowcount
                if updated != 1:
                    raise TaskIsolationViolation("执行记录与当前任务的运行状态不匹配")


# --------------------------------------------------------------------------- #
# v3：报告快照 / 待处理候选 / 分析假设
# --------------------------------------------------------------------------- #
class SnapshotRepo(_Base):
    def add(self, snap: ReportSnapshot) -> None:
        with self.store.tx() as c:
            c.execute(
                "INSERT INTO report_snapshot(snapshot_id,task_id,kind,task_version,digest,"
                "included,excluded,documents,review_sources,status,file_path,created_at,"
                "published_at,workspace_mode) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (snap.snapshot_id, snap.task_id, snap.kind, snap.task_version, snap.digest,
                 dumps(list(snap.included)), dumps(list(snap.excluded)),
                 dumps(list(snap.documents)), dumps(list(snap.review_sources)),
                 snap.status, snap.file_path, snap.created_at.isoformat(),
                 snap.published_at.isoformat() if snap.published_at else None,
                 snap.workspace_mode))

    def get(self, task_id: str, snapshot_id: str) -> ReportSnapshot:
        row = self.conn.execute("SELECT * FROM report_snapshot WHERE snapshot_id=?",
                                (snapshot_id,)).fetchone()
        if row is None:
            raise KeyError(snapshot_id)
        if row["task_id"] != task_id:
            raise TaskIsolationViolation(f"快照 {snapshot_id} 不属于任务 {task_id}")
        return self._row(row)

    def list(self, task_id: str, kind: str | None = None) -> list[ReportSnapshot]:
        if kind is None:
            rows = self.conn.execute(
                "SELECT * FROM report_snapshot WHERE task_id=? ORDER BY created_at, rowid",
                (task_id,))
        else:
            rows = self.conn.execute(
                "SELECT * FROM report_snapshot WHERE task_id=? AND kind=?"
                " ORDER BY created_at, rowid", (task_id, kind))
        return [self._row(r) for r in rows]

    def count(self, task_id: str, kind: str) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM report_snapshot WHERE task_id=? AND kind=?",
            (task_id, kind)).fetchone()
        return int(row["n"])

    def set_status(self, snapshot_id: str, status: str, *,
                   file_path: str | None = None, published: bool = False) -> None:
        with self.store.tx() as c:
            c.execute("UPDATE report_snapshot SET status=? WHERE snapshot_id=?",
                      (status, snapshot_id))
            if file_path is not None:
                c.execute("UPDATE report_snapshot SET file_path=? WHERE snapshot_id=?",
                          (file_path, snapshot_id))
            if published:
                c.execute("UPDATE report_snapshot SET published_at=? WHERE snapshot_id=?",
                          (utcnow().isoformat(), snapshot_id))

    @staticmethod
    def _row(row) -> ReportSnapshot:
        return ReportSnapshot(
            snapshot_id=row["snapshot_id"], task_id=row["task_id"], kind=row["kind"],
            task_version=row["task_version"], digest=row["digest"],
            included=tuple(json.loads(row["included"])),
            excluded=tuple(json.loads(row["excluded"])),
            documents=tuple(json.loads(row["documents"])),
            review_sources=tuple(json.loads(row["review_sources"])),
            status=row["status"], file_path=row["file_path"],
            workspace_mode=row["workspace_mode"] if "workspace_mode" in row.keys()
            else "unknown",
            created_at=datetime.fromisoformat(row["created_at"]),
            published_at=_dt(row["published_at"]))


class CandidateRepo(_Base):
    def add(self, cand: FactCandidate) -> None:
        with self.store.tx() as c:
            c.execute(
                "INSERT OR IGNORE INTO fact_candidate(candidate_id,task_id,fact_id,doc_id,"
                "field_code,candidate_value,candidate_raw,reason,status,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (cand.candidate_id, cand.task_id, cand.fact_id, cand.doc_id, cand.field_code,
                 str(cand.candidate_value) if cand.candidate_value is not None else None,
                 cand.candidate_raw, cand.reason, cand.status,
                 cand.created_at.isoformat()))

    def list(self, task_id: str, status: str | None = None) -> list[FactCandidate]:
        if status is None:
            rows = self.conn.execute(
                "SELECT * FROM fact_candidate WHERE task_id=? ORDER BY created_at, rowid",
                (task_id,))
        else:
            rows = self.conn.execute(
                "SELECT * FROM fact_candidate WHERE task_id=? AND status=?"
                " ORDER BY created_at, rowid", (task_id, status))
        return [FactCandidate(
            candidate_id=r["candidate_id"], task_id=r["task_id"], fact_id=r["fact_id"],
            doc_id=r["doc_id"], field_code=r["field_code"],
            candidate_value=_dec(r["candidate_value"]), candidate_raw=r["candidate_raw"],
            reason=r["reason"], status=r["status"],
            created_at=datetime.fromisoformat(r["created_at"])) for r in rows]

    def resolve(self, candidate_id: str, status: str) -> None:
        with self.store.tx() as c:
            c.execute("UPDATE fact_candidate SET status=? WHERE candidate_id=?",
                      (status, candidate_id))


class AssumptionRepo(_Base):
    def add(self, a: Assumption) -> None:
        with self.store.tx() as c:
            c.execute(
                "INSERT OR IGNORE INTO assumption(assumption_id,task_id,fact_id,base_revision,"
                "base_value,assumed_value,reason,author,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (a.assumption_id, a.task_id, a.fact_id, a.base_revision,
                 str(a.base_value) if a.base_value is not None else None,
                 str(a.assumed_value), a.reason, a.author, a.created_at.isoformat()))

    def list(self, task_id: str) -> list[Assumption]:
        rows = self.conn.execute(
            "SELECT * FROM assumption WHERE task_id=? ORDER BY created_at, rowid", (task_id,))
        return [Assumption(
            assumption_id=r["assumption_id"], task_id=r["task_id"], fact_id=r["fact_id"],
            base_revision=r["base_revision"], base_value=_dec(r["base_value"]),
            assumed_value=_dec(r["assumed_value"]), reason=r["reason"], author=r["author"],
            created_at=datetime.fromisoformat(r["created_at"])) for r in rows]


# --------------------------------------------------------------------------- #
class ResearchRepo(_Base):
    """版本化研究上下文与比较关系（feature23，ResearchTaskContract.md）。

    - 上下文按版本追加：同 (task, version) 重复保存是编程错误，直接报错不覆盖；
    - 比较关系绑定上下文版本，本期/基期必须是服务端解析过的事实修订引用；
    - 旧行不补造新语义：旧任务没有这些行，读取端如实返回空。
    """

    def save_context(self, ctx, *, connection=None) -> None:
        from ..ids import research_context_id as make_ctx_id
        from ..research import ResearchContext
        if not isinstance(ctx, ResearchContext):
            raise InvalidInput("save_context 需要 ResearchContext")
        cid = make_ctx_id(ctx.task_id, ctx.version)
        now = utcnow().isoformat()
        with (nullcontext(connection) if connection is not None else self.store.tx()) as c:
            task = c.execute("SELECT task_type,issuer_id,listing_id FROM task WHERE task_id=?",
                             (ctx.task_id,)).fetchone()
            if task is None or task["task_type"] != "invest_research":
                raise InvalidInput("研究上下文必须绑定真实的投研任务")
            if task["issuer_id"] != ctx.issuer_id or any(
                    i.listing_id != task["listing_id"] for i in ctx.report_identities):
                raise InvalidInput("研究上下文主体或上市标的与任务不一致")
            from ..task_profiles import get_profile
            if set(ctx.selected_metric_codes) - set(get_profile(task["task_type"]).supported_metrics):
                raise InvalidInput("研究上下文包含未支持指标")
            exists = c.execute(
                "SELECT 1 FROM research_context WHERE task_id=? AND version=?",
                (ctx.task_id, ctx.version)).fetchone()
            if exists:
                raise InvalidInput(
                    f"研究上下文 {ctx.task_id} v{ctx.version} 已存在；"
                    "内容变更请新增版本，不覆盖旧版本")
            c.execute(
                "INSERT INTO research_context(context_id,task_id,version,question,"
                "issuer_id,identities_json,metrics_json,data_asof,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (cid, ctx.task_id, ctx.version, ctx.question, ctx.issuer_id,
                 dumps([i.as_dict() for i in ctx.report_identities]),
                 dumps(list(ctx.selected_metric_codes)),
                 ctx.data_asof.isoformat(), now))

    def latest_context(self, task_id: str):
        from ..research import ResearchContext
        row = self.conn.execute(
            "SELECT * FROM research_context WHERE task_id=?"
            " ORDER BY version DESC LIMIT 1", (task_id,)).fetchone()
        return self._ctx_row(row) if row else None

    def list_contexts(self, task_id: str) -> list:
        from ..research import ResearchContext
        rows = self.conn.execute(
            "SELECT * FROM research_context WHERE task_id=? ORDER BY version",
            (task_id,))
        return [self._ctx_row(r) for r in rows]

    @staticmethod
    def _ctx_row(row):
        from ..research import ReportIdentity, ResearchContext
        return ResearchContext(
            task_id=row["task_id"], version=row["version"], question=row["question"],
            issuer_id=row["issuer_id"],
            report_identities=tuple(ReportIdentity.from_dict(i)
                                    for i in json.loads(row["identities_json"])),
            selected_metric_codes=tuple(json.loads(row["metrics_json"])),
            data_asof=date.fromisoformat(row["data_asof"]))

    def save_pair(self, pair, *, context_version: int) -> None:
        from ..ids import research_pair_id as make_pair_id
        from ..research import ResearchPair
        if not isinstance(pair, ResearchPair):
            raise InvalidInput("save_pair 需要 ResearchPair")
        pid = make_pair_id(pair.task_id, context_version, pair.metric_code,
                           pair.relation, pair.current_ref, pair.base_ref)
        # 本期/基期必须是本任务内真实存在的事实引用：跨任务、不存在的事实
        # 不能进入比较（服务层解析出的引用在这里做最后一道存在性核对）。
        for label, (fid, rev) in (("本期", pair.current_ref), ("基期", pair.base_ref)):
            row = self.conn.execute(
                "SELECT task_id FROM fact WHERE fact_id=?", (fid,)).fetchone()
            if row is None:
                raise InvalidInput(f"{label}引用的事实不存在：{fid}")
            if row["task_id"] != pair.task_id:
                raise TaskIsolationViolation(
                    f"{label}引用的事实 {fid} 属于任务 {row['task_id']}，"
                    f"不能进入任务 {pair.task_id} 的比较关系")
        now = utcnow().isoformat()
        with self.store.tx() as c:
            c.execute(
                "INSERT INTO research_pair(pair_id,task_id,context_version,metric_code,"
                "relation,current_fact_id,current_revision,base_fact_id,base_revision,"
                "basis_hash,comparability,reasons_json,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (pid, pair.task_id, context_version, pair.metric_code, pair.relation,
                 pair.current_ref[0], pair.current_ref[1],
                 pair.base_ref[0], pair.base_ref[1],
                 pair.basis_hash, pair.comparability, dumps(list(pair.reasons)), now))

    def list_pairs(self, task_id: str, context_version: int | None = None) -> list:
        from ..research import ResearchPair
        if context_version is None:
            rows = self.conn.execute(
                "SELECT * FROM research_pair WHERE task_id=?"
                " ORDER BY context_version, rowid", (task_id,))
        else:
            rows = self.conn.execute(
                "SELECT * FROM research_pair WHERE task_id=? AND context_version=?"
                " ORDER BY rowid", (task_id, context_version))
        return [ResearchPair(
            task_id=r["task_id"],
            pair_id=r["pair_id"],
            metric_code=r["metric_code"], relation=r["relation"],
            current_ref=(r["current_fact_id"], r["current_revision"]),
            base_ref=(r["base_fact_id"], r["base_revision"]),
            basis_hash=r["basis_hash"], comparability=r["comparability"],
            reasons=tuple(json.loads(r["reasons_json"]))) for r in rows]
