"""写操作的唯一实现：CLI 与本地工作台共用。

分工（这条边界是本阶段的核心）：

- 本模块只做**编排**：取对象 → 调 `Workspace` / `report` → 拼返回结构；
- 业务判定（版本事务、失效传播、门禁、快照）全部在 `service.py` / `gates.py` /
  `report.py`，这里不复写、也不放宽；
- 返回的是结构化 dict，不含任何"给人看的措辞决定"，终端/页面的措辞由各自渲染；
- 页面的复核来源由**工作区模式**决定（`ws.ui_review_source`），不从请求参数取。

因此"网页点按钮"和"命令行敲命令"走的是同一批函数，不存在第二套业务规则。
"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import uuid
from dataclasses import replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable

from .domain import Claim, Task, ToolExecution, utcnow
from .enums import Confirmation, ReviewDecision, RevisionKind, RunStatus
from .errors import ExportConflict, InvalidInput, PreviewRequired, TaskIsolationViolation
from .gates import fact_publish_reasons
from .ids import execution_id
from .intent import READ_CAPABILITIES
from .service import Workspace

# 探针固定公开演示句（E1）：联调探针只做连通性/协议验证，绝不外发用户原始业务
# 数据；复用 minimize 的同一套脱敏纪律，但用固定公开句而非任意 utterance。
PROBE_JEV_DEMO_UTTERANCE = (
    "受控联调用：请判断该请求是否明确适用某个候选主题"
    "（固定演示句，不含任何业务数据）。")


def _payload_hash_of(content) -> str:
    """按实际请求载荷计算内容哈希，取代固定字符串冒充内容指纹。"""
    canonical = json.dumps(content, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:64]


def _task(ws: Workspace, task_id: str) -> Task:
    return ws.store.tasks.get(task_id)


def _rev(ws: Workspace, task: Task, fact_id: str, revision_no: int):
    return ws.store.facts.get_revision(task.task_id, fact_id, revision_no)


# --------------------------------------------------------------------------- #
# 事实：确认 / 修改 / 拒绝
# --------------------------------------------------------------------------- #
def confirm_fact(ws: Workspace, *, task_id: str, fact_id: str, revision_no: int,
                 expect_version: int, reviewer: str,
                 confirmation: str = "human") -> dict:
    task = _task(ws, task_id)
    rev = _rev(ws, task, fact_id, revision_no)
    if confirmation not in ("human", "rule"):
        raise InvalidInput(f"未知的确认类型：{confirmation}（只接受 human / rule）")
    target = (Confirmation.CONFIRMED_HUMAN if confirmation == "human"
              else Confirmation.CONFIRMED_RULE)
    ws.confirm_fact(task, rev, target, expected_version=expect_version, reviewer=reviewer)
    after = ws.store.facts.effective(task.task_id, fact_id)
    if after is None:                                   # pragma: no cover - 防御
        raise InvalidInput("确认后没有有效修订")
    return {"fact_id": fact_id, "revision_no": after.revision_no,
            "confirmation": after.confirmation.value,
            "previous_confirmation": rev.confirmation.value,
            "reviewer": reviewer,
            "note": "确认状态只表示\"这条事实可用\"，不等于结论复核",
            "task_version": ws.store.tasks.version(task.task_id)}


def revise_fact(ws: Workspace, *, task_id: str, fact_id: str, revision_no: int,
                value: str, kind: str, reason: str, note: str | None,
                expect_version: int, reviewer: str,
                idem_key: str | None = None) -> dict:
    task = _task(ws, task_id)
    rev = _rev(ws, task, fact_id, revision_no)
    try:
        new_value = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise InvalidInput(f"不是合法的十进制数值：{value!r}") from exc
    if not reason or not reason.strip():
        raise InvalidInput("人工修改必须写明依据或原因（--reason / 表单的\"依据\"）")

    result = ws.revise_fact(task, rev, new_value=new_value, reason=reason,
                            expected_version=expect_version,
                            kind=RevisionKind(kind), note=note,
                            idem_key=idem_key, author=reviewer)
    version = ws.store.tasks.version(task.task_id)
    if kind == RevisionKind.ASSUMPTION.value:
        return {"kind": "assumption", "assumption_id": result.assumption_id,
                "fact_id": result.fact_id, "base_value": str(result.base_value),
                "assumed_value": str(result.assumed_value), "reason": result.reason,
                "note": "假设不覆盖披露事实，不参与正式计算与导出",
                "task_version": version}

    after = ws.store.facts.effective(task.task_id, fact_id)
    return {"kind": kind, "fact_id": fact_id,
            "revision_no": None if after is None else after.revision_no,
            "value": None if after is None else str(after.normalized_value),
            "previous_value": str(rev.normalized_value),
            "raw_value_str": None if after is None else after.raw_value_str,
            "invalidated_calcs": list(getattr(result, "invalidated_calcs", ())),
            "stale_reviews": list(getattr(result, "stale_reviews", ())),
            "flags": [] if after is None else list(after.ambiguity_flags),
            "fact_publish_reasons": [] if after is None else list(
                fact_publish_reasons(after, ws.store)),
            "note": ("与已抽取原文不一致，不能作为\"原文已验证值\"发布"
                     if after is not None and "raw_mismatch" in after.ambiguity_flags
                     else "已保留原文，人工值作为新修订"),
            "task_version": version}


def reject_fact(ws: Workspace, *, task_id: str, fact_id: str, revision_no: int,
                reason: str, expect_version: int, reviewer: str) -> dict:
    task = _task(ws, task_id)
    rev = _rev(ws, task, fact_id, revision_no)
    if not reason or not reason.strip():
        raise InvalidInput("拒绝事实必须写出理由（不硬删，理由要留档）")
    ws.reject_fact(task, rev, note=reason, expected_version=expect_version,
                   reviewer=reviewer)
    after = ws.store.facts.effective(task.task_id, fact_id)
    return {"fact_id": fact_id, "revision_no": revision_no, "status": "rejected",
            "reason": reason,
            "effective_now": None if after is None else after.revision_no,
            "note": "修订与理由都保留；下游计算与结论已失效；重抽/重算不会自动撤销拒绝",
            "task_version": ws.store.tasks.version(task.task_id)}


# --------------------------------------------------------------------------- #
# 重算
# --------------------------------------------------------------------------- #
def _save_recalc_execution(ws: Workspace, task_id: str, run_id: str | None,
                           started_at: datetime, status: str, error_class: str | None) -> None:
    if run_id is None:
        return
    execution = ToolExecution(
        exec_id=execution_id(run_id, "N4", 1), run_id=run_id, task_id=task_id,
        node="N4", tool_id="T3", params_redacted={"operation": "recalc"},
        started_at=started_at, ended_at=utcnow(), status=status, error_class=error_class,
    )
    try:
        ws.store.tools.add(execution, finish_run=(RunStatus.FAILED if status == "error"
                                                  else RunStatus.COMMITTED))
    except (sqlite3.Error, TaskIsolationViolation):
        # Business calculations may already be committed. Preserve the original response.
        logging.getLogger(__name__).warning("N4 execution evidence could not be saved")


def recalc(ws: Workspace, *, task_id: str) -> dict:
    from .extract.verify import build_claims, disclosure_checks, run_plan

    task = _task(ws, task_id)
    try:
        run_id = ws.new_run(task.task_id)
    except sqlite3.Error:
        logging.getLogger(__name__).warning("N4 execution evidence could not be started")
        run_id = None
    started_at = utcnow()
    try:
        outcomes = run_plan(ws, task)
    except Exception as exc:
        _save_recalc_execution(ws, task.task_id, run_id, started_at, "error", type(exc).__name__)
        raise
    statuses = {outcome.status for outcome in outcomes.values()}
    error_class = None
    if "error" in statuses:
        status = "error"
        error_class = next(outcome.error_class for outcome in outcomes.values()
                           if outcome.status == "error")
    elif statuses == {"applied"} or statuses == {"blocked"}:
        status = next(iter(statuses))
    else:
        status = "partial" if "applied" in statuses else "not_applied"
    _save_recalc_execution(ws, task.task_id, run_id, started_at, status, error_class)
    claims, notes = build_claims(ws, task, outcomes)
    if any(claim.metric_code and claim.metric_code.startswith("M-RISK-")
           for claim in ws.store.claims.list(task.task_id)):
        from .risk_signals import build_risk_signals
        risk_claims, gaps = build_risk_signals(ws, task)
        claims.extend(risk_claims)
        notes.extend(gaps.values())
    checks = disclosure_checks(ws, task, outcomes)
    return {"strategy": "完整重算：6 个规格全部按当前有效事实重算（不重新解析 PDF）",
            "task_version": ws.store.tasks.version(task.task_id),
            "calculations": [o.as_dict() for o in outcomes.values()],
            "claims": [{"claim_id": c.claim_id, "metric_code": c.metric_code,
                        "review_state": c.review_state.value, "text": c.text}
                       for c in claims],
            "notes": notes,
            "disclosure_checks": [c.as_dict() for c in checks],
            "review_state_hint": "重算成功不等于复核通过：新结论需要重新复核"}


# --------------------------------------------------------------------------- #
# 结论复核
# --------------------------------------------------------------------------- #
def review_claim(ws: Workspace, *, task_id: str, claim_id: str, decision: str,
                 expect_version: int, expect_basis: str, reviewer: str,
                 note: str | None = None, idem_key: str | None = None,
                 source: str | None = None) -> dict:
    task = _task(ws, task_id)
    claim: Claim = ws.store.claims.get(task.task_id, claim_id)
    if not expect_basis:
        raise InvalidInput("必须提交你实际看到的依据摘要（页面上是\"复核依据\"），"
                           "避免把决定记到没看过的内容上")
    use_source = source or ws.ui_review_source
    outcome = ws.review_claim(
        task, claim, decision=ReviewDecision(decision), reviewer=reviewer, note=note,
        idem_key=idem_key, source=use_source,
        expected_version=expect_version, expected_basis=expect_basis)
    after = ws.store.claims.get(task.task_id, claim_id)
    return {"claim_id": claim_id, "decision": outcome.review.decision,
            "review_id": outcome.review.review_id, "seq": outcome.review.seq,
            "source": outcome.review.source, "reviewer": outcome.review.reviewer,
            "replayed": outcome.replayed, "review_state": after.review_state.value,
            "task_version": ws.store.tasks.version(task.task_id),
            "note": ("同一逻辑请求重放，返回原事件" if outcome.replayed
                     else "已追加新事件")}


# --------------------------------------------------------------------------- #
# 导出（两阶段）
# --------------------------------------------------------------------------- #
def _manifest_gate(snapshot_id: str, manifest_path=None) -> dict:
    """发布身份门禁：正式产物**落盘前**由代码核对构建清单。

    `manifest_path` 只用于测试注入另一份清单文件以构造反例；生产调用方
    （CLI / 页面）一律不传，固定核对产品清单，不能借此绕过门禁。

    借鉴 in-toto / Sigstore 发布前验证（verification failure stops
    publication）与 xgauntlet 的「本地验证报告 / 权威证明」两层边界：
    `verify_manifest()` 是责任层纯函数，这里把它接到 CLI `export`、
    `--commit-snapshot` 与页面 `/api/export` 共用的业务入口上，而不是只留
    一个需要人记得执行的 `manifest --check`。清单缺失或任一身份字段漂移
    一律拒绝落盘（fail-closed），成功时返回可回读的结构化身份记录。

    诚实边界：这只是**本地发布前的漂移门禁**，不是 CI 签名证明；仓库仍无
    CI/打包流水线，不据此写成「发布已自动阻断漂移」或「已接入 CI 证明」。
    """
    from .build import ROOT as BUILD_ROOT, verify_manifest

    result = verify_manifest(Path(manifest_path) if manifest_path is not None
                             else BUILD_ROOT / "build_manifest.json")
    identity = {
        "ok": result["ok"],
        "reason": result["reason"],
        "path": str(result["path"]),
        "source_hash": result.get("current_source_hash"),
        "recorded_source_hash": result.get("recorded_source_hash"),
        "mismatches": [dict(m) for m in result["mismatches"]],
    }
    if not result["ok"]:
        fields = ",".join(m["field"] for m in result["mismatches"]) or result["reason"]
        raise ExportConflict(
            snapshot_id,
            f"构建清单漂移（{result['reason']}），禁止导出：{fields}")
    return identity


def export_report(ws: Workspace, *, task_id: str, kind: str, out_dir: str | Path,
                  preview, prepare_only: bool = False,
                  manifest_path: str | Path | None = None) -> dict:
    """导出。`preview` 必须是用户实际看过的那次预览（`PreviewBinding`）。

    入口不提供"不带预览直接导出"的分支：那等于让代码替用户确认一份没看过的产物。
    CLI 与页面各自从自己的预览入口拿到摘要/版本，再回到这里走同一条路径。
    """
    from .report import (PreviewBinding, commit, current_status, prepare,
                         qualification_of)

    if not isinstance(preview, PreviewBinding):
        raise PreviewRequired("导出必须提交预览绑定（摘要 + 版本），不接受空值")
    task = _task(ws, task_id)
    snapshot = prepare(ws, task, kind, preview=preview)
    payload = {"snapshot_id": snapshot.snapshot_id, "kind": snapshot.kind,
               "task_version": snapshot.task_version, "digest": snapshot.digest,
               "included": len(snapshot.included), "excluded": len(snapshot.excluded),
               "review_sources": list(snapshot.review_sources),
               "workspace_mode": snapshot.workspace_mode,
               "qualification": qualification_of(snapshot.kind, snapshot.workspace_mode),
               "status": snapshot.status,
               "excluded_items": [{"claim_id": e["claim_id"],
                                   "metric_code": e["metric_code"],
                                   "reasons": e["reasons"]} for e in snapshot.excluded]}
    if prepare_only:
        return payload

    payload["manifest_identity"] = _manifest_gate(snapshot.snapshot_id, manifest_path)
    md, js = commit(ws, task, snapshot.snapshot_id, Path(out_dir))
    state, why = current_status(ws, ws.store.snapshots.get(task.task_id,
                                                           snapshot.snapshot_id))
    payload.update({"markdown": str(md), "json": str(js), "current": state, "why": why})
    return payload


def commit_snapshot(ws: Workspace, *, task_id: str, snapshot_id: str,
                    out_dir: str | Path,
                    manifest_path: str | Path | None = None) -> dict:
    from .report import commit, current_status

    task = _task(ws, task_id)
    # 由发布快照再导出正式报告同样属于落盘路径，必须与 export_report 走
    # 同一道门禁，避免留下绕过 `manifest --check` 的第二条出口。
    gate = _manifest_gate(snapshot_id, manifest_path)
    md, js = commit(ws, task, snapshot_id, Path(out_dir))
    state, why = current_status(ws, ws.store.snapshots.get(task.task_id, snapshot_id))
    return {"snapshot_id": snapshot_id, "markdown": str(md), "json": str(js),
            "status": "published", "current": state, "why": why,
            "manifest_identity": gate}


# --------------------------------------------------------------------------- #
# N2 来源缓存接入：CLI 与页面共用这里的实现，不各写一份来源事实
# --------------------------------------------------------------------------- #
def register_cached_source(ws: Workspace, *, task_id: str, url: str,
                           cache_dir: str | Path) -> dict:
    """把来源缓存里的一条记录登记为任务的文档。

    分层核验（不能合成一个"verified"）：
    - **字节完整性**：实际文件存在、大小与 SHA-256 与记录一致（`verify_file`）；
    - **内容核验**：记录 verify_status == verified_pdf（只覆盖 PDF 三道检查）；
    - **元数据**：发布主体/公告 ID/期间等为调用方声明，未经独立核实，如实透传；
    - **业务可用性**：登记进任务是否成功（复用 import_document 的 sha 去重）。
    任一前两层不过 → 拒绝登记。
    """
    from .sources import SourceCache

    task = _task(ws, task_id)
    cache = SourceCache(cache_dir)
    record, fv = cache.resolved_record(url)
    if record is None:
        raise InvalidInput(f"来源缓存里没有 {url} 的记录；先执行受控下载")
    if not fv.ok:
        raise InvalidInput(
            f"来源缓存文件字节完整性校验失败（{fv.status}，实际 sha256="
            f"{fv.actual_sha256 or '文件不存在'}，记录 sha256={record.sha256[:12]}）；"
            "拒绝把异常缓存登记为任务文档，先重新受控下载（留痕，不是无痕修复）")
    if not record.verified:
        raise InvalidInput(
            f"来源记录未通过 PDF 验证（{record.verify_status}），"
            "不能登记为任务文档")
    imp = ws.import_document(
        task, file_sha256=record.sha256, byte_size=record.file_size,
        page_count=record.page_count or 0, parse_status="ok",
        source_url=record.original_url, announcement_id=record.announcement_id)
    ws.audit.write("source_registered", task_id=task.task_id,
                   payload={"doc_id": imp.document.doc_id, "url": record.url_key,
                            "sha256": record.sha256[:16], "cached": imp.reused,
                            "version": record.version})
    return {"doc_id": imp.document.doc_id, "reused": imp.reused,
            "sha256": record.sha256, "source_version": record.version,
            "verify_status": record.verify_status,
            # 分层核验报告：各层含义不同，不得合并成一个 verified
            "verification": {
                "byte_integrity": fv.status,
                "content_check": record.verify_status,
                "metadata": "declared_by_caller_unverified",
                "parse": (f"verified_pdf({record.page_count} pages)"
                          if record.page_count else "not_available"),
                "business": "registered" if not imp.reused else "reused_existing_doc"},
            "notes": list(record.notes)}


# --------------------------------------------------------------------------- #
# Phase 4A / F5-N5：解释草稿（CLI 与本地工作台共用；不改任何正式状态）
# --------------------------------------------------------------------------- #
def generate_explanation(ws: Workspace, *, task_id: str,
                         focus: tuple[str, ...] = (),
                         scope=None) -> dict:
    """生成解释草稿。真实调用未就绪时返回失败状态，绝不回退模板冒充模型生成。

    `scope` 是**代码裁定过的**对象范围（`scope.ResolvedScope`）；给定时输入与
    校验上下文一并收窄，未裁定出可用范围则在派发前拒绝，不回退整任务。
    """
    from . import explain
    return explain.draft_view(
        explain.generate_draft(ws, task_id=task_id, focus=focus, scope=scope))


def explanation_rows(ws: Workspace, task_id: str) -> list[dict]:
    from . import explain
    return [explain.draft_view(d) for d in explain.list_drafts(ws, task_id)]


def explanation_view(ws: Workspace, *, draft_id: str, task_id: str | None = None) -> dict:
    """只读视图：附加与本版 binding 一致的 AI 建议（不派发任何请求）。"""
    from . import assertion_advisory, explain
    d = explain.load_draft(ws, draft_id)
    if d is None or (task_id is not None and d.get("task_id") != task_id):
        raise InvalidInput(f"当前任务中没有这个解释草稿：{draft_id}")
    view = explain.draft_view(d)
    # 逐条解释「为什么没通过完整业务校验」：只读诊断、不改裁决，
    # 只给结构化元数据与固定白名单文案，不回吐模型自由文本（4I 口径）。
    from . import binding_diagnostics
    view["binding_diagnostics"] = binding_diagnostics.from_draft(d)
    view["ai_assertion_advice"] = assertion_advisory.advisory_for_view(ws, d)
    return view


def request_assertion_advice(ws: Workspace, *, draft_id: str,
                             task_id: str | None = None,
                             expect_assertions: str = "", **test_injection) -> dict:
    """任务 C：显式用户动作 → Jev 受限语义建议（与 HTTP/CLI 共用）。

    `test_injection` 只由离线测试注入 config/runtime/adapter_factory；
    HTTP 入口不接受任何模型身份或传输参数。
    """
    from . import assertion_advisory
    return assertion_advisory.request_advisory(
        ws, draft_id=draft_id, task_id=task_id,
        expect_assertions=expect_assertions, **test_injection)


def review_explanation(ws: Workspace, *, draft_id: str, decision: str,
                       reviewer: str, expect_basis: str, task_id: str | None = None,
                       allow_withheld: bool = False, allow_partial: bool = False,
                       assertion_reviews: dict | None = None,
                       expect_assertions: str = "") -> dict:
    """人工复核绑定具体草稿与其依据；不写 review 表、不自动产生发布资格。"""
    from . import explain
    if task_id is not None:
        explanation_view(ws, draft_id=draft_id, task_id=task_id)
    return explain.draft_view(explain.record_review(
        ws, draft_id=draft_id, decision=decision, reviewer=reviewer,
        expect_basis=expect_basis, allow_withheld=allow_withheld, allow_partial=allow_partial,
        assertion_reviews=assertion_reviews, expect_assertions=expect_assertions))


# --------------------------------------------------------------------------- #
# Phase 4E / T2：Jev 意图真实入口（只读建议 + 审计留痕；不改任何正式状态）
# --------------------------------------------------------------------------- #
def _intent_ledger(ws: Workspace):
    """意图与解释共用工作区持久预算账本（角色分账在账本内强制隔离）。"""
    from . import explain
    from .modeladapter import BudgetLedger
    return BudgetLedger.load(explain._root(ws) / "budget.json")


def referable_registry(ws: Workspace, task_id: str):
    """当前任务的真实可引用对象清单：只有字段标识/序号/当前有效修订号。

    金额、原文引文、全文 PDF、测试答案都不进入这里。序号绑定该清单的版本指纹。
    """
    from .scope import ScopeRef
    out = []
    for i, fid in enumerate(ws.store.facts.list_facts(task_id)):
        key = ws.store.facts.key_of(task_id, fid)
        rev = ws.store.facts.effective(task_id, fid)
        out.append(ScopeRef(ordinal=i + 1, kind="fact", ref_id=fid,
                            revision_no=(None if rev is None else rev.revision_no),
                            short=str(key.field_code)))
    return tuple(out)


def decide_intent(ws: Workspace, *, task_id: str, utterance: str,
                  recent_turns: Iterable = (),
                  allowed: Iterable[str] | None = None,
                  adapter_factory=None, include_depth: bool = False,
                  registry=None) -> dict:
    """只读意图判断服务：构造最小上下文 → 受限 Runtime → IntentDecision。

    - 上下文按当前任务组装（task_version 绑定），发送内容是 `ctx.minimize()`
      白名单快照，原话与脱敏映射不出服务端；
    - 真实/stub 模式注入**绑定工作区持久账本**的 Runtime（角色分账由账本
      强制），off/门禁关闭时 Decider 诚实返回 unknown，不外发；
    - `adapter_factory(cfg)` 仅用于受控测试注入捕获网络 opener 的适配器
      （默认 build_adapter，走同一适配器代码，只替换传输层）；
    - 审计经 `record_decision` 只追加事件，不写 fact/calc/claim/review；
    - 返回结构不含密钥与完整敏感原话。
    """
    from . import explain, triage
    from .intent import (IntentContext, JevIntentDecider, Referable, current_decider,
                         plan_operations, record_decision)
    from .modeladapter import ModelRuntime, build_adapter
    from .routing import (ModelRole, Purpose, RouteContext, decide_route,
                          load_policy, load_role_config, resolve_dispatch_config)

    task = _task(ws, task_id)
    allowed_f = frozenset(str(a) for a in allowed) if allowed else READ_CAPABILITIES
    task_version = ws.store.tasks.version(task.task_id)
    # Phase 4H T1：目标注册表由调用方（工作台/服务层）显式传入，保证判断与
    # 最终过滤用同一份清单；未传时沿用旧行为（include_depth 才带对象列表）。
    refs = tuple(registry) if registry is not None else (
        referable_registry(ws, task.task_id) if include_depth else ())
    from .scope import registry_fingerprint
    registry_hash = (registry_fingerprint(task.task_id, task_version, refs)
                     if refs else "")
    referable = tuple(Referable(kind=r.kind, ref_id=r.ref_id, short=r.short,
                                revision_no=r.revision_no, ordinal=r.ordinal)
                      for r in refs)
    ctx = IntentContext(
        utterance=str(utterance or ""),
        task_id=task.task_id,
        task_version=task_version,
        allowed=allowed_f,
        recent_turns=tuple(recent_turns),
        referable=referable,
    )
    pol = load_policy()
    cfg = load_role_config(ModelRole.JEV, policy=pol)
    runtime = None
    route_block: str | None = None
    if not cfg.is_off:
        route = decide_route(RouteContext(
            mode=cfg.mode,
            provider=cfg.provider if cfg.is_real else "",
            strategy=pol.strategy, purpose=Purpose.INTENT_ONLY,
            evidence_ready=True, task_id=task.task_id), pol)
        if route.blocks_real_call:
            route_block = route.reason          # Decider 内部会再次判定并如实返回
        elif cfg.is_real:
            cfg2, problems = resolve_dispatch_config(cfg, route, pol)
            if problems:
                return {"status": "dispatch_config_unresolved",
                        "problems": list(problems), "mode": cfg.mode,
                        "dispatch_attempts": 0,
                        "triage_diagnostic": triage.make(
                            source="config", status="dispatch_config_unresolved",
                            model_identity=f"{cfg.provider}/{cfg.model_id}"),
                        "note": "路由决定 → 配置核对失败，未发起任何模型调用"}
            cfg = cfg2
        adapter = (adapter_factory(cfg) if adapter_factory is not None
                   else build_adapter(cfg))
        runtime = ModelRuntime(cfg, adapter,
                               log_path=Path(explain._root(ws)) / "intent-calls.jsonl",
                               budget=_intent_ledger(ws),
                               workspace_budget=pol.workspace_budget())
    decider = JevIntentDecider(cfg, runtime=runtime, policy=pol,
                               include_depth=include_depth,
                               target_registry_hash=registry_hash)
    current_decider()          # 工厂保持可注入语义；服务显式构造受控 Decider
    decision = decider.decide(ctx)
    plan = plan_operations(ctx, decision)
    fp = record_decision(ws.audit, task_id=task.task_id, ctx=ctx,
                         decision=decision, plan=plan)
    minimized = ctx.minimize()
    snap = (runtime.budget.snapshot() if runtime is not None else None)
    diagnostic = dict(decision.triage_diagnostic or {})
    if (route_block and diagnostic.get("source") in (None, "", "ok", "semantic")):
        # I1：外层路由门禁已拦截，不能用「用户没说清楚」掩盖策略拦截。
        diagnostic = triage.make(source="policy", status="route_blocked",
                                 model_identity=f"{cfg.provider}/{cfg.model_id}")
    return {
        "status": "unknown" if decision.unknown else
                  ("needs_clarification" if decision.needs_clarification
                   else "candidate"),
        "advisory": True,
        "triage_diagnostic": diagnostic,
        "decision": decision.as_dict(),
        "plan": plan.as_dict(),
        "mode": cfg.mode,
        "model_identity": f"{cfg.provider}/{cfg.model_id}",
        "route_block": route_block,
        "scope_registry_hash": registry_hash,
        "scope_registry": [r.as_dict() for r in refs],
        "target_scope": decision.target_scope,
        "context_fingerprint": fp,
        "context_shape": {"placeholders": minimized["redaction"]["placeholders"],
                          "truncations": len(minimized["truncation"]),
                          "degraded": len(minimized["degraded"])},
        "budget": snap,
        "note": "只读建议：不修改事实、计算、复核记录或发布资格；"
                "脱敏映射只保留在服务端本地",
    }


def model_check(ws: Workspace, *, role: str) -> dict:
    """只读本地角色配置与协议就绪状态；外发计数 0。"""
    from .modelconfig import ModelConfig
    from .routing import ModelRole, load_policy, load_role_config

    try:
        r = ModelRole(role)
    except ValueError as exc:
        raise InvalidInput(f"未知角色：{role!r}（允许 jev/deepseek/hy4）") from exc
    if r is ModelRole.NONE:
        raise InvalidInput("none 不是模型角色")
    cfg = load_role_config(r)
    return {
        "role": role,
        "mode": cfg.mode,
        "provider": cfg.provider,
        "model_id": cfg.model_id,
        "protocol": cfg.request_mapping_version,
        "currency": cfg.currency,
        "credential_env_name": cfg.credential_env,   # 只显示环境变量名，不读值
        "credential_source": cfg.credential_source,
        "credential_available": cfg.credential_available,
        "cost_budget": cfg.cost_budget,
        "cost_policy": cfg.cost_policy,
        "max_calls_total": cfg.max_calls_total,
        "max_calls_per_task": cfg.max_calls_per_task,
        "preflight_blockers": list(cfg.preflight()),
        "dispatch_attempts": 0,
        "note": "只读本地配置与协议就绪状态，未发起任何模型调用（外发 0 次）；"
                "preflight_blockers 全部消除且账本允许时才可能真实调用",
    }


def model_probe(ws: Workspace, *, role: str, task_id: str | None = None,
                live: bool = False, utterance: str = "",
                adapter_factory=None) -> dict:
    """受控联调探针：默认只读（外发 0）；`--live` 显式触发且走服务端门禁。

    - 没有确认预算 / Key 时返回缺失项清单，不偷偷试调用；
    - HY4 保留当前独立显式开关及用途限制（live 探针同样受 HY4 四门约束）；
    - live 消耗与未知费用都进工作区持久账本（与真实调用同一份）；
    - 真实评测的目标角色由 `role` 显式声明，路由据此选择 Jev/DeepSeek/HY4，
      不再把 Jev 误派给 DeepSeek（B1）；
    - Jev 探针只发送固定公开演示句，不把用户原始业务数据外发（E1）。
    """
    from .modeladapter import ModelRuntime, STATUS_OK, build_adapter
    from .modelconfig import SCHEMA_VERSION
    from .routing import (ModelRole, Purpose, RouteContext, decide_route,
                          load_policy, load_role_config)
    from . import explain

    try:
        r = ModelRole(role)
    except ValueError as exc:
        raise InvalidInput(f"未知角色：{role!r}（允许 jev/deepseek/hy4）") from exc
    if r is ModelRole.NONE:
        raise InvalidInput("none 不是模型角色")
    pol = load_policy()
    cfg = load_role_config(r, policy=pol)
    base: dict = {
        "role": role, "mode": cfg.mode, "live_requested": bool(live),
        "model_id": cfg.model_id, "protocol": cfg.request_mapping_version,
        "dispatch_attempts": 0,
    }
    if not live:
        base.update({"status": "readonly",
                     "preflight_blockers": list(cfg.preflight()),
                     "note": "默认只读探针：未发起任何模型调用；"
                             "确认预算与凭据后加 --live 触发受控联调"})
        return base
    if not cfg.is_real:
        base.update(status="disabled" if cfg.is_off else "unconfigured",
                    note="探针未处于real模式，不派发；测试替身须由测试显式注入")
        return base
    # live：用途=LIVE_EVALUATION，预算确认必须来自服务端 env（load_policy）。
    # 目标角色由 role 显式声明：Jev 不会被误派给 DeepSeek，HY4 仍过独立门禁。
    # 真实评测语境下「预算确认」即服务端 env 显式开启的 live_eval_enabled，
    # 与 HY4 离线对照共用 hy4_budget_confirmed 语义，避免 live 分支漏过门禁。
    route = decide_route(RouteContext(
        mode=cfg.mode, provider=cfg.provider if cfg.is_real else "",
        strategy=pol.strategy, purpose=Purpose.LIVE_EVALUATION,
        evidence_ready=True,
        live_budget_confirmed=pol.live_eval_enabled,
        hy4_budget_confirmed=pol.live_eval_enabled,
        explicit_hy4=(r is ModelRole.HY4),
        requested_role=r, task_id=task_id or ""), pol)
    if route.blocks_real_call or route.role is not r:
        base.update({"status": "blocked", "reason": route.reason,
                     "gates": list(route.gates),
                     "note": "门禁未放行，未发起任何模型调用（外发 0 次）"})
        return base
    missing = list(cfg.preflight())
    if missing:
        base.update({"status": "unconfigured", "missing": missing,
                     "note": "配置不齐，未发起任何模型调用（外发 0 次）"})
        return base
    from .routing import resolve_dispatch_config
    cfg2, problems = resolve_dispatch_config(cfg, route, pol)
    if problems:
        base.update({"status": "dispatch_config_unresolved",
                     "problems": list(problems),
                     "note": "未发起任何模型调用"})
        return base
    cfg = cfg2
    injected = adapter_factory is not None
    adapter = (adapter_factory(cfg) if injected else build_adapter(cfg))
    if injected:
        from .modeladapter import StubProvider
        captured_adapter = adapter
        adapter = StubProvider(lambda request: captured_adapter.invoke(request), config=cfg)
    runtime = ModelRuntime(cfg, adapter,
                           log_path=Path(explain._root(ws)) / "probe-calls.jsonl",
                           budget=_intent_ledger(ws),
                           workspace_budget=pol.workspace_budget())
    from .modeladapter import ModelRequest
    if r is ModelRole.JEV:
        jev_state = {"utterance": PROBE_JEV_DEMO_UTTERANCE, "locale": "zh-CN"}
        jev_questions = {"probe_applicable": {
            "type": "noul",
            "instructions": "该请求是否表达了一个明确的业务请求？"}}
        req = ModelRequest(
            request_id=f"REQ-PROBE-{uuid.uuid4().hex[:12]}",
            messages=(), max_output_tokens=cfg.max_output_tokens,
            timeout_seconds=cfg.timeout_seconds, payload_hash="",
            prompt_version="probe-v1", schema_version="jev-state-v1",
            task_id=task_id or "",
            jev_state=jev_state, jev_questions=jev_questions)
        req = replace(req, payload_hash=_payload_hash_of(
            {"jev_state": jev_state, "jev_questions": jev_questions}))
    else:   # DeepSeek/HY4 use the same tiny probe output, with their own wire protocols.
        messages = ({"role": "user",
                     "content": "探针：请只回复 JSON {\"ok\": true}"},)
        req = ModelRequest(
            request_id=f"REQ-PROBE-{uuid.uuid4().hex[:12]}",
            messages=messages,
            max_output_tokens=min(cfg.max_output_tokens, 64),
            timeout_seconds=cfg.timeout_seconds, payload_hash="",
            prompt_version="probe-v1", schema_version=SCHEMA_VERSION,
            task_id=task_id or "",
            response_schema={"type": "object", "properties": {"ok": {"type": "boolean"}},
                             "required": ["ok"], "additionalProperties": False})
        req = replace(req, payload_hash=_payload_hash_of({"messages": messages}))
    result, rec = runtime.invoke(req)
    base["dispatch_attempts"] = runtime.calls
    probe_status = result.status
    unresolved = None
    if r is ModelRole.JEV and result.status == STATUS_OK:
        # 传输成功 ≠ 有效判断成功：Jev 个别问题未解决不能给总体 ok
        try:
            parsed = json.loads(result.raw_text)
            answers = parsed.get("answers") if isinstance(parsed, dict) else None
            from .providers import _finite_unit_prob
            unresolved = [qid for qid in req.jev_questions
                          if not isinstance(answers, dict)
                          or not isinstance(answers.get(qid), dict)
                          or answers[qid].get("status") != "ok"
                          or answers[qid].get("type") != "noul"
                          or _finite_unit_prob(answers[qid].get("noul")) is None]
        except (ValueError, TypeError):
            unresolved = ["parse_error"]
        if unresolved:
            probe_status = "unresolved"
    elif result.status == STATUS_OK:
        try:
            value = json.loads(result.raw_text)
            if not isinstance(value, dict) or set(value) != {"ok"} or value["ok"] is not True:
                probe_status = "invalid_format"
        except (ValueError, TypeError):
            probe_status = "invalid_format"
    base.update({
        "status": "ok" if probe_status == STATUS_OK else probe_status,
        "error": result.error,
        # 测试替身**永久标记**：由注入的适配器工厂构造即视为替身，强制留痕，
        # 不采信替身自报的 test_double=False —— 否则替身可冒充真实成功。
        "test_double": bool(result.test_double) or injected,
        "usage": result.usage,
        "budget_after": runtime.budget.snapshot(),
        "dispatch_attempts": base["dispatch_attempts"],
        "unresolved_questions": unresolved,
        "note": ("受控联调探针：消耗与未知费用已进工作区持久账本；"
                "探针输出不进入任何正式状态"
                + ("；使用注入的测试替身，结果不代表真实上游" if injected else "")
                + ("；Jev 部分问题未解决，不记为有效判断" if unresolved else ""))
                if probe_status == STATUS_OK else
                "探针未成功；如为未知结局，预占保留不退回",
    })
    return base
