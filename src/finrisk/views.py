"""派生视图：只读同一快照，不做任何计算。

一致性比较的是**语义值 + 单位 + 币种 + 期间 + 舍入 + 版本**，
不要求字符串字节一致（"215,653 百万元"与"215653 CNY_MM"可以语义一致）。
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from .domain import Calculation
from .numfmt import format_amount


@dataclass(frozen=True, slots=True)
class Snapshot:
    task_id: str
    version: int
    calcs: tuple[Calculation, ...]

    @classmethod
    def of(cls, store, task_id: str) -> Snapshot:
        task = store.tasks.get(task_id)
        return cls(task_id=task_id, version=task.version, calcs=tuple(store.calcs.list(task_id)))

    def applied(self) -> tuple[Calculation, ...]:
        return tuple(c for c in self.calcs if c.result is not None and not c.invalidated)


@dataclass(frozen=True, slots=True)
class ViewRow:
    calc_id: str
    label: str
    value_text: str
    value: Decimal | None
    unit_code: str | None
    version: int


def render_table(snapshot: Snapshot) -> tuple[ViewRow, ...]:
    rows = []
    for c in snapshot.applied():
        rows.append(ViewRow(
            calc_id=c.calc_id,
            label=f"{c.spec_code} {c.formula}",
            value_text=format_amount(c.result, c.unit_code) if c.result is not None else "",
            value=c.result,
            unit_code=c.unit_code.value if c.unit_code else None,
            version=snapshot.version))
    return tuple(rows)


def render_report_lines(snapshot: Snapshot) -> tuple[str, ...]:
    lines = []
    for c in snapshot.applied():
        unit = c.unit_code.value if c.unit_code else "-"
        lines.append(f"{c.spec_code}｜{c.result}｜{unit}｜精度{c.precision}｜舍入{c.rounding}"
                     f"｜快照v{snapshot.version}")
    return tuple(lines)


def calc_signature(calc: Calculation) -> tuple:
    """语义签名：用于跨视图比较，不看格式。"""
    return (
        calc.result,
        calc.unit_code.value if calc.unit_code else None,
        calc.precision,
        calc.rounding,
        calc.task_id,
        calc.calc_id,
    )


def semantically_equal(a: Calculation, b: Calculation) -> bool:
    return calc_signature(a) == calc_signature(b)
