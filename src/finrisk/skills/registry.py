"""技能注册表：登记即校验，不留"先跑起来再说"的口子。

校验项都是**真实踩过的坑**的对应约束：

| 约束 | 不这么做的后果 |
|---|---|
| id 唯一 | 两个技能同名，编排时静默取到错的那个 |
| 前缀分层（至少一个点） | `balance` 这类名字无法看出属于哪条线 |
| 业务线必须在登记表内 | 出现第四条"影子业务线" |
| `write` 必须人工确认 | 没人点确认就落库，责任无法追溯 |
| `external` 必须声明工具 | 声称联网却没登记工具，等于口头保证 |
| 工具必须在工具注册表里 | 编排到那一步才发现没有执行器 |
| 摘要不能是占位词 | "TODO""待补"会一路带到界面上 |
"""
from __future__ import annotations

import re
from typing import Iterable

from .spec import LINES, SIDE_EFFECTS, SkillSpec

CONTRACT = "skill-registry-v1"

_ID = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
_PLACEHOLDER = ("todo", "fixme", "待补", "占位", "tbd", "xxx")


class SkillError(Exception):
    """登记或查找失败。`reasons` 逐条列出，不允许被上层压成一句"失败"。"""

    def __init__(self, subject: str, reasons: list[str]) -> None:
        super().__init__(f"{subject}: " + "; ".join(reasons))
        self.subject = subject
        self.reasons = tuple(reasons)


class SkillRegistry:
    def __init__(self, *, tools: Iterable[str] | None = None) -> None:
        #: 已知工具名；None 表示"不校验工具"（单独用注册表时不强绑工具层）
        self._tools = None if tools is None else frozenset(tools)
        self._skills: dict[str, SkillSpec] = {}

    # -- 登记 -------------------------------------------------------------
    def register(self, spec: SkillSpec) -> None:
        problems: list[str] = []
        if not _ID.match(spec.skill_id):
            problems.append(f"技能 id「{spec.skill_id}」须为小写点分（如 wealth.element.check）")
        if spec.skill_id in self._skills:
            problems.append(f"技能重复登记：{spec.skill_id}")
        if spec.line not in LINES:
            problems.append(f"业务线「{spec.line}」不在登记范围 {LINES}")
        if spec.side_effect not in SIDE_EFFECTS:
            problems.append(f"副作用「{spec.side_effect}」不在 {SIDE_EFFECTS}")
        if spec.side_effect == "write" and not spec.requires_confirmation:
            problems.append("写操作必须声明人工确认（requires_confirmation=True）")
        if spec.side_effect == "external" and not spec.tools:
            problems.append("外部操作必须声明所用工具，不允许口头保证")
        if not spec.inputs:
            problems.append("必须声明至少一个输入")
        if not spec.outputs:
            problems.append("必须声明至少一个输出")
        lowered = spec.summary.strip().lower()
        # 先判占位再判长度：「TODO」既短又是占位，报"占位"更能说明问题。
        if lowered in _PLACEHOLDER or lowered.startswith(("todo", "fixme", "tbd")):
            # 只认"整句就是占位词"的情况。按子串匹配会把
            # 「拒绝占位与证券同形」这种正常表述误判成占位摘要。
            problems.append("摘要本身就是占位词，不许进注册表")
        elif len(lowered) < 8:
            problems.append("摘要过短，无法让人判断它做什么")
        if self._tools is not None:
            unknown = [t for t in spec.tools if t not in self._tools]
            if unknown:
                problems.append(f"工具未在工具注册表登记：{unknown}")
        if problems:
            raise SkillError(spec.skill_id or "<空 id>", problems)
        self._skills[spec.skill_id] = spec

    # -- 查询 -------------------------------------------------------------
    def get(self, skill_id: str) -> SkillSpec | None:
        return self._skills.get(skill_id)

    def require(self, skill_id: str) -> SkillSpec:
        spec = self._skills.get(skill_id)
        if spec is None:
            raise SkillError(skill_id, ["未登记的技能",
                                        f"已登记：{sorted(self._skills)}"])
        return spec

    def names(self) -> list[str]:
        return sorted(self._skills)

    def by_line(self, line: str) -> list[SkillSpec]:
        return [self._skills[n] for n in self.names() if self._skills[n].line == line]

    def describe(self) -> list[dict]:
        return [self._skills[n].as_dict() for n in self.names()]

    def implemented(self) -> list[str]:
        return [n for n in self.names() if self._skills[n].implemented]

    def stats(self) -> dict:
        rows = list(self._skills.values())
        by_line = {line: 0 for line in LINES}
        for s in rows:
            by_line[s.line] += 1
        return {
            "contract": CONTRACT,
            "total": len(rows),
            "implemented": sum(1 for s in rows if s.implemented),
            "contract_only": sum(1 for s in rows if not s.implemented),
            "by_line": by_line,
            "tools_declared": sorted({t for s in rows for t in s.tools}),
            "note": ("implemented=False 表示契约已登记、执行体未绑定；"
                     "注册数量不等于可用能力数量"),
        }
