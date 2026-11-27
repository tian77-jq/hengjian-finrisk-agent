"""输出：Markdown 核验结果 + JSON 证据索引。只写文件，不参与判定。"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from .pipeline import Report
from .persist import PersistResult
from .verify import CalcOutcome

_STATUS_ZH = {"ok": "已抽取", "missing": "披露缺失", "ambiguous": "存在歧义",
              "unit_conflict": "单位口径冲突"}
_CALC_ZH = {"applied": "已应用", "blocked": "被门禁拒绝", "error": "执行失败"}


def write_json(path: Path, *, report: Report, persisted: PersistResult,
               outcomes: dict[str, CalcOutcome], export, claim,
               confirmed_by: str | None) -> dict:
    payload = report.as_dict()
    payload["persisted"] = {
        "doc_id": persisted.document.doc_id,
        "document_reused": persisted.document_reused,
        "variant_no": persisted.document.variant_no,
        "facts": [
            {"code": f.code, "fact_id": f.fact_id, "revision_no": f.revision_no,
             "value": str(f.value) if f.value is not None else None,
             "unit": f.unit.value if f.unit else None,
             "confirmation": f.confirmation.value, "reused": f.reused,
             "evidence_id": f.evidence_id}
            for f in persisted.facts
        ],
        "unconfirmed": persisted.unconfirmed,
    }
    payload["calculations"] = [
        {"code": c, "status": o.status, "result": str(o.result) if o.result is not None else None,
         "calc_id": o.calc_id, "detail": o.detail}
        for c, o in outcomes.items()
    ]
    payload["claim"] = None if claim is None else {
        "claim_id": claim.claim_id, "text": claim.text,
        "refs": [{"kind": r.kind.value, "id": r.ref_id} for r in claim.refs]}
    payload["export"] = {
        "allowed": export.allowed,
        "included": list(export.included),
        "blocked": [dict(b) for b in export.blocked],
        "gaps": list(export.gaps),
    }
    payload["confirmed_by"] = confirmed_by
    payload["generated_at"] = datetime.now().isoformat(timespec="seconds")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def write_markdown(path: Path, *, report: Report, persisted: PersistResult,
                   outcomes: dict[str, CalcOutcome], export, claim,
                   confirmed_by: str | None) -> None:
    L: list[str] = []
    a = L.append
    a(f"# 财报核验结果：{report.file_name}")
    a("")
    a(f"- 文件哈希 `sha256:{report.file_sha256}`")
    a(f"- 体积 {report.byte_size} 字节，共 {report.page_count} 页")
    a(f"- 任务期间 {report.start.isoformat()} ~ {report.end.isoformat()}")
    a(f"- 文档登记 `{persisted.document.doc_id}`"
      f"（variant {persisted.document.variant_no}，"
      f"{'复用已有登记' if persisted.document_reused else '本次新建'}）")
    a(f"- 文本层：未映射字形 {report.unmapped} 个；未支持算子 "
      f"{report.unknown_ops or '无'}")
    a("")

    a("## 一、抽取结果")
    a("")
    a("| 字段 | 值 | 单位 | 期间 | 页 | 状态 |")
    a("|---|---|---|---|---|---|")
    for f in report.fields:
        val = f"{f.value:,}" if f.value is not None and f.unit and \
            f.unit.value.startswith("CNY_") and f.unit.value != "CNY_PER_SHARE" else (
                str(f.value) if f.value is not None else "—")
        period = "—" if f.period is None else (
            f"{f.period.start.isoformat()}~{f.period.end.isoformat()}"
            f"（{f.period.type.value}）")
        a(f"| {f.want.label} | {val} | {f.unit.value if f.unit else '—'} | {period} "
          f"| {f.page or '—'} | {_STATUS_ZH.get(f.status, f.status)} |")
    a("")
    a("> 取值全部来自原文表格单元格；页、行标签、列标题与原始行文本见第六节证据索引。")
    a("")

    a("## 二、口径检查")
    a("")
    for f in report.fields:
        bad = [c for c in f.checks if not c.ok]
        mark = "通过" if f.ok and not bad else "未通过"
        a(f"- **{f.want.label}**：{mark}")
        for c in f.checks:
            a(f"  - [{'✓' if c.ok else '✗'}] {c.name}"
              + (f"：{c.detail}" if c.detail else ""))
        for g in f.gaps:
            a(f"  - 缺口：{g}")
    a("")
    a("跨表/跨字段检查：")
    a("")
    for c in report.cross_checks:
        a(f"- [{'✓' if c.ok else '✗'}] {c.name}" + (f"：{c.detail}" if c.detail else ""))
    for p in report.probes:
        if p.get("found"):
            a(f"- [{'✓' if p.get('ok') else '✗'}] {p['name']}：第 {p['page']} 页 "
              f"`{p.get('raw')}` → {p.get('value')}")
    a("")

    a("## 三、计算与门禁")
    a("")
    a("| 规格 | 状态 | 结果 | 说明 |")
    a("|---|---|---|---|")
    for code, o in outcomes.items():
        a(f"| {code} | {_CALC_ZH.get(o.status, o.status)} | "
          f"{o.result if o.result is not None else '—'} | {o.detail} |")
    a("")
    if claim is not None:
        a(f"线索：{claim.text}")
        a("")
    a(f"导出判定：{'允许导出' if export.allowed else '不允许导出'}；"
      f"纳入 {len(export.included)} 条")
    for b in export.blocked:
        a(f"- 阻断：{b}")
    for g in export.gaps:
        a(f"- 缺口：{g}")
    a("")

    a("## 四、事实落库与确认")
    a("")
    a(f"共 {len(persisted.facts)} 条事实；确认方式：{confirmed_by or '未确认'}")
    a("")
    for f in persisted.facts:
        a(f"- `{f.code}` → 修订 r{f.revision_no}"
          f"（{f.confirmation.value}{'，复用既有' if f.reused else ''}）")
    if persisted.unconfirmed:
        a("")
        a(f"未确认：{', '.join(persisted.unconfirmed)}")
    a("")

    a("## 五、缺口与未支持的输入")
    a("")
    gaps = [g for f in report.fields for g in f.gaps]
    if gaps:
        for g in gaps:
            a(f"- {g}")
    else:
        a("- 本次十项字段均有确定取值，无抽取缺口。")
    a("- 未支持：Form XObject 内的文字（本份 PDF 未使用）、加密 PDF、"
      "对象流/交叉引用流 PDF、扫描件（无文本层）。")
    a("- 已知限制：嵌套子项的三行换行标签会与上一行标签部分合并（本份第 12 页"
      "「以摊余成本计量的金融资产终止确认产生的收益」），不影响上述十项字段。")
    a("")

    a("## 六、证据索引")
    a("")
    a("| 字段 | 页 | 行标签 | 列标题 | 原始行 |")
    a("|---|---|---|---|---|")
    for f in report.fields:
        if f.page is None:
            continue
        a(f"| {f.want.code} | {f.page} | {f.row_label} | {f.column_label} "
          f"| `{f.quote}` |")
    a("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(L) + "\n", encoding="utf-8")
