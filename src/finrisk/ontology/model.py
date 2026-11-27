"""本体元模型：类（Concept）、对象属性（关系）、数据属性。

为什么需要这一层
----------------
`domain.py` 里的 `Task/Document/Fact/Calculation/Claim` 是**存储与计算**对象，
它们的字段名服务的是写入与校验；而对外解释、跨模型表述、跨文献对齐需要的
是**概念层的同一套说法**。两者不是一回事：

- 存储层可以说 `FactRevision.raw_value_str`，但两个模型解释同一件事时，
  一个说「营业总收入」、一个说「营业收入」，如果不落回同一个概念码，
  下游就无法判断它们说的是不是同一件事——这正是用户要求的"一致性"。
- 业务关系（这份 PDF 属于哪个主体、这份表格里的数支撑哪条结论、
  这个事件导致了哪个风险信号）在存储层只有外键，没有**语义**；
  外键能查出关联，但说不出"是哪种关联"。

因此本模块定义三件事，且只有这三件事：

1. **类**：一个概念只有一个规范中文名（`label`），别名只是检索入口；
2. **对象属性**：关系的域/值域显式声明，方向唯一，逆关系成对登记；
3. **数据属性**：字面量槽位，声明数据类型与是否必需。

边界（写对外材料必须原样带上）
------------------------------
- 这是**手工维护的小本体**（`fin-ontology-v1`），不是自动学习的本体，
  也不声称覆盖整个金融域；未登记的术语一律 `unknown`，不猜。
- 本体**不产生事实**、不计算数值；它只回答"这是什么、和什么有关系、
  该用什么规范名说"。
- 一致性指的是**术语归一**（同一概念同一说法），**不是**语义等价判定：
  两个不同概念不会被合并，跨语言与长句改写仍可能归一失败。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Iterable, Mapping

CONTRACT = "fin-ontology-v1"


class OntologyError(ValueError):
    """本体定义自身不合法（开发期错误，必须在导入时炸掉，不进入运行期兜底）。"""


@dataclass(frozen=True, slots=True)
class Concept:
    """一个概念（类）。

    `label` 是**唯一规范中文名**：对外解释、报告、跨模型对齐都用它。
    `aliases` 只用于把其它写法**归一到** `label`，永不反过来。
    """

    code: str
    label: str
    definition: str
    parent: str | None = None
    abstract: bool = False
    aliases: tuple[str, ...] = ()
    #: 该概念在业务上是否必须能回溯到披露原文（金额类为真）。
    requires_provenance: bool = False

    def as_dict(self) -> dict:
        return {"code": self.code, "label": self.label, "parent": self.parent,
                "abstract": self.abstract, "definition": self.definition,
                "aliases": list(self.aliases),
                "requires_provenance": self.requires_provenance}


@dataclass(frozen=True, slots=True)
class ObjectProperty:
    """关系（对象属性）。方向单一，逆关系成对登记。"""

    code: str
    label: str
    definition: str
    domain: tuple[str, ...]
    range: tuple[str, ...]
    inverse: str | None = None
    #: 函数式关系：同一主语在此关系上至多一个宾语（如 `hasIssuer`）。
    functional: bool = False

    def as_dict(self) -> dict:
        return {"code": self.code, "label": self.label, "domain": list(self.domain),
                "range": list(self.range), "inverse": self.inverse,
                "functional": self.functional, "definition": self.definition}


@dataclass(frozen=True, slots=True)
class DataProperty:
    """字面量槽位。`datatype` 用受控字符串，不接受自由文本类型名。"""

    code: str
    label: str
    definition: str
    domain: tuple[str, ...]
    datatype: str
    required: bool = False

    def as_dict(self) -> dict:
        return {"code": self.code, "label": self.label, "domain": list(self.domain),
                "datatype": self.datatype, "required": self.required,
                "definition": self.definition}


#: 受控数据类型。`enum:<Code>` 表示引用另一个概念的取值集合。
DATATYPES = frozenset({"string", "text", "decimal", "integer", "date",
                       "datetime", "boolean", "duration"})


@dataclass(frozen=True, slots=True)
class Ontology:
    """一份本体：导入时全量校验，构造后不可变。"""

    version: str
    concepts: tuple[Concept, ...]
    object_properties: tuple[ObjectProperty, ...]
    data_properties: tuple[DataProperty, ...] = ()
    #: 关系上的基数约束：`(property_code, subject_concept, "max"|"min", n)`。
    cardinality: tuple[tuple[str, str, str, int], ...] = ()
    notes: tuple[str, ...] = ()

    # ------------------------------------------------------------------ 索引
    @property
    def by_code(self) -> dict[str, Concept]:
        return {c.code: c for c in self.concepts}

    @property
    def props_by_code(self) -> dict[str, ObjectProperty]:
        return {p.code: p for p in self.object_properties}

    @property
    def data_by_code(self) -> dict[str, DataProperty]:
        return {d.code: d for d in self.data_properties}

    def concept(self, code: str) -> Concept | None:
        return self.by_code.get(code)

    def ancestors(self, code: str) -> tuple[str, ...]:
        """自然序（近祖先在前）。环在构造时已被拒绝，这里不防御。"""
        out: list[str] = []
        cur = self.by_code.get(code)
        seen: set[str] = set()
        while cur is not None and cur.parent and cur.parent not in seen:
            out.append(cur.parent)
            seen.add(cur.parent)
            cur = self.by_code.get(cur.parent)
        return tuple(out)

    def is_a(self, child: str, ancestor: str) -> bool:
        """包含自身：`is_a("X","X")` 为真（概念的子类自反性）。"""
        return child == ancestor or ancestor in self.ancestors(child)

    def descendants(self, code: str) -> tuple[str, ...]:
        return tuple(c.code for c in self.concepts
                     if c.code != code and self.is_a(c.code, code))

    def properties_for(self, concept: str) -> tuple[str, ...]:
        """该概念（含祖先）可用的对象属性：域必须包含自身或某个祖先。"""
        chain = (concept,) + self.ancestors(concept)
        return tuple(p.code for p in self.object_properties
                     if any(self.is_a(x, d) for x in chain for d in p.domain))

    # ------------------------------------------------------------------ 校验
    def validate(self) -> tuple[str, ...]:
        """返回问题清单；空元组表示通过。构造器会直接抛错，这里供测试逐项断言。"""
        problems: list[str] = []
        codes = [c.code for c in self.concepts]
        if len(set(codes)) != len(codes):
            dup = sorted({c for c in codes if codes.count(c) > 1})
            problems.append(f"概念码重复：{dup}")
        labels = [c.label for c in self.concepts]
        if len(set(labels)) != len(labels):
            dup = sorted({x for x in labels if labels.count(x) > 1})
            problems.append(f"规范名重复（同一说法不能指两个概念）：{dup}")

        known = set(codes)
        for c in self.concepts:
            if c.parent is not None and c.parent not in known:
                problems.append(f"{c.code} 的父类 {c.parent} 未登记")
            for a in c.aliases:
                if a == c.label:
                    problems.append(f"{c.code} 的别名与规范名相同：{a}")

        # 别名/规范名跨概念碰撞：这是"一致性"的硬约束，必须报错而不是取其一。
        owners: dict[str, set[str]] = {}
        for c in self.concepts:
            for name in (c.label, *c.aliases):
                owners.setdefault(name, set()).add(c.code)
        for name, who in sorted(owners.items()):
            if len(who) > 1:
                problems.append(f"术语 {name!r} 同时指向 {sorted(who)}（必须只保留一个规范归属）")

        # 无环
        for c in self.concepts:
            seen: set[str] = set()
            cur = c
            while cur.parent:
                if cur.parent in seen or cur.parent == c.code:
                    problems.append(f"{c.code} 的父类链有环")
                    break
                seen.add(cur.parent)
                nxt = self.by_code.get(cur.parent)
                if nxt is None:
                    break
                cur = nxt

        pp = [p.code for p in self.object_properties]
        if len(set(pp)) != len(pp):
            problems.append(f"对象属性码重复：{sorted({x for x in pp if pp.count(x) > 1})}")
        pp_set = set(pp)
        for p in self.object_properties:
            for d in p.domain:
                if d not in known:
                    problems.append(f"{p.code} 的域 {d} 未登记")
            for r in p.range:
                if r not in known:
                    problems.append(f"{p.code} 的值域 {r} 未登记")
            if p.inverse is not None:
                if p.inverse not in pp_set:
                    problems.append(f"{p.code} 的逆关系 {p.inverse} 未登记")
                else:
                    back = self.props_by_code[p.inverse]
                    if back.inverse != p.code:
                        problems.append(
                            f"{p.code}.inverse={p.inverse}，但 {p.inverse}.inverse="
                            f"{back.inverse!r}（逆关系必须成对）")

        dd = [d.code for d in self.data_properties]
        if len(set(dd)) != len(dd):
            problems.append(f"数据属性码重复：{sorted({x for x in dd if dd.count(x) > 1})}")
        for d in self.data_properties:
            for x in d.domain:
                if x not in known:
                    problems.append(f"{d.code} 的域 {x} 未登记")
            base = d.datatype.split(":", 1)[0]
            if base == "enum":
                if d.datatype.split(":", 1)[1] not in known:
                    problems.append(f"{d.code} 的枚举类型 {d.datatype} 未登记为概念")
            elif base not in DATATYPES:
                problems.append(f"{d.code} 的数据类型 {d.datatype!r} 不在受控集合内")

        for prop, subject, kind, n in self.cardinality:
            if prop not in pp_set:
                problems.append(f"基数约束引用未登记关系 {prop}")
            if subject not in known:
                problems.append(f"基数约束引用未登记概念 {subject}")
            if kind not in ("min", "max"):
                problems.append(f"基数约束类型只能是 min/max，收到 {kind!r}")
            if n < 0:
                problems.append(f"基数约束数量不能为负：{prop}/{subject}={n}")
        return tuple(problems)

    def __post_init__(self) -> None:
        problems = self.validate()
        if problems:
            raise OntologyError("本体定义不合法：\n- " + "\n- ".join(problems))

    # ------------------------------------------------------------------ 指纹
    def fingerprint(self) -> str:
        """本体身份：任何定义变化都会改变它，供产物标注"用哪一版本体解释的"。"""
        body = {
            "contract": CONTRACT, "version": self.version,
            "concepts": [c.as_dict() for c in self.concepts],
            "object_properties": [p.as_dict() for p in self.object_properties],
            "data_properties": [d.as_dict() for d in self.data_properties],
            "cardinality": [list(x) for x in self.cardinality],
        }
        raw = json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:16]

    def stats(self) -> dict:
        return {"contract": CONTRACT, "version": self.version,
                "fingerprint": self.fingerprint(),
                "concepts": len(self.concepts),
                "object_properties": len(self.object_properties),
                "data_properties": len(self.data_properties),
                "abstract_concepts": sum(1 for c in self.concepts if c.abstract)}


def build(*, version: str, concepts: Iterable[Concept],
          object_properties: Iterable[ObjectProperty],
          data_properties: Iterable[DataProperty] = (),
          cardinality: Iterable[tuple[str, str, str, int]] = (),
          notes: Iterable[str] = ()) -> Ontology:
    return Ontology(version=version, concepts=tuple(concepts),
                    object_properties=tuple(object_properties),
                    data_properties=tuple(data_properties),
                    cardinality=tuple(cardinality), notes=tuple(notes))
