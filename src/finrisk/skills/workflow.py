"""工作流：把技能按「谁依赖谁」连成一张有向无环图，并**先算计划再执行**。

三条硬规则
----------
1. **入口唯一**：整张图必须只有一个没有前置的节点，它就是用户视角的起点。
   多于一个说明"这条链该从哪儿开始"没有定论，编排就会随实现顺序漂移。
2. **出口唯一**：只有一个节点不被别人依赖，它就是主产出（`terminal`）。
   其余全是"次"——辅助它成立。
3. **无环**：有环就没有可执行的顺序，必须当场拒绝，不许"跑到一半再看"。

执行分两步，这是刻意的：`plan()` 只算不跑，可以把"这条链现在能不能跑"单独
展示给用户；`run()` 才真正调执行体。**没实现的节点不会被执行体蒙过去**——
`implemented=False` 在计划阶段就会标出来，`run` 直接拒绝。
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Mapping

from .registry import SkillRegistry, SkillError
from .spec import LINES

CONTRACT = "skill-workflow-v1"

STEP_STATUSES = ("ready", "missing", "not_implemented",
                 "needs_confirmation", "ok", "failed", "skipped")


class WorkflowError(Exception):
    def __init__(self, wf_id: str, reasons: list[str]) -> None:
        super().__init__(f"{wf_id}: " + "; ".join(reasons))
        self.wf_id = wf_id
        self.reasons = tuple(reasons)


@dataclass(frozen=True, slots=True)
class Node:
    skill_id: str
    needs: tuple[str, ...] = ()
    #: 可选节点：不参与判定"能否运行"，失败也不中断主链（例如交付导出）。
    optional: bool = False
    allow_partial_inputs: bool = False
    enabled_by: str | None = None


@dataclass(frozen=True, slots=True)
class Workflow:
    wf_id: str
    name: str
    line: str
    entry: str
    nodes: tuple[Node, ...]
    notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Step:
    seq: int
    skill_id: str
    name: str
    status: str
    reasons: tuple[str, ...]
    optional: bool
    business_status: str = 'not_evaluated'
    execution_status: str = 'not_run'
    requires_confirmation: bool = False

    def as_dict(self) -> dict:
        return {"seq": self.seq, "skill_id": self.skill_id, "name": self.name,
                "status": self.status, "reasons": list(self.reasons),
                "optional": self.optional, "business_status": self.business_status,
                "execution_status": self.execution_status,
                "requires_confirmation": self.requires_confirmation}


@dataclass(frozen=True, slots=True)
class Plan:
    wf_id: str
    status: str
    entry: str
    terminal: str
    steps: tuple[Step, ...]
    problems: tuple[str, ...]

    @property
    def runnable(self) -> bool:
        return self.status == "runnable"

    def as_dict(self) -> dict:
        return {"contract": CONTRACT, "wf_id": self.wf_id, "status": self.status,
                "entry": self.entry, "terminal": self.terminal,
                "problems": list(self.problems),
                "steps": [s.as_dict() for s in self.steps]}


@dataclass(frozen=True, slots=True)
class RunReport:
    wf_id: str
    status: str          # completed / failed
    steps: tuple[Step, ...]
    outputs: Mapping[str, object]
    error: str | None = None

    @property
    def business_status(self):
        from .results import aggregate
        return aggregate([s.business_status for s in self.steps if not s.optional])

    @property
    def delivery_status(self):
        delivery = next((s for s in self.steps if s.skill_id == 'deliver.report'), None)
        if delivery is None:
            return 'not_requested'
        if delivery.execution_status == 'succeeded':
            return 'written'
        if delivery.requires_confirmation:
            return 'pending_confirmation'
        return 'not_written'

    @property
    def optional_failures(self) -> tuple[str, ...]:
        """可选节点失败的技能 id。**单独报**，不混进主链失败。"""
        return tuple(s.skill_id for s in self.steps
                     if s.optional and s.status == "failed")

    def as_dict(self) -> dict:
        return {"contract": CONTRACT, "wf_id": self.wf_id, "status": self.status,
                "status_semantics": "execution_only", "execution_status": self.status,
                "business_status": self.business_status,
                "delivery_status": self.delivery_status,
                "error": self.error, "steps": [s.as_dict() for s in self.steps],
                "optional_failures": list(self.optional_failures),
                "outputs": dict(self.outputs)}


def _toposort(nodes: tuple[Node, ...]) -> tuple[list[Node], list[str]]:
    """Kahn；同一层按声明顺序，保证两次编排结果一致（可复现）。"""
    index = {n.skill_id: i for i, n in enumerate(nodes)}
    indeg = {n.skill_id: 0 for n in nodes}
    for n in nodes:
        for need in n.needs:
            if need in indeg:
                indeg[n.skill_id] += 1
    ready = sorted([n for n in nodes if indeg[n.skill_id] == 0], key=lambda n: index[n.skill_id])
    order: list[Node] = []
    while ready:
        node = ready.pop(0)
        order.append(node)
        for n in nodes:
            if node.skill_id in n.needs:
                indeg[n.skill_id] -= 1
                if indeg[n.skill_id] == 0:
                    ready.append(n)
        ready.sort(key=lambda n: index[n.skill_id])
    problems = [] if len(order) == len(nodes) else ["工作流存在环，无法确定执行顺序"]
    return order, problems


def plan(wf: Workflow, skills: SkillRegistry, *, confirm: bool = False) -> Plan:
    problems: list[str] = []
    ids = [n.skill_id for n in wf.nodes]

    if not wf.nodes:
        problems.append("工作流没有任何节点")
    if len(set(ids)) != len(ids):
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        problems.append(f"节点重复：{dupes}")
    if wf.line not in LINES:
        problems.append(f"业务线「{wf.line}」不在登记范围 {LINES}")
    if wf.entry not in ids:
        problems.append(f"入口 {wf.entry} 不在节点内")

    for n in wf.nodes:
        for need in n.needs:
            if need not in ids:
                problems.append(f"{n.skill_id} 依赖了不存在的节点 {need}")

    entry_nodes = [n for n in wf.nodes if not n.needs]
    if len(entry_nodes) != 1:
        problems.append(f"入口必须唯一：当前无前置节点 {[n.skill_id for n in entry_nodes]}")
    elif entry_nodes[0].skill_id != wf.entry:
        problems.append(f"入口声明为 {wf.entry}，但唯一无前置节点是 {entry_nodes[0].skill_id}")

    order, topo_problems = _toposort(wf.nodes)
    problems.extend(topo_problems)

    needed = {need for n in wf.nodes for need in n.needs}
    terminals = [n.skill_id for n in wf.nodes if n.skill_id not in needed]
    terminal = terminals[0] if len(terminals) == 1 else ""
    if len(terminals) != 1:
        problems.append(f"主产出必须唯一：当前无后继节点 {terminals}")

    steps: list[Step] = []
    blocking = False
    for seq, node in enumerate(order, start=1):
        reasons: list[str] = []
        spec = skills.get(node.skill_id)
        if spec is None:
            status = "missing"
            reasons.append("技能未登记")
        elif not spec.implemented:
            status = "not_implemented"
            reasons.append("契约已登记，执行体未绑定")
        elif spec.side_effect == "write" and not confirm:
            status = "needs_confirmation"
            reasons.append("写操作，需人工确认")
        else:
            status = "ready"
        if status != "ready" and not node.optional:
            blocking = True
        steps.append(Step(seq=seq, skill_id=node.skill_id,
                          name=(spec.name if spec else node.skill_id),
                          status=status, reasons=tuple(reasons),
                          requires_confirmation=bool(spec and spec.requires_confirmation),
                          optional=node.optional))

    status = "runnable" if not problems and not blocking else "blocked"
    return Plan(wf_id=wf.wf_id, status=status, entry=wf.entry,
                terminal=terminal, steps=tuple(steps), problems=tuple(problems))


def run(wf: Workflow, skills: SkillRegistry, context: Mapping[str, object] | None = None,
        *, confirm: bool = False) -> RunReport:
    """按计划执行。**计划不可运行就拒绝，不做"尽力而为"**。"""
    p = plan(wf, skills, confirm=confirm)
    if not p.runnable:
        raise WorkflowError(wf.wf_id, list(p.problems) or
                            [f"{s.skill_id} 状态 {s.status}" for s in p.steps
                             if s.status != "ready" and not s.optional])

    ctx: dict[str, object] = dict(context or {})
    if ctx.get('allow_recalc') is True and not confirm:
        raise WorkflowError(wf.wf_id, ['重算是写操作，需要显式确认'])
    task = ctx.get('task')
    if ctx.get('workspace') is not None and task is not None:
        if wf.line != 'shared' and getattr(task, 'task_type', None) != wf.line:
            raise WorkflowError(wf.wf_id, ['任务类型与工作流业务线不一致'])
    from .results import business_status
    from .selection import selection_for
    selection = selection_for(ctx)
    if selection is not None:
        ctx['selection'] = selection.metadata
    done: list[Step] = []
    nodes = {n.skill_id: n for n in wf.nodes}

    def outputs():
        result = {s.skill_id: ctx[s.skill_id] for s in done if s.skill_id in ctx}
        if 'selection' in ctx:
            result['selection'] = ctx['selection']
        return result
    for step in p.steps:
        # 可选节点未就绪（未实现 / 待确认）就跳过，不拖垮主链——
        # 但**必须留痕**，不能让"没跑"看起来像"跑过了"。
        if step.status != "ready":
            done.append(replace(step, status="skipped",
                                reasons=step.reasons + ("可选节点未就绪，跳过",)))
            continue
        node = nodes[step.skill_id]
        if node.enabled_by and ctx.get(node.enabled_by) is not True:
            done.append(replace(step, status='skipped', reasons=('能力未启用，未执行',)))
            continue
        parents = [s for s in done if s.skill_id in node.needs]
        blocked = [s for s in parents if s.execution_status != 'succeeded'
                   or s.business_status in ('blocked', 'needs_info', 'failed')
                   or (s.business_status == 'partial' and not node.allow_partial_inputs)]
        if blocked:
            inherited = ('needs_info' if any(s.business_status == 'needs_info' for s in blocked)
                         else 'blocked')
            done.append(replace(step, status='skipped', business_status=inherited,
                                reasons=tuple(f'上游 {s.skill_id} 未满足业务条件' for s in blocked)))
            continue
        spec = skills.require(step.skill_id)
        try:
            output = spec.handler(ctx)                 # type: ignore[misc]
            outcome = business_status(spec.result_policy, output)
        except Exception as exc:                       # noqa: BLE001 - 逐步留证
            failure = replace(step, status="failed",
                              business_status='failed', execution_status='failed',
                              reasons=(f"{type(exc).__name__}: {exc}",))
            done.append(failure)
            # 可选节点（如交付导出）失败**不中断主链**——它不在主产出路径上。
            # 但必须留痕：RunReport.optional_failures 会把它单独报出来，
            # 不能让人以为"这条链全绿"。
            if step.optional:
                continue
            return RunReport(wf.wf_id, "failed", tuple(done),
                             outputs(),
                             error=f"{step.skill_id}: {exc}")
        ctx[step.skill_id] = output
        done.append(replace(step, status="ok", reasons=(), business_status=outcome,
                            execution_status='succeeded'))

    return RunReport(wf.wf_id, "completed", tuple(done),
                     outputs())
