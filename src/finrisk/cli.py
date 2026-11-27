"""本地 CLI：确定性操作入口（**不是**自然语言 Agent，也不是产品前端）。

命令按"用户实际要做的动作"组织，每个动作都是一个明确的本地操作：

    probe / smoke / manifest / initdb        开发与自检
    extract PDF --db --out                   抽取 → 落库 → 规则检查 → 计算 → 待复核草稿
    tasks  查看任务（task_id / 公司 / 报告期 / 文档哈希 / 版本 / 复核进度）
    facts  查看事实与证据（只读，不改业务状态）
    fact-confirm / fact-revise / fact-reject 人工确认 / 修改 / 拒绝
    recalc 按当前有效事实重算（不重新解析 PDF）
    claims 查看结论、计算、输入修订、证据与依据摘要
    review 对某条结论作出接受 / 存疑 / 驳回（必须携带用户看到的版本与依据）
    export 导出草稿或正式报告（正式报告由发布快照生成）
    reports 查看历史产物及其当前是否仍然有效

约定：
- 只有 `review` 会写人工复核事件；`extract` 永远不会自己写人工接受。
- 所有写操作都要求 `--expect-version`（用户看到的任务版本），冲突就拒绝。
- `--json` 输出机器可读结果，便于自动化与回归；人读输出只是同一份数据的排版。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

from .build import probe, verify_manifest, write_manifest

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_DOMAIN = 3
EXIT_CONFLICT = 4
EXIT_EXPORT = 5


# --------------------------------------------------------------------------- #
# 公共
# --------------------------------------------------------------------------- #
def _workspace(args):
    from .service import Workspace
    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    return Workspace(args.db)


def _fail(msg: str, code: int = EXIT_DOMAIN) -> int:
    print(msg, file=sys.stderr)
    return code


def _emit(payload, *, as_json: bool, human=None) -> None:
    if as_json or human is None:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    else:
        print(human(payload))


def _manifest(args) -> int:
    """写构建清单；--check 只核对不写，漂移返回非零退出码。"""
    if getattr(args, "check", False):
        result = verify_manifest(args.path)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if not result["ok"]:
            print(f"构建清单漂移（{result['reason']}）：{args.path}；发布前请重生成",
                  file=sys.stderr)
            return EXIT_DOMAIN
        return EXIT_OK
    data = write_manifest(args.path)
    result = verify_manifest(args.path)
    print(json.dumps(data, ensure_ascii=False, indent=2))
    if not result["ok"]:
        return _fail("生成的清单与当前源码树不一致，禁止作为发布身份", EXIT_DOMAIN)
    return EXIT_OK


def _resolve_task(ws, args):
    from .errors import InvalidInput
    if getattr(args, "task", None):
        return ws.store.tasks.get(args.task)
    ids = [r["task_id"] for r in ws.store.conn.execute(
        "SELECT task_id FROM task ORDER BY created_at, rowid")]
    if not ids:
        raise InvalidInput("库里没有任务；先运行 extract")
    if len(ids) > 1:
        raise InvalidInput("库里有多个任务，请用 --task 明确指定，避免把不同任务静默合并："
                           + "、".join(ids))
    return ws.store.tasks.get(ids[0])


def _qualification_of(ws, snapshot) -> str:
    from .api import qualification_of as _q

    return _q(snapshot.kind, snapshot.workspace_mode)


def _task_summary(ws, task) -> dict:
    """视图实现只有一份：`api.task_summary`（与本地工作台共用）。"""
    from .api import task_summary

    return task_summary(ws, task)


def _fact_view(ws, task, fact_id: str) -> dict:
    from .api import fact_view

    return fact_view(ws, task, fact_id)


def _fact_human(v: dict) -> str:
    lines = [f"{v['field_code']}  {v['fact_id']}  当前修订 r{v['current_revision']}",
             f"  口径：{v['basis']} / 调整 {v['adjustment']} / "
             f"{v['period']['start']}~{v['period']['end']}（{v['period']['type']}）"
             f" / {v['unit']} {v['currency']}",
             f"  主体：{v['entity_id']}",
             f"  原文披露：`{v['raw_value_str']}`   当前有效值：{v['current_value']}"
             f"（{v['current_confirmation']}，{v['origin']}）"]
    if v["flags"]:
        lines.append(f"  标记：{v['flags']}")
    if v["publish_reasons"]:
        lines.append(f"  不能进入正式报告：{v['publish_reasons']}")
    src = v["source"]
    ev = v["evidence"]
    if src:
        lines.append(f"  来源文档：{src['doc_id']}（variant {src['variant']}）")
    if ev:
        lines.append(f"  证据：第 {ev['page']} 页 {ev['section'] or ''} "
                     f"[{ev['locator'] or ''}] `{ev['quote']}`")
    lines.append("  修订历史：")
    for h in v["history"]:
        lines.append(f"    r{h['revision_no']} {h['origin']}/{h['confirmation']}"
                     f"/{h['status']} = {h['value']}（原文 {h['raw']}）"
                     + (f" 备注：{h['note']}" if h["note"] else ""))
    for c in v["candidates"]:
        lines.append(f"  待处理候选：{c['value']}（{c['reason']}）")
    for a in v["assumptions"]:
        lines.append(f"  假设：{a['base_value']} → {a['assumed_value']}（{a['reason']}）")
    return "\n".join(lines)


def _claim_view(ws, task, claim) -> dict:
    from .api import claim_view

    return claim_view(ws, task, claim)


def _claim_human(v: dict) -> str:
    lines = [f"[{v['metric_code'] or '未分类'}] {v['claim_id']}",
             f"  结论：{v['text']}",
             f"  复核状态：{v['review_state']}；支持：{v['support_status']}",
             f"  依据摘要：{v['basis'][:24]}"]
    for c in v["calculations"]:
        if c.get("missing"):
            lines.append(f"  计算 {c['calc_id']}：无法解析")
            continue
        lines.append(f"  计算 {c['spec']} {c['calc_id']}: {c['status']} = {c['result']}"
                     + ("（已失效）" if c["invalidated"] else ""))
        for i in c["inputs"]:
            lines.append(f"    输入 {i['role']} ← {i['kind']}:{i['ref_id']}"
                         + (f" r{i['revision_no']}" if i["revision_no"] else "")
                         + f" = {i['value']} {i['unit']}")
    for f in v["facts"]:
        if f.get("missing"):
            lines.append(f"  事实 {f['fact_id']}：无法解析")
            continue
        ev = f["evidence"]
        lines.append(f"  事实 {f['fact_id']} r{f['revision_no']} = {f['value']} "
                     f"{f['unit']}（{f['confirmation']}/{f['status']}）"
                     + (f" 第 {ev['page']} 页 `{ev['quote'][:60]}`" if ev else ""))
    for r in v["reviews"]:
        lines.append(f"    #{r['seq']} {r['decision']} by {r['reviewer']}"
                     f"（{r['source']}）{'[已失效]' if r['stale'] else ''}"
                     + (f" 备注：{r['note']}" if r["note"] else ""))
    if v["publish_reasons"]:
        lines.append("  不能进入正式报告：" + "；".join(v["publish_reasons"]))
    else:
        lines.append("  门禁：通过（可进入正式报告）")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# extract
# --------------------------------------------------------------------------- #
def _resolve_report_period(data: bytes):
    """从标题区推断报告期；失败或与内容冲突一律中止（BC-010）。"""
    from .extract.reportperiod import ReportPeriodError, infer_report_period
    from .pdf.objects import PdfDocument
    from .pdf.text import extract_page

    try:
        doc = PdfDocument(data)
        pages = [extract_page(doc, i).text for i in range(min(3, len(doc.pages)))]
        return infer_report_period(pages), None
    except ReportPeriodError as exc:
        return None, f"报告期无法确定：{exc}"


def _table_period_ends(tables: list[dict]) -> list[date]:
    ends: list[date] = []
    for t in tables:
        for c in t.get("columns", []):
            key = c.get("period")
            if not key or "~" not in key:
                continue
            try:
                ends.append(date.fromisoformat(key.split("~", 1)[1].split("@", 1)[0]))
            except ValueError:
                continue
    return ends


def _extract(args) -> int:
    from .extract import extract_report
    from .extract.persist import persist_report
    from .extract.reportperiod import cross_check
    from .extract.verify import (build_claims, disclosure_checks, derived_is_estimate,
                                 run_plan)
    from .ids import task_id as make_task_id
    from .report import PreviewBinding, commit, plan, prepare
    from .service import Workspace

    pdf = Path(args.pdf)
    if not pdf.exists():
        return _fail(f"找不到 PDF：{pdf}")
    data = pdf.read_bytes()

    period, why = _resolve_report_period(data)
    if period is None:
        return _fail(why or "报告期无法确定")

    report = extract_report(data, file_name=pdf.name,
                            start=period.start, end=period.end)

    mismatch = cross_check(period, _table_period_ends(report.tables))
    if mismatch is not None:
        return _fail(f"报告期与文档内容不一致，已中止：{mismatch}")

    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    ws = Workspace(args.db, requested_mode=args.mode)
    try:
        if args.task:
            task = ws.store.tasks.get(args.task)
        else:
            tid = make_task_id(args.seed)
            try:
                task = ws.store.tasks.get(tid)
            except KeyError:
                task = ws.new_task(seed=args.seed, period_start=period.start,
                                   period_end=period.end,
                                   report_type=period.kind)
        # 任务期间必须与本文档报告期一致，否则抽取结果与任务语义键对不上
        # （BC-011：字段抽到了却"缺少可用输入"）。不一致就中止，不静默复用。
        if (task.period_start, task.period_end) != (period.start, period.end):
            return _fail(
                f"任务 {task.task_id} 期间为 {task.period_start}..{task.period_end}，"
                f"与文档报告期 {period.start}..{period.end}（{period.evidence}）不一致；"
                "请换 --seed 建新任务，不要复用期间不同的任务")
        persisted = persist_report(ws, task, report, rule_confirm=not args.no_rule_confirm)
        outcomes = run_plan(ws, task)
        claims, claim_notes = build_claims(ws, task, outcomes)
        checks = disclosure_checks(ws, task, outcomes)
        derived = derived_is_estimate(ws, task, outcomes)

        # 诊断草稿：同一条命令里刚算完就落一份纯诊断产物（不是正式报告）。
        # 这里**不是**"替用户确认预览"：source=system 在 report.prepare 里被限制
        # 只能生成 draft，正式报告仍必须由 ui/cli 的真实预览绑定。
        p = plan(ws, task, "draft")
        snapshot = prepare(ws, task, "draft", preview=PreviewBinding(
            digest=p.digest, task_version=p.task_version, source="system"))
        md_path, json_path = commit(ws, task, snapshot.snapshot_id, Path(args.out))
        summary = {
            "task_id": task.task_id,
            "report_period": period.as_dict(),
            "document": {"doc_id": persisted.document.doc_id,
                         "sha256": persisted.document.file_sha256,
                         "variant": persisted.document.variant_no,
                         "reused": persisted.document_reused},
            "fields": [f.as_dict() for f in report.fields],
            "extraction_checks": [{"name": c.name, "ok": c.ok, "detail": c.detail}
                                  for c in report.cross_checks],
            "persisted": {
                "facts": [{"code": f.code, "fact_id": f.fact_id,
                           "revision_no": f.revision_no,
                           "value": None if f.value is None else str(f.value),
                           "unit": f.unit.value if f.unit else None,
                           "confirmation": f.confirmation.value,
                           "decision": f.decision,
                           "reused": f.reused, "note": f.note}
                          for f in persisted.facts],
                "unconfirmed": persisted.unconfirmed,
                "skipped": persisted.skipped,
                "conflicts": [{"candidate_id": c.candidate_id, "fact_id": c.fact_id,
                               "field": c.field_code,
                               "value": None if c.candidate_value is None
                               else str(c.candidate_value),
                               "reason": c.reason} for c in persisted.conflicts],
            },
            "calculations": [o.as_dict() for o in outcomes.values()],
            "claims": [{"claim_id": c.claim_id, "metric_code": c.metric_code,
                        "text": c.text, "review_state": c.review_state.value}
                       for c in claims],
            "claim_notes": claim_notes,
            "disclosure_checks": [c.as_dict() for c in checks],
            "derived_check": derived.as_dict(),
            "workspace_mode": ws.store.mode,
            "draft": {"snapshot_id": snapshot.snapshot_id, "markdown": str(md_path),
                      "json": str(json_path),
                      "qualification": _qualification_of(ws, snapshot)},
            "task_version": ws.store.tasks.version(task.task_id),
            "review_events_created": 0,
            "next": "用 facts / claims 查看，再用 review 作出人工决定；"
                    "extract 不会自己写人工复核",
        }
        if args.json:
            print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
        else:
            print(f"任务 {task.task_id}  文档 {persisted.document.doc_id}"
                  f"（{'复用' if persisted.document_reused else '新建'}）"
                  f"  工作区 {ws.store.mode}")
            print(f"{'字段':<26}{'状态':<9}{'值':>13}  {'单位':<15}{'页':<4}确认")
            print("-" * 82)
            for f in report.fields:
                print(f"{f.want.code:<26}{f.status:<9}{str(f.value):>13}  "
                      f"{f.unit.value if f.unit else '-':<15}{f.page or '-':<4}"
                      f"{persisted.ref(f.want.code).confirmation.value if persisted.ref(f.want.code) else '-'}")
            print("-" * 82)
            print(f"{'规格':<10}{'状态':<14}{'结果':>16}  说明")
            for o in outcomes.values():
                print(f"{o.code:<10}{o.status:<14}{str(o.result):>16}  {o.detail}")
            print("-" * 82)
            for c in report.cross_checks:
                print(f"  [{'✓' if c.ok else '✗'}] {c.name}：{c.detail}")
            for c in checks:
                print(f"  [{'✓' if c.ok else '✗'}] {c.name}：{c.detail}")
            print(f"  [{'✓' if derived.ok else '✗'}] {derived.name}：{derived.detail}")
            print("-" * 82)
            if persisted.conflicts:
                print(f"待处理候选 {len(persisted.conflicts)} 条（人工结果与本次抽取不同）：")
                for c in persisted.conflicts:
                    print(f"  - {c.field_code} 抽到 {c.candidate_value}：{c.reason}")
            print(f"结论 {len(claims)} 条，全部为**待复核**；本次未产生任何人工复核事件。")
            for note in claim_notes:
                print(f"  未生成：{note}")
            if persisted.unconfirmed:
                print(f"未自动确认的字段：{', '.join(persisted.unconfirmed)}")
            print(f"草稿：{md_path}")
            print(f"       {json_path}")
        return EXIT_OK
    finally:
        ws.close()


# --------------------------------------------------------------------------- #
# 查询
# --------------------------------------------------------------------------- #
def _tasks(args) -> int:
    ws = _workspace(args)
    try:
        rows = [r["task_id"] for r in ws.store.conn.execute(
            "SELECT task_id FROM task ORDER BY created_at, rowid")]
        payload = [_task_summary(ws, ws.store.tasks.get(t)) for t in rows]
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        else:
            if not payload:
                print("（没有任务）")
            for t in payload:
                print(f"{t['task_id']}  {t['listing']} {t['report_type']} {t['period']}"
                      f"  v{t['version']}")
                for d in t["documents"]:
                    print(f"   文档 {d['doc_id']} sha256:{(d['sha256'] or '—')[:16]}"
                          f" variant {d['variant']} parse={d['parse_status']}")
                c = t["claims"]
                print(f"   结论 {c['total']} 条：可发布 {c['publishable']} / "
                      f"待复核 {c['pending']} / 已失效 {c['stale']} / 已驳回 {c['rejected']}")
                r = t["reviews"]
                print(f"   复核事件 {r['total']} 条，来源 {r['by_source'] or '{}'}")
                for cand in t["candidates"]:
                    print(f"   待处理候选：{cand['field']} = {cand['value']}"
                          f"（{cand['reason']}）")
        return EXIT_OK
    finally:
        ws.close()


def _facts(args) -> int:
    ws = _workspace(args)
    try:
        task = _resolve_task(ws, args)
        ids = [args.fact] if args.fact else ws.store.facts.list_facts(task.task_id)
        if args.fact and args.fact not in ws.store.facts.list_facts(task.task_id):
            return _fail(f"任务 {task.task_id} 没有事实 {args.fact}")
        views = [_fact_view(ws, task, fid) for fid in ids]
        if args.json:
            print(json.dumps(views, ensure_ascii=False, indent=2, default=str))
        else:
            print(f"任务 {task.task_id} 共 {len(views)} 条事实（只读，不修改任何状态）")
            for v in views:
                print("-" * 78)
                print(_fact_human(v))
        return EXIT_OK
    finally:
        ws.close()


def _claims(args) -> int:
    ws = _workspace(args)
    try:
        task = _resolve_task(ws, args)
        rows = ws.store.claims.list(task.task_id)
        if args.claim:
            rows = [c for c in rows if c.claim_id == args.claim]
            if not rows:
                return _fail(f"任务 {task.task_id} 没有结论 {args.claim}")
        views = [_claim_view(ws, task, c) for c in rows]
        if args.json:
            print(json.dumps({"task_id": task.task_id,
                              "task_version": ws.store.tasks.version(task.task_id),
                              "claims": views}, ensure_ascii=False, indent=2,
                             default=str))
        else:
            print(f"任务 {task.task_id} 版本 v{ws.store.tasks.version(task.task_id)}，"
                  f"结论 {len(views)} 条")
            for v in views:
                print("-" * 78)
                print(_claim_human(v))
        return EXIT_OK
    finally:
        ws.close()


def _serve(args) -> int:
    """统一启动入口：与 `python -m finrisk.web` 同一份实现。"""
    from .web.__main__ import main as web_main

    argv = ["--db", args.db, "--out", args.out, "--host", args.host,
            "--port", str(args.port), "--period", args.period,
            "--reviewer", args.reviewer, "--sources", args.sources,
            "--corpus-manifest", args.corpus_manifest]
    if args.mode:
        argv += ["--mode", args.mode]
    if args.label:
        argv += ["--label", args.label]
    if args.open:
        argv.append("--open")
    for sample in args.sample:
        argv += ["--sample", sample]
    return web_main(argv)


def _reports(args) -> int:
    from .api import report_rows

    ws = _workspace(args)
    try:
        task = _resolve_task(ws, args)
        out = report_rows(ws, task)
        if args.json:
            print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
        else:
            if not out:
                print("（还没有导出产物）")
            for r in out:
                print(f"{r['snapshot_id']} {r['kind']:<7} v{r['task_version']} "
                      f"{r['digest'][:8]} 状态={r['status']} 现在={r['current']} "
                      f"资格={r['qualification']}（{r['workspace_mode']}）")
                print(f"   文件：{r['file'] or '（未落文件）'}")
                print(f"   判定：{r['why']}")
        return EXIT_OK
    finally:
        ws.close()


# --------------------------------------------------------------------------- #
# 写操作
# --------------------------------------------------------------------------- #
def _fact_confirm(args) -> int:
    from . import actions
    from .errors import InvalidInput
    ws = _workspace(args)
    try:
        task = _resolve_task(ws, args)
        payload = actions.confirm_fact(
            ws, task_id=task.task_id, fact_id=args.fact, revision_no=args.revision,
            expect_version=args.expect_version, reviewer=args.reviewer,
            confirmation=args.confirm)
        _emit(payload, as_json=args.json, human=lambda p: (
            f"已确认 {p['fact_id']} r{p['revision_no']} → {p['confirmation']}"
            f"（任务版本 v{p['task_version']}；reviewer={p['reviewer']} 仅为审计标签）\n"
            f"  {p['note']}"))
        if payload["confirmation"] is None:                  # pragma: no cover
            raise InvalidInput("确认后没有有效修订")
        return EXIT_OK
    finally:
        ws.close()


def _fact_revise(args) -> int:
    from . import actions
    ws = _workspace(args)
    try:
        task = _resolve_task(ws, args)
        payload = actions.revise_fact(
            ws, task_id=task.task_id, fact_id=args.fact, revision_no=args.revision,
            value=args.value, kind=args.kind, reason=args.reason, note=args.note,
            expect_version=args.expect_version, reviewer=args.reviewer,
            idem_key=args.idem_key)
        if payload["kind"] == "assumption":
            _emit(payload, as_json=args.json, human=lambda p: (
                f"已记录假设 {p['assumption_id']}：{p['base_value']} → "
                f"{p['assumed_value']}（披露事实未改动，假设不参与正式导出）"))
            return EXIT_OK
        _emit(payload, as_json=args.json, human=lambda p: (
            f"已追加修订 r{p['revision_no']} = {p['value']}（原文仍为 {p['raw_value_str']}）\n"
            f"  失效计算 {len(p['invalidated_calcs'])} 个，失效复核 "
            f"{len(p['stale_reviews'])} 条\n"
            + (f"  标记：{p['flags']}（{p['note']}）\n" if p["flags"] else "")))
        return EXIT_OK
    finally:
        ws.close()


def _fact_reject(args) -> int:
    from . import actions
    ws = _workspace(args)
    try:
        task = _resolve_task(ws, args)
        payload = actions.reject_fact(
            ws, task_id=task.task_id, fact_id=args.fact, revision_no=args.revision,
            reason=args.reason, expect_version=args.expect_version,
            reviewer=args.reviewer)
        _emit(payload, as_json=args.json, human=lambda p: (
            f"已拒绝 {p['fact_id']} r{p['revision_no']}（理由：{p['reason']}）\n"
            f"  {p['note']}"))
        return EXIT_OK
    finally:
        ws.close()


def _recalc(args) -> int:
    from . import actions
    ws = _workspace(args)
    try:
        task = _resolve_task(ws, args)
        payload = actions.recalc(ws, task_id=task.task_id)
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        else:
            print(f"任务 {task.task_id} 版本 v{payload['task_version']}；{payload['strategy']}")
            for o in payload["calculations"]:
                print(f"  {o['code']:<10}{o['status']:<14}{str(o['result']):>16}  {o['detail']}")
            print("-" * 78)
            for c in payload["claims"]:
                print(f"  结论 [{c['metric_code']}] {c['claim_id']} "
                      f"复核状态={c['review_state']}")
                print(f"    {c['text']}")
            for note in payload["notes"]:
                print(f"  未生成：{note}")
            for chk in payload["disclosure_checks"]:
                print(f"  [{'✓' if chk['ok'] else '✗'}] {chk['name']}：{chk['detail']}")
            print("重算成功不代表复核通过：请用 review 重新作出决定。")
        return EXIT_OK
    finally:
        ws.close()


def _review(args) -> int:
    from . import actions
    from .errors import BasisConflict, IdempotencyConflict, VersionConflict
    ws = _workspace(args)
    try:
        task = _resolve_task(ws, args)
        if not args.expect_basis:
            return _fail("必须用 --expect-basis 提交你实际看到的依据摘要"
                         "（先运行 claims 查看），避免把决定记到没看过的内容上")
        payload = actions.review_claim(
            ws, task_id=task.task_id, claim_id=args.claim, decision=args.decision,
            expect_version=args.expect_version, expect_basis=args.expect_basis,
            reviewer=args.reviewer, note=args.note, idem_key=args.idem_key,
            source=args.source)
        _emit(payload, as_json=args.json, human=lambda p: (
            f"{'重放' if p['replayed'] else '已记录'}：{p['claim_id']} → {p['decision']}"
            f"（事件 {p['review_id']} #{p['seq']}，来源 {p['source']}，"
            f"reviewer={p['reviewer']}）\n"
            f"  线索状态 {p['review_state']}；任务版本 v{p['task_version']}"))
        return EXIT_OK
    except VersionConflict as exc:
        return _fail(f"版本冲突：{exc}", EXIT_CONFLICT)
    except BasisConflict as exc:
        return _fail(f"依据冲突：{exc}", EXIT_CONFLICT)
    except IdempotencyConflict as exc:
        return _fail(f"幂等冲突：{exc}", EXIT_CONFLICT)
    finally:
        ws.close()


def _preview(args) -> int:
    """只读预览：给出本次导出会纳入/排除什么，以及绑定用的摘要与版本。"""
    from . import api
    ws = _workspace(args)
    try:
        task = _resolve_task(ws, args)
        payload = api.export_preview(ws, task, args.kind)
        if args.json_only:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return EXIT_OK
        print(f"预览：{payload['qualification']}（{payload['workspace_mode']} 工作区）")
        print(f"  纳入 {len(payload['included'])} 条，排除 {len(payload['excluded'])} 条")
        for row in payload["excluded"]:
            print(f"  [排除] {row['claim_id']}（{row.get('metric_code')}）："
                  f"{'；'.join(row['reasons'])}")
        print(f"  预览摘要：{payload['digest']}")
        print(f"  任务版本：{payload['task_version']}")
        print("  导出时请带上这两个值；期间任何状态变化都会被拒绝。")
        return EXIT_OK
    finally:
        ws.close()


def _export(args) -> int:
    from . import actions
    from .errors import ExportConflict, InvalidInput
    from .report import PreviewBinding
    ws = _workspace(args)
    try:
        task = _resolve_task(ws, args)
        if args.commit_snapshot:
            try:
                payload = actions.commit_snapshot(
                    ws, task_id=task.task_id, snapshot_id=args.commit_snapshot,
                    out_dir=args.out)
            except ExportConflict as exc:
                return _fail(f"导出冲突：{exc}", EXIT_EXPORT)
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return EXIT_OK

        if args.kind == "formal":
            from .gates import publish_reasons
            for claim in ws.store.claims.list(task.task_id):
                reasons = publish_reasons(ws.store, claim)
                if reasons:
                    print(f"[排除] {claim.claim_id}（{claim.metric_code}）：{'；'.join(reasons)}",
                          file=sys.stderr)

        # 入口约束：没有"用户看过的预览"就不导出，不用当前状态补一份。
        preview = PreviewBinding.parse(args.expect_digest, args.expect_version,
                                       source="cli")
        payload = actions.export_report(
            ws, task_id=task.task_id, kind=args.kind, out_dir=args.out,
            preview=preview, prepare_only=args.prepare_only)
        if args.prepare_only:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return EXIT_OK
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"{payload['qualification']}：{payload['markdown']}")
            print(f"  快照 {payload['snapshot_id']} v{payload['task_version']} "
                  f"{payload['digest'][:8]}")
            print(f"  纳入 {payload['included']} 条，排除 {payload['excluded']} 条")
            if payload["review_sources"]:
                print(f"  复核来源：{', '.join(payload['review_sources'])}"
                      + ("（含测试事件，不构成真实人工验收）"
                         if "test" in payload["review_sources"] else ""))
            print(f"  证据索引：{payload['json']}")
        return EXIT_OK
    except ExportConflict as exc:
        return _fail(f"导出冲突：{exc}", EXIT_EXPORT)
    except InvalidInput as exc:
        return _fail(f"参数或状态不合法：{exc}")
    finally:
        ws.close()


# --------------------------------------------------------------------------- #
# 兼容旧入口：probe / smoke / manifest / initdb
# --------------------------------------------------------------------------- #
def _sources_fetch(args) -> int:
    """N2 受控下载：已知 URL → 验证 → 缓存。**不是**公告自动搜索。"""
    from .errors import InvalidInput
    from .sources import SourceCache
    metadata = {k: getattr(args, k) for k in
                ("publisher", "title", "announcement_id", "disclosure_date",
                 "subject", "period")}
    try:
        result = SourceCache(args.cache).fetch(
            args.url, metadata=metadata, timeout=args.timeout,
            max_bytes=args.max_bytes, force=args.force)
    except InvalidInput as exc:
        return _fail(f"来源获取失败：{exc}")
    payload = {"cached": result.cached, "file": str(result.file_path),
               **result.record.as_dict()}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        r = result.record
        print(f"{'回读缓存' if result.cached else '新取得'}：v{r.version} "
              f"{r.verify_status} sha256={r.sha256[:16]}…")
        print(f"  URL：{r.original_url}")
        print(f"  文件：{result.file_path}（{r.file_size} 字节，"
              f"{r.page_count or '?'} 页）")
        for n in r.notes:
            print(f"  [注] {n}")
    return EXIT_OK


def _sources_list(args) -> int:
    from .sources import SourceCache
    cache = SourceCache(args.cache)
    if args.url:
        versions = cache.history(args.url)
        rows = [r.as_dict() for r in versions]
    else:
        rows = []
        for p in sorted(cache.records_dir.glob("*.json")):
            data = json.loads(p.read_text(encoding="utf-8"))
            last = data["versions"][-1]
            rows.append({"url_key": data["url_key"], "versions": len(data["versions"]),
                         **{k: last[k] for k in
                            ("sha256", "verify_status", "version", "fetched_at",
                             "title", "announcement_id", "file_size")}})
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        for r in rows:
            print(f"v{r.get('version')} {r.get('verify_status')} "
                  f"{(r.get('sha256') or '')[:16]}… {r.get('url_key', '')}")
            if r.get("title"):
                print(f"   {r['title']}")
    return EXIT_OK


def _source_register(args) -> int:
    from . import actions
    from .errors import InvalidInput
    ws = _workspace(args)
    try:
        task = _resolve_task(ws, args)
        payload = actions.register_cached_source(ws, task_id=task.task_id,
                                                 url=args.url, cache_dir=args.cache)
        print(json.dumps(payload, ensure_ascii=False, indent=2)
              if args.json else
              f"已登记 {payload['doc_id']}（reused={payload['reused']}，"
              f"来源 v{payload['source_version']}）")
        return EXIT_OK
    except InvalidInput as exc:
        return _fail(f"登记失败：{exc}")
    finally:
        ws.close()


def _smoke() -> int:
    """用冻结夹具把"事实 → 计算 → 结论 → 复核 → 导出"跑一遍。

    它**不是**产品验收：夹具是人工核过的值，复核事件标为 `test`（来源自检），
    因此结果只能说明领域/计算/事务/门禁串起来能用。
    """
    import shutil
    import tempfile

    from .build import ROOT
    from .domain import ClaimRef
    from .enums import (Adjustment, Basis, ClaimType, Confirmation, PeriodType, RefKind,
                        ReviewDecision, ReviewSource, SupportStatus, UnitCode)
    from .numrefs import classify_numbers
    from .service import FactRef, Workspace

    fixture = ROOT / "tests" / "fixtures" / "sample_601328_2026q3.json"
    if not fixture.exists():
        print(f"缺少夹具：{fixture}", file=sys.stderr)
        return 2

    data = json.loads(fixture.read_text(encoding="utf-8"))
    tmp = Path(tempfile.mkdtemp(prefix="finrisk-smoke-"))
    checks: list[tuple[str, bool, str]] = []

    try:
        ws = Workspace(tmp / "finrisk.db", requested_mode="drill")
        try:
            task = ws.new_task(seed="smoke")
            doc = ws.add_document(task, file_sha256=data["source"]["file_sha256"],
                                  page_count=data["source"]["page_count"],
                                  source_url=data["source"]["url"],
                                  announcement_id=data["source"]["announcement_id"])
            facts = {}
            for f in data["facts"]:
                ev = ws.add_evidence(task, doc, page=f["page"], quote=f["quote"],
                                     section_title=f["label"],
                                     locator_hint=f["column_label"])
                key = ws.fact_key(
                    task, field_code=f["field_code"],
                    period_start=date.fromisoformat(f["period_start"]),
                    period_end=date.fromisoformat(f["period_end"]),
                    period_type=PeriodType(f["period_type"]),
                    unit_code=UnitCode(f["unit_code"]),
                    basis=Basis(f["basis"]),
                    adjustment=Adjustment.NOT_APPLICABLE)
                facts[f["id"]] = ws.put_fact(
                    task, key, value=Decimal(f["value"]), doc=doc, evidence=ev,
                    column_label=f["column_label"], raw_value_str=f["raw_value_str"],
                    raw_text=f["quote"], confirmation=Confirmation.CONFIRMED_HUMAN)

            plan = {
                "SPEC-001": {"ocf": "ocf_ytd_2026", "profit": "profit_ytd_2026"},
                "SPEC-002A": {"profit": "profit_ytd_2026",
                              "profit_deducted": "profit_deducted_ytd_2026"},
                "SPEC-002B": {"profit": "profit_ytd_2026",
                              "profit_deducted": "profit_deducted_ytd_2026"},
                "SPEC-003": {"end": "assets_end_2026", "begin": "assets_begin_2026"},
                "SPEC-004": {"current": "revenue_ytd_2026",
                             "prior_direct": "revenue_ytd_2025",
                             "disclosed_yoy": "revenue_yoy_disclosed"},
                "SPEC-005": {"current": "revenue_ytd_2026",
                             "disclosed_yoy": "revenue_yoy_disclosed"},
            }
            calcs = {}
            print(f"库：{tmp / 'finrisk.db'}（演练工作区；复核来源 test，产物只能作为演练样例）")
            print(f"{'spec':<10}{'status':<16}{'result':>16}{'expect':>16}")
            print("-" * 62)
            for code, roles in plan.items():
                calc = ws.run_calc(task, code,
                                   {r: FactRef.of(facts[fid]) for r, fid in roles.items()})
                calcs[code] = calc
                want = _EXPECT[code]
                ok = str(calc.result) == want
                checks.append((f"{code} 结果", ok, f"{calc.result} vs {want}"))
                print(f"{code:<10}{calc.status.value:<16}{str(calc.result):>16}{want:>16}")

            from .calc.engine import judge_within_bound
            derived, direct = calcs["SPEC-005"], facts["revenue_ytd_2025"].normalized_value
            checks.append(("反推值仅作估计", derived.tolerance.get("is_estimate") is True, ""))
            checks.append(("反推值落在传播容差内", judge_within_bound(derived, direct) is True,
                           f"差 {abs(derived.result - direct)}"))
            checks.append(("同比优先用直接披露", calcs["SPEC-004"].tolerance.get("uses")
                           == "prior_direct", ""))

            text = "经营现金流为净利润的 2.8633 倍，资产总额较年初增长 5.9665%"
            claim = ws.add_claim(
                task, text=text, claim_type=ClaimType.NUMERIC,
                refs=(ClaimRef(kind=RefKind.CALC, ref_id=calcs["SPEC-001"].calc_id),
                      ClaimRef(kind=RefKind.CALC, ref_id=calcs["SPEC-003"].calc_id)),
                support=SupportStatus.SUPPORTED)
            scan = classify_numbers(text, allowed_values={calcs["SPEC-001"].result,
                                                          calcs["SPEC-003"].result})
            checks.append(("正文数字均可溯源", scan.ok, str(scan.unsourced)))

            before = ws.export_decision(task)
            checks.append(("未复核不导出", before.included == (), f"included={before.included}"))
            ws.review_claim(task, claim, decision=ReviewDecision.ACCEPT, reviewer="smoke",
                            source=ReviewSource.TEST.value)
            after = ws.export_decision(task)
            checks.append(("复核后可导出", after.allowed and after.included
                           == (claim.claim_id,),
                           f"gaps={[g['kind'] for g in after.gaps]}"))

            ws.revise_fact(task, facts["profit_ytd_2026"], new_value=Decimal("74262"),
                           reason="smoke 复核确认",
                           expected_version=ws.store.tasks.version(task.task_id))
            checks.append(("改版后旧计算失效",
                           ws.store.calcs.get(task.task_id,
                                              calcs["SPEC-001"].calc_id).invalidated is True, ""))

            print("-" * 62)
            bad = [c for c in checks if not c[1]]
            for name, ok, detail in checks:
                print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
                      + (f"  ({detail})" if detail else ""))
            print("-" * 62)
            print(f"结论：{len(checks) - len(bad)}/{len(checks)} 通过"
                  "（自检，不含真实人工复核）")
            return 0 if not bad else 1
        finally:
            ws.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


_EXPECT = {
    "SPEC-001": "2.8633",      # 经营现金流 / 净利润
    "SPEC-002A": "296.00",     # 净利润 − 扣非净利润
    "SPEC-002B": "0.3986",     # 差额占比 %
    "SPEC-003": "5.9665",      # 总资产较年初增长 %
    "SPEC-004": "8.0182",      # 收入同比（用直接披露的上年同期）
    "SPEC-005": "199641.73",   # 用披露比例反推上年同期
}


def _initdb(args) -> int:
    from .store.db import Store
    store = Store(args.path, mode=args.mode)
    tables = [r["name"] for r in store.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    print(json.dumps({"db": str(store.path), "schema": store.schema_version,
                      "mode": store.mode, "mode_origin": store.mode_origin,
                      "tables": tables}, ensure_ascii=False, indent=2))
    store.close()
    return EXIT_OK


# --------------------------------------------------------------------------- #
# 参数解析
# --------------------------------------------------------------------------- #
# --------------------------------------------------------------------------- #
# 语料构建 / 校验 / 发布 / 健康（Phase 3C §二–§五）
# --------------------------------------------------------------------------- #
def _corpus_build(args) -> int:
    from .corpus import load_manifest
    from .sources import SourceCache
    from . import devcorpus as dc

    cache = SourceCache(args.cache) if args.cache else None
    manifest = load_manifest(Path(args.manifest), cache=cache)
    out, bm, version_dir = dc.build_and_publish(
        manifest, cache, Path(args.out),
        split_target=args.split_target,
        require_within_root=Path(args.root) if args.root else Path.cwd())
    rep = dc.verify_index(out, manifest,
                         expected_index_sha256=json.loads(
                             Path(bm).read_text(encoding="utf-8")).get("index_sha256"),
                         expected_chunk_count=rep_chunks(bm),
                         expected_corpus=manifest)
    print(json.dumps({
        "index": str(out), "manifest": str(bm), "version_dir": str(version_dir),
        "corpus_id": manifest.corpus_id, "corpus_version": manifest.version,
        "chunk_count": rep.chunk_count,
        "verify_passed": rep.passed, "errors": rep.errors,
    }, ensure_ascii=False, indent=2))
    return EXIT_OK if rep.passed else EXIT_DOMAIN


def rep_chunks(manifest_path: Path) -> int:
    try:
        return int(json.loads(Path(manifest_path).read_text(encoding="utf-8"))["chunk_count"])
    except (OSError, KeyError, json.JSONDecodeError):
        return -1


def _corpus_verify(args) -> int:
    from .corpus import load_manifest
    from .sources import SourceCache
    from . import devcorpus as dc

    cache = SourceCache(args.cache) if args.cache else None
    manifest = load_manifest(Path(args.manifest), cache=cache)
    rep = dc.verify_index(args.index, manifest, expected_corpus=manifest)
    print(json.dumps(rep.as_dict(), ensure_ascii=False, indent=2))
    return EXIT_OK if rep.passed else EXIT_DOMAIN


def _corpus_health(args) -> int:
    from .corpus import load_manifest
    from . import devcorpus as dc

    path = dc.resolve_index_path(
        explicit=args.index, env_value=os.environ.get("KB_SEARCH_CHUNKS"),
        default=args.default, project_root=Path(args.root) if args.root else None)
    bm_path = Path(str(path)).with_suffix(".manifest.json")
    receipt = dc.retrieval_receipt_path(path)
    expected_corpus = None
    if args.manifest:
        try:
            expected_corpus = load_manifest(Path(args.manifest), cache=None)
        except Exception as exc:                              # noqa: BLE001
            # 显式传了 --manifest 却加载失败＝corpus 身份校验失效，不能再返回
            # EXIT_OK 给一个失真的健康结论（fail-open）。如实报错并给出非零退出。
            print(json.dumps({
                "contract": "corpus-health-v1",
                "status": "manifest_unreadable",
                "manifest": str(args.manifest),
                "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                "note": "显式传入的清单无法读取，拒绝给出可能失真的健康结论",
            }, ensure_ascii=False, indent=2))
            return EXIT_DOMAIN
    h = dc.check_health(path, build_manifest_path=bm_path,
                        retrieval_receipt=receipt, expected_corpus=expected_corpus)
    print(json.dumps(h.as_dict(), ensure_ascii=False, indent=2))
    return EXIT_OK


def _corpus_retrieve(args) -> int:
    """候选检索入口：真实清单 + 隔离索引 → 候选 search 子进程 → 共用校验。"""
    from .sources import SourceCache
    from . import devretrieval as dr

    index = (args.index or os.environ.get("KB_SEARCH_CHUNKS")
             or "var/candidate/isolated-index/chunks.json")
    cache = SourceCache(args.cache) if args.cache else None
    run = dr.run_candidate_retrieval(
        args.query, manifest_path=args.manifest, index_path=index,
        search_script=args.script, cache=cache, top_k=args.top_k,
        write_receipt=not args.no_receipt)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(run.as_dict(), ensure_ascii=False, indent=2),
                                  encoding="utf-8")
        print(f"检索证据已写入：{args.out}")
    else:
        summary = {
            "run_id": run.run_id, "query": run.query,
            "returncode": run.returncode, "parse_ok": run.parse_ok,
            "manifest_sha256": run.manifest_sha256,
            "index_sha256": run.index_sha256,
            "accepted_count": len(run.accepted),
            "rejected_count": len(run.rejected),
            "errors": run.errors,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        for a in run.accepted:
            print(f"  [候选] {a['doc_key']} {a['chunk_id']} p{a['page']} "
                  f"score={a['score']} :: {a['snippet'][:50]}")
        for r in run.rejected:
            print(f"  [拒绝] {r.get('reason')} :: {r.get('source_file')}")
    return EXIT_OK if run.accepted else EXIT_DOMAIN


def _research_view(args) -> int:
    from . import api
    if not Path(args.db).is_file():
        return _fail("任务库不存在；未创建新库")
    with _workspace(args) as ws:
        task = ws.store.tasks.get(args.task)
        _emit(api.research_view(ws, task), as_json=args.json)
    return EXIT_OK


def _research_operation(args) -> int:
    from .research_actions import execute
    body = json.loads(Path(args.input).read_text(encoding="utf-8-sig"))
    with _workspace(args) as ws:
        _emit(execute(ws, args.operation, body), as_json=True)
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="finrisk", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("eval", help="从指定本地评测记录生成只读 JSON")
    s.add_argument("--call-log", action="append", type=Path, default=[])
    s.add_argument("--draft-dir", action="append", type=Path, default=[])
    s.add_argument("--db", action="append", type=Path, default=[],
                   help="只读核对 SQLite 审计与工具执行覆盖量")
    s.add_argument("--intent-records", type=Path,
                   help="含独立真值和完整观察记录的 JSON 文件")
    s.set_defaults(func=_evaluation)

    s = sub.add_parser("probe", help="运行时探针")
    s.set_defaults(func=lambda a: (print(json.dumps(probe(), ensure_ascii=False, indent=2)),
                                   EXIT_OK)[1])

    s = sub.add_parser("smoke", help="样例闭环自检（临时库，跑完即删；不含真实人工复核）")
    s.set_defaults(func=lambda a: _smoke())

    s = sub.add_parser("manifest", help="写构建清单（--check 只校验当前树，不写文件）")
    s.add_argument("path", nargs="?", default="build_manifest.json")
    s.add_argument("--check", action="store_true",
                   help="只比对清单与当前源码树；漂移时返回非零，不修改任何文件")
    s.set_defaults(func=_manifest)

    s = sub.add_parser("initdb", help="初始化数据库并打印表清单")
    s.add_argument("path", nargs="?", default="var/finrisk.db")
    s.add_argument("--mode", choices=("normal", "drill"), default=None,
                   help="工作区模式（仅建库时生效）")
    s.set_defaults(func=_initdb)

    def add_db(sp):
        sp.add_argument("--db", default="var/finrisk.db", help="SQLite 路径")
        sp.add_argument("--json", action="store_true", help="输出机器可读 JSON")

    s = sub.add_parser("research-view", help="只读投研上下文、文档身份与比较；不自动计算或调用模型")
    add_db(s)
    s.add_argument("--task", required=True)
    s.set_defaults(func=_research_view)

    s = sub.add_parser("research", help="执行有版本约束的投研操作")
    add_db(s)
    s.add_argument("operation", choices=("create", "import", "calculate", "review-explanation"))
    s.add_argument("--input", required=True, help="UTF-8 JSON 请求文件；PDF 为 base64，不接受服务端任意路径")
    s.set_defaults(func=_research_operation)

    s = sub.add_parser("extract", help="本地 PDF 抽取 → 落库 → 计算 → 待复核草稿")
    s.add_argument("pdf")
    add_db(s)
    s.add_argument("--out", default="var/out", help="产物目录")
    s.add_argument("--seed", default="phase2b", help="任务种子（决定 task_id）")
    s.add_argument("--task", default=None, help="对既有任务重新抽取")
    s.add_argument("--mode", choices=("normal", "drill"), default=None,
                   help="仅在建库时生效：normal=正常工作区，drill=演练工作区。"
                        "已存在的库以库内登记为准，传入不一致会拒绝")
    s.add_argument("--no-rule-confirm", action="store_true",
                   help="规则检查不通过时不置 confirmed_rule（默认通过才确认）")
    s.set_defaults(func=_extract)

    s = sub.add_parser("tasks", help="列出任务与复核进度")
    add_db(s)
    s.set_defaults(func=_tasks)

    s = sub.add_parser("facts", help="查看事实与证据（只读）")
    add_db(s)
    s.add_argument("--task", default=None)
    s.add_argument("--fact", default=None, help="只看某条事实（FCT-…）")
    s.set_defaults(func=_facts)

    s = sub.add_parser("fact-confirm", help="人工确认某条修订")
    add_db(s)
    s.add_argument("--task", default=None)
    s.add_argument("--fact", required=True)
    s.add_argument("--revision", type=int, required=True)
    s.add_argument("--confirm", choices=("human", "rule"), default="human")
    s.add_argument("--expect-version", type=int, required=True)
    s.add_argument("--reviewer", default="local-operator")
    s.set_defaults(func=_fact_confirm)

    s = sub.add_parser("fact-revise", help="人工修改某条事实（追加修订，不覆盖原文）")
    add_db(s)
    s.add_argument("--task", default=None)
    s.add_argument("--fact", required=True)
    s.add_argument("--revision", type=int, required=True)
    s.add_argument("--value", required=True)
    s.add_argument("--reason", required=True)
    s.add_argument("--kind", choices=("correction", "assumption", "override"),
                   default="correction")
    s.add_argument("--note", default=None)
    s.add_argument("--expect-version", type=int, required=True)
    s.add_argument("--reviewer", default="local-operator")
    s.add_argument("--idem-key", default=None)
    s.set_defaults(func=_fact_revise)

    s = sub.add_parser("fact-reject", help="人工拒绝某条修订（保留理由与历史）")
    add_db(s)
    s.add_argument("--task", default=None)
    s.add_argument("--fact", required=True)
    s.add_argument("--revision", type=int, required=True)
    s.add_argument("--reason", required=True)
    s.add_argument("--expect-version", type=int, required=True)
    s.add_argument("--reviewer", default="local-operator")
    s.set_defaults(func=_fact_reject)

    s = sub.add_parser("recalc", help="按当前有效事实重算（不重新解析 PDF）")
    add_db(s)
    s.add_argument("--task", default=None)
    s.set_defaults(func=_recalc)

    s = sub.add_parser("claims", help="查看结论、计算、输入修订与证据")
    add_db(s)
    s.add_argument("--task", default=None)
    s.add_argument("--claim", default=None)
    s.set_defaults(func=_claims)

    s = sub.add_parser("review", help="对结论作出接受 / 存疑 / 驳回")
    add_db(s)
    s.add_argument("--task", default=None)
    s.add_argument("--claim", required=True)
    s.add_argument("--decision", choices=("accept", "question", "reject"), required=True)
    s.add_argument("--expect-version", type=int, required=True)
    s.add_argument("--expect-basis", required=True)
    s.add_argument("--reviewer", default="local-operator")
    s.add_argument("--note", default=None)
    s.add_argument("--idem-key", default=None)
    s.add_argument("--source", choices=("human", "test"), default="human",
                   help="事件来源；自动化脚本必须用 test，不得冒称人工")
    s.set_defaults(func=_review)

    s = sub.add_parser("preview", help="查看某次导出的预览（只读）：纳入/排除范围与摘要")
    add_db(s)
    s.add_argument("--task", default=None)
    s.add_argument("--kind", choices=("draft", "formal"), default="formal")
    s.add_argument("--json-only", action="store_true")
    s.set_defaults(func=_preview)

    s = sub.add_parser("export", help="导出草稿或正式报告（必须提交预览摘要与版本）")
    add_db(s)
    s.add_argument("--task", default=None)
    s.add_argument("--kind", choices=("draft", "formal"), default="formal")
    s.add_argument("--out", default="var/reports")
    s.add_argument("--prepare-only", action="store_true", help="只冻结快照，不落文件")
    s.add_argument("--commit-snapshot", default=None, help="提交先前冻结的快照")
    s.add_argument("--expect-digest", default=None,
                   help="必填（--commit-snapshot 除外）：你在 preview 里看到的摘要；"
                        "缺失或与当前不一致一律拒绝")
    s.add_argument("--expect-version", type=int, default=None,
                   help="必填（--commit-snapshot 除外）：预览时的任务版本")
    s.set_defaults(func=_export)

    s = sub.add_parser("serve", help="启动本地 T6 工作台（只监听回环地址）")
    s.add_argument("--db", default="var/workbench.db")
    s.add_argument("--out", default="var/reports")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--mode", choices=("normal", "drill"), default=None,
                   help="仅建库时生效；已存在的库以库内登记为准")
    s.add_argument("--sample", action="append", default=[], metavar="PDF")
    s.add_argument("--period", default="2026-01-01:2026-09-30")
    s.add_argument("--label", default="")
    s.add_argument("--reviewer", default="local-user")
    s.add_argument("--sources", default="var/sources",
                   help="来源缓存目录（只读展示；空字符串关闭）")
    s.add_argument("--corpus-manifest", default="docs/corpus_manifest.json",
                   help="语料清单路径（只读展示；空字符串关闭）")
    s.add_argument("--open", action="store_true", help="启动后打开浏览器")
    s.set_defaults(func=_serve)

    s = sub.add_parser("reports", help="查看历史产物及其当前是否仍有效")
    add_db(s)
    s.add_argument("--task", default=None)
    s.set_defaults(func=_reports)

    s = sub.add_parser("sources-fetch",
                       help="受控下载一条已知公告来源进缓存（N2；不做自动搜索）")
    s.add_argument("url")
    s.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    s.add_argument("--cache", default="var/sources", help="来源缓存目录")
    s.add_argument("--publisher", default=None, help="发布主体（未给则记未核实）")
    s.add_argument("--title", default=None)
    s.add_argument("--announcement-id", default=None, help="公告 ID")
    s.add_argument("--disclosure-date", default=None, help="披露日期 YYYY-MM-DD")
    s.add_argument("--subject", default=None, help="报告主体（公司）")
    s.add_argument("--period", default=None, help="报告期间，如 2026Q3")
    s.add_argument("--force", action="store_true",
                   help="重新下载；内容变化会新增版本，不覆盖旧字节")
    s.add_argument("--timeout", type=float, default=30.0)
    s.add_argument("--max-bytes", type=int, default=64 * 1024 * 1024)
    s.set_defaults(func=_sources_fetch)

    s = sub.add_parser("sources-list", help="列出来源缓存记录（只读）")
    s.add_argument("--cache", default="var/sources")
    s.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    s.add_argument("--url", default=None, help="只看某个 URL 的全部版本")
    s.set_defaults(func=_sources_list)

    s = sub.add_parser("source-register",
                       help="把缓存中已验证的来源登记为任务文档")
    add_db(s)
    s.add_argument("url")
    s.add_argument("--task", default=None)
    s.add_argument("--cache", default="var/sources")
    s.set_defaults(func=_source_register)

    # ---- 语料构建 / 校验 / 发布 / 健康 / 候选检索（Phase 3C.1 §二–§四 + §一）----
    s = sub.add_parser("corpus-build",
                       help="从语料清单 + 来源缓存（已核字节）构建隔离索引并版本化发布"
                            "（先临时构建+校验，两份文件成功才切换活动版本；失败保留旧版）")
    s.add_argument("--manifest", default="docs/corpus_manifest.json")
    s.add_argument("--cache", default="var/sources")
    s.add_argument("--out", default="var/candidate/isolated-index/chunks.json",
                   help="规范（canonical）索引路径；实际版本存于同目录 .versions/")
    s.add_argument("--root", default=None,
                   help="把 --out 限制在该项目根内（防止覆盖共享索引）")
    s.add_argument("--split-target", type=int, default=1200)
    s.set_defaults(func=_corpus_build)

    s = sub.add_parser("corpus-verify", help="校验已有隔离索引（结构/归属/覆盖/邻接/哈希/页码/身份）")
    s.add_argument("--index", required=True)
    s.add_argument("--manifest", default="docs/corpus_manifest.json")
    s.add_argument("--cache", default="var/sources")
    s.set_defaults(func=_corpus_verify)

    s = sub.add_parser("corpus-health",
                       help="索引健康（绑定当前版本）：存在/可读/结构检查/真实检索成功")
    s.add_argument("--index", default=None, help="显式索引路径（优先）")
    s.add_argument("--default", default="var/candidate/isolated-index/chunks.json",
                   help="默认索引路径（缺失即缺失，不静默回退共享索引）")
    s.add_argument("--manifest", default="docs/corpus_manifest.json",
                   help="用于把健康状态与当前语料身份/版本绑定的来源清单")
    s.add_argument("--root", default=None)
    s.set_defaults(func=_corpus_health)

    s = sub.add_parser("corpus-retrieve",
                       help="候选检索入口：真实清单+隔离索引→候选 search 子进程→共用校验"
                            "（落盘完整证据：命令/返回码/stdout/stderr/哈希/接受拒绝原因）")
    s.add_argument("query", help="检索词")
    s.add_argument("--index", default=None, help="隔离索引路径（优先于 KB_SEARCH_CHUNKS 与默认）")
    s.add_argument("--manifest", default="docs/corpus_manifest.json")
    s.add_argument("--script", default="var/candidate/search_docs.py",
                   help="候选检索脚本（本项目候选副本，非外部共享原脚本）")
    s.add_argument("--cache", default="var/sources")
    s.add_argument("--top-k", type=int, default=5)
    s.add_argument("--out", default=None, help="把完整检索证据写 JSON（不填则打印摘要）")
    s.add_argument("--no-receipt", action="store_true",
                   help="不写检索回执（默认会写结构化回执供健康检查绑定版本）")
    s.set_defaults(func=_corpus_retrieve)

    # ---- Phase 4A / F5-N5：解释草稿（真实调用未就绪时如实显示失败/未生成）----
    s = sub.add_parser("explain-generate",
                       help="为当前任务生成 N5 解释草稿（模型不可用则记录失败，不冒充生成）")
    add_db(s)
    s.add_argument("--task", default=None)
    s.add_argument("--focus", default="", help="关注指标，逗号分隔；留空用任务自带关注点")
    s.add_argument("--scope", default=None,
                   help="对象范围：all 或 refs:<fact_id>[,<fact_id>...]；留空按整任务材料派发"
                        "（焦点不等于派发范围）；显式范围未通过代码校验时拒绝派发，不回退整任务")
    s.set_defaults(func=_explain_generate)   # --json 由 add_db 提供

    s = sub.add_parser("assistant-run", help="按任务分派Jev/DeepSeek/HY4，仅查看或生成待复核草稿")
    add_db(s)
    s.add_argument("--task", default=None)
    s.add_argument("--mode", choices=("auto", "daily", "deep"), default="auto")
    s.add_argument("--utterance", default="")
    s.add_argument("--scope", default=None,
                   help="结构化对象范围：all 或 refs:<fact_id>[,<fact_id>...]；"
                        "显式模式默认 all（整任务按钮），自动模式由Jev受限判断后代码校验")
    s.set_defaults(func=_assistant_run)

    s = sub.add_parser("explain-list", help="查看任务的解释草稿及各自显示状态")
    add_db(s)
    s.add_argument("--task", default=None)
    s.set_defaults(func=_explain_list)

    s = sub.add_parser("explain-view", help="查看某份草稿的依据、缺口、失败原因与调用记录")
    add_db(s)
    s.add_argument("--draft", required=True)
    s.set_defaults(func=_explain_view)

    s = sub.add_parser("explain-review", help="人工复核草稿（绑定依据，不自动产生发布资格）")
    add_db(s)
    s.add_argument("--draft", required=True)
    s.add_argument("--decision", choices=("accept", "question", "reject"), required=True)
    s.add_argument("--expect-basis", required=True, help="你看到的草稿 basis_hash")
    s.add_argument("--reviewer", default="local-operator")
    s.add_argument("--allow-withheld", action="store_true",
                   help="仅在明确知情、接受「已扣留不可绑定叙述」时显式确认")
    s.add_argument("--allow-partial", action="store_true",
                   help="明确仅接受校验通过的保留条目，不接受已隔离条目")
    s.add_argument("--expect-assertions", default="", help="当前草稿的逐断言审阅指纹")
    s.add_argument("--assertion-reviews", type=json.loads, help="断言 ID 到人工判定的 JSON 对象")
    s.set_defaults(func=_explain_review)

    s = sub.add_parser("explain-assertion-advice",
                       help="显式请求 Jev 逐断言受限语义建议（独立保存，不写人审记录）")
    add_db(s)
    s.add_argument("--draft", required=True)
    s.add_argument("--task", default=None)
    s.add_argument("--expect-assertions", required=True,
                   help="当前草稿的逐断言审阅指纹（explain-view 的 assertion_review.binding）")
    s.set_defaults(func=_explain_assertion_advice)

    # ---- Phase 4E：意图真实入口与受控模型探针（只读建议，不改正式状态）----
    s = sub.add_parser("intent-decide",
                       help="只读意图判断：最小上下文 → Jev 受限判断 → 建议/澄清")
    add_db(s)
    s.add_argument("--task", required=True)
    s.add_argument("--utterance", required=True, help="用户原话（服务端脱敏后发送）")
    s.add_argument("--allowed", default="",
                   help="允许能力，逗号分隔（留空用只读能力默认集）")
    s.set_defaults(func=_intent_decide)

    s = sub.add_parser("model-check",
                       help="只读角色配置与协议就绪状态（外发 0 次）")
    add_db(s)
    s.add_argument("--role", required=True, choices=("jev", "deepseek", "hy4"))
    s.set_defaults(func=_model_check)

    s = sub.add_parser("model-probe",
                       help="受控联调探针：默认只读；--live 显式触发且走服务端门禁")
    add_db(s)
    s.add_argument("--role", required=True, choices=("jev", "deepseek", "hy4"))
    s.add_argument("--task", default=None)
    s.add_argument("--live", action="store_true",
                   help="显式触发真实受控联调（需服务端 env 确认与预算）")
    s.add_argument("--utterance", default="", help="live 探针的输入句（Jev）")
    s.set_defaults(func=_model_probe)

    s = sub.add_parser("ontology",
                       help="财报域本体：统计 / 术语归一 / 表述一致性 / 任务关系图（只读）")
    add_db(s)
    s.add_argument("--stats", action="store_true", help="打印本体与词表统计")
    s.add_argument("--terms", default=None, help="对一句话做指标归一与歧义提示")
    s.add_argument("--consistency", action="append", default=None,
                   help="给多句话做术语一致性检查（可重复）")
    s.add_argument("--task", default=None, help="按任务构图（关系图）")
    s.add_argument("--describe", default=None, help="描述图中某个节点（配合 --task）")
    s.add_argument("--export", choices=("catalog", "jsonld", "ttl"), default=None,
                   help="导出本体目录或任务关系图")
    s.set_defaults(func=_ontology)

    s = sub.add_parser("dialogue",
                       help="多轮上下文重放：只看代码如何继承/覆盖/澄清（不调用模型）")
    s.add_argument("--script", required=True,
                   help="JSON 脚本文件路径，或内联 JSON 数组")
    s.add_argument("--task", default=None, help="会话初始 task_id")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=_dialogue_replay)

    s = sub.add_parser("wealth-review",
                       help="第三类业务：产品要素 + 适当性核对（确定性判定，不调用模型）")
    s.add_argument("--product", default=None,
                   help="产品要素 JSON 文件路径；省略则用内置样例")
    s.add_argument("--investor", default=None,
                   help="投资者画像 JSON 文件路径；省略则只做产品侧核对")
    s.add_argument("--demo", action="store_true", help="使用内置样例（含投资者画像）")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=_wealth_review)

    s = sub.add_parser("evidence",
                       help="检索取证：本地知识库（默认）+ 公开网页（--web，外发且计费未观测）")
    s.add_argument("--query", required=True, help="检索词（1–200 字符）")
    s.add_argument("--k", type=int, default=5, help="每条通道返回条数（1–20）")
    s.add_argument("--web", action="store_true", help="同时调用外网检索（真实外发请求）")
    s.add_argument("--index", default=None, help="隔离索引路径；省略用内置开发索引")
    s.add_argument("--script", default=None, help="检索脚本路径；省略用内置候选脚本")
    s.add_argument("--receipt", default=None, help="把整次取证的信封写到该文件")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=_evidence)

    s = sub.add_parser("answer",
                       help="有据回答：先检索、再只搬原文作答；每个数字都能翻回片段")
    s.add_argument("--question", required=True, help="问题（1–500 字符）")
    s.add_argument("--entity", default="", help="已确定的主体；给了就要求片段里出现它")
    s.add_argument("--k", type=int, default=4, help="每条通道取几条片段（1–20）")
    s.add_argument("--web", action="store_true", help="同时查外网（真实外发请求）")
    s.add_argument("--receipt", default=None, help="把整份答复写到该文件")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=_answer)

    s = sub.add_parser("deliver",
                       help="交付物生成：写文件，必须先过签署闸门并显式 --confirm")
    s.add_argument("--review", required=True, help="结构化核对结果 JSON 文件")
    s.add_argument("--out", required=True, help="输出目录")
    s.add_argument("--kind", default="draft", choices=("draft", "formal"))
    s.add_argument("--reviewer", required=True, help="确认人（占位词会被拒）")
    s.add_argument("--signed-at", required=True, help="签署时间（ISO 8601）")
    s.add_argument("--note", default="", help="备注")
    s.add_argument("--confirm", action="store_true",
                   help="确认执行写操作；不加只做预览，不落盘")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=_deliver)

    s = sub.add_parser("dialogue-quality",
                       help="多轮对话回答质量：按场景真跑并逐条判定（规则检查，不是评分）")
    s.add_argument("--scenario", default="all", help="场景编号，或 all")
    s.add_argument("--web", action="store_true", help="作答时同时查外网")
    s.add_argument("--receipt", default=None, help="把逐轮判定写到该文件")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=_dialogue_quality)
    return p


# --------------------------------------------------------------------------- #
# Phase 4A / F5-N5：解释草稿入口（与本地工作台共用 actions.generate_explanation）
# --------------------------------------------------------------------------- #
def _explain_generate(args) -> int:
    from . import actions
    ws = _workspace(args)
    try:
        task = _resolve_task(ws, args)
        focus = tuple(x.strip() for x in (args.focus or "").split(",") if x.strip())
        scope = None
        if getattr(args, "scope", None):
            # 与自动入口共用同一套代码校验；解析不出可用范围时，
            # 由 prepare_generate 在派发前拒绝（不回退整任务）。
            from .assistance import explicit_scope_for
            scope = explicit_scope_for(ws, task, args.scope)
        view = actions.generate_explanation(ws, task_id=task.task_id,
                                            focus=focus, scope=scope)
        if args.json:
            _emit(view, as_json=True)
        else:
            print(f"[{view['display_kind']}] 草稿 {view['draft_id']} · "
                  f"status={view['status']} · mode={view['model_mode']}")
            if view.get("failure"):
                print(f"失败/未生成原因：{json.dumps(view['failure'], ensure_ascii=False)}")
            print(f"缺口 {len(view.get('gaps', []))} 项：")
            for g in view.get("gaps", []):
                print(f"  - {g}")
            print("提示：解释草稿不改变事实、计算、复核决定或发布资格。")
        return EXIT_OK
    finally:
        ws.close()


def _ontology(args) -> int:
    """本体入口：只读，不写库、不调用模型。"""
    from .ontology import (ONTOLOGY, build_graph, describe, dumps_ontology,
                           find_ambiguous, find_metrics, graph_ttl,
                           consistency_report, terms_stats)

    if args.stats:
        payload = {"ontology": ONTOLOGY.stats(), "terms": terms_stats()}
        if args.json:
            _emit(payload, as_json=True)
        else:
            o, t = payload["ontology"], payload["terms"]
            print(f"本体 {o['version']}（{o['contract']}）fingerprint={o['fingerprint']}")
            print(f"  类 {o['concepts']} 个（抽象 {o['abstract_concepts']}）"
                  f"· 关系 {o['object_properties']} 条 · 数据属性 {o['data_properties']} 个")
            print(f"指标词表 {t['metrics']} 个指标 / {t['surfaces']} 种写法"
                  f"（别名 {t['aliases']}），歧义短词 {t['ambiguous_terms']} 个")
            print("边界：手工小本体，未登记术语一律 unknown；不产生事实、不计算数值。")
        return EXIT_OK

    if args.terms:
        hits = find_metrics(args.terms)
        ambs = find_ambiguous(args.terms)
        payload = {"text": args.terms,
                   "metrics": [h.as_dict() for h in hits],
                   "ambiguous": [a.as_dict() for a in ambs]}
        if args.json:
            _emit(payload, as_json=True)
        else:
            print(f"输入：{args.terms}")
            for h in hits:
                print(f"  归一 → {h.metric.label}（{h.metric.code}，"
                      f"原写法「{h.surface}」，按 {h.matched_by} 命中）")
            for a in ambs:
                print(f"  歧义 → 「{a.surface}」候选："
                      f"{'、'.join(a.as_dict()['labels'])}（不替你选）")
            if not hits and not ambs:
                print("  未识别：没有命中任何已登记指标（不猜最近的词）")
        return EXIT_OK

    if args.consistency:
        report = consistency_report(args.consistency)
        if args.json:
            _emit(report, as_json=True)
        else:
            for row in report["rows"]:
                print(f"  {row['metrics'] or '（无）'}  ←  {row['text']}")
            print(f"收敛：{report['converged']}；共同指标：{report['common_metrics']}"
                  f"；全部指标：{report['all_metrics']}")
            print("说明：只判术语层是否收敛，不判数值与结论对错。")
        return EXIT_OK

    if args.export == "catalog":
        text = dumps_ontology()
        print(text)
        return EXIT_OK

    # 以下都需要任务
    from .ontology.exports import graph_jsonld

    ws = _workspace(args)
    try:
        task = _resolve_task(ws, args)
        docs = ws.store.documents.list(task.task_id)
        evds = ws.store.evidence.list(task.task_id)
        facts = []
        for fid in ws.store.facts.list_facts(task.task_id):
            rev = ws.store.facts.effective(task.task_id, fid)
            if rev is None:
                continue
            key = ws.store.facts.key_of(task.task_id, fid)
            facts.append({"fact_id": fid, "key": key, "normalized_value":
                          rev.normalized_value, "unit_code": rev.unit_code,
                          "currency": rev.currency, "raw_value_str": rev.raw_value_str,
                          "doc_id": rev.doc_id, "evidence_id": rev.evidence_id,
                          "derived_from_calc": rev.derived_from_calc})
        graph = build_graph(task=task, documents=docs, evidences=evds,
                            facts=facts, calculations=ws.store.calcs.list(task.task_id),
                            claims=ws.store.claims.list(task.task_id))

        if args.export == "ttl":
            print(graph_ttl(graph))
            return EXIT_OK
        if args.export == "jsonld":
            _emit(graph_jsonld(graph), as_json=True)
            return EXIT_OK
        if args.describe:
            payload = describe(graph, args.describe)
            if args.json:
                _emit(payload, as_json=True)
            else:
                if not payload["found"]:
                    print(f"图里没有节点 {args.describe}")
                    return EXIT_DOMAIN
                print(f"{payload['node_id']} 是「{payload['type']}」")
                for k, v in payload["attributes"].items():
                    print(f"  属性 {k} = {v}")
                for r in payload["relations"]:
                    print(f"  --{r['relation']}--> {r['target']}")
                for r in payload["referenced_by"]:
                    print(f"  <--{r['relation']}-- {r['source']}")
                print(payload["explain"])
            return EXIT_OK

        problems = graph.validate()
        payload = {**graph.as_dict(), "validation": list(problems)}
        if args.json:
            _emit(payload, as_json=True)
        else:
            print(f"任务 {task.task_id} 关系图：{len(graph.nodes)} 个对象 / "
                  f"{len(graph.edges)} 条关系（本体 {graph.ontology_version} "
                  f"fingerprint={graph.ontology_fingerprint}）")
            if problems:
                print(f"校验发现 {len(problems)} 个问题：")
                for p in problems:
                    print(f"  - {p}")
            else:
                print("校验：全部关系的域/值域与基数约束均符合本体。")
            unr = graph.unregistered_metrics()
            if unr:
                print(f"未登记指标（不并入任何已登记指标）：{list(unr)}")
            print("说明：图只表达已登记的关系，不做推断；相邻不等于因果。")
        return EXIT_OK if not problems else EXIT_DOMAIN
    finally:
        ws.close()


def _dialogue_replay(args) -> int:
    """多轮上下文重放：纯内存，不写库、不调用模型。"""
    from .capability.dialogue import replay

    raw = args.script
    path = Path(raw)
    try:
        if path.exists():
            script = json.loads(path.read_text(encoding="utf-8"))
        else:
            script = json.loads(raw)
    except (OSError, json.JSONDecodeError) as exc:
        return _fail(f"脚本无法解析：{exc}", EXIT_USAGE)
    if isinstance(script, dict) and "script" in script:
        script = script["script"]
    if not isinstance(script, list):
        return _fail("脚本必须是 JSON 数组（每项 {utterance, slots}）", EXIT_USAGE)

    out = replay(script, task_id=args.task)
    if args.json:
        _emit(out, as_json=True)
    else:
        for row in out["turns"]:
            clar = row.get("clarification") or {}
            tail = ""
            if row["action"] in ("clarify", "empty_input"):
                tail = f"  问：{clar.get('question', '')}"
            print(f"T{row['seq']} [{row['action']}] 生效={row['effective']}"
                  f"{('  变更=' + str(row['changed'])) if row['changed'] else ''}{tail}")
        print(f"\n{out['stats']['turns']} 轮；动作分布 {out['stats']['actions']}")
        carry = out["carry_over"]
        print("长记忆锚点：" + (carry["text"] if carry
                              else "未生成（语境不完整，残缺语境不写入长记忆）"))
    return EXIT_OK


def _wealth_review(args) -> int:
    """第三类业务的成品入口：产品要素 + 适当性。纯确定性，不调模型、不读库。"""
    from .wealth import review
    from .wealth.samples import NOTE, SAMPLE_INVESTOR, SAMPLE_PRODUCT

    def _load(raw: str | None) -> dict | None:
        if not raw:
            return None
        path = Path(raw)
        try:
            text = path.read_text(encoding="utf-8") if path.exists() else raw
        except OSError as exc:
            raise ValueError(f"无法读取 {raw}：{exc}") from exc
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("要素与画像必须是 JSON 对象")
        return data

    try:
        product = _load(args.product)
        investor = _load(args.investor)
    except (ValueError, json.JSONDecodeError) as exc:
        return _fail(f"输入无法解析：{exc}", EXIT_USAGE)

    if product is None:
        product = SAMPLE_PRODUCT
        print(f"# {NOTE}")
        if investor is None:
            investor = SAMPLE_INVESTOR

    result = review(product, investor)
    payload = result.as_dict()
    if args.json:
        _emit(payload, as_json=True)
    else:
        ident = payload["identity"]
        print(f"产品：{ident['full_name'] or '（无全称）'}  "
              f"[{ident['product_code'] or '无代码'}]  {ident['product_type_label']}  "
              f"{ident['risk_rating']}")
        print(f"结论：{result.headline()}（verdict={payload['verdict']}）")
        rows = (payload["identity_findings"] + payload["elements"]["findings"])
        if rows:
            for f in rows:
                print(f"  [{f['level']:5}] {f['code']}  {f['message']}")
        else:
            print("  要素检查：未发现问题")
        print(f"适当性：{result.suitability.one_line()}")
        if result.suitability.gaps:
            for g in result.suitability.gaps:
                print(f"  缺口：{g}")
        print("边界：")
        for b in payload["boundary"]:
            print(f"  - {b}")
    return EXIT_OK if payload["verdict"] == "passed" else EXIT_DOMAIN


def _evidence(args) -> int:
    """检索取证入口：本地知识库 + （可选）公开网页，两条通道分开报状态。

    这里刻意不做"合并成一个结果数"：本地跑失败与外网跑失败是两件事，
    合起来报会让人以为一键就有结果。
    """
    import os
    from dataclasses import replace

    from .evidence import build_registry, default_index, gather
    from .skills.retrieval import CorpusIndex

    try:
        if args.index:
            base = default_index(Path(__file__).resolve().parents[2])
            index = CorpusIndex(
                index_path=Path(args.index),
                script=Path(args.script) if args.script else base.script,
                manifest_path=Path(args.index).with_suffix(".manifest.json"),
            )
        else:
            index = default_index(Path(__file__).resolve().parents[2])
            if args.script:
                index = replace(index, script=Path(args.script))
        client = None
        if args.web:
            from .websearch import DeepSeekSearchClient, SearchConfig
            # --web 是显式动作：明确把开关打开，并把凭据来源固定到当前环境，
            # 不去猜 Windows 凭据库（那边没有就会变成"听起来能跑但没跑"）。
            cfg = SearchConfig(enabled=True, credential_source="env")
            os.environ.setdefault("FINRISK_WEBSEARCH_CREDENTIAL_SOURCE", "env")
            client = DeepSeekSearchClient(cfg)
        reg, binding = build_registry(index=index, client=client)
        bundle = gather(reg, args.query, limit=args.k, include_web=bool(args.web))
    except (ValueError, OSError) as exc:
        return _fail(f"检索请求无效：{exc}", EXIT_USAGE)
    payload = bundle.as_dict()
    payload["binding"] = binding
    if args.receipt:
        target = Path(args.receipt)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
                          encoding="utf-8")
    if args.json:
        _emit(payload, as_json=True)
    else:
        print(f"检索词：{payload['query']}   通道状态：{payload['status']}")
        for src in payload["sources"]:
            head = f"[{src['label']}] {src['status']}  命中 {src['count']}"
            if src["detail"].get("elapsed_ms") is not None:
                head += f"  {src['detail']['elapsed_ms']}ms"
            print(head)
            if src["reason"]:
                print(f"  原因：{src['reason']}")
            for hit in src["hits"]:
                if src["name"] == "local":
                    where = f"{hit['document_title']} {hit['section']}"
                    print(f"  - {where}  score={hit['score']}")
                    print(f"    {hit['snippet'][:100].replace(chr(10), ' ')}…")
                else:
                    print(f"  - {hit['title']}（{hit['site'] or '未知站点'}）")
                    print(f"    {hit['url']}")
                    print(f"    {hit['snippet'][:100]}")
        print(f"说明：{payload['note']}")
    return EXIT_OK if payload["status"] == "ok" else EXIT_DOMAIN


def _retrieval_registry(*, web: bool = False):
    """建一个绑好检索通道的注册表。`web=True` 才构造外网客户端（显式出网）。"""
    import os

    from .evidence import build_registry, default_index

    client = None
    if web:
        from .websearch import DeepSeekSearchClient, SearchConfig
        os.environ.setdefault("FINRISK_WEBSEARCH_CREDENTIAL_SOURCE", "env")
        client = DeepSeekSearchClient(SearchConfig(enabled=True, credential_source="env"))
    return build_registry(index=default_index(Path(__file__).resolve().parents[2]),
                          client=client)


def _answer(args) -> int:
    """有据回答：检索 → 只搬原文 → 逐数字审计。"""
    from .evidence import gather
    from .grounded import compose

    if not str(args.question or "").strip():
        return _fail("问题不能为空", EXIT_USAGE)
    try:
        reg, binding = _retrieval_registry(web=bool(args.web))
        bundle = gather(reg, args.question, limit=args.k, include_web=bool(args.web))
        answer = compose(args.question, bundle, limit=args.k,
                         expect_entity=args.entity)
    except (ValueError, OSError) as exc:
        return _fail(f"回答请求无效：{exc}", EXIT_USAGE)
    payload = {**answer.as_dict(), "binding": binding}
    if args.receipt:
        target = Path(args.receipt)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
                          encoding="utf-8")
    if args.json:
        _emit(payload, as_json=True)
    else:
        print(answer.as_text())
        print("")
        print(f"状态：{answer.status}   作答方式：{answer.writer}   "
              f"审计：{'通过' if answer.audit.get('ok') else '未通过'}")
    return EXIT_OK if answer.status in ("answered", "partial") else EXIT_DOMAIN


def _deliver(args) -> int:
    """交付：不加 --confirm 只预览；加了才写，写完把摘要与字节数报出来。"""
    from .delivery import DeliveryRefused, to_bundle, write

    source = Path(args.review)
    try:
        review = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return _fail(f"读不到核对结果：{exc}", EXIT_USAGE)
    signoff = {"reviewer": args.reviewer, "decision": "approve",
               "signed_at": args.signed_at, "note": args.note}
    try:
        if not args.confirm:
            payload = to_bundle(review, signoff, kind=args.kind)
            payload["written"] = False
        else:
            payload = {**write(review, signoff, args.out, kind=args.kind), "written": True}
    except DeliveryRefused as exc:
        for reason in exc.reasons:
            print(f"拒绝交付：{reason}", file=sys.stderr)
        return EXIT_DOMAIN
    if args.json:
        _emit(payload, as_json=True)
    else:
        if payload.get("written"):
            for path in payload["paths"]:
                print(f"已写入：{path}（{payload['bytes'][path]} 字节）")
            print(f"摘要：{payload['digest']}")
        else:
            print("预览（未落盘）：")
            print(payload["preview"])
        for warning in payload.get("warnings") or ():
            print(f"提醒：{warning}")
    return EXIT_OK


def _dialogue_quality(args) -> int:
    """多轮质量：真跑场景，逐条判定；不产出总分。"""
    from .capability.dialogue_quality import SCENARIO_IDS
    from .capability.dialogue_run import run_all, run_one

    reg, binding = _retrieval_registry(web=bool(args.web))
    if args.scenario == "all":
        payload = run_all(reg, include_web=bool(args.web))
    elif args.scenario in SCENARIO_IDS:
        payload = run_one(args.scenario, reg, include_web=bool(args.web))
    else:
        return _fail(f"未登记的场景 {args.scenario}；可选 {list(SCENARIO_IDS)} 或 all",
                     EXIT_USAGE)
    payload["binding"] = binding
    if args.receipt:
        target = Path(args.receipt)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
                          encoding="utf-8")
    reports = payload.get("reports") or [payload]
    if args.json:
        _emit(payload, as_json=True)
    else:
        for report in reports:
            print(f"== {report.get('scenario')}  {report.get('verdicts')}")
            for row in report.get("rows") or ():
                failed = [n for n, c in row["checks"].items()
                          if c.get("applicable", True) and not c["ok"]]
                print(f"  第 {row['seq']} 轮 {row['action']} → {row['verdict']}"
                      + (f"  未过：{failed}" if failed else ""))
        if "summary" in payload:
            print(f"\n汇总：{payload['summary']['verdicts']}  共 {payload['summary']['turns']} 轮")
            for name, stat in payload["summary"]["per_check"].items():
                if stat["failed"]:
                    print(f"  {name}：{stat['failed']}/{stat['applicable']} 未过")
            print(f"说明：{payload['summary']['note']}")
    has_bad = any((r.get("verdicts") or {}).get("bad") for r in reports)
    return EXIT_DOMAIN if has_bad else EXIT_OK


def _assistant_run(args) -> int:
    from .assistance import run
    ws = _workspace(args)
    try:
        task = _resolve_task(ws, args)
        result = run(ws, task_id=task.task_id, mode=args.mode,
                     utterance=args.utterance, scope=args.scope)
        _emit(result, as_json=args.json)
        return EXIT_OK
    finally:
        ws.close()


def _explain_list(args) -> int:
    from . import actions
    ws = _workspace(args)
    try:
        task = _resolve_task(ws, args)
        rows = actions.explanation_rows(ws, task.task_id)
        if args.json:
            _emit({"task_id": task.task_id, "explanations": rows}, as_json=True)
        else:
            print(f"任务 {task.task_id} 共 {len(rows)} 份解释草稿")
            for v in rows:
                print(f"  {v['draft_id']}  {v['status']:<10} "
                      f"{v['display_kind']}  复用={v.get('reused')}")
        return EXIT_OK
    finally:
        ws.close()


def _explain_view(args) -> int:
    from . import actions
    ws = _workspace(args)
    try:
        view = actions.explanation_view(ws, draft_id=args.draft)
        _emit(view, as_json=True)
        return EXIT_OK
    finally:
        ws.close()


def _explain_review(args) -> int:
    from . import actions
    ws = _workspace(args)
    try:
        view = actions.review_explanation(
            ws, draft_id=args.draft, decision=args.decision,
            reviewer=args.reviewer, expect_basis=args.expect_basis,
            allow_withheld=args.allow_withheld, allow_partial=args.allow_partial,
            assertion_reviews=args.assertion_reviews,
            expect_assertions=args.expect_assertions)
        _emit(view, as_json=True)
        return EXIT_OK
    finally:
        ws.close()


def _explain_assertion_advice(args) -> int:
    """显式命令：普通 explain-view / model-check 不会到达这里。"""
    from . import actions
    ws = _workspace(args)
    try:
        payload = actions.request_assertion_advice(
            ws, draft_id=args.draft, task_id=args.task,
            expect_assertions=args.expect_assertions)
        _emit(payload, as_json=True)
        return EXIT_OK
    finally:
        ws.close()


# --------------------------------------------------------------------------- #
# Phase 4E：意图判断 / 模型检查 / 受控探针（与 HTTP 共用 actions 服务）
# --------------------------------------------------------------------------- #
def _intent_decide(args) -> int:
    from . import actions
    ws = _workspace(args)
    try:
        task = _resolve_task(ws, args)
        allowed = tuple(x.strip() for x in (args.allowed or "").split(",")
                        if x.strip()) or None
        payload = actions.decide_intent(ws, task_id=task.task_id,
                                        utterance=args.utterance,
                                        allowed=allowed)
        if args.json:
            _emit(payload, as_json=True)
        else:
            print(f"[{payload['status']}] advisory={payload['advisory']} · "
                  f"mode={payload['mode']} · {payload['model_identity']}")
            d = payload["decision"]
            print(f"unknown={d['unknown']} 需澄清={d['needs_clarification']} "
                  f"混合={d['mixed']}")
            for c in d["candidates"]:
                print(f"  候选: {c['kind']}（能力 {c['capability']}）note={c['note']}")
            print(f"审计指纹: {payload['context_fingerprint'][:16]}…；"
                  f"上下文形态: {payload['context_shape']}")
            print("提示：只读建议，不修改事实、计算、复核记录或发布资格。")
        return EXIT_OK
    finally:
        ws.close()


def _model_check(args) -> int:
    from . import actions
    ws = _workspace(args)
    try:
        payload = actions.model_check(ws, role=args.role)
        _emit(payload, as_json=True)
        return EXIT_OK
    finally:
        ws.close()


def _model_probe(args) -> int:
    from . import actions
    ws = _workspace(args)
    try:
        task_id = None
        if args.task:
            task = _resolve_task(ws, args)
            task_id = task.task_id
        payload = actions.model_probe(ws, role=args.role, task_id=task_id,
                                      live=bool(args.live),
                                      utterance=args.utterance or "")
        _emit(payload, as_json=True)
        return EXIT_OK
    finally:
        ws.close()


def _evaluation(args) -> int:
    from .eval_report import build_report
    _emit(build_report(args.call_log, args.draft_dir, args.intent_records, args.db), as_json=True)
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    except SystemExit as exc:            # argparse 用它表达"用法错误"或 -h
        return int(exc.code or 0)
    if not args.cmd:
        parser.print_help()
        return EXIT_OK
    from .errors import FinRiskError
    try:
        return int(args.func(args) or 0)
    except FinRiskError as exc:
        return _fail(f"{type(exc).__name__}: {exc}")
    except KeyError as exc:
        return _fail(f"找不到对象：{exc}")
    except Exception as exc:                          # noqa: BLE001 - 入口统一报错
        return _fail(f"执行失败：{type(exc).__name__}: {exc}", 1)


if __name__ == "__main__":
    raise SystemExit(main())
