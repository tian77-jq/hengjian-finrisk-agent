"""节点执行策略：保持 workflow 架构，让每个节点声明"用什么方式执行"。

为什么要有这一层
----------------
`workflow.py` 只描述"谁依赖谁"，`registry.py` 只描述"这一步是什么技能"。
它们都回答不了用户真正关心的问题：**这条链里哪一步是代码算的、哪一步
是模型判断的、哪一步碰了本地知识/本体、哪一步真的出网**。

本模块给每个节点补上三件事，且只做**声明与校验**，不改变任何业务裁决：

1. `mode` —— 执行方式，三选一：
   - `skill`        确定性执行体（Router 命中后直接调代码，如身份校验、数值扫描）；
   - `router_skill` 先由 Router 判意图/选路，再落到某个确定性 skill；
   - `agent`        单 Agent：模型 + 上下文 + 工具调用（投研/理财的对话节点）。
2. `ontology` —— 该节点绑定的本体概念与它承诺的保证（来源/期间/准确性/安全）。
   投研（`invest_research`）与理财（`wealth_edu`）两条线**强制**绑定，缺了就
   `validate()` 不通过；其余线不强制。
3. 诚实接线状态 —— `model_connected` / `function_calling_connected` 一律按真实现状
   填。**当前 function calling 没有接入任何模型**，`tool_calling` 能力只有本地
   schema 闸门；把 `agent` 节点写成"已能自主调工具"就是升级口径，禁止。

 ontology 在这里的作用（对应用户要求的四件事）
-------------------------------------------------
- 本地知识：绑定 `FIN:` 受控概念，模型输出只能引用已登记概念，不自由造词；
- 安全性：`requires_provenance` 为真的事实必须带证据引用才能通过 `guard_ontology`；
- 准时性：`FIN:Period` / `FIN:InstantPeriod` / `FIN:DurationPeriod` 期间语义绑定，
  时点与期间段不能混用；
- 准确性：走 `terms.consistency_report`，只核术语归一是否收敛，**不判数值对错**。

`guard_ontology` 是只读检查，返回 pass / needs_info / blocked，不改变正式状态。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from ..ontology import ontology as build_ontology
from ..ontology import terms
from .builtin import build_workflows
from .spec import LINES

CONTRACT = "node-execution-policy-v1"

#: 三种执行方式。字符串常量而非 Enum，便于直接进 JSON 与前端契约。
MODE_SKILL = "skill"
MODE_ROUTER_SKILL = "router_skill"
MODE_AGENT = "agent"
MODES = (MODE_SKILL, MODE_ROUTER_SKILL, MODE_AGENT)

#: 必须绑定 ontology 的业务线。投研与理财直接处理本地知识与用户资金相关要素。
ONTOLOGY_REQUIRED_LINES = ("invest_research", "wealth_edu")

#: 本体保证的受控取值。避免"安全/准确"这种万能词被到处贴。
GUARANTEES = ("provenance", "timeliness", "accuracy", "safety")


@dataclass(frozen=True, slots=True)
class OntologyBinding:
    concepts: tuple[str, ...]
    guarantees: tuple[str, ...]
    note: str = ""

    def as_dict(self) -> dict:
        return {"concepts": list(self.concepts), "guarantees": list(self.guarantees),
                "note": self.note}


@dataclass(frozen=True, slots=True)
class NodeExecution:
    workflow_id: str
    line: str
    skill_id: str
    mode: str
    ontology: OntologyBinding | None = None
    model_role: str = "none"          # none / intent_only / narrative_only
    tools: tuple[str, ...] = ()
    model_connected: bool = False      # 真实模型链路当前是否接通
    function_calling_connected: bool = False  # 恒 False：尚无模型 function calling
    note: str = ""

    def as_dict(self) -> dict:
        return {
            "contract": CONTRACT,
            "workflow_id": self.workflow_id, "line": self.line,
            "skill_id": self.skill_id, "mode": self.mode,
            "ontology": self._ontology_dict(),
            "model_role": self.model_role, "tools": list(self.tools),
            "model_connected": self.model_connected,
            "function_calling_connected": self.function_calling_connected,
            "note": self.note,
        }

    def _ontology_dict(self) -> dict | None:
        return self.ontology.as_dict() if self.ontology else None


def _b(concepts: tuple[str, ...], guarantees: tuple[str, ...], note: str = "") -> OntologyBinding:
    return OntologyBinding(concepts=concepts, guarantees=guarantees, note=note)


def build_execution() -> tuple[NodeExecution, ...]:
    """把四条工作流的每个节点配成一条执行策略。声明顺序即工作流声明顺序。

    `wealth` 与 `research` 的关键节点绑本体；`deliver.report` 是共享写节点，
    本体绑定由它上游的结论节点承担，这里不重复绑，但校验器对这两条线的
    所有非交付节点都要求有绑定。
    """
    rows: tuple[NodeExecution, ...] = (
        # ---- 理财助手（agent + ontology） ----
        NodeExecution("wf.wealth.review", "wealth_edu", "wealth.identity.check",
                      MODE_SKILL,
                      _b(("FIN:Issuer", "FIN:Listing", "FIN:Disclosure"),
                         ("safety", "provenance"),
                         "身份来自产品要素表；拒绝占位与证券同形，不调模型"),
                      note="确定性：代码校验代码/全称/发行人/类型/风险等级/成立日"),
        NodeExecution("wf.wealth.review", "wealth_edu", "wealth.element.check",
                      MODE_SKILL,
                      _b(("FIN:Metric", "FIN:NumericFact", "FIN:DisclosedFact"),
                         ("accuracy", "provenance"),
                         "费率/基准/开放频率按受控词表归一，不自造指标名"),
                      note="确定性：只查要素自洽，不评价产品优劣"),
        NodeExecution("wf.wealth.review", "wealth_edu", "wealth.suitability.match",
                      MODE_SKILL,
                      _b(("FIN:Finding", "FIN:BoundaryNote"),
                         ("safety", "accuracy"),
                         "适当性是硬约束；缺字段给 needs_info，不默认放行"),
                      note="确定性：风险等级 × 承受能力，不给购买建议"),
        NodeExecution("wf.wealth.review", "wealth_edu", "wealth.product.review",
                      MODE_AGENT,
                      _b(("FIN:Finding", "FIN:BoundaryNote", "FIN:Disclosure"),
                         ("safety", "accuracy", "provenance"),
                         "对话节点：模型只组织措辞，结论来自上面三个确定性节点"),
                      model_role="narrative_only",
                      tools=("corpus_search",),
                      model_connected=False,
                      note="单 Agent 雏形：模型+上下文+本地 schema 闸门；未接 function calling"),
        # ---- 财报核验（Router + skill，非 ontology 强制线） ----
        NodeExecution("wf.fin.verify", "risk_review", "task.intake",
                      MODE_ROUTER_SKILL,
                      note="确定性：校验任务单完整性；缺字段回问，不猜填主体或期间"),
        NodeExecution("wf.fin.verify", "risk_review", "source.acquire",
                      MODE_SKILL,
                      note="确定性：盘点已取得文件的字节身份与来源元数据；不做在线取数"),
        NodeExecution("wf.fin.verify", "risk_review", "fin.fact.extract",
                      MODE_ROUTER_SKILL,
                      note="确定性取证：读已入库事实的当前有效修订，按 field_code 过滤"),
        NodeExecution("wf.fin.verify", "risk_review", "calc.run",
                      MODE_SKILL,
                      note="确定性：读注册 CalcSpec 的计算结果；默认只读，重算需显式开启"),
        NodeExecution("wf.fin.verify", "risk_review", "risk.signal.scan",
                      MODE_SKILL,
                      note="确定性数值异常扫描，只报线索不判对错"),
        NodeExecution("wf.fin.verify", "risk_review", "fin.claim.verify",
                      MODE_ROUTER_SKILL,
                      note="确定性绑定核验：核「结论→引用」与单位/期间自洽，不判对错"),
        NodeExecution("wf.fin.verify", "risk_review", "fin.explain.draft",
                      MODE_AGENT,
                      model_role="narrative_only",
                      model_connected=False,
                      note="确定性模板草稿：不调模型，数值原样取自计算表；"
                           "模型版草稿走 explain.prepare_generate"),
        # ---- 投研资料核对（router_skill + agent + ontology） ----
        NodeExecution("wf.research.crosscheck", "invest_research", "task.intake",
                      MODE_ROUTER_SKILL,
                      _b(("FIN:Period", "FIN:InstantPeriod", "FIN:DurationPeriod"),
                         ("timeliness",),
                         "任务单的期间类型决定时点/期间段，混用会让两期无法比较"),
                      note="确定性：校验任务单；期间类型与报告类型冲突时回问"),
        NodeExecution("wf.research.crosscheck", "invest_research", "source.acquire",
                      MODE_SKILL,
                      _b(("FIN:DisclosureDocument", "FIN:Disclosure", "FIN:Evidence"),
                         ("provenance",),
                         "文件字节身份与来源元数据分开报；缺公告编号不算来源完整"),
                      note="确定性：盘点文件与来源元数据，不冒充在线取数"),
        NodeExecution("wf.research.crosscheck", "invest_research", "research.pair.compare",
                      MODE_ROUTER_SKILL,
                      _b(("FIN:Period", "FIN:DurationPeriod", "FIN:DisclosedFact"),
                         ("timeliness", "accuracy", "provenance"),
                         "两期口径绑定：时点/期间段不混用；口径不同拒绝折算"),
                      note="确定性：并列两期披露值并判可比性，差额与同比走 CalcSpec"),
        NodeExecution("wf.research.crosscheck", "invest_research", "risk.signal.scan",
                      MODE_SKILL,
                      _b(("FIN:RiskSignal", "FIN:AnomalySignal"),
                         ("accuracy",),
                         "信号只提示人工看一眼，不是结论"),
                      note="确定性扫描"),
        NodeExecution("wf.research.crosscheck", "invest_research", "market.brief",
                      MODE_AGENT,
                      _b(("FIN:Disclosure", "FIN:DisclosureDocument", "FIN:Evidence"),
                         ("provenance", "safety"),
                         "检索结果只作候选；出网须显式开启，费用本系统观测不到"),
                      model_role="intent_only",
                      tools=("web_search", "corpus_search"),
                      model_connected=True,
                      note="已接本地检索执行器；web_search 默认只查本地，出网需显式"),
        # ---- 有据回答（shared，agent + ontology 保证引用可回溯） ----
        NodeExecution("wf.answer.grounded", "shared", "market.brief",
                      MODE_AGENT,
                      model_role="intent_only",
                      tools=("web_search", "corpus_search"),
                      model_connected=True,
                      note="取证节点：默认本地，出网显式"),
        NodeExecution("wf.answer.grounded", "shared", "fin.answer.grounded",
                      MODE_AGENT,
                      _b(("FIN:Evidence", "FIN:NumericFact", "FIN:BoundaryNote"),
                         ("provenance", "accuracy", "safety"),
                         "作答只搬原文；每个数字都要能翻回片段，审计不过整段作废"),
                      model_role="narrative_only",
                      model_connected=True,
                      note="确定性作答 + 可选模型润色；审计不过回落原文"),
        # ---- 共享交付写节点（三个 workflow 复用同一条声明） ----
        NodeExecution("wf.wealth.review", "wealth_edu", "deliver.report",
                      MODE_SKILL,
                      note="写操作：需人工确认，闸门在 delivery；本体由上游结论节点负责"),
        NodeExecution("wf.fin.verify", "risk_review", "deliver.report",
                      MODE_SKILL,
                      note="写操作：需人工确认"),
        NodeExecution("wf.research.crosscheck", "invest_research", "deliver.report",
                      MODE_SKILL,
                      note="写操作：需人工确认"),
        NodeExecution("wf.answer.grounded", "shared", "deliver.report",
                      MODE_SKILL,
                      note="写操作：需人工确认"),
    )
    return rows


def describe() -> dict:
    """执行策略只读视图。节点状态由 workflow/skill 现算，不缓存。"""
    from .registry import SkillRegistry  # 局部导入，避免与 builtin 形成导入环
    from .builtin import build_skills

    rows = build_execution()
    skills = build_skills()
    catalog_nodes = {(n.skill_id, wf.wf_id) for wf in build_workflows() for n in wf.nodes}
    by_mode = {m: 0 for m in MODES}
    by_line: dict[str, int] = {line: 0 for line in LINES}
    for r in rows:
        by_mode[r.mode] = by_mode.get(r.mode, 0) + 1
        by_line[r.line] = by_line.get(r.line, 0) + 1
    return {
        "contract": CONTRACT,
        "modes": list(MODES),
        "ontology_required_lines": list(ONTOLOGY_REQUIRED_LINES),
        "nodes": [r.as_dict() for r in rows],
        "stats": {
            "total": len(rows),
            "by_mode": by_mode,
            "by_line": by_line,
            "ontology_bound": sum(1 for r in rows if r.ontology is not None),
            "agent_nodes": sum(1 for r in rows if r.mode == MODE_AGENT),
            "model_connected": sum(1 for r in rows if r.model_connected),
        },
        "declared_in_workflow": all((r.skill_id, r.workflow_id) in catalog_nodes for r in rows),
        "skill_registered": all(skills.get(r.skill_id) is not None for r in rows),
        "note": ("agent 是节点执行方式的声明，不等于已接 function calling；"
                 "当前 function_calling_connected 全为 False，工具仅本地 schema 闸门"),
    }


def validate() -> dict:
    """校验策略自身是否自洽。任何一条不成立就 ok=False，逐条给理由，不压成一句。"""
    problems: list[str] = []
    rows = build_execution()
    onto = build_ontology()
    known_concepts = {c.code for c in onto.concepts}
    workflows = {wf.wf_id: wf for wf in build_workflows()}
    catalog_nodes = {(n.skill_id, wf.wf_id) for wf in workflows.values() for n in wf.nodes}

    for r in rows:
        if r.mode not in MODES:
            problems.append(f"{r.skill_id} 执行方式非法：{r.mode}")
        if (r.skill_id, r.workflow_id) not in catalog_nodes:
            problems.append(f"{r.skill_id} 不在工作流 {r.workflow_id} 的节点表里")
        if r.line not in LINES:
            problems.append(f"{r.skill_id} 业务线非法：{r.line}")
        if r.line in ONTOLOGY_REQUIRED_LINES and r.skill_id != "deliver.report":
            if r.ontology is None:
                problems.append(f"{r.skill_id} 属于 {r.line}，必须绑定 ontology")
            else:
                bad = sorted(set(r.ontology.concepts) - known_concepts)
                if bad:
                    problems.append(f"{r.skill_id} 绑定了本体未登记的概念：{bad}")
                bad_g = sorted(set(r.ontology.guarantees) - set(GUARANTEES))
                if bad_g:
                    problems.append(f"{r.skill_id} 声明了未登记的保证：{bad_g}")
        if r.mode == MODE_AGENT and r.model_role not in ("intent_only", "narrative_only"):
            problems.append(f"{r.skill_id} 是 agent 节点但没声明模型角色")
        if r.function_calling_connected:
            problems.append(f"{r.skill_id} 声称接了 function calling，与当前事实不符")
        if r.model_connected and r.model_role == "none":
            problems.append(f"{r.skill_id} 声称模型已接通却没有模型角色")

    # 每个 workflow 的入口节点必须有策略（路由层不能漏掉起点）
    for wf_id, wf in workflows.items():
        if not any(r.workflow_id == wf_id and r.skill_id == wf.entry for r in rows):
            problems.append(f"工作流 {wf_id} 的入口 {wf.entry} 没有执行策略")

    return {"contract": CONTRACT, "ok": not problems,
            "problems": problems, "checked_nodes": len(rows),
            "note": "校验策略声明与本体概念是否真实登记；不校验业务结论正确性"}


def guard_ontology(node: NodeExecution, payload: Mapping[str, object]) -> dict:
    """对某个节点的输入做本体只读检查。返回 pass / needs_info / blocked。

    检查三件事，全部来自真实本体数据与真实文本，不合成结论：
    1. 绑定概念是否都在本体目录里；
    2. 若文本里出现指标名，跑 `terms.consistency_report`，报告是否收敛；
    3. 若绑定含 provenance 保证但 payload 没给 evidence_refs，判 needs_info。
    """
    reasons: list[str] = []
    status = "pass"
    binding = node.ontology
    if binding is None:
        return {"contract": CONTRACT, "skill_id": node.skill_id, "status": "pass",
                "reasons": ["该节点未绑定本体，跳过本体检查"],
                "note": "未绑定不等于通过业务校验"}

    known = {c.code for c in build_ontology().concepts}
    unknown = sorted(set(binding.concepts) - known)
    if unknown:
        return {"contract": CONTRACT, "skill_id": node.skill_id, "status": "blocked",
                "reasons": [f"本体概念未登记：{unknown}"]}

    texts = [str(t) for t in (payload.get("texts") or ()) if str(t).strip()]
    consistency: dict | None = None
    if texts:
        consistency = terms.consistency_report(texts)
        # 只有"多段文本各自都识别出了指标"时，收敛性才有意义；
        # 单段文本或没有识别出任何指标时不能报"未收敛"——那是噪声。
        if len(texts) >= 2 and consistency["all_metrics"] and not consistency["converged"]:
            status = "needs_info"
            reasons.append("术语未收敛：不同表述指向的指标集合不一致")

    if "provenance" in binding.guarantees:
        refs = payload.get("evidence_refs")
        if not refs:
            if status == "pass":
                status = "needs_info"
            reasons.append("绑定了来源保证但未提供 evidence_refs；数字不可无来源")

    if "timeliness" in binding.guarantees:
        period = payload.get("period")
        if not period:
            if status == "pass":
                status = "needs_info"
            reasons.append("绑定了期间保证但未提供 period；时点/期间段无法区分")

    return {
        "contract": CONTRACT,
        "skill_id": node.skill_id,
        "status": status,
        "reasons": reasons,
        "consistency": consistency,
        "note": "只读术语/概念检查；不判数值对错，不替代人工复核",
    }


def node_for(skill_id: str, workflow_id: str | None = None) -> NodeExecution | None:
    for r in build_execution():
        if r.skill_id == skill_id and (workflow_id is None or r.workflow_id == workflow_id):
            return r
    return None
