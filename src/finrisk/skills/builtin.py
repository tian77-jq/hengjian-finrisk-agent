"""内置技能与三条业务线的工作流。

登记原则：**能确定性算的才给执行体**，需要模型或外部服务的先登记契约、
`implemented=False`，由计划阶段明示"这一步还跑不了"。这样界面上呈现的
"这条链能跑到哪一步"就不会撒谎。

执行体只有三类会"碰到外面"：`market.brief` 可能出网（默认只查本地，要显式
打开）、`fin.answer.grounded` 只读片段、`deliver.report` 会写文件（因此要求
人工确认，且闸门在 `delivery` 里）。其余一律纯计算：不改库、不调模型。
"""
from __future__ import annotations

from typing import Mapping

from .fin_handlers import (calc_run as _h_calc_run,
                           explain_draft as _h_explain_draft,
                           extract_facts as _h_fact_extract,
                           pair_compare as _h_pair_compare,
                           source_acquire as _h_source_acquire,
                           task_intake as _h_task_intake,
                           verify_claims as _h_claim_verify)
from .registry import SkillRegistry
from .spec import SkillSpec
from .workflow import Node, Workflow

CONTRACT = "skill-builtin-v1"


# --------------------------------------------------------------------------- #
# 执行体：确定性判定
# --------------------------------------------------------------------------- #
def _need_product(ctx: Mapping[str, object]) -> Mapping[str, object]:
    product = ctx.get("product")
    if not isinstance(product, Mapping):
        raise ValueError("缺少 product 要素表（必须是以字段为键的对象）")
    return product


def _h_identity(ctx: Mapping[str, object]) -> dict:
    from ..wealth import check_identity, parse_identity

    ident = parse_identity(_need_product(ctx))
    findings = check_identity(ident)
    return {"identity": ident.as_dict(),
            "findings": [f.as_dict() for f in findings],
            "blocked": any(f.level == "block" for f in findings)}


def _h_elements(ctx: Mapping[str, object]) -> dict:
    from ..wealth import check_elements

    report = check_elements(_need_product(ctx))
    return report.as_dict()


def _h_suitability(ctx: Mapping[str, object]) -> dict:
    from ..wealth import evaluate

    product = _need_product(ctx)
    ident = ctx.get("wealth.identity.check") or {}
    rating = ""
    if isinstance(ident, Mapping):
        rating = str((ident.get("identity") or {}).get("risk_rating") or "")
    rating = rating or str(product.get("risk_rating") or "")
    investor = ctx.get("investor")
    result = evaluate(risk_rating=rating,
                      investor=investor if isinstance(investor, Mapping) else None,
                      lockup_days=product.get("lockup_days"))
    return {**result.as_dict(), "one_line": result.one_line()}


def _h_wealth_review(ctx: Mapping[str, object]) -> dict:
    from ..wealth import review

    product = _need_product(ctx)
    investor = ctx.get("investor")
    result = review(product, investor if isinstance(investor, Mapping) else None)
    payload = result.as_dict()
    payload["headline"] = result.headline()
    return payload


#: 数值异常扫描规则：只报"值得看一眼"，不判对错。
MAGNITUDE_LIMIT = 1e13          # 十万亿：超过这个量级几乎一定是单位错
RATIO_LIMIT = 100.0             # 占比类字段超过 100% 需人工确认


def _h_market_brief(ctx: Mapping[str, object]) -> dict:
    """公开资料速览：**真调**已绑定的检索通道，默认不出网。

    为什么要求注入 `registry`：技能执行体不该自己 new 一个注册表——那样
    "这次到底用了哪条通道、有没有出网"就查不到了。调用方给什么就查什么。
    """
    from ..evidence import gather

    registry = ctx.get("registry")
    if registry is None:
        raise ValueError("market.brief 需要 context['registry']：已绑定检索通道的工具注册表")
    query = str(ctx.get("query") or "").strip()
    if not query:
        raise ValueError("market.brief 需要 query")
    limit = int(ctx.get("limit") or 5)
    include_web = ctx.get("include_web") is True    # 出网必须显式，默认不出
    return gather(registry, query, limit=limit, include_web=include_web).as_dict()


def _h_grounded_answer(ctx: Mapping[str, object]) -> dict:
    """把上一节点的取证结果装成带引用的答复。"""
    from ..evidence import bundle_from_dict
    from ..grounded import compose

    payload = ctx.get("market.brief") or ctx.get("evidence")
    if not isinstance(payload, Mapping):
        raise ValueError("fin.answer.grounded 需要 market.brief 的输出（取证信封）")
    bundle = bundle_from_dict(payload)
    question = str(ctx.get("question") or bundle.query).strip()
    if not question:
        raise ValueError("fin.answer.grounded 需要 question（或信封里带 query）")
    answer = compose(question, bundle, limit=int(ctx.get("limit") or 3),
                     expect_entity=str(ctx.get("entity") or ""))
    return answer.as_dict()


def _h_deliver(ctx: Mapping[str, object]) -> dict:
    """交付物生成：写操作。**先过闸门再落盘**，闸门在 `delivery` 里。"""
    from ..delivery import write

    review = ctx.get("review") or ctx.get("wealth.product.review") or ctx.get("fin.claim.verify")
    if not isinstance(review, Mapping):
        raise ValueError("deliver.report 需要 review（结构化核对结果）")
    out_dir = ctx.get("out_dir")
    if not out_dir:
        raise ValueError("deliver.report 需要 out_dir：写到哪里必须显式给")
    return write(review, ctx.get("signoff"), out_dir, kind=str(ctx.get("kind") or "draft"))


def _h_risk_scan(ctx: Mapping[str, object]) -> dict:
    rows = ctx.get("numbers")
    if rows is None:
        # 上游取证节点的输出可以直接当扫描输入：`fin.fact.extract` 给 facts，
        # 投研比较给 pairs。这样编排里不用再插一个"把 facts 转成 numbers"的
        # 中间节点，也不会因为调用方漏传 numbers 就把整条链判死。
        upstream = ctx.get("fin.fact.extract")
        if isinstance(upstream, Mapping) and "facts" in upstream:
            rows = [{"name": f.get("field_code"), "value": f.get("value"),
                     "unit": f.get("unit")} for f in upstream["facts"]
                    if isinstance(f, Mapping)]
        elif isinstance(ctx.get("research.pair.compare"), Mapping):
            rows = [{"name": p.get("field_code"),
                     "value": (p.get("current") or {}).get("value"),
                     "unit": (p.get("current") or {}).get("unit")}
                    for p in ctx["research.pair.compare"].get("pairs") or ()
                    if isinstance(p, Mapping)]
    if not isinstance(rows, (list, tuple)):
        raise ValueError("numbers 必须是数组（每项 {name, value, unit?}），"
                         "或由上游取证/比较节点提供")
    signals: list[dict] = []
    for row in rows:
        if not isinstance(row, Mapping):
            signals.append({"code": "risk.value.malformed", "level": "warn",
                            "name": "", "message": "条目不是对象，无法核对"})
            continue
        name = str(row.get("name") or "")
        unit = str(row.get("unit") or "")
        raw = row.get("value")
        try:
            value = float(raw)                     # type: ignore[arg-type]
        except (TypeError, ValueError):
            signals.append({"code": "risk.value.not_numeric", "level": "warn",
                            "name": name, "message": f"{name} 的取值「{raw}」不是数字"})
            continue
        if abs(value) >= MAGNITUDE_LIMIT:
            signals.append({"code": "risk.value.magnitude", "level": "warn", "name": name,
                            "message": f"{name} = {value:,.2f}{unit}，量级异常，"
                                       "通常是单位（元/万元/亿元）没统一"})
        if row.get("measure_kind") == "share" and unit in ("%", "PCT") and value > RATIO_LIMIT:
            signals.append({"code": "risk.ratio.over_100", "level": "warn", "name": name,
                            "message": f"{name} = {value}%，占比超过 100%，需确认口径"})
        if value == 0:
            signals.append({"code": "risk.value.zero", "level": "info", "name": name,
                            "message": f"{name} 为 0；需区分「确实为零」与「没有取到」"})
    return {"scanned": len(rows), "signals": signals,
            "note": "信号只表示值得人工看一眼，不是结论，也不等于已确认的问题"}


# --------------------------------------------------------------------------- #
# 技能登记
# --------------------------------------------------------------------------- #
def build_skills(*, tool_names: list[str] | None = None) -> SkillRegistry:
    """`tool_names` 传工具注册表的登记名，用于校验技能引用的工具是否存在。"""
    reg = SkillRegistry(tools=tool_names)

    # ---- 第一类：财报核验 --------------------------------------------------
    # 四个执行体都是确定性代码，见 `fin_handlers.py`；它们**不调模型**。
    # 此前这四个是"契约已登记、执行体未绑定"，导致 `wf.fin.verify` 与
    # `wf.research.crosscheck` 在计划阶段直接 blocked，端到端完成率为 0。
    reg.register(SkillSpec(
        skill_id="fin.fact.extract",
        name="受控指标取证",
        line="risk_review",
        summary="从已入库事实取当前有效修订与证据定位；不重解析原文、不补缺失值",
        inputs=("field_code",),
        outputs=("facts", "evidence_refs"),
        tools=("corpus_search",),
        side_effect="read",
        handler=_h_fact_extract,
        result_policy='status',
    ))
    reg.register(SkillSpec(
        skill_id="fin.claim.verify",
        name="逐项绑定核验",
        line="risk_review",
        summary="核「结论→引用」这条边与单位/期间自洽，不判断结论对错",
        inputs=("claims", "facts"),
        outputs=("bound_findings", "gate_status"),
        side_effect="read",
        handler=_h_claim_verify,
        result_policy='status',
    ))
    reg.register(SkillSpec(
        skill_id="fin.explain.draft",
        name="解释草稿模板",
        line="risk_review",
        summary="用固定模板把已有计算结果搬进句子，不做算术、不调模型",
        inputs=("claim", "calculation"),
        outputs=("draft", "validation"),
        side_effect="read",
        handler=_h_explain_draft,
        result_policy='status',
    ))

    # ---- 第二类：投研资料核对 ----------------------------------------------
    reg.register(SkillSpec(
        skill_id="research.pair.compare",
        name="两期口径比对",
        line="invest_research",
        summary="并列两期直接披露值并判定是否可比；单位/口径不同拒绝折算",
        inputs=("primary_report", "prior_period_report"),
        outputs=("pairs", "conflicts"),
        side_effect="read",
        handler=_h_pair_compare,
        result_policy='status',
    ))

    # ---- 第三类：产品资料核对与投教（本轮实现） ---------------------------
    reg.register(SkillSpec(
        skill_id="wealth.identity.check",
        name="产品身份校验",
        line="wealth_edu",
        summary="校验产品代码/全称/发行人/类型/风险等级/成立日，拒绝占位与证券同形",
        inputs=("product",),
        outputs=("identity", "findings"),
        side_effect="read",
        handler=_h_identity,
        result_policy='blocked',
    ))
    reg.register(SkillSpec(
        skill_id="wealth.element.check",
        name="产品要素核对",
        line="wealth_edu",
        summary="核对费率、业绩比较基准、开放频率与锁定期是否自相矛盾",
        inputs=("product",),
        outputs=("findings", "checked"),
        side_effect="read",
        handler=_h_elements,
        result_policy='blocked',
    ))
    reg.register(SkillSpec(
        skill_id="wealth.suitability.match",
        name="适当性匹配",
        line="wealth_edu",
        summary="按风险等级与承受能力做硬约束匹配，不给购买建议，缺字段不猜",
        inputs=("product", "investor"),
        outputs=("verdict", "reasons", "gaps"),
        side_effect="read",
        handler=_h_suitability,
        result_policy='suitability',
    ))
    reg.register(SkillSpec(
        skill_id="wealth.product.review",
        name="产品材料整包核对",
        line="wealth_edu",
        summary="汇总身份、要素、适当性三段结论并附固定边界说明，产出四段式结果",
        inputs=("product", "investor"),
        outputs=("review", "verdict"),
        side_effect="read",
        handler=_h_wealth_review,
        result_policy='wealth',
    ))

    # ---- 共用能力 ----------------------------------------------------------
    # N1/N2/N4：三条业务线共用的骨架节点。此前它们只存在于 CLI/服务层，
    # 不在工作流图上，导致"从建任务到出报告"这条链在工作流视图里是断的。
    reg.register(SkillSpec(
        skill_id="task.intake",
        name="任务单校验",
        line="shared",
        summary="校验代码/期间/报告类型/关注维度是否齐全自洽，缺失就回问不猜填",
        inputs=("task",),
        outputs=("task", "reasons"),
        side_effect="read",
        handler=_h_task_intake,
        result_policy='status',
    ))
    reg.register(SkillSpec(
        skill_id="source.acquire",
        name="披露文件与来源盘点",
        line="shared",
        summary="盘点已取得文件的字节身份、来源元数据与解析状态；不冒充在线取数",
        inputs=("documents",),
        outputs=("documents",),
        side_effect="read",
        handler=_h_source_acquire,
        result_policy='status',
    ))
    reg.register(SkillSpec(
        skill_id="calc.run",
        name="确定性计算清单",
        line="shared",
        summary="读已注册 CalcSpec 的计算结果并报状态；默认只读，重算需显式开启",
        inputs=("claims",),
        outputs=("calculations",),
        side_effect="read",
        handler=_h_calc_run,
        result_policy='status',
    ))
    reg.register(SkillSpec(
        skill_id="risk.signal.scan",
        name="数值异常扫描",
        line="shared",
        summary="扫描量级异常、占比越界与零值，只报值得看的线索，不判对错",
        inputs=("numbers",),
        outputs=("signals",),
        side_effect="read",
        handler=_h_risk_scan,
        result_policy='scan',
    ))
    reg.register(SkillSpec(
        skill_id="market.brief",
        name="公开资料速览",
        line="shared",
        summary="用外部检索与本地语料补齐公开信息；默认只查本地，出网需显式开启",
        inputs=("query",),
        outputs=("hits",),
        tools=("web_search", "corpus_search"),
        side_effect="external",
        handler=_h_market_brief,
        result_policy='status',
    ))
    reg.register(SkillSpec(
        skill_id="fin.answer.grounded",
        name="带引用的答复",
        line="shared",
        summary="只搬原文作答，每个数字都要能翻回被引用片段；写手输出过不了审计就作废",
        inputs=("market.brief", "question"),
        outputs=("answer", "citations", "gaps"),
        side_effect="read",
        handler=_h_grounded_answer,
    ))
    reg.register(SkillSpec(
        skill_id="deliver.report",
        name="交付物生成",
        line="shared",
        summary="把已核验结论装订为可交付文件；写操作，必须人工确认后才落盘",
        inputs=("review", "signoff"),
        outputs=("artifact_path",),
        side_effect="write",
        requires_confirmation=True,
        handler=_h_deliver,
    ))
    return reg


# --------------------------------------------------------------------------- #
# 工作流：入口唯一、出口唯一
# --------------------------------------------------------------------------- #
def build_workflows() -> tuple[Workflow, ...]:
    deliver = Node("deliver.report", needs=("wealth.product.review",), optional=True)
    wealth = Workflow(
        wf_id="wf.wealth.review",
        name="产品材料核对",
        line="wealth_edu",
        entry="wealth.identity.check",
        nodes=(
            Node("wealth.identity.check"),
            Node("wealth.element.check", needs=("wealth.identity.check",)),
            Node("wealth.suitability.match", needs=("wealth.element.check",)),
            Node("wealth.product.review", needs=("wealth.suitability.match",)),
            deliver,
        ),
        notes=("主链全为确定性判定，可端到端执行；交付节点为可选，未实现时跳过并留痕",
               "适当性缺字段给 needs_info，不默认放行"),
    )

    verify = Workflow(
        wf_id="wf.fin.verify",
        name="财报核验",
        line="risk_review",
        entry="task.intake",
        nodes=(
            Node("task.intake"),
            Node("source.acquire", needs=("task.intake",)),
            Node("fin.fact.extract", needs=("source.acquire",), allow_partial_inputs=True),
            Node("calc.run", needs=("fin.fact.extract",)),
            Node("risk.signal.scan", needs=("calc.run",)),
            Node("fin.explain.draft", needs=("risk.signal.scan",)),
            Node("fin.claim.verify", needs=("fin.explain.draft",)),
            Node("deliver.report", needs=("fin.claim.verify",), optional=True),
        ),
        notes=("节点按已提交 N1→N7 排列（N1 校验、N2 取数、N3 字段、N4 计算、"
               "N5 解释、N6 三方核验、N7 人工采纳与导出）；risk.signal.scan 是"
               "N4 之后的共用辅助，不属于 N1–N7",
               "八步全为确定性代码，可端到端执行；数值来自内核计算表，"
               "解释草稿是模板不是模型生成"),
    )

    crosscheck = Workflow(
        wf_id="wf.research.crosscheck",
        name="投研两期核对",
        line="invest_research",
        entry="task.intake",
        nodes=(
            Node("task.intake"),
            Node("source.acquire", needs=("task.intake",)),
            Node("research.pair.compare", needs=("source.acquire",), allow_partial_inputs=True),
            Node("risk.signal.scan", needs=("research.pair.compare",)),
            Node("market.brief", needs=("risk.signal.scan",), optional=True,
                 enabled_by='include_retrieval'),
            Node("deliver.report", needs=("market.brief",), optional=True),
        ),
        notes=("external 节点默认只查本地语料；出网需要在上下文里显式给 include_web",
               "两期口径不同直接判不可比，不算差额、不折算"),
    )

    answer = Workflow(
        wf_id="wf.answer.grounded",
        name="有据回答",
        line="shared",
        entry="market.brief",
        nodes=(
            Node("market.brief"),
            Node("fin.answer.grounded", needs=("market.brief",)),
            Node("deliver.report", needs=("fin.answer.grounded",), optional=True),
        ),
        notes=("主链两步即可端到端跑：先取证，再按片段原文作答",
               "交付节点为写操作，未确认时跳过并留痕"),
    )
    return (wealth, verify, crosscheck, answer)


def build_default(tool_names: list[str] | None = None
                  ) -> tuple[SkillRegistry, tuple[Workflow, ...]]:
    return build_skills(tool_names=tool_names), build_workflows()
