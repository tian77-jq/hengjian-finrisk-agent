"""核对发现：一条发现必须能回答「哪一项、为什么、严重到什么程度」。

为什么不复用 `capability/badcases.py` 的结构：那个是**开发过程**的缺陷台账
（人写的），这里的是**运行时**对输入要素的判断结果（代码算的）。两者混在
一个类型里，迟早会出现"把开发缺陷当成用户数据问题"的误读。

`level` 只有三档，且**没有 default**：
- `block`：结论不成立，产品必须停下来说"这项不行"
- `warn`：能出结论，但必须把风险写在旁边
- `info`：陈述事实，不改变结论
"""
from __future__ import annotations

from dataclasses import dataclass

LEVELS = ("block", "warn", "info")


@dataclass(frozen=True, slots=True)
class Finding:
    """一条核对发现。`code` 稳定可检索，`field` 指向具体要素字段。"""

    code: str
    level: str
    field: str
    message: str

    def __post_init__(self) -> None:
        # 等级写错必须当场失败：静默降级会让 block 变成 warn，等于放过风险。
        if self.level not in LEVELS:
            raise ValueError(f"level 必须是 {LEVELS} 之一，收到 {self.level!r}")
        if not self.code or not self.message:
            raise ValueError("发现必须带 code 与 message")

    def as_dict(self) -> dict:
        return {"code": self.code, "level": self.level,
                "field": self.field, "message": self.message}


def blocking(findings: tuple[Finding, ...] | list[Finding]) -> tuple[Finding, ...]:
    return tuple(f for f in findings if f.level == "block")


def summarize(findings: tuple[Finding, ...] | list[Finding]) -> dict:
    """按等级计数；**不做**"加权得分"，因为加权会把两种不同性质的风险混成一个数字。"""
    counts = {level: 0 for level in LEVELS}
    for f in findings:
        counts[f.level] += 1
    return {"total": len(findings), **counts}
