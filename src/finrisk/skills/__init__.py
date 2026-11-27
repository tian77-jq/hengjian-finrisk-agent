"""技能层：把"能力"做成可登记、可编排、可拒绝的数据。

对外能说的三句话，都有代码依据：

1. **有注册表**：`SkillRegistry.register()` 逐条校验后才进表（重复、越线、
   写操作不确认、外部操作不声明工具、摘要占位词一律拒绝）。
2. **有编排**：`plan()` 先算入口/出口是否唯一、有没有环、每步能不能跑，
   `run()` 才执行；不可运行就拒绝，不做"尽力而为"。
3. **不冒充**：`implemented=False` 的技能在计划里就是 `not_implemented`，
   运行时跳过并留痕，不会因为"注册了"就被当成"能用了"。
"""
from __future__ import annotations

from .builtin import build_default, build_skills, build_workflows
from .execution import (CONTRACT as EXECUTION_CONTRACT, MODE_AGENT, MODE_ROUTER_SKILL,
                        MODE_SKILL, MODES, NodeExecution, OntologyBinding,
                        build_execution, describe as describe_execution,
                        guard_ontology, node_for, validate as validate_execution)
from .lineage import (CONTRACT as LINEAGE_CONTRACT, N_IDS, N_NODES,
                      check as check_lineage, coverage as n_coverage)
from .registry import CONTRACT as REGISTRY_CONTRACT, SkillError, SkillRegistry
from .spec import LINES, SIDE_EFFECTS, SkillSpec
from .workflow import (CONTRACT as WORKFLOW_CONTRACT, Node, Plan, RunReport,
                       Workflow, WorkflowError, plan, run)

__all__ = [
    "LINES", "REGISTRY_CONTRACT", "SIDE_EFFECTS", "WORKFLOW_CONTRACT",
    "EXECUTION_CONTRACT", "LINEAGE_CONTRACT", "MODE_SKILL", "MODE_ROUTER_SKILL",
    "MODE_AGENT", "MODES", "N_IDS", "N_NODES",
    "Node", "NodeExecution", "OntologyBinding",
    "Plan", "RunReport", "SkillError", "SkillRegistry", "SkillSpec", "Workflow",
    "WorkflowError", "build_default", "build_skills", "build_workflows",
    "build_execution", "check_lineage", "describe_execution", "guard_ontology",
    "n_coverage", "node_for", "validate_execution", "plan", "run",
]
