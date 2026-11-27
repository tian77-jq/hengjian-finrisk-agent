"""报告导出：草稿与正式报告资格不同，正式报告必须由发布快照生成。

三条铁律：

1. **导出时重新读取实际状态并执行统一门禁**（`gates.publish_reasons`），
   不信任任何"之前算过"的结论；不在草稿后面补一句"门禁未过"就当正式报告。
2. **准备 → 渲染 → 复核 → 提交**四步之间状态一变就报冲突，绝不把旧内容挂在新版本上；
   产物名带任务版本与摘要，历史产物保留，不静默覆盖。
3. **交互导出必须绑定用户实际看过的预览**（`PreviewBinding`）。缺失预览不是
   "按最新状态导出"，而是拒绝：入口没有资格替用户确认一份没看过的产物。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .calc.engine import result_period_view
from .domain import ReportSnapshot, Task, utcnow
from .enums import ExportKind, ReportQualification, SnapshotStatus, WorkspaceMode
from .errors import ExportConflict, InvalidInput, PreviewInvalid, PreviewRequired
from .gates import claim_basis_hash, latest_decision, publish_reasons
from .ids import snapshot_id as make_snapshot_id
from .service import Workspace

_DIGEST_RE = re.compile(r"[0-9a-f]{64}")
#: ui/cli 才是"人看过某次预览"；system 只允许用于同一命令内的诊断草稿（见 prepare）。
PREVIEW_SOURCES = ("ui", "cli", "system")


@dataclass(frozen=True)
class PreviewBinding:
    """"用户看过的这次预览"：内容摘要 + 任务版本 + 入口来源。

    摘要覆盖纳入/排除范围、依据摘要与文档哈希，版本覆盖任务状态；
    两者一起才说明"这条导出对应哪一次实际展示"。
    """

    digest: str
    task_version: int
    source: str = "unknown"

    def __post_init__(self) -> None:
        if not isinstance(self.digest, str) or not _DIGEST_RE.fullmatch(self.digest.strip()):
            raise PreviewInvalid(
                "预览摘要必须是 64 位十六进制摘要（由预览接口返回）；"
                f"收到 {self.digest!r}")
        object.__setattr__(self, "digest", self.digest.strip())
        if isinstance(self.task_version, bool) or not isinstance(self.task_version, int):
            raise PreviewInvalid(
                f"预览时的任务版本必须是整数；收到 {self.task_version!r}")
        if self.task_version < 0:
            raise PreviewInvalid(f"任务版本不能为负：{self.task_version}")
        if self.source not in PREVIEW_SOURCES + ("unknown",):
            raise InvalidInput(f"未知的预览来源：{self.source}")

    @classmethod
    def parse(cls, digest: object, version: object, *, source: str = "unknown") -> "PreviewBinding":
        """从请求/命令行参数构造；缺失或空白一律 `PreviewRequired`。"""
        for name, value in (("预览摘要 expect_digest", digest),
                            ("预览版本 expect_version", version)):
            if value is None or (isinstance(value, str) and not value.strip()):
                raise PreviewRequired(
                    f"缺少{name}：交互导出必须先取一次预览，并提交你实际看到的摘要与版本；"
                    "服务端不会用当前最新状态替你补齐")
        return cls(digest=str(digest).strip(), task_version=version, source=source)

    def as_dict(self) -> dict:
        return {"digest": self.digest, "task_version": self.task_version,
                "source": self.source}


# 能力边界：任何正式报告都必须原样带上，不允许"报告看起来全过"而隐去限制。
CAPABILITY_LIMITS = (
    "单份季报、单一公司、本地工作台/CLI 复核入口；本报告包含确定性核验结果，模型解释草稿不自动纳入。",
    "抽取只覆盖列明的字段；PDF 文本层缺失/加密/对象流的输入不支持，缺口如实列出。",
    "reviewer 只是审计标签，不构成身份认证；本地单用户，没有多租户隔离。",
    "算术与披露一致性核对只证明其覆盖的结构、算术与引用条件，不构成舞弊认定或行业判断。",
)

_DECISION_ZH = {"accept": "接受", "question": "存疑", "reject": "驳回"}
_QUALIFICATION_ZH = {
    ReportQualification.FORMAL.value: "正式核验报告",
    ReportQualification.DRILL.value: "演练核验样例（非正式核验报告）",
    ReportQualification.DRAFT.value: "诊断草稿（非正式）",
}


@dataclass(frozen=True)
class Plan:
    kind: str
    task_version: int
    digest: str
    included: tuple[dict, ...]
    excluded: tuple[dict, ...]
    documents: tuple[dict, ...]
    review_sources: tuple[str, ...]
    workspace_mode: str = "unknown"
    qualification: str = ReportQualification.DRAFT.value

    @property
    def formal(self) -> bool:
        """只有 qualification=formal 才算"正式核验报告"；演练产物不算。"""
        return self.qualification == ReportQualification.FORMAL.value


def _documents(ws: Workspace, task: Task) -> tuple[dict, ...]:
    context = ws.store.research.latest_context(task.task_id) if task.task_type == "invest_research" else None
    return tuple({"doc_id": d.doc_id, "sha256": d.file_sha256, "variant": d.variant_no,
                  **({"research_context": context.as_dict(),
                      "research_calculations": [{"calc_id": c.calc_id, "result": str(c.result),
                                                 "invalidated": c.invalidated, "status": c.status.value}
                                                for c in ws.store.calcs.list(task.task_id)],
                      "report_period": [d.period_start.isoformat(), d.period_end.isoformat()],
                      "identity": ws.store.documents.identity(d.doc_id)} if context else {}),
                  "parse_status": d.parse_status}
                 for d in ws.store.documents.list(task.task_id))


def _included_entry(ws: Workspace, claim) -> dict:
    review = latest_decision(ws.store, claim)
    return {
        "claim_id": claim.claim_id,
        "metric_code": claim.metric_code,
        "text": claim.text,
        "basis": claim_basis_hash(ws.store, claim),
        "review_id": review.review_id if review else None,
        "review_seq": review.seq if review else None,
        "review_source": review.source if review else None,
        "reviewer": review.reviewer if review else None,
        "decision": review.decision if review else None,
        "refs": [{"kind": r.kind.value, "ref_id": r.ref_id, "revision_no": r.revision_no}
                 for r in claim.refs],
    }


def plan(ws: Workspace, task: Task, kind: str) -> Plan:
    """按**当前**状态算出这次导出应当纳入什么、排除什么。"""
    if kind not in (ExportKind.DRAFT.value, ExportKind.FORMAL.value):
        raise InvalidInput(f"未知的导出类型：{kind}")
    included: list[dict] = []
    excluded: list[dict] = []
    for claim in ws.store.claims.list(task.task_id):
        if claim.superseded_by:
            excluded.append({"claim_id": claim.claim_id, "metric_code": claim.metric_code,
                             "reasons": [f"已被 {claim.superseded_by} 替代"]})
            continue
        reasons = list(publish_reasons(ws.store, claim))
        if kind == ExportKind.FORMAL.value and reasons:
            excluded.append({"claim_id": claim.claim_id, "metric_code": claim.metric_code,
                             "reasons": reasons})
        else:
            entry = _included_entry(ws, claim)
            if reasons:
                entry["gate_reasons"] = reasons      # 草稿：把未通过的原因一并写明
            included.append(entry)

    sources = tuple(sorted({e["review_source"] for e in included
                            if e.get("review_source")}))
    docs = _documents(ws, task)
    version = ws.store.tasks.version(task.task_id)
    mode = ws.store.mode
    qualification = _qualification(kind, mode)
    digest = _digest(kind, version, included, excluded, docs, mode)
    return Plan(kind=kind, task_version=version, digest=digest,
                included=tuple(included), excluded=tuple(excluded),
                documents=docs, review_sources=sources,
                workspace_mode=mode, qualification=qualification)


def qualification_of(kind: str, mode: str) -> str:
    """对外只读判定：产物资格 = f(导出类型, 工作区模式)。"""
    return _qualification(kind, mode)


def _qualification(kind: str, mode: str) -> str:
    """产物资格由 (导出类型, 工作区模式) 决定，不由请求参数决定。"""
    if kind != ExportKind.FORMAL.value:
        return ReportQualification.DRAFT.value
    if mode == WorkspaceMode.NORMAL.value:
        return ReportQualification.FORMAL.value
    if mode == WorkspaceMode.DRILL.value:
        return ReportQualification.DRILL.value
    # 模式未知（旧库产物、跨版本）：不声称正式
    return ReportQualification.DRAFT.value


def _digest(kind: str, version: int, included, excluded, documents,
            mode: str = "unknown") -> str:
    payload = {"kind": kind, "version": version, "mode": mode,
               "included": sorted(included, key=lambda e: e["claim_id"]),
               "excluded": sorted(excluded, key=lambda e: e["claim_id"]),
               "documents": sorted(documents, key=lambda d: d["doc_id"])}
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        .encode("utf-8")).hexdigest()


def prepare(ws: Workspace, task: Task, kind: str, *,
            preview: PreviewBinding) -> ReportSnapshot:
    """冻结一次导出：先把"纳入范围 + 依据摘要"写进快照，再渲染。

    `preview` 是"用户实际看过的那次预览"（摘要 + 版本），**必填**：
    页面先看预览再点导出，中间任何状态变化都会让摘要不匹配 ——
    此时拒绝，**不**用最新的内容替用户确认一次没看过的导出。
    """
    if not isinstance(preview, PreviewBinding):        # pragma: no cover - 防御
        raise PreviewRequired("交互导出必须提交预览绑定（PreviewBinding）")
    p = plan(ws, task, kind)
    if preview.source == "system" and kind != ExportKind.DRAFT.value:
        # system 只用于"同一命令内刚算完就落一份诊断草稿"，绝不能签正式报告。
        raise PreviewRequired(
            "system 自动绑定只能生成诊断草稿；正式报告必须由 ui/cli 的真实预览确认")
    p = plan(ws, task, kind)
    if p.task_version != preview.task_version:
        raise ExportConflict(
            "preview",
            f"预览时为任务版本 {preview.task_version}，现在是 {p.task_version}；"
            "请刷新预览后重新确认")
    if p.digest != preview.digest:
        raise ExportConflict(
            "preview",
            f"预览时的内容摘要 {preview.digest[:8]} 与当前 {p.digest[:8]} 不一致"
            "（纳入/排除范围或依据已变化）；请重新预览后再导出")
    seq = ws.store.snapshots.count(task.task_id, kind) + 1
    snapshot = ReportSnapshot(
        snapshot_id=make_snapshot_id(task.task_id, kind, p.digest, seq),
        task_id=task.task_id, kind=kind, task_version=p.task_version, digest=p.digest,
        included=p.included, excluded=p.excluded, documents=p.documents,
        review_sources=p.review_sources, status=SnapshotStatus.PREPARED.value,
        workspace_mode=p.workspace_mode)
    ws.store.snapshots.add(snapshot)
    ws.audit.write("report_prepared", task_id=task.task_id,
                   payload={"snapshot_id": snapshot.snapshot_id, "kind": kind,
                            "task_version": p.task_version, "digest": p.digest[:12],
                            "included": len(p.included), "excluded": len(p.excluded),
                            "review_sources": list(p.review_sources),
                            "workspace_mode": p.workspace_mode,
                            "qualification": p.qualification,
                            "preview": preview.as_dict()})
    return snapshot


def commit(ws: Workspace, task: Task, snapshot_id: str, out_dir: Path) -> tuple[Path, Path]:
    """渲染并提交。提交前重新读取状态：变了就冲突，不发布。"""
    snapshot = ws.store.snapshots.get(task.task_id, snapshot_id)
    if snapshot.status != SnapshotStatus.PREPARED.value:
        raise ExportConflict(snapshot_id, f"快照状态为 {snapshot.status}，不可重复提交")

    out_dir.mkdir(parents=True, exist_ok=True)
    suffix = "-drill" if snapshot.workspace_mode == WorkspaceMode.DRILL.value else ""
    stem = (f"{snapshot.kind}-{task.task_id}-v{snapshot.task_version}"
            f"-{snapshot.digest[:8]}{suffix}")
    md_path, json_path = out_dir / f"{stem}.md", out_dir / f"{stem}.json"
    tmp_md, tmp_json = out_dir / f".{stem}.md.tmp", out_dir / f".{stem}.json.tmp"

    _write_markdown(ws, tmp_md, task, snapshot)
    _write_json(ws, tmp_json, task, snapshot)

    # 渲染期间状态变了？重新读取一次再判定
    now = plan(ws, task, snapshot.kind)
    if now.digest != snapshot.digest or now.task_version != snapshot.task_version:
        tmp_md.unlink(missing_ok=True)
        tmp_json.unlink(missing_ok=True)
        ws.store.snapshots.set_status(snapshot.snapshot_id, SnapshotStatus.CONFLICT.value)
        ws.audit.write("report_conflict", task_id=task.task_id,
                       payload={"snapshot_id": snapshot.snapshot_id,
                                "prepared_version": snapshot.task_version,
                                "current_version": now.task_version,
                                "prepared_digest": snapshot.digest[:12],
                                "current_digest": now.digest[:12]})
        raise ExportConflict(
            snapshot.snapshot_id,
            f"准备时为版本 {snapshot.task_version}（{snapshot.digest[:8]}），"
            f"提交前已变为版本 {now.task_version}（{now.digest[:8]}）；"
            "请重新导出，不能把旧内容挂成当前版本")

    final_md = _unique(md_path, tmp_md)
    final_json = _unique(json_path, tmp_json)
    os.replace(tmp_md, final_md)
    os.replace(tmp_json, final_json)
    ws.store.snapshots.set_status(snapshot.snapshot_id, SnapshotStatus.PUBLISHED.value,
                                  file_path=str(final_md), published=True)
    ws.audit.write("report_published", task_id=task.task_id,
                   payload={"snapshot_id": snapshot.snapshot_id, "kind": snapshot.kind,
                            "task_version": snapshot.task_version,
                            "file": str(final_md), "included": len(snapshot.included)})
    return final_md, final_json


def _unique(path: Path, tmp: Path) -> Path:
    """同名文件已存在且内容不同 → 换名，不覆盖历史产物。"""
    if not path.exists():
        return path
    same = path.read_bytes() == tmp.read_bytes()
    if same:
        return path
    for i in range(2, 100):
        cand = path.with_name(f"{path.stem}-{i}{path.suffix}")
        if not cand.exists():
            return cand
    raise ExportConflict(path.stem, "同名产物过多，拒绝继续写入")


def read_published_report(snapshot: ReportSnapshot, out_dir: Path, fmt: str) -> bytes | None:
    """只读回工作台报告目录中、与已发布快照匹配的原有产物。"""
    if snapshot.status != SnapshotStatus.PUBLISHED.value or not snapshot.file_path:
        return None
    root = out_dir.resolve()
    md = Path(snapshot.file_path)
    if md.resolve().parent != root:
        return None
    base = f"{snapshot.kind}-{snapshot.task_id}-v{snapshot.task_version}-{snapshot.digest[:8]}"
    # 两个格式可能独立避让重名，不能从 Markdown 文件名直接换后缀。
    name = re.fullmatch(re.escape(base) + r"(-drill)?(?:-[2-9]|-[1-9][0-9])?\.md", md.name)
    if name is None:
        return None
    if fmt == "md":
        try:
            body = md.read_bytes()
        except OSError:
            return None
        marker = f"- 快照 `{snapshot.snapshot_id}`，任务版本 v{snapshot.task_version}，内容摘要 `{snapshot.digest[:16]}`"
        return body if marker.encode("utf-8") in body else None

    stem = base + (name[1] or "")
    for suffix in ("", *(f"-{i}" for i in range(2, 100))):
        candidate = root / f"{stem}{suffix}.json"
        if candidate.resolve().parent != root:
            continue
        try:
            body = candidate.read_bytes()
            data = json.loads(body)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and (
            data.get("task_id"), data.get("snapshot_id"), data.get("digest")
        ) == (snapshot.task_id, snapshot.snapshot_id, snapshot.digest):
            return body
    return None


def current_status(ws: Workspace, snapshot: ReportSnapshot) -> tuple[str, str]:
    """历史快照现在还算不算数：按当前状态重算，不信任快照里的结论。

    除了"门禁是否仍满足"，还要看**这份产物当时是在什么工作区生成的**：
    演练产物即使流程全通，也不是正式核验报告；模式未知的旧产物不能补签。
    """
    if snapshot.status != SnapshotStatus.PUBLISHED.value:
        return snapshot.status, "未发布"

    state, why = _validity(ws, snapshot)
    if snapshot.workspace_mode == WorkspaceMode.DRILL.value:
        return state, f"演练产物（{why}）；仅用于验证流程，不计为正式核验报告"
    if snapshot.workspace_mode != WorkspaceMode.NORMAL.value:
        if state == "current":
            return ("unqualified",
                    f"{why}；但该产物生成于工作区模式隔离之前（模式未知），"
                    "不能作为正式核验报告")
        return state, f"{why}；且生成于工作区模式隔离之前，模式未知"
    return state, why


def _validity(ws: Workspace, snapshot: ReportSnapshot) -> tuple[str, str]:
    if not snapshot.included:
        # 空报告也是"当前产物"，但它不是核验通过证明——这句话必须写出来，
        # 否则"current"会被读成"已核验通过"。
        return "current", "本产物不含任何通过门禁的结论，不能作为核验通过证明"
    for entry in snapshot.included:
        try:
            claim = ws.store.claims.get(snapshot.task_id, entry["claim_id"])
        except KeyError:
            return "invalidated", f"结论 {entry['claim_id']} 已不存在"
        reasons = publish_reasons(ws.store, claim)
        if reasons:
            return "invalidated", f"结论 {entry['claim_id']} 已不满足门禁：{reasons[0]}"
        if claim_basis_hash(ws.store, claim) != entry["basis"]:
            return "invalidated", f"结论 {entry['claim_id']} 的依据已变化"
    return "current", "仍满足发布门禁"



# --------------------------------------------------------------------------- #
# 渲染
# --------------------------------------------------------------------------- #
def _evidence_rows(ws: Workspace, claim) -> list[str]:
    rows: list[str] = []
    for ref in claim.refs:
        if ref.kind.value == "fact" and ref.revision_no is not None:
            try:
                rev = ws.store.facts.get_revision(claim.task_id, ref.ref_id, ref.revision_no)
            except KeyError:
                rows.append(f"| `{ref.ref_id}` r{ref.revision_no} | — | 修订无法解析 |")
                continue
            page, quote = "—", rev.raw_value_str or ""
            if rev.evidence_id:
                try:
                    ev = ws.store.evidence.get(claim.task_id, rev.evidence_id)
                    page, quote = str(ev.page), ev.quote
                except KeyError:
                    page = "?"
            rows.append(f"| `{rev.fact_id}` r{rev.revision_no} | {page} | "
                        f"{rev.column_label or '—'}：`{quote}` |")
    return rows


def _write_markdown(ws: Workspace, path: Path, task: Task, snap: ReportSnapshot) -> None:
    L: list[str] = []
    a = L.append
    qual = _qualification(snap.kind, snap.workspace_mode)
    formal = qual == ReportQualification.FORMAL.value
    a(f"# {_QUALIFICATION_ZH[qual]}：{task.task_id}")
    if task.task_type == "invest_research":
        a("\n## 投研资料包：单公司两期营业收入核对\n")
    a("")
    if qual == ReportQualification.DRAFT.value:
        a("> **这是一份草稿。** 它包含待复核、未通过门禁和被排除的内容，"
          "不能作为正式核验结论使用，也没有发布资格。")
        a("")
    elif qual == ReportQualification.DRILL.value:
        a("> **这是演练产物。** 本工作区允许脚本模拟人工作业，用于验证同一套状态机与"
          "导出路径；其中的复核事件不构成真实人工验收，本文件也不能作为正式核验报告。")
        a("")
    a(f"- 快照 `{snap.snapshot_id}`，任务版本 v{snap.task_version}，"
      f"内容摘要 `{snap.digest[:16]}`")
    a(f"- 工作区模式：`{snap.workspace_mode}`，产物资格：`{qual}`")
    a(f"- 生成时间 {datetime.now().isoformat(timespec='seconds')}")
    a(f"- 报告期 {task.period_start.isoformat()} ~ {task.period_end.isoformat()}"
      f"（{task.report_type}）")
    for d in snap.documents:
        a(f"- 文档 `{d['doc_id']}` sha256:`{(d['sha256'] or '—')[:32]}` "
          f"variant {d['variant']} parse={d['parse_status']}")
    if snap.review_sources:
        src = "、".join(snap.review_sources)
        a(f"- 纳入结论依赖的复核来源：**{src}**")
        if "test" in snap.review_sources:
            a("  - 其中包含由自动化脚本驱动的测试复核事件，**不构成真实人工验收**。")
        if "human" in snap.review_sources:
            a("  - `human` 表示本地入口的明确人工操作；reviewer 只是审计标签，"
              "未做身份认证。")
    else:
        a("- 纳入结论依赖的复核来源：（无）")
    a("")

    strict = qual != ReportQualification.DRAFT.value
    a(f"## 一、{'纳入的结论' if strict else '结论（含未通过门禁项）'}")
    a("")
    if not snap.included:
        a("（本次**没有**任何结论通过门禁；下列排除项即为全部原因。"
          "这不表示该财报已核验完成，也不表示财报没有问题。）")
        a("")
    for i, entry in enumerate(snap.included, start=1):
        a(f"### {i}. `{entry.get('metric_code') or '未分类'}`")
        a("")
        a(entry["text"])
        a("")
        basis = "、".join(
            f"`{r['kind']}:{r['ref_id']}`" + (f" r{r['revision_no']}" if r["revision_no"]
                                              else "")
            for r in entry["refs"])
        a(f"- 引用：{basis}")
        a(f"- 依据摘要 `{entry['basis'][:16]}`")
        rv = entry.get("review_id")
        if rv:
            a(f"- 适用复核 `{rv}`（第 {entry.get('review_seq')} 次，"
              f"{entry.get('review_source')}，reviewer={entry.get('reviewer')}，"
              f"{_DECISION_ZH.get(entry.get('decision'), entry.get('decision'))}）")
        else:
            a("- 适用复核：（无）")
        if entry.get("gate_reasons"):
            a(f"- **未通过门禁**：{'；'.join(entry['gate_reasons'])}")
        rows = _evidence_rows(ws, ws.store.claims.get(snap.task_id, entry["claim_id"]))
        if rows:
            a("")
            a("| 事实修订 | 页 | 列标题：原文片段 |")
            a("|---|---|---|")
            L.extend(rows)
        a("")

    a("## 二、排除项与原因")
    a("")
    if not snap.excluded:
        a("（无）")
    for e in snap.excluded:
        a(f"- `{e['claim_id']}`（{e.get('metric_code') or '未分类'}）："
          + "；".join(e["reasons"]))
    a("")

    a("## 三、计算明细")
    a("")
    a("| 规格 | 状态 | 结果 | 说明 |")
    a("|---|---|---|---|")
    for calc in sorted(ws.store.calcs.list(task.task_id), key=lambda c: c.spec_code):
        a(f"| {calc.spec_code} | {calc.status.value}"
          f"{'/失效' if calc.invalidated else ''}"
          f"{'/历史' if calc.historical else ''} | "
          f"{calc.result if calc.result is not None else '—'} | {calc.calc_id} |")
    a("")

    a("## 四、能力限制")
    a("")
    for index, line in enumerate(CAPABILITY_LIMITS):
        if index == 0 and task.task_type == "invest_research":
            line = "限定同一公司两份三季报累计收入；模型解释仅在逐断言复核并纳入后具有相应交付资格。"
        a(f"- {line}")
    a("")
    path.write_text("\n".join(L) + "\n", encoding="utf-8")


def _write_json(ws: Workspace, path: Path, task: Task, snap: ReportSnapshot) -> None:
    payload = {
        "snapshot_id": snap.snapshot_id,
        "kind": snap.kind,
        "workspace_mode": snap.workspace_mode,
        "qualification": _qualification(snap.kind, snap.workspace_mode),
        "formal": _qualification(snap.kind, snap.workspace_mode)
        == ReportQualification.FORMAL.value,
        "drill": snap.workspace_mode == WorkspaceMode.DRILL.value,
        "task_id": task.task_id,
        "task_version": snap.task_version,
        "digest": snap.digest,
        "generated_at": utcnow().isoformat(),
        "period": {"start": task.period_start.isoformat(),
                   "end": task.period_end.isoformat(), "type": task.report_type},
        "documents": list(snap.documents),
        "review_sources": list(snap.review_sources),
        "included": list(snap.included),
        "excluded": list(snap.excluded),
        "calculations": [{"calc_id": c.calc_id, "spec": c.spec_code,
                          "spec_version": c.spec_version,
                          "result_period": result_period_view(c),
                          "status": c.status.value, "result": str(c.result)
                          if c.result is not None else None,
                          "invalidated": c.invalidated, "historical": c.historical,
                          "input_snapshot": c.input_snapshot,
                          "inputs": [{"role": i.role, "kind": i.kind.value,
                                      "ref_id": i.ref_id, "revision_no": i.revision_no,
                                      "value": str(i.value),
                                      "source_value": str(i.source_value)
                                      if i.source_value is not None else None,
                                      "unit": i.unit_code.value,
                                      "source_unit": i.source_unit_code.value
                                      if i.source_unit_code else None,
                                      "entity": i.entity_id,
                                      "period": [i.period_start.isoformat(),
                                                 i.period_end.isoformat(),
                                                 i.period_type.value],
                                      "currency": i.currency}
                                     for i in c.inputs]}
                         for c in sorted(ws.store.calcs.list(task.task_id),
                                         key=lambda c: c.spec_code)],
        "evidence_index": [
            {"evidence_id": ev.evidence_id, "page": ev.page, "doc_id": ev.doc_id,
             "section": ev.section_title, "locator": ev.locator_hint,
             "quote": ev.quote, "quote_sha256": ev.quote_sha256}
            for ev in ws.store.evidence.list(task.task_id)],
        "capability_limits": list(CAPABILITY_LIMITS),
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
