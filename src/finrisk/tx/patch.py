"""Patch 七步提交：解析目标 → 计划 → 预检 → 暂存 → 重算 → 校验 → 原子提交。

Phase 1 落地的部分：
- 版本乐观锁（`expected_version`）；
- 范围校验（该变的变了、该保持的没变）；
- 下游失效（沿 fact→calc→calc→claim→review 传递，见 `deps.invalidate`）；
- 取消检查（run 被取消则拒绝提交）；
- 幂等（key 与 payload 分离）；
- 审计在业务提交/回滚**之后**用独立连接写入。
"""
from __future__ import annotations

from .. import deps
from ..domain import NewFactRevision, PatchResult, PatchSpec, TaskFieldChange
from ..errors import RunCanceled, ScopeViolation, StateUnknown, VersionConflict
from ..ids import patch_id as make_patch_id
from ..store.db import dumps
from . import idem
from .audit import AuditLog

_ALLOWED_TASK_FIELDS = {"state", "focus"}


def _assert_run_active(c, run_id: str) -> None:
    row = c.execute("SELECT status, cancel_requested FROM run WHERE run_id=?", (run_id,)).fetchone()
    if row is None:
        raise StateUnknown(f"运行不存在：{run_id}")
    if row["status"] != "running" or int(row["cancel_requested"]) == 1:
        raise RunCanceled(f"运行 {run_id} 已处于 {row['status']} / cancel={row['cancel_requested']}")


def _apply_task_field(c, task_id: str, change: TaskFieldChange) -> str:
    if change.field not in _ALLOWED_TASK_FIELDS:
        raise ScopeViolation(f"任务字段 {change.field} 不在允许修改范围内")
    if change.field == "state":
        c.execute("UPDATE task SET state=? WHERE task_id=?", (str(change.value), task_id))
    else:
        c.execute("UPDATE task SET focus=? WHERE task_id=?", (dumps(list(change.value)), task_id))
    return f"task:{change.field}"


def _invalidate(c, task_id: str, fact_ids) -> deps.Invalidation:
    return deps.invalidate(c, task_id, fact_ids=fact_ids)


def apply_patch(store, spec: PatchSpec, *, run_id: str | None = None,
                audit: AuditLog | None = None) -> PatchResult:
    key = spec.idem_key
    operation = "patch"
    pid = "-"

    if key is not None:
        replay = idem.check(store, spec.task_id, operation, key, spec.payload_hash)
        if replay is not None:
            if audit:
                audit.write("patch_replayed", task_id=spec.task_id, run_id=run_id,
                            payload={"patch_id": replay})
            return PatchResult(patch_id=replay, task_version=store.tasks.version(spec.task_id),
                               applied=(), invalidated_calcs=(), stale_reviews=(),
                               replayed=True)

    applied: list[str] = []
    changed_facts: list[str] = []
    preserved_before: dict[str, int | None] = {}
    for fid in spec.preserved_fields:
        eff = store.facts.effective(spec.task_id, fid)
        preserved_before[fid] = eff.revision_no if eff else None

    try:
        with store.tx() as c:
            current = store.tasks.version(spec.task_id)
            if current != spec.expected_version:
                raise VersionConflict(
                    f"任务 {spec.task_id} 期望版本 {spec.expected_version}，当前 {current}")
            if run_id:
                _assert_run_active(c, run_id)

            # 逻辑请求身份：显式 idem_key 优先，否则用任务内自增序号（不同请求不会合并）
            if key is None:
                row = c.execute("SELECT COUNT(*) AS n FROM patch WHERE task_id=?",
                                (spec.task_id,)).fetchone()
                request_key = f"auto:{int(row['n']) + 1}"
            else:
                request_key = key
            pid = make_patch_id(spec.task_id, request_key, spec.payload_hash)

            for change in spec.changes:
                if isinstance(change, NewFactRevision):
                    store.facts._add_revision(
                        c, spec.task_id, change.fact_id,
                        origin=change.origin, unit_code=change.unit_code,
                        currency=change.currency, normalized_value=change.normalized_value,
                        raw_text=change.raw_text, raw_value_str=change.raw_value_str,
                        doc_id=change.doc_id, column_label=change.column_label,
                        evidence_id=change.evidence_id, confirmation=change.confirmation,
                        ambiguity_flags=change.ambiguity_flags, note=change.note,
                        comparison=(store.facts.effective(spec.task_id, change.fact_id).comparison
                                    if store.facts.effective(spec.task_id, change.fact_id) else None))
                    applied.append(f"fact:{change.fact_id}")
                    changed_facts.append(change.fact_id)
                elif isinstance(change, TaskFieldChange):
                    applied.append(_apply_task_field(c, spec.task_id, change))
                else:  # pragma: no cover
                    raise ScopeViolation(f"不支持的变更类型：{type(change)!r}")

            declared = set(spec.changed_fields)
            actual = set(applied)
            extra = actual - declared
            if extra:
                raise ScopeViolation(f"出现未声明的变更：{sorted(extra)}")
            not_happened = declared - actual
            if not_happened:
                raise ScopeViolation(f"声明了但未发生的变更：{sorted(not_happened)}")

            for fid in spec.preserved_fields:
                eff = store.facts.effective(spec.task_id, fid)
                now = eff.revision_no if eff else None
                if now != preserved_before[fid]:
                    raise ScopeViolation(f"应保持的事实 {fid} 被改动：{preserved_before[fid]} → {now}")

            invalidation = _invalidate(c, spec.task_id, changed_facts)
            invalidated = list(invalidation.calcs)
            stale_reviews = list(invalidation.reviews)

            new_version = spec.expected_version + 1
            cur = c.execute("UPDATE task SET version=? WHERE task_id=? AND version=?",
                            (new_version, spec.task_id, spec.expected_version))
            if cur.rowcount != 1:  # pragma: no cover - 上面已校验
                raise VersionConflict("并发修改")

            c.execute(
                "INSERT INTO patch(patch_id,task_id,target_ref,changed_fields,preserved_fields,"
                "expected_version,reason,recompute_scope,origin_utterance,status,idem_key,"
                "payload_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,datetime('now'))",
                (pid, spec.task_id, spec.changes[0].fact_id if isinstance(
                    spec.changes[0], NewFactRevision) else "task", dumps(sorted(declared)),
                 dumps(sorted(spec.preserved_fields)), spec.expected_version, spec.reason,
                 dumps(sorted(changed_facts)), spec.origin_utterance, "committed", request_key,
                 spec.payload_hash))
            if key is not None:
                idem.record(store, spec.task_id, operation, key, spec.payload_hash, pid)

    except Exception as exc:
        if audit:
            audit.write("patch_rejected", task_id=spec.task_id, run_id=run_id,
                        payload={"patch_id": pid, "reason": spec.reason,
                                 "error": type(exc).__name__, "detail": str(exc)[:500]})
        raise

    if audit:
        audit.write("patch_committed", task_id=spec.task_id, run_id=run_id,
                    payload={"patch_id": pid, "reason": spec.reason,
                             "applied": applied, "invalidated": invalidated,
                             "stale_reviews": stale_reviews, "version": new_version})
    return PatchResult(patch_id=pid, task_version=new_version, applied=tuple(applied),
                       invalidated_calcs=tuple(invalidated), stale_reviews=tuple(stale_reviews))
