"""财报线与投研线的确定性执行体（N3/N4/N5/N6 的代码侧）。

为什么这四个执行体此前一直是"契约已登记、执行体未绑定"
------------------------------------------------------
不是没写，而是**写错方向**容易出事。这类节点的诱惑是：调一次模型让它
"核验一下""解释一下""比较一下"，看起来立刻就能跑。但那样做会把三件
本应由代码负责的事交给模型——绑定核验、口径判断、数值搬运。一旦如此，
`publish_eligible`、`evidence_id`、口径三元组就全部失去确定性来源，
前面所有"可核验"都变成模型自述。

所以本模块只做代码能确定性做完的部分，并且**宁缺勿造**：

| 执行体 | 做 | 明确不做 |
|---|---|---|
| `extract_facts` | 从已入库事实里按字段取当前有效修订 + 证据定位 | 不重新解析 PDF、不补缺失值 |
| `verify_claims` | 逐条检查引用是否落在本次事实集合内、单位/期间是否自洽 | 不判断结论对不对、不改 support_status |
| `explain_draft` | 用固定模板把**已有的** calc 结果搬进句子 | 不做任何算术、不写因果推断 |
| `pair_compare` | 两期直接披露值并列，判定口径是否可比 | 不算差额、不算同比（属 N4 计算规格，须走 CalcSpec） |

`pair_compare` 特意不算同比：项目里同比已有 `SPEC-R01` 等注册规格，
在这里另算一套会出现"同一个数两个来源"，比不做更糟。它只回答用户真正
在问的那句"两期数据能对上吗"——能不能对上，取决于口径是否一致。

输入形态
--------
生产入口有workspace+task时读取服务端Selection，不采信客户端金额和引用快照。
纯数据模式保留用于独立处理与测试，但无工作区时不能证明存储计算绑定有效。
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Mapping

EXTRACT_CONTRACT = "skill-fin-extract-v1"
VERIFY_CONTRACT = "skill-fin-verify-v1"
EXPLAIN_CONTRACT = "skill-fin-explain-v1"
COMPARE_CONTRACT = "skill-research-compare-v1"
INTAKE_CONTRACT = "skill-task-intake-v1"
SOURCE_CONTRACT = "skill-source-acquire-v1"
CALC_CONTRACT = "skill-calc-run-v1"

#: 字段名归一：模型/页面可能写中文，库里只存受控 code。
FIELD_ALIASES: dict[str, str] = {
    "营业收入": "revenue", "营业总收入": "revenue", "revenue": "revenue",
    "归母净利润": "net_profit_attributable", "净利润": "net_profit",
    "net_profit": "net_profit",
    "net_profit_attributable": "net_profit_attributable",
    "经营活动产生的现金流量净额": "operating_cash_flow",
    "operating_cash_flow": "operating_cash_flow",
    "总资产": "total_assets", "total_assets": "total_assets",
    "资产负债率": "debt_ratio", "debt_ratio": "debt_ratio",
}


def norm_field(value: object) -> str:
    """把字段名折成受控 code；不认识的原样返回（不猜）。"""
    key = str(value or "").strip()
    return FIELD_ALIASES.get(key, key)


def _wanted(ctx: Mapping[str, object]) -> tuple[str, ...]:
    raw = ctx.get("field_code")
    if raw is None:
        raw = ctx.get("fields")
    if isinstance(raw, str):
        items = [x for x in raw.replace("，", ",").split(",")]
    elif isinstance(raw, (list, tuple)):
        items = [str(x) for x in raw]
    else:
        items = []
    out = [norm_field(x) for x in items if str(x).strip()]
    return tuple(dict.fromkeys(out))


def _facts_from_ctx(ctx: Mapping[str, object]) -> tuple[list[dict], str | None]:
    """取事实集合。返回 (rows, 取数失败原因)。"""
    from .selection import selection_for
    selection = selection_for(ctx)
    if selection is not None:
        return list(selection.facts), None
    given = ctx.get("facts")
    if isinstance(given, (list, tuple)):
        return [dict(r) for r in given if isinstance(r, Mapping)], None
    ws = ctx.get("workspace")
    task = ctx.get("task")
    if ws is None or task is None:
        return [], ("未提供 facts 数组，也未提供 workspace+task："
                    "本执行体不自行去别处找数据")
    from .. import api

    return api.fact_rows(ws, task), None


def _slim_fact(row: Mapping[str, object]) -> dict:
    """只留可核验要素；`history`/`candidates` 这类长尾不进节点输出。"""
    period = row.get("period") or {}
    evidence = row.get("evidence") or {}
    return {
        "fact_id": row.get("fact_id"),
        "field_code": norm_field(row.get("field_code")),
        "entity_id": row.get("entity_id"),
        "basis": row.get("basis"),
        "period": {"start": period.get("start"), "end": period.get("end"),
                   "type": period.get("type")} if isinstance(period, Mapping) else None,
        "unit": row.get("unit"),
        "currency": row.get("currency"),
        "value": row.get("current_value"),
        "confirmation": row.get("current_confirmation"),
        "status": row.get("current_status"),
        "publish_reasons": list(row.get("publish_reasons") or ()),
        "flags": list(row.get("flags") or ()),
        "evidence_id": evidence.get("evidence_id") if isinstance(evidence, Mapping) else None,
        "page": evidence.get("page") if isinstance(evidence, Mapping) else None,
        "quote": evidence.get("quote") if isinstance(evidence, Mapping) else None,
    }


# --------------------------------------------------------------------------- #
# N3：披露数值抽取（读的是**已入库**事实，不重新解析原文）
# --------------------------------------------------------------------------- #
def extract_facts(ctx: Mapping[str, object]) -> dict:
    rows, error = _facts_from_ctx(ctx)
    if error:
        return {"contract": EXTRACT_CONTRACT, "status": "needs_info",
                "facts": [], "evidence_refs": [], "reasons": [error]}

    wanted = _wanted(ctx)
    from .selection import selection_for
    selection = selection_for(ctx)
    if selection is not None:
        wanted = ()  # Already selected once, including necessary dependencies.
    picked = [_slim_fact(r) for r in rows
              if not wanted or norm_field(r.get("field_code")) in wanted]
    missing_value = [f["field_code"] for f in picked if f.get("value") in (None, "")]
    no_evidence = [f["fact_id"] for f in picked if not f.get("evidence_id")]
    found_fields = sorted({str(f["field_code"]) for f in picked})
    absent = [w for w in wanted if w not in found_fields]

    reasons: list[str] = []
    if absent:
        reasons.append(f"未在事实集合中找到字段：{absent}（记缺口，不补造）")
    if missing_value:
        reasons.append(f"字段已登记但没有当前值：{sorted(set(missing_value))}")
    if no_evidence:
        reasons.append(f"{len(no_evidence)} 条事实没有证据定位，无法翻回原文")

    if not picked:
        status = "needs_info"
        reasons.insert(0, "没有取到任何事实：先完成 N2 取数与导入，本步不凭空产生数据")
    elif absent or missing_value or no_evidence:
        status = "partial"
    else:
        status = "ok"

    return {
        "contract": EXTRACT_CONTRACT, "status": status,
        "field_code": list(wanted),
        "facts": picked,
        "evidence_refs": [
            {"fact_id": f["fact_id"], "evidence_id": f["evidence_id"],
             "page": f["page"], "quote": f["quote"], "locator": "fact.evidence"}
            for f in picked if f.get("evidence_id")],
        "counts": {"rows": len(rows), "picked": len(picked),
                   "missing_value": len(missing_value), "no_evidence": len(no_evidence)},
        "reasons": reasons,
        "note": ("只读已入库事实的当前有效修订；不重新解析 PDF、不补缺失值。"
                 "status=partial 表示可用但不完整，不等于通过 N3 质检"),
    }


# --------------------------------------------------------------------------- #
# N4/N6：逐项绑定核验
# --------------------------------------------------------------------------- #
def _dec(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _claims_from_ctx(ctx: Mapping[str, object]) -> tuple[list[dict], str | None]:
    from .selection import selection_for
    selection = selection_for(ctx)
    if selection is not None:
        return list(selection.claims), None
    given = ctx.get("claims")
    if isinstance(given, (list, tuple)):
        return [dict(c) for c in given if isinstance(c, Mapping)], None
    ws = ctx.get("workspace")
    task = ctx.get("task")
    if ws is None or task is None:
        return [], "未提供 claims 数组，也未提供 workspace+task"
    from .. import api

    return api.claim_rows(ws, task), None


def verify_claims(ctx: Mapping[str, object]) -> dict:
    """逐条检查「结论 → 引用」这条边，以及引用之间的口径自洽。

    这里刻意**不判断结论对不对**。一条结论说"收入增长 3%"，本执行体只回答
    "它引用的计算和事实是否都在、单位是否一致"，对错由 N6 的三方核验与
    人工复核负责。把"能对上"说成"是对的"，是所有假阳性里最常见的一种。
    """
    claims, error = _claims_from_ctx(ctx)
    if error:
        return {"contract": VERIFY_CONTRACT, "status": "needs_info",
                "bound_findings": [], "gate_status": "blocked", "reasons": [error]}

    # With a workspace, resolve typed stored references; never compare result
    # units to input units or require both sides of a comparison to be one date.
    ws, task = ctx.get('workspace'), ctx.get('task')
    if ws is not None and task is not None:
        return _verify_stored_claims(ctx, claims)

    # Offline caller-supplied views only prove presence, not stored arithmetic.
    upstream = ctx.get("fin.fact.extract")
    known: set[str] = set()
    fact_index: dict[str, Mapping[str, object]] = {}
    if isinstance(upstream, Mapping):
        for f in upstream.get("facts") or ():
            if isinstance(f, Mapping) and f.get("fact_id"):
                known.add(str(f["fact_id"]))
                fact_index[str(f["fact_id"])] = f

    findings: list[dict] = []
    for claim in claims:
        cid = str(claim.get("claim_id") or "")
        problems: list[str] = []
        unit_set: set[str] = set()
        period_set: set[str] = set()
        fact_refs = [f for f in (claim.get("facts") or ()) if isinstance(f, Mapping)]
        calc_refs = [c for c in (claim.get("calculations") or ()) if isinstance(c, Mapping)]

        if not fact_refs and not calc_refs:
            problems.append("结论没有任何事实或计算引用：未绑定")

        for ref in fact_refs:
            fid = str(ref.get("fact_id") or "")
            if ref.get("missing"):
                problems.append(f"引用的 {fid} 在库中不存在")
                continue
            if isinstance(upstream, Mapping) and fid not in known:
                problems.append(f"引用的 {fid} 不在本次抽取范围：核验范围与结论范围不一致")
            row = fact_index.get(fid) or ref
            if row.get("unit"):
                unit_set.add(str(row["unit"]))
            if _dec(ref.get("value")) is None:
                problems.append(f"{fid} 的引用值为空，无法核对")

        for ref in calc_refs:
            problems.append('计算引用需要工作区与注册规格核验，视图不能冒充受信计算')
            if ref.get("missing"):
                problems.append(f"引用的计算 {ref.get('calc_id')} 不存在")
                continue
            if ref.get("unit"):
                unit_set.add(str(ref["unit"]))
            if ref.get("status") not in (None, "applied"):
                problems.append(f"计算 {ref.get('calc_id')} 状态为 {ref.get('status')}，"
                                "不是已应用结果")
            for inp in ref.get("inputs") or ():
                if isinstance(inp, Mapping) and isinstance(inp.get("period"), list):
                    period_set.add("|".join(str(x) for x in inp["period"]))

        if len(unit_set) > 1:
            problems.append(f"同一条结论引用了多个单位 {sorted(unit_set)}：口径不一致，不折算")
        if len(period_set) > 1:
            problems.append("同一条结论引用了多个期间：" + str(len(period_set)) + " 种，时点不可混用")

        declared = str(claim.get("support_status") or "")
        if declared in ("supported", "supported_candidate") and problems:
            problems.append(f"结论自报 {declared}，但绑定核验未通过：状态与证据矛盾")

        findings.append({
            "claim_id": cid,
            "metric_code": claim.get("metric_code"),
            "declared_support": declared or None,
            "fact_refs": len(fact_refs), "calc_refs": len(calc_refs),
            "bound": not problems,
            "problems": problems,
        })

    unbound = [f["claim_id"] for f in findings if not f["bound"]]
    contradictions = [f["claim_id"] for f in findings
                      if any("状态与证据矛盾" in p for p in f["problems"])]
    if not findings:
        gate = "blocked"
        reasons = ["没有结论可核验：先执行计算与结论生成，本步不凭空造结论"]
    elif contradictions:
        gate = "blocked"
        reasons = [f"{len(contradictions)} 条结论自报已支持但绑定未通过，必须回退"]
    elif unbound:
        gate = "partial"
        reasons = [f"{len(unbound)}/{len(findings)} 条结论存在绑定问题，不能进正式报告"]
    else:
        gate = "pass"
        reasons = []

    return {
        "contract": VERIFY_CONTRACT, "status": "ok" if gate == "pass" else gate,
        "bound_findings": findings,
        "gate_status": gate,
        "counts": {"claims": len(findings), "bound": len(findings) - len(unbound),
                   "unbound": len(unbound), "contradictions": len(contradictions)},
        "reasons": reasons,
        "note": ("只核「结论→引用」这条边与单位/期间自洽；不判断结论对错，"
                 "不改 support_status，不授予发布资格"),
    }


def _verify_stored_claims(ctx, claims):
    from ..errors import FinRiskError
    from ..gates import citation_check, claim_semantic_reasons
    from ..service import FactRef
    from .selection import selection_for
    ws, task = ctx['workspace'], ctx['task']
    selection = selection_for(ctx)
    known = set(selection.metadata['fact_ids'])
    findings = []
    for row in claims:
        problems = []
        try:
            claim = ws.store.claims.get(task.task_id, row['claim_id'])
            problems.extend(f'{f.code}:{f.detail}' for f in citation_check(claim, ws.store))
            problems.extend(claim_semantic_reasons(ws.store, claim))
            for ref in claim.refs:
                if ref.kind.value == 'fact':
                    if ref.ref_id not in known:
                        problems.append(f'引用的 {ref.ref_id} 不在本次选择范围')
                    ws._resolve_input(task, 'binding', FactRef(ref.ref_id, ref.revision_no), historical=False)
                elif ref.kind.value == 'calc':
                    problems.extend(f'计算 {ref.ref_id}: {reason}' for reason in
                                    ws.calculation_binding_reasons(task, ref.ref_id))
        except (KeyError, FinRiskError) as exc:
            problems.append(f'引用或计算不可用: {exc}')
        findings.append({'claim_id': row['claim_id'], 'metric_code': row.get('metric_code'),
                         'declared_support': row.get('support_status'),
                         'fact_refs': len(row['facts']), 'calc_refs': len(row['calculations']),
                         'bound': not problems, 'problems': problems})
    unbound = sum(not f['bound'] for f in findings)
    gate = 'pass' if findings and not unbound else 'blocked'
    return {'contract': VERIFY_CONTRACT, 'status': 'ok' if gate == 'pass' else gate,
            'gate_status': gate, 'bound_findings': findings,
            'binding_level': 'stored_spec_and_revision',
            'counts': {'claims': len(findings), 'bound': len(findings)-unbound,
                       'unbound': unbound, 'contradictions': unbound},
            'reasons': [] if gate == 'pass' else ['当前选择的结论未全部通过引用与计算核验'],
            'note': '只证明引用/算术/类型绑定；语义支持、人工复核和发布资格仍独立'}


# --------------------------------------------------------------------------- #
# N5：确定性解释草稿（不调模型）
# --------------------------------------------------------------------------- #
def explain_draft(ctx: Mapping[str, object]) -> dict:
    """把已算出的结果搬进句子。**模板里没有任何算术**。

    `no_model=True` 是这版草稿的诚实标签：它不是模型写的，所以也不能拿去
    证明"模型解释能力"。要模型版本走 `explain.prepare_generate` 那条链。
    """
    upstream = ctx.get("fin.claim.verify")
    claims, error = _claims_from_ctx(ctx)
    if error:
        return {"contract": EXPLAIN_CONTRACT, "status": "needs_info",
                "draft": [], "reasons": [error]}

    gate = str(upstream.get("gate_status")) if isinstance(upstream, Mapping) else "unknown"
    findings = {}
    if isinstance(upstream, Mapping):
        findings = {str(f.get("claim_id")): f for f in upstream.get("bound_findings") or ()
                    if isinstance(f, Mapping)}

    items: list[dict] = []
    for claim in claims:
        cid = str(claim.get("claim_id") or "")
        metric = str(claim.get("metric_code") or "未命名指标")
        calcs = [c for c in (claim.get("calculations") or ())
                 if isinstance(c, Mapping) and not c.get("missing")]
        if not calcs:
            items.append({"item_id": cid, "metric_code": metric, "skipped": True,
                          "reason": "没有可用计算结果，不生成解释"})
            continue
        calc = calcs[0]
        result = calc.get("result")
        unit = calc.get("unit") or ""
        # 句子只做拼接，不做格式化运算：result 原样来自计算表。
        text = (f"{metric} 的计算结果为 {result}{unit}，"
                f"计算规格 {calc.get('spec')}（{calc.get('spec_version')}），"
                f"公式 {calc.get('formula')}。")
        bound = (findings.get(cid) or {}).get("bound")
        items.append({
            "item_id": cid, "metric_code": metric, "skipped": False,
            "text": text,
            "fact_refs": [str(f.get("fact_id")) for f in (claim.get("facts") or ())
                          if isinstance(f, Mapping)],
            "calc_refs": [str(calc.get("calc_id"))],
            "binding_ok": bound,
            "numeric_source": "calc.result",
        })

    written = [i for i in items if not i["skipped"]]
    status = "ok" if written else "needs_info"
    reasons = [] if written else ["没有任何可引用的计算结果：不生成解释草稿"]
    if gate == "blocked" and written:
        status = "partial"
        reasons.append("上游绑定核验为 blocked：草稿可读但不得进入正式报告")

    return {
        "contract": EXPLAIN_CONTRACT, "status": status,
        "draft": items, "no_model": True,
        "counts": {"items": len(items), "written": len(written),
                   "skipped": len(items) - len(written)},
        "reasons": reasons,
        "note": ("确定性模板草稿：数值原样取自计算表，未调用任何模型；"
                 "它不证明模型解释能力，也不能替代 N5 模型版草稿"),
    }


# --------------------------------------------------------------------------- #
# 投研：两期口径可比性
# --------------------------------------------------------------------------- #
def pair_compare(ctx: Mapping[str, object]) -> dict:
    """两期直接披露值并列，判定**能不能比**。不算差额、不算同比。

    用户问"两期数据能对上吗"，真实答案往往不是"差多少"，而是
    "一期是合并口径、一期是母公司口径"或"一期单位是万元"。这类不一致
    折算一下就"对上"了，但那是造数。所以本执行体的产出是 `comparable`
    与不可比的**具体原因**，差额留给注册过的 CalcSpec。
    """
    ws, task = ctx.get('workspace'), ctx.get('task')
    if ws is not None and task is not None:
        from .. import api
        from ..research_service import document_scope_reasons
        gaps = document_scope_reasons(ws, task)
        if gaps:
            return {'contract': COMPARE_CONTRACT, 'status': 'needs_info',
                    'pairs': [], 'reasons': list(gaps)}
        view = api.research_view(ws, task)
        pairs = []
        for comparison in view['comparisons']:
            pairs.append({'field_code': comparison['metric'],
                          'comparable': comparison['comparability'] == 'comparable',
                          'reason': '；'.join(comparison['reasons']),
                          'current': comparison['current'], 'base': comparison['base']})
        status = 'ok' if pairs and all(p['comparable'] for p in pairs) else 'needs_info'
        return {'contract': COMPARE_CONTRACT, 'status': status, 'pairs': pairs,
                'conflicts': [p for p in pairs if not p['comparable']],
                'counts': {'pairs': len(pairs), 'comparable': sum(p['comparable'] for p in pairs)},
                'reasons': [] if status == 'ok' else ['研究上下文或两期可比事实尚未就绪'],
                'note': '复用服务端ResearchContext与引用裁定；不计算差额或同比'}
    current = ctx.get("current_facts")
    base = ctx.get("base_facts")
    if not isinstance(current, (list, tuple)) or not isinstance(base, (list, tuple)):
        return {"contract": COMPARE_CONTRACT, "status": "needs_info",
                "pairs": [], "reasons": ["需要 current_facts 与 base_facts 两个事实数组；"
                                         "缺任一期就不做比较"]}

    index: dict[str, dict] = {}
    for row in base:
        if isinstance(row, Mapping):
            index[norm_field(row.get("field_code"))] = _slim_fact(row)

    pairs: list[dict] = []
    for row in current:
        if not isinstance(row, Mapping):
            continue
        cur = _slim_fact(row)
        field = str(cur["field_code"])
        prev = index.get(field)
        if prev is None:
            pairs.append({"field_code": field, "comparable": False,
                          "reason": "基期没有同字段披露：不能比", "current": cur})
            continue
        problems: list[str] = []
        if (cur.get("unit") or "") != (prev.get("unit") or ""):
            problems.append(f"单位不同（本期 {cur.get('unit')} / 基期 {prev.get('unit')}），"
                            "不折算")
        if (cur.get("currency") or "") != (prev.get("currency") or ""):
            problems.append(f"币种不同（{cur.get('currency')} / {prev.get('currency')}）")
        if (cur.get("basis") or "") != (prev.get("basis") or ""):
            problems.append(f"合并口径不同（{cur.get('basis')} / {prev.get('basis')}）")
        cur_period = (cur.get("period") or {}).get("end")
        base_period = (prev.get("period") or {}).get("end")
        if cur_period and base_period and cur_period <= base_period:
            problems.append(f"基期 {base_period} 不早于本期 {cur_period}：比较方向不成立")
        for side, item in (("本期", cur), ("基期", prev)):
            if _dec(item.get("value")) is None:
                problems.append(f"{side}没有数值（只有披露口径）")
        pairs.append({
            "field_code": field, "comparable": not problems,
            "reason": "；".join(problems) if problems else "单位/币种/口径/期间一致，可以比",
            "current": {"value": cur.get("value"), "unit": cur.get("unit"),
                        "period": cur_period, "fact_id": cur.get("fact_id")},
            "base": {"value": prev.get("value"), "unit": prev.get("unit"),
                     "period": base_period, "fact_id": prev.get("fact_id")},
        })

    comparable = [p for p in pairs if p["comparable"]]
    if not pairs:
        status = "needs_info"
        reasons = ["本期没有任何事实可用于比较"]
    elif not comparable:
        status = "partial"
        reasons = [f"{len(pairs)} 个字段全部不可比，逐条见 reason"]
    elif len(comparable) < len(pairs):
        status = "partial"
        reasons = [f"{len(pairs) - len(comparable)} 个字段不可比"]
    else:
        status = "ok"
        reasons = []

    return {
        "contract": COMPARE_CONTRACT, "status": status,
        "pairs": pairs,
        "conflicts": [p for p in pairs if not p["comparable"]],
        "counts": {"pairs": len(pairs), "comparable": len(comparable)},
        "reasons": reasons,
        "note": ("只判定两期是否可比并并列原始披露值；差额与同比走注册过的 "
                 "CalcSpec（如 SPEC-R01），本执行体不另算一套"),
    }


# --------------------------------------------------------------------------- #
# N1：输入解析与任务单
# --------------------------------------------------------------------------- #
def task_intake(ctx: Mapping[str, object]) -> dict:
    """校验任务单：代码、期间、报告类型、关注维度是否齐全且互不自相矛盾。

    **不做猜测**。缺主体就报缺主体，期间类型与报告类型对不上就报冲突；
    不会"默认按三季度处理"——那是替用户签字。
    """
    task = ctx.get("task")
    if task is None:
        return {"contract": INTAKE_CONTRACT, "status": "needs_info",
                "task": None, "reasons": ["未提供任务单：N1 必须由调用方给出 "
                                          "listing_code / period / report_type"]}

    def pick(name: str) -> object:
        return task.get(name) if isinstance(task, Mapping) else getattr(task, name, None)

    listing = str(pick("listing_id") or "")
    period_start = pick("period_start")
    period_end = pick("period_end")
    period_type = str(pick("period_type") or "")
    report_type = str(pick("report_type") or "")
    focus = pick("focus") or ()

    problems: list[str] = []
    if not listing:
        problems.append("缺少证券代码/上市地（不猜填主体）")
    if not period_end:
        problems.append("缺少报告期末（期间不能留空）")
    if period_start and period_end and str(period_start) > str(period_end):
        problems.append(f"期间起点 {period_start} 晚于终点 {period_end}")
    if report_type and period_type:
        wants_instant = "INSTANT" in period_type.upper()
        if report_type.endswith("_bs") and not wants_instant:
            problems.append(f"报告类型 {report_type} 是时点报表，但期间类型为 {period_type}")
    if not tuple(focus):
        problems.append("关注维度为空：不知道要核哪些指标")

    return {
        "contract": INTAKE_CONTRACT,
        "status": "needs_info" if problems else "ok",
        "task": {"task_id": pick("task_id"), "listing_id": listing,
                 "period_start": str(period_start) if period_start else None,
                 "period_end": str(period_end) if period_end else None,
                 "period_type": period_type or None,
                 "report_type": report_type or None,
                 "focus": list(focus)},
        "reasons": problems,
        "note": "只校验任务单自身是否完整自洽；不判断主体是否存在、不补默认期间",
    }


# --------------------------------------------------------------------------- #
# N2：取得披露文件与来源元数据
# --------------------------------------------------------------------------- #
_SOURCE_FIELDS = ("source_url", "announcement_id", "disclosure_ts")


def source_acquire(ctx: Mapping[str, object]) -> dict:
    """盘点已取得的披露文件：**有文件不等于来源合规**。

    逐份报三件事：字节身份（sha256）、来源元数据是否齐全、解析状态。
    缺 `announcement_id` 或 `source_url` 的，标 `provenance_incomplete`——
    这种文件可以用于本地开发，但不能写进"来源完整率"。
    """
    docs = ctx.get("documents")
    if not isinstance(docs, (list, tuple)):
        ws = ctx.get("workspace")
        task = ctx.get("task")
        if ws is None or task is None:
            return {"contract": SOURCE_CONTRACT, "status": "needs_info",
                    "documents": [], "reasons": ["未提供 documents 数组，"
                                                 "也未提供 workspace+task"]}
        tid = task.get("task_id") if isinstance(task, Mapping) else task.task_id
        docs = ws.store.documents.list(tid)

    rows: list[dict] = []
    for doc in docs:
        get = (doc.get if isinstance(doc, Mapping)
               else lambda k, d=None, _o=doc: getattr(_o, k, d))
        missing = [f for f in _SOURCE_FIELDS if not get(f)]
        rows.append({
            "doc_id": get("doc_id"),
            "variant_no": get("variant_no"),
            "sha256": get("file_sha256"),
            "page_count": get("page_count"),
            "report_type": get("report_type"),
            "period": [str(get("period_start")), str(get("period_end"))],
            "source_url": get("source_url"),
            "announcement_id": get("announcement_id"),
            "disclosure_ts": str(get("disclosure_ts") or "") or None,
            "audit_status": get("audit_status"),
            "parse_status": get("parse_status"),
            "provenance_complete": not missing,
            "provenance_missing": missing,
        })

    incomplete = [r["doc_id"] for r in rows if not r["provenance_complete"]]
    # parse_status 的受控取值是 ok | partial | failed（见 domain.Document）。
    unparsed = [r["doc_id"] for r in rows if r.get("parse_status") in (None, "", "failed")]
    partly = [r["doc_id"] for r in rows if r.get("parse_status") == "partial"]
    reasons: list[str] = []
    if not rows:
        reasons.append("没有任何披露文件：N2 未完成，后续节点没有输入")
    if incomplete:
        reasons.append(f"{len(incomplete)} 份文件来源元数据不全 {incomplete}："
                       "可用于本地开发，但不得计入来源完整率")
    if unparsed:
        reasons.append(f"{len(unparsed)} 份文件解析失败或未解析：证据定位会缺失")
    if partly:
        reasons.append(f"{len(partly)} 份文件仅部分解析：覆盖不完整")

    status = "needs_info" if not rows else ("partial" if (incomplete or unparsed or partly)
                                            else "ok")
    return {"contract": SOURCE_CONTRACT, "status": status, "documents": rows,
            "counts": {"documents": len(rows), "provenance_incomplete": len(incomplete),
                       "unparsed": len(unparsed), "partial_parse": len(partly)},
            "reasons": reasons,
            "note": ("只盘点已取得的文件与来源元数据；不做在线公告查询与下载，"
                     "不把本地导入说成 T1 已跑通")}


# --------------------------------------------------------------------------- #
# N4：确定性计算
# --------------------------------------------------------------------------- #
def calc_run(ctx: Mapping[str, object]) -> dict:
    """计算节点。默认**只读**已有计算结果；显式 `allow_recalc=True` 才触发重算。

    为什么默认只读：`actions.recalc` 会写库、生成新的 conclusions/claims，
    属于有副作用的操作。工作流节点默认只读，副作用必须由调用方显式打开，
    否则"跑一遍工作流"就悄悄改了任务状态。
    """
    ws = ctx.get("workspace")
    task = ctx.get("task")
    recalc_result = None
    if ctx.get("allow_recalc") is True:
        if ws is None or task is None:
            return {"contract": CALC_CONTRACT, "status": "needs_info",
                    "calculations": [],
                    "reasons": ["allow_recalc=True 需要 workspace+task；"
                                "没有工作区就不触发任何写入"]}
        from .. import actions

        tid = task.get("task_id") if isinstance(task, Mapping) else task.task_id
        recalc_result = actions.recalc(ws, task_id=tid)

    from .selection import selection_for
    selection = selection_for(ctx, refresh=recalc_result is not None)
    claims = list(selection.claims) if selection is not None else ctx.get("claims")
    if not isinstance(claims, (list, tuple)):
        if ws is None or task is None:
            given = ctx.get("calculations")
            if isinstance(given, (list, tuple)):
                claims = [{"claim_id": None, "metric_code": None,
                           "calculations": given}]
            else:
                return {"contract": CALC_CONTRACT, "status": "needs_info",
                        "calculations": [],
                        "reasons": ["未提供 claims/calculations，也未提供 "
                                    "workspace+task：没有可核验的计算记录"]}
        else:
            from .. import api

            claims = api.claim_rows(ws, task)

    calcs: list[dict] = []
    for claim in claims:
        if not isinstance(claim, Mapping):
            continue
        for calc in claim.get("calculations") or ():
            if not isinstance(calc, Mapping):
                continue
            calcs.append({"calc_id": calc.get("calc_id"), "spec": calc.get("spec"),
                          "spec_version": calc.get("spec_version"),
                          "status": calc.get("status"), "result": calc.get("result"),
                          "unit": calc.get("unit"), "formula": calc.get("formula"),
                          "invalidated": calc.get("invalidated"),
                          "missing": bool(calc.get("missing"))})

    from ..errors import FinRiskError
    for calc in calcs:
        calc['binding_reasons'] = []
        if ws is not None and task is not None:
            try:
                calc['binding_reasons'] = list(ws.calculation_binding_reasons(task, calc['calc_id']))
            except (KeyError, ValueError, FinRiskError) as exc:
                calc['binding_reasons'] = [str(exc)]
    eligible = [c for c in calcs if c['status'] == 'applied' and not c['missing']
                and not c['invalidated'] and not c['binding_reasons']]
    no_result = [c['calc_id'] for c in eligible if c['result'] in (None, '')]
    applied = [c for c in eligible if c['result'] not in (None, '')]
    blocked = [c for c in calcs if c not in applied]
    reasons: list[str] = []
    if not calcs:
        reasons.append("没有任何计算记录：N4 未执行（需要先 recalc）")
    if blocked:
        reasons.append(f"{len(blocked)} 条计算未应用或被阻断，不能作为解释依据")
    if no_result:
        reasons.append(f"{len(no_result)} 条已应用计算没有结果值")

    status = ("needs_info" if not calcs
              else ("partial" if applied and blocked else "blocked" if blocked else "ok"))
    return {
        "contract": CALC_CONTRACT, "status": status,
        "calculations": calcs,
        "counts": {"calculations": len(calcs), "applied": len(applied),
                   "blocked": len(blocked), "no_result": len(no_result)},
        "recalc": recalc_result,
        "reasons": reasons,
        "note": ("默认只读已算结果；allow_recalc=True 才调 actions.recalc。"
                 "本节点不另算公式，全部走已注册 CalcSpec"),
    }


__all__ = ["extract_facts", "verify_claims", "explain_draft", "pair_compare",
           "task_intake", "source_acquire", "calc_run", "norm_field",
           "EXTRACT_CONTRACT", "VERIFY_CONTRACT", "EXPLAIN_CONTRACT",
           "COMPARE_CONTRACT", "INTAKE_CONTRACT", "SOURCE_CONTRACT",
           "CALC_CONTRACT"]
