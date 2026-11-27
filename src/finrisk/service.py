"""组合层：把仓储、计算、门禁串成够用的用例，供测试与 CLI 调用。

Phase 1.1 之后，**服务入口不再信任调用方填的事实属性**：

- 计算入口只接受 `FactRef(fact_id, revision_no)` 或 `CalcRef(calc_id)`；
- 服务自己从仓储解析主体/单位/币种/期间/修订状态，先过 `can_use_in_calc` 再算；
- 历史复算走 `run_calc_historical`，产出的计算标 `historical=True`，不进入发布。
"""
from __future__ import annotations

from dataclasses import InitVar, dataclass, replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Mapping

from . import CODE_VERSION, deps
from .calc import engine
from .calc.specs import get_spec
from .domain import (CalcInput, Calculation, Claim, ClaimRef, Document,
                     Evidence, FactKey, FactRevision, ModelMeta, NewFactRevision, PatchSpec,
                     Review, Task, utcnow)
from .enums import (Adjustment, Basis, ClaimType, Confirmation, FactOrigin, FactStatus,
                    ModelMode, PeriodType, RefKind, ReviewDecision, ReviewSource, ReviewState,
                    RevisionKind, SupportStatus, TaskState, TaskType, UnitCode)
from .errors import (BasisConflict, CalcNotUsable, FactNotUsable, InvalidInput,
                     SnapshotIncomplete, StaleRevision, UnknownRole, VersionConflict)
from .gates import can_use_in_calc, can_use_in_calc_historical, claim_basis_hash
from .gates import export_gate, publish_review_sources
from .ids import (claim_id as make_claim_id)
from .ids import (doc_id as make_doc_id)
from .ids import (evidence_id as make_evidence_id)
from .ids import (review_id as make_review_id)
from .ids import (run_id as make_run_id)
from .ids import (task_id as make_task_id)
from .store.db import Store
from .tx.audit import AuditLog
from .tx import idem as idem_mod
from .tx.patch import apply_patch


# --------------------------------------------------------------------------- #
# 引用：计算入口只认这两种东西
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class FactRef:
    fact_id: str
    revision_no: int

    @classmethod
    def of(cls, rev) -> "FactRef":
        return cls(fact_id=rev.fact_id, revision_no=rev.revision_no)


@dataclass(frozen=True, slots=True)
class CalcRef:
    calc_id: str


@dataclass(frozen=True, slots=True)
class DocumentImport:
    document: Document
    reused: bool
    previous_doc_id: str | None = None


@dataclass(frozen=True, slots=True)
class ReviewOutcome:
    review: Review
    replayed: bool = False


_NUMBER_TOKEN = r"\(?-?\d[\d,]*(?:\.\d+)?\)?"


def _traceable_in_source(value: Decimal | None, rev: FactRevision) -> bool:
    """人工给的新值能不能在**已定位的原文片段**里找到同值数字。

    找不到不等于用户错，只说明"这不是原文已验证值"，因此必须打标记、
    不能拿它冒充披露原文（`raw_mismatch`）。
    """
    import re

    from .numfmt import parse_disclosed
    if value is None:
        return False
    want = str(value)
    blob = " ".join(x for x in (rev.raw_value_str, rev.raw_text) if x)
    for token in re.findall(_NUMBER_TOKEN, blob):
        try:
            if str(parse_disclosed(token).value) == want:
                return True
        except Exception:                                  # noqa: BLE001 - 解析不了就跳过
            continue
    return False


@dataclass
class Workspace:
    db_path: str | Path
    files_root: str | Path | None = None
    #: 只在该库**尚未建立**时生效；已存在的库以库内 `workspace_meta` 为准，
    #: 传入不一致的值会直接报错，避免"这次算演练"式的门禁旁路。
    requested_mode: InitVar[str | None] = None

    def __post_init__(self, requested_mode: str | None) -> None:
        self.store = Store(self.db_path, files_root=self.files_root, mode=requested_mode)
        self.audit = AuditLog(self.db_path)

    @property
    def mode(self) -> str:
        """库内登记的模式（只读）。"""
        return self.store.mode

    @property
    def mode_label(self) -> str:
        return "演练工作区" if self.store.is_drill else "正常工作区"

    @property
    def ui_review_source(self) -> str:
        """页面/脚本在本工作区做复核时应写的来源。

        正常库：`human`（真实的人在工作台点按钮）；演练库：`test`（自动化或演练）。
        由工作区决定，**不**从前端参数取，避免"传个 source=human 就成正式复核"。
        """
        return ReviewSource.TEST.value if self.store.is_drill else ReviewSource.HUMAN.value

    # -- 生命周期 -----------------------------------------------------------
    @property
    def file_store(self):
        return self.store.file_store

    def close(self) -> None:
        self.audit.close()
        self.store.close()

    def __enter__(self) -> Workspace:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- 任务 ---------------------------------------------------------------
    def new_task(self, *, listing_market: str = "SSE", listing_code: str = "601328",
                 period_start: date = date(2026, 1, 1), period_end: date = date(2026, 9, 30),
                 period_type: PeriodType = PeriodType.DURATION_YTD,
                 report_type: str = "q3", focus: tuple[str, ...] = ("revenue",),
                 data_asof: date = date(2026, 10, 31), seed: str | None = None,
                 task_type: str = TaskType.RISK_REVIEW.value) -> Task:
        from .ids import issuer_id, listing_id
        from .task_profiles import get_profile, require_open_entry
        # 未知类型在服务层拒绝，不默认成 risk_review；入口未开放的类型
        # （wealth_edu）给出具体原因，不用假上下文兼容。
        profile = get_profile(task_type)
        require_open_entry(task_type)
        lst = listing_id(listing_market, listing_code)
        iss = issuer_id(market=listing_market, code=listing_code)
        task = Task(task_id=make_task_id(seed), task_type=profile.task_type,
                    issuer_id=iss, listing_id=lst, period_start=period_start,
                    period_end=period_end, period_type=period_type, report_type=report_type,
                    focus=focus, data_asof=data_asof, state=TaskState.CREATED.value, version=0)
        self.store.tasks.create(task)
        self.audit.write("task_created", task_id=task.task_id,
                         payload={"listing": lst, "task_type": profile.task_type})
        return task

    def entity(self, task: Task, basis: Basis = Basis.CONSOLIDATED) -> str:
        from .ids import entity_id
        return entity_id(task.issuer_id, basis.value)

    def new_run(self, task_id: str) -> str:
        rid = make_run_id()
        self.store.runs.create(task_id, rid)
        return rid

    # -- 文档与证据 ---------------------------------------------------------
    def import_document(self, task: Task, *, file_sha256: str | None = None,
                        page_count: int = 24, parse_status: str = "ok",
                        source_url: str | None = None, announcement_id: str | None = None,
                        file_id: str | None = None, byte_size: int | None = None,
                        parser_name: str = "local-pdf", parser_version: str = "1",
                        reimport: bool = False,
                        report_identity=None) -> DocumentImport:
        """导入登记（任务内身份 + 内容哈希去重）。

        - 同一任务、同一 sha256、`reimport=False`：复用已有导入，不新建文档；
        - `reimport=True`：新增 variant，旧文档保留并写 `supersedes_doc_id`，不覆盖；
        - 文档身份带任务作用域，两个任务导入同一份 PDF 是两条独立登记。
        - `report_identity`（feature23/B1）：文档自己的主体/类型/报告期身份。
          risk_review 未传时沿用既有行为（沿用任务期）；invest_research 必须
          提供与研究上下文一致的身份，缺失就拒绝登记，不静默取任务期——
          文件名与用户选择只是候选信息，不能顶替原文身份。
        """
        from .research import ReportIdentity
        if report_identity is not None and not isinstance(report_identity, ReportIdentity):
            raise InvalidInput("report_identity 必须是 ReportIdentity")
        if task.task_type == "invest_research":
            if report_identity is None:
                raise InvalidInput(
                    "研究任务导入必须提供文档报告身份（主体/类型/报告期与来源定位）；"
                    "不能默认沿用任务期")
            if report_identity.issuer_id != task.issuer_id:
                raise InvalidInput(
                    f"报告身份发行人 {report_identity.issuer_id} 与任务发行人 "
                    f"{task.issuer_id} 不一致，拒绝登记")
            if report_identity.listing_id != task.listing_id:
                raise InvalidInput("报告上市标的与研究任务不一致")
            context = self.store.research.latest_context(task.task_id)
            if context is not None and not any(
                    (i.issuer_id, i.listing_id, i.report_type, i.period_start, i.period_end)
                    == (report_identity.issuer_id, report_identity.listing_id,
                        report_identity.report_type, report_identity.period_start,
                        report_identity.period_end) for i in context.report_identities):
                raise InvalidInput("报告身份不在当前研究上下文允许的范围内")
            # 身份未确认可以暂存候选，但不得以「已确认」资格进入比较；
            # 已确认身份必须带来源定位（ReportIdentity.__post_init__ 已强制）。

        if file_sha256 and not reimport:
            existing = self.store.documents.find_by_sha(task.task_id, file_sha256)
            if existing is not None:
                if report_identity is not None and (
                    existing.listing_id, existing.report_type,
                    existing.period_start, existing.period_end
                ) != (report_identity.listing_id, report_identity.report_type,
                      report_identity.period_start, report_identity.period_end):
                    raise InvalidInput("相同字节已登记为另一报告身份，不能重新标注报告期")
                return DocumentImport(document=existing, reused=True)

        if report_identity is not None:
            scope = (task.task_id, report_identity.listing_id, report_identity.report_type,
                     report_identity.period_start.isoformat(),
                     report_identity.period_end.isoformat())
        else:
            scope = (task.task_id, task.listing_id, task.report_type,
                     task.period_start.isoformat(), task.period_end.isoformat())
        previous = (self.store.documents.find_by_sha(task.task_id, file_sha256)
                    if file_sha256 else None)
        if reimport and report_identity is not None:
            # 更正/重述关系按文档身份作用域关联：同主体/类型/报告期的最新 variant
            # 是被替代对象（同字节重新导入走 sha 复用，到不了这里）。
            latest = self.store.documents.max_variant(*scope)
            if latest:
                prev_row = self.store.conn.execute(
                    "SELECT doc_id FROM document WHERE task_id=? AND listing_id=?"
                    " AND report_type=? AND period_start=? AND period_end=?"
                    " AND variant_no=?",
                    (*scope, latest)).fetchone()
                if prev_row is not None:
                    previous = self.store.documents.get(task.task_id, prev_row["doc_id"])
        variant = self.store.documents.max_variant(*scope) + 1
        did = make_doc_id(*scope, variant)
        ident = report_identity
        doc = Document(doc_id=did, task_id=task.task_id,
                       listing_id=(ident.listing_id if ident else task.listing_id),
                       report_type=(ident.report_type if ident else task.report_type),
                       period_start=(ident.period_start if ident else task.period_start),
                       period_end=(ident.period_end if ident else task.period_end),
                       variant_no=variant, file_id=file_id,
                       file_sha256=file_sha256, byte_size=byte_size, page_count=page_count,
                       source_url=source_url, announcement_id=announcement_id,
                       disclosure_ts=None, audit_status=None, parse_status=parse_status,
                       parser_name=parser_name, parser_version=parser_version,
                       obtained_at=utcnow(),
                       supersedes_doc_id=(previous.doc_id if reimport and previous else None))
        self.store.documents.add(doc)
        if ident is not None:
            # 身份确认状态与文件登记同批落库；未确认= pending，保存 ≠ 使用。
            self.store.documents.set_identity(
                doc.doc_id, status=ident.status, confirmed_by=ident.confirmed_by,
                source_refs=ident.source_identity_refs)
        self.audit.write("document_imported", task_id=task.task_id,
                         payload={"doc_id": doc.doc_id, "variant": variant,
                                  "sha256": (file_sha256 or "")[:16],
                                  "reimport": reimport,
                                  "report_identity": (ident.as_dict() if ident else None)})
        return DocumentImport(document=doc, reused=False,
                              previous_doc_id=(previous.doc_id if previous else None))

    def add_document(self, task: Task, *, file_sha256: str | None = None,
                     page_count: int = 24, parse_status: str = "ok",
                     source_url: str | None = "https://static.cninfo.com.cn/finalpage/"
                                              "2026-10-31/1225650048.PDF",
                     announcement_id: str | None = "1225650048",
                     variant_no: int = 1) -> Document:
        """低层登记（显式 variant_no，不做去重）。日常请用 `import_document`。"""
        did = make_doc_id(task.task_id, task.listing_id, task.report_type,
                          task.period_start, task.period_end, variant_no)
        doc = Document(doc_id=did, task_id=task.task_id, listing_id=task.listing_id,
                       report_type=task.report_type, period_start=task.period_start,
                       period_end=task.period_end, variant_no=variant_no, file_id=None,
                       file_sha256=file_sha256, byte_size=None, page_count=page_count,
                       source_url=source_url, announcement_id=announcement_id,
                       disclosure_ts=None, audit_status="未经审计", parse_status=parse_status,
                       parser_name="manual-fixture", parser_version="1",
                       obtained_at=utcnow())
        self.store.documents.add(doc)
        return doc

    def add_evidence(self, task: Task, doc: Document, *, page: int, quote: str,
                     block_type: str = "table_cell", section_title: str | None = None,
                     locator_hint: str | None = None,
                     source_identity: str | None = None) -> Evidence:
        # 结构化单元格提供自己的坐标身份，同一行不同列不再共用证据。
        # 旧调用保持原身份，已保存的证据和人工记录不改写。
        anchor = quote[:64] if source_identity is None else quote + "\0" + source_identity
        eid = make_evidence_id(doc.doc_id, page, block_type, anchor)
        ev = Evidence(evidence_id=eid, task_id=task.task_id, doc_id=doc.doc_id, page=page,
                      block_type=block_type, quote=quote,
                      quote_sha256=Evidence.hash_quote(quote), section_title=section_title,
                      locator_hint=locator_hint)
        self.store.evidence.add(ev)
        return ev

    # -- 事实 ---------------------------------------------------------------
    def fact_key(self, task: Task, *, field_code: str, period_start: date, period_end: date,
                 period_type: PeriodType, unit_code: UnitCode,
                 basis: Basis = Basis.CONSOLIDATED,
                 adjustment: Adjustment = Adjustment.NOT_APPLICABLE,
                 currency: str = "CNY") -> FactKey:
        return FactKey(field_code=field_code, entity_id=self.entity(task, basis), basis=basis,
                       adjustment=adjustment, period_start=period_start,
                       period_end=period_end, period_type=period_type,
                       unit_code=unit_code, currency=currency)

    def put_fact(self, task: Task, key: FactKey, *, value: Decimal | None,
                 doc: Document | None = None, evidence: Evidence | None = None,
                 column_label: str | None = None, raw_text: str | None = None,
                 raw_value_str: str | None = None,
                 confirmation: Confirmation = Confirmation.UNCONFIRMED,
                 origin: FactOrigin = FactOrigin.DISCLOSURE,
                 ambiguity_flags: tuple[str, ...] = (),
                 derived_from_calc: str | None = None,
                 note: str | None = None, comparison=None) -> FactRevision:
        """首次导入 = 建事实身份 + r1；同一语义键再次写入 = 追加修订并触发下游失效。"""
        fid = key.fact_id(task.task_id)
        with self.store.tx() as c:
            self.store.facts.ensure_in(c, task.task_id, key)
            prev = self.store.facts.effective(task.task_id, fid)
            rev = self.store.facts._add_revision(
                c, task.task_id, fid, origin=origin, unit_code=key.unit_code,
                currency=key.currency, normalized_value=value, raw_text=raw_text,
                raw_value_str=raw_value_str, doc_id=doc.doc_id if doc else None,
                column_label=column_label,
                evidence_id=evidence.evidence_id if evidence else None,
                confirmation=confirmation, ambiguity_flags=ambiguity_flags,
                derived_from_calc=derived_from_calc, note=note, comparison=comparison)
            invalidation = None
            if prev is not None:
                invalidation = deps.invalidate(c, task.task_id, fact_ids=[fid])
                c.execute("UPDATE task SET version=version+1 WHERE task_id=?", (task.task_id,))
        if invalidation is not None:
            self.audit.write("fact_revised_via_put", task_id=task.task_id,
                             payload={"fact_id": fid, "revision_no": rev.revision_no,
                                      "invalidated_calcs": list(invalidation.calcs),
                                      "stale_claims": list(invalidation.claims)})
        return rev

    def confirm_fact(self, task: Task, rev: FactRevision,
                     confirmation: Confirmation = Confirmation.CONFIRMED_HUMAN, *,
                     expected_version: int,
                     reviewer: str | None = None,
                     run_id: str | None = None) -> FactRevision:
        """改确认状态。可用性变化（或即将变化）同样要触发下游失效。"""
        return self._mutate_fact(
            task, rev, expected_version=expected_version, run_id=run_id,
            reason=f"确认状态改为 {confirmation.value}", reviewer=reviewer,
            action=("confirm", confirmation))

    def reject_fact(self, task: Task, rev: FactRevision, *, note: str | None = None,
                    expected_version: int, reviewer: str | None = None,
                    run_id: str | None = None) -> FactRevision:
        return self._mutate_fact(
            task, rev, expected_version=expected_version, run_id=run_id, reviewer=reviewer,
            reason="人工否定该事实", action=("reject", note))

    def _mutate_fact(self, task: Task, rev: FactRevision, *, expected_version: int,
                     reason: str, action, run_id: str | None,
                     reviewer: str | None = None) -> FactRevision:
        kind, arg = action
        with self.store.tx() as c:
            current = self.store.tasks.version(task.task_id)
            if current != expected_version:
                raise VersionConflict(
                    f"任务 {task.task_id} 期望版本 {expected_version}，当前 {current}")
            row = c.execute(
                "SELECT confirmation, status FROM fact_revision WHERE fact_id=?"
                " AND revision_no=? AND task_id=?",
                (rev.fact_id, rev.revision_no, task.task_id)).fetchone()
            if row is None:
                raise KeyError(f"{rev.fact_id} r{rev.revision_no}")
            changed = False
            if kind == "confirm":
                if row["confirmation"] != arg.value:
                    c.execute("UPDATE fact_revision SET confirmation=? WHERE fact_id=?"
                              " AND revision_no=? AND task_id=?",
                              (arg.value, rev.fact_id, rev.revision_no, task.task_id))
                    changed = True
            else:
                if row["status"] != FactStatus.REJECTED.value:
                    # 拒绝理由必须留在修订上（不硬删、不覆盖既有说明），
                    # 否则"为什么被否定"只存在于审计日志里，回看事实时看不到。
                    prior_note = c.execute(
                        "SELECT note FROM fact_revision WHERE fact_id=? AND revision_no=?"
                        " AND task_id=?",
                        (rev.fact_id, rev.revision_no, task.task_id)).fetchone()["note"]
                    text = f"拒绝理由：{arg or '未填写'}"
                    merged = f"{prior_note}；{text}" if prior_note else text
                    c.execute("UPDATE fact_revision SET status=?, note=? WHERE fact_id=?"
                              " AND revision_no=? AND task_id=?",
                              (FactStatus.REJECTED.value, merged, rev.fact_id,
                               rev.revision_no, task.task_id))
                    changed = True
            if changed:
                deps.invalidate(c, task.task_id, fact_ids=[rev.fact_id])
                c.execute("UPDATE task SET version=version+1 WHERE task_id=? AND version=?",
                          (task.task_id, expected_version))
        if changed:
            self.audit.write("fact_mutated", task_id=task.task_id, run_id=run_id,
                             payload={"fact_id": rev.fact_id, "revision_no": rev.revision_no,
                                      "action": kind, "reason": reason,
                                      "reviewer": reviewer, "note": arg if kind == "reject"
                                      else None})
        return self.store.facts.get_revision(task.task_id, rev.fact_id, rev.revision_no)

    def effective_fact(self, task: Task, fact_id: str) -> FactRevision | None:
        return self.store.facts.effective(task.task_id, fact_id)

    # -- 计算 ---------------------------------------------------------------
    def _resolve_input(self, task: Task, role: str, ref,
                       *, historical: bool) -> CalcInput:
        if isinstance(ref, FactRef):
            rev = self.store.facts.get_revision(task.task_id, ref.fact_id, ref.revision_no)
            key = self.store.facts.key_of(task.task_id, ref.fact_id)
            expected_entity = self.entity(task, key.basis)
            if key.entity_id != expected_entity:
                raise InvalidInput(
                    f"事实 {ref.fact_id} 的主体 {key.entity_id} 不属于任务主体 {expected_entity}")
            from .gates import fact_semantic_reasons
            semantic = fact_semantic_reasons(self.store, rev)
            if semantic:
                raise FactNotUsable(ref.fact_id, semantic)
            if historical:
                ok, reasons = can_use_in_calc_historical(rev)
                if not ok:
                    raise FactNotUsable(ref.fact_id, reasons)
            elif not can_use_in_calc(rev):
                reasons = list(rev.requires_confirmation())
                if rev.status is not FactStatus.ACTIVE:
                    reasons.append(f"status={rev.status.value}")
                if rev.confirmation not in (Confirmation.CONFIRMED_RULE,
                                            Confirmation.CONFIRMED_HUMAN):
                    reasons.append(f"confirmation={rev.confirmation.value}")
                if rev.derived_from_calc is not None:
                    reasons.append("derived_value")
                raise FactNotUsable(ref.fact_id, reasons or ["未通过 can_use_in_calc"])
            effective = self.store.facts.effective(task.task_id, ref.fact_id)
            if (not historical and effective is not None
                    and effective.revision_no != rev.revision_no):
                raise StaleRevision(
                    f"事实 {ref.fact_id} 引用了 r{rev.revision_no}，当前有效修订为 "
                    f"r{effective.revision_no}；历史复算请用 run_calc_historical")
            return CalcInput(role=role, kind=RefKind.FACT, ref_id=ref.fact_id,
                             revision_no=rev.revision_no, value=rev.normalized_value,
                             unit_code=key.unit_code, currency=key.currency,
                             entity_id=key.entity_id, period_start=key.period_start,
                             period_end=key.period_end, period_type=key.period_type)

        if isinstance(ref, CalcRef):
            calc = self.store.calcs.get(task.task_id, ref.calc_id)
            from .gates import calculation_semantic_reasons
            semantic = calculation_semantic_reasons(self.store, calc)
            if semantic:
                raise CalcNotUsable("；".join(semantic))
            if calc.status.value != "applied" or calc.result is None:
                raise CalcNotUsable(f"计算 {ref.calc_id} 状态为 {calc.status.value}，不可作为输入")
            if calc.invalidated:
                raise CalcNotUsable(f"计算 {ref.calc_id} 已失效")
            if calc.historical and not historical:
                raise CalcNotUsable(f"计算 {ref.calc_id} 是历史快照，当前计算不得默认使用")
            if calc.input_snapshot != "complete":
                raise CalcNotUsable(f"计算 {ref.calc_id} 的输入快照不完整，口径无法解释")
            if calc.unit_code is None:
                raise CalcNotUsable(f"计算 {ref.calc_id} 没有结果单位")
            entities = {i.entity_id for i in calc.inputs}
            if len(entities) != 1:
                raise CalcNotUsable(f"计算 {ref.calc_id} 的输入主体不唯一")
            periods = {(i.period_start, i.period_end, i.period_type) for i in calc.inputs}
            if len(periods) != 1:
                raise CalcNotUsable(f"计算 {ref.calc_id} 的输入期间不唯一")
            period = engine.result_period(calc)
            if period is None:
                raise CalcNotUsable(f"计算 {ref.calc_id} 的结果期间无法核验")
            currencies = {i.currency for i in calc.inputs if i.currency}
            currency = currencies.pop() if len(currencies) == 1 else ""
            return CalcInput(role=role, kind=RefKind.CALC, ref_id=ref.calc_id,
                             revision_no=None, value=calc.result,
                             unit_code=calc.unit_code, currency=currency,
                             entity_id=entities.pop(), period_start=period.start,
                             period_end=period.end, period_type=period.type)

        raise InvalidInput(
            f"角色 {role} 的输入必须是 FactRef 或 CalcRef，收到 {type(ref).__name__}；"
            "服务入口不接受调用方自造的 CalcInput")

    def _resolve(self, task: Task, spec_code: str, refs: Mapping[str, object],
                 *, historical: bool) -> dict[str, CalcInput]:
        spec = get_spec(spec_code)
        if not isinstance(refs, Mapping):
            raise InvalidInput("计算输入必须是 {role: FactRef|CalcRef} 映射")
        unknown = set(refs) - set(spec.roles)
        if unknown:
            raise UnknownRole(f"{spec_code} 没有这些输入角色：{sorted(unknown)}")
        missing = set(spec.roles) - set(refs)
        if missing:
            raise UnknownRole(f"{spec_code} 缺少必需输入角色：{sorted(missing)}")
        return {role: self._resolve_input(task, role, refs[role], historical=historical)
                for role in spec.roles}

    def calculation_binding_reasons(self, task: Task, calc_id: str) -> tuple[str, ...]:
        """Read-only audit through the same reference resolver and CalcSpec engine.

        Input roles/periods and result units are different types, not one set.
        No upsert, audit event, confirmation or publication is performed here.
        """
        calc = self.store.calcs.get(task.task_id, calc_id)
        spec = get_spec(calc.spec_code)
        if (not calc.publishable or calc.input_snapshot != 'complete'
                or calc.spec_version != spec.version):
            return ('calculation_unavailable_or_version_mismatch',)
        refs = {i.role: (FactRef(i.ref_id, i.revision_no) if i.kind is RefKind.FACT
                         else CalcRef(i.ref_id)) for i in calc.inputs}
        if len(refs) != len(calc.inputs):
            return ('duplicate_input_role',)
        current = self._resolve(task, calc.spec_code, refs, historical=False)
        checked = engine.evaluate(calc.spec_code, current, task_id=task.task_id)
        reasons = []
        if (not checked.applied or {i.role: i for i in checked.inputs}
                != {i.role: i for i in calc.inputs}):
            reasons.append('calculation_input_binding_mismatch')
        if (checked.result, checked.unit_code, checked.formula, checked.precision,
            checked.rounding) != (calc.result, calc.unit_code, calc.formula,
                                  calc.precision, calc.rounding):
            reasons.append('calculation_result_binding_mismatch')
        return tuple(reasons)

    def run_calc(self, task: Task, spec_code: str,
                 refs: Mapping[str, object]) -> Calculation:
        """正式计算入口：只接受引用，值/主体/单位/期间全部由服务解析。"""
        return self._run(task, spec_code, refs, historical=False, reason=None)

    def run_calc_historical(self, task: Task, spec_code: str, refs: Mapping[str, object],
                            *, reason: str) -> Calculation:
        """历史快照复算：显式允许非当前修订，产出的计算标 historical，不参与发布。"""
        if not reason:
            raise InvalidInput("历史复算必须写明原因")
        return self._run(task, spec_code, refs, historical=True, reason=reason)

    def _run(self, task: Task, spec_code: str, refs: Mapping[str, object], *,
             historical: bool, reason: str | None) -> Calculation:
        inputs = self._resolve(task, spec_code, refs, historical=historical)
        calc = engine.evaluate(spec_code, inputs, task_id=task.task_id)
        if calc.code_version != CODE_VERSION:
            calc = replace(calc, code_version=CODE_VERSION)
        if historical:
            calc = replace(calc, historical=True,
                           tolerance={**(calc.tolerance or {}), "historical_reason": reason})
        self.store.calcs.save(calc)
        self.audit.write("calc_recorded", task_id=task.task_id,
                         payload={"calc_id": calc.calc_id, "spec": spec_code,
                                  "status": calc.status.value,
                                  "historical": historical,
                                  "inputs": [{"role": i.role, "kind": i.kind.value,
                                              "ref": i.ref_id, "rev": i.revision_no}
                                             for i in inputs.values()],
                                  "reason": calc.reason.value if calc.reason else None})
        return calc

    # -- 线索与复核 ---------------------------------------------------------
    def add_claim(self, task: Task, *, text: str, claim_type: ClaimType,
                  refs: tuple[ClaimRef, ...], support: SupportStatus,
                  seq: int = 1, model_meta: ModelMeta | None = None,
                  metric_code: str | None = None) -> Claim:
        """写一条结论。**重复写入同一条不会重置既有复核状态**：
        同一结论重跑是幂等的，依据变了才把旧接受降为 stale。"""
        cid = make_claim_id(task.task_id, seq, text)
        claim = Claim(claim_id=cid, task_id=task.task_id, claim_type=claim_type, text=text,
                      refs=refs, support_status=support, review_state=ReviewState.PENDING,
                      model_meta=model_meta or ModelMeta(mode=ModelMode.NONE), seq=seq,
                      metric_code=metric_code)
        stored, existed = self.store.claims.upsert_preserving_review(claim)
        if not existed:
            self.audit.write("claim_recorded", task_id=task.task_id,
                             payload={"claim_id": cid, "metric": metric_code})
        return stored

    def basis_hash(self, claim: Claim) -> str:
        return claim_basis_hash(self.store, claim)

    def review_claim(self, task: Task, claim: Claim, *, decision: ReviewDecision,
                     reviewer: str, note: str | None = None,
                     idem_key: str | None = None,
                     source: str = ReviewSource.HUMAN.value,
                     expected_version: int | None = None,
                     expected_basis: str | None = None) -> ReviewOutcome:
        """追加一条复核事件，并**原子**更新线索当前复核状态。

        - `source` 记录事件来源；只有 human/test 能构成正式复核资格
          （rule/system/unknown 会被发布判定拒绝）；
        - `expected_version` / `expected_basis` 是"用户实际看到的版本"：
          事务内重新校验，不一致就抛错，**不替用户接受没看过的内容**；
        - 同一 `idem_key` + 相同内容 = 同一逻辑请求，重放返回原事件；
        - 不同 `idem_key`（或未给）= 新请求，即使决定相同也新增一条事件。
        """
        if source not in {s.value for s in ReviewSource}:
            raise InvalidInput(f"未知的复核来源：{source}")
        allowed = publish_review_sources(self.store.mode)
        if source not in allowed:
            raise InvalidInput(
                f"当前是{self.mode_label}，不接受 source={source} 的复核事件；"
                f"本工作区可接受的来源：{'、'.join(allowed)}。"
                "自动化脚本与演练请另建演练工作区（建库时 --mode drill），"
                "其产物会显式标为演练样例")
        operation = "review"
        state = {ReviewDecision.ACCEPT: ReviewState.ACCEPTED,
                 ReviewDecision.QUESTION: ReviewState.QUESTIONED,
                 ReviewDecision.REJECT: ReviewState.REJECTED}[decision]

        with self.store.tx() as c:
            if expected_version is not None:
                current = self.store.tasks.version(task.task_id)
                if current != expected_version:
                    raise VersionConflict(
                        f"任务 {task.task_id} 期望版本 {expected_version}，当前 {current}；"
                        "请重新查看后再提交")
            basis = self.basis_hash(claim)
            if expected_basis is not None and basis != expected_basis:
                raise BasisConflict(
                    f"线索 {claim.claim_id} 的依据已变化：提交的是 {expected_basis[:12]}，"
                    f"当前为 {basis[:12]}；请重新查看后决定")

            payload = {"claim": claim.claim_id, "decision": decision.value,
                       "reviewer": reviewer, "note": note or "", "basis": basis,
                       "source": source}
            phash = idem_mod.payload_hash(payload)
            if idem_key:
                replay = idem_mod.check(self.store, task.task_id, operation, idem_key, phash)
                if replay is not None:
                    for r in self.store.reviews.list_for_claim(task.task_id, claim.claim_id):
                        if r.review_id == replay:
                            return ReviewOutcome(review=r, replayed=True)
                    raise SnapshotIncomplete(f"幂等记录指向不存在的复核事件：{replay}")

            seq = self.store.reviews.next_seq(c, task.task_id, claim.claim_id)
            review = Review(review_id=make_review_id(task.task_id, claim.claim_id, seq, basis),
                            task_id=task.task_id, claim_id=claim.claim_id, claim_version=1,
                            review_basis_hash=basis, decision=decision.value,
                            reviewer=reviewer, note=note, seq=seq, source=source)
            self.store.reviews._add(c, review)
            c.execute("UPDATE claim SET review_state=? WHERE claim_id=? AND task_id=?",
                      (state.value, claim.claim_id, task.task_id))
            if idem_key:
                idem_mod.record(self.store, task.task_id, operation, idem_key, phash,
                                review.review_id)
        self.audit.write("claim_reviewed", task_id=task.task_id,
                         payload={"claim_id": claim.claim_id, "decision": decision.value,
                                  "review_id": review.review_id, "seq": seq,
                                  "source": source, "reviewer": reviewer})
        return ReviewOutcome(review=review, replayed=False)

    # -- 修改 ---------------------------------------------------------------
    def revise_fact(self, task: Task, rev: FactRevision, *, new_value: Decimal | None,
                    reason: str, expected_version: int,
                    kind: RevisionKind = RevisionKind.CORRECTION,
                    note: str | None = None, idem_key: str | None = None,
                    author: str | None = None,
                    run_id: str | None = None) -> object:
        """人工修改事实，三种语义分开处理（不得互相冒称）：

        - `correction`：修正解析错误。值仍应忠于**已定位原文**；若新值在原文片段里
          找不到，自动打 `raw_mismatch` 标记（保留原文值，不删除证据）；
        - `assumption`：分析假设。写进独立 `assumption` 表，**不覆盖披露事实、
          不参与正式计算与导出**；
        - `override`：其他人工覆盖。明确标 `MANUAL_OVERRIDE` + `raw_mismatch`，
          不能作为"原文已验证值"进入正式报告。

        `expected_version` 由调用方给出（它看到的那个版本），服务不自动换成最新版本。
        """
        if kind is RevisionKind.ASSUMPTION:
            return self._record_assumption(task, rev, new_value=new_value, reason=reason,
                                           expected_version=expected_version,
                                           author=author or "unnamed")

        origin = (FactOrigin.MANUAL_CORRECTION if kind is RevisionKind.CORRECTION
                  else FactOrigin.MANUAL_OVERRIDE)
        flags = tuple(rev.ambiguity_flags)
        if not _traceable_in_source(new_value, rev):
            flags = tuple(dict.fromkeys(flags + ("raw_mismatch",)))
        change = NewFactRevision(fact_id=rev.fact_id, origin=origin,
                                 normalized_value=new_value, unit_code=rev.unit_code,
                                 currency=rev.currency, doc_id=rev.doc_id,
                                 raw_text=rev.raw_text, raw_value_str=rev.raw_value_str,
                                 column_label=rev.column_label, evidence_id=rev.evidence_id,
                                 confirmation=Confirmation.CONFIRMED_HUMAN,
                                 ambiguity_flags=flags,
                                 note=note or reason)
        payload = {
            "fact": rev.fact_id,
            "revision_no": rev.revision_no,
            "value": str(new_value),
            "reason": reason,
            "kind": kind.value,
            "origin": origin.value,
            "confirmation": Confirmation.CONFIRMED_HUMAN.value,
            "unit": rev.unit_code.value,
            "currency": rev.currency,
            "doc": rev.doc_id,
            "column": rev.column_label,
            "evidence": rev.evidence_id,
            "flags": list(flags),
            "author": author,
            "note": note,
        }
        # 说明：`expected_version` 是并发令牌，不是"内容"——把它放进 payload_hash 会让
        # 同一请求的重试在第一次提交后必然变成"不同内容"，从而破坏幂等重放。
        # 它仍然参与冲突检测（PatchSpec.expected_version）。
        spec = PatchSpec(
            task_id=task.task_id, reason=reason,
            payload_hash=idem_mod.payload_hash(payload),
            changes=(change,),
            expected_version=expected_version,
            changed_fields=(f"fact:{rev.fact_id}",), idem_key=idem_key)
        return apply_patch(self.store, spec, run_id=run_id, audit=self.audit)

    def _record_assumption(self, task: Task, rev: FactRevision, *, new_value: Decimal | None,
                           reason: str, expected_version: int, author: str):
        from .domain import Assumption
        from .ids import assumption_id as make_assumption_id
        if new_value is None:
            raise InvalidInput("假设必须有数值")
        current = self.store.tasks.version(task.task_id)
        if current != expected_version:
            from .errors import VersionConflict
            raise VersionConflict(
                f"任务 {task.task_id} 期望版本 {expected_version}，当前 {current}")
        a = Assumption(assumption_id=make_assumption_id(task.task_id, rev.fact_id,
                                                       str(new_value), reason),
                       task_id=task.task_id, fact_id=rev.fact_id,
                       base_revision=rev.revision_no, base_value=rev.normalized_value,
                       assumed_value=new_value, reason=reason, author=author)
        self.store.assumptions.add(a)
        self.audit.write("assumption_recorded", task_id=task.task_id,
                         payload={"assumption_id": a.assumption_id, "fact_id": rev.fact_id,
                                  "base_revision": rev.revision_no,
                                  "base_value": str(rev.normalized_value),
                                  "assumed_value": str(new_value), "reason": reason,
                                  "author": author,
                                  "note": "假设不覆盖披露事实，不参与正式计算与导出"})
        return a

    # -- 导出 ---------------------------------------------------------------
    def export_decision(self, task: Task):
        return export_gate(self.store, task.task_id)
