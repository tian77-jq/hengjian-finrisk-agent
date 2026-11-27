"""技能契约：一个技能就是「一段可被编排的能力」，不是一个提示词。

为什么把技能做成数据而不是函数集合
--------------------------------
函数集合没法回答三个问题：这一步属于哪条业务线、它需要哪些前置、它会不会
写东西。而这三个问题**恰恰是产品能不能被信任的地方**——一条链上只要有一步
没人确认就落了库，前面所有"可核验"都白做。

所以 `SkillSpec` 是纯数据：名字、所属业务线、输入输出、需要的工具、副作用、
是否需要人工确认。真正的执行体 `handler` 可以为空——**为空就代表"契约登记
了、实现没有"**，不许用空函数假装实现。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Mapping

#: 业务线：三条产品线 + 共用能力。与 `task_profiles.py` 的键必须一致。
LINES: tuple[str, ...] = ("risk_review", "invest_research", "wealth_edu", "shared")

#: 副作用三档。`write` 必须人工确认，`external` 必须声明工具。
SIDE_EFFECTS: tuple[str, ...] = ("read", "write", "external")

Handler = Callable[[Mapping[str, object]], object]


@dataclass(frozen=True, slots=True)
class SkillSpec:
    skill_id: str
    name: str
    line: str
    summary: str
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    tools: tuple[str, ...] = ()
    side_effect: str = "read"
    requires_confirmation: bool = False
    handler: Handler | None = None
    result_policy: str = 'opaque'

    def __post_init__(self):
        from .results import POLICIES
        if self.result_policy not in POLICIES:
            raise ValueError('未登记的技能输出契约')

    @property
    def implemented(self) -> bool:
        """有执行体才算实现。空 handler 一律算"契约先行"。"""
        return self.handler is not None

    def as_dict(self) -> dict:
        return {
            "skill_id": self.skill_id, "name": self.name, "line": self.line,
            "summary": self.summary, "inputs": list(self.inputs),
            "outputs": list(self.outputs), "tools": list(self.tools),
            "side_effect": self.side_effect,
            "requires_confirmation": self.requires_confirmation,
            "implemented": self.implemented,
            "result_policy": self.result_policy,
        }
