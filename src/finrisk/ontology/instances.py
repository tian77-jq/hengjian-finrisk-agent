"""域对象 → 本体实例与三元组的映射。

`domain.py` 的对象是**存储**对象：外键、状态、修订号。这里把它们投影成
本体实例，回答用户要的那几个问题——"这份 PDF 属于谁、和另一个是什么关系、
又导致了什么"。投影是**单向只读**的：不改任何存储对象，只产出一张图。

关键约束（写对外材料必须原样带上）
------------------------------
- 图里的节点 id 直接复用存储层 id（`TSK-` / `DOC-` / `FCT-` …），
  因此不存在"图里的对象找不到原件"的情况。
- 每条边在 `Graph.validate()` 里按本体的 domain/range 校验：
  方向写反、域外连接会**报错**，不是静默接受。
- 图上没有推断：`causes` 不会因为两件事相邻就自动生成；只有显式传入的
  事实才有边。本体提供的是**词汇与约束**，不是自动推理机。
- 未在词表中登记的指标会以 `registered=False` 出现在图里并单独列出，
  **绝不**就近归并到某个已登记指标。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Mapping, Sequence

from .catalog import ONTOLOGY
from .model import Ontology
from .terms import METRICS

CONTRACT = "fin-ontology-graph-v1"


def _get(obj, *names, default=None):
    for name in names:
        if isinstance(obj, Mapping):
            if name in obj and obj[name] is not None:
                return obj[name]
        else:
            val = getattr(obj, name, None)
            if val is not None:
                return val
    return default


def _jsonable(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if hasattr(value, "value") and hasattr(value, "name"):   # StrEnum
        return value.value
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


@dataclass(frozen=True, slots=True)
class Node:
    node_id: str
    concept: str
    attrs: tuple[tuple[str, object], ...] = ()

    def attr(self, name: str, default=None):
        for k, v in self.attrs:
            if k == name:
                return v
        return default

    def as_dict(self) -> dict:
        return {"id": self.node_id, "concept": self.concept,
                "concept_label": (ONTOLOGY.concept(self.concept).label
                                  if ONTOLOGY.concept(self.concept) else None),
                "attrs": {k: _jsonable(v) for k, v in self.attrs}}


@dataclass(frozen=True, slots=True)
class Edge:
    subject: str
    predicate: str
    object: str

    def as_dict(self) -> dict:
        prop = ONTOLOGY.props_by_code.get(self.predicate)
        return {"s": self.subject, "p": self.predicate,
                "p_label": prop.label if prop else None, "o": self.object}


@dataclass(frozen=True, slots=True)
class Graph:
    """只读图。构造后不改；校验与导出都不写回存储。"""

    contract: str = CONTRACT
    ontology_version: str = "v1"
    ontology_fingerprint: str = ""
    nodes: tuple[Node, ...] = ()
    edges: tuple[Edge, ...] = ()

    @property
    def by_id(self) -> dict[str, Node]:
        return {n.node_id: n for n in self.nodes}

    # ------------------------------------------------------------------ 查询
    def out_edges(self, node_id: str, predicate: str | None = None) -> tuple[Edge, ...]:
        return tuple(e for e in self.edges
                     if e.subject == node_id and (predicate is None or e.predicate == predicate))

    def in_edges(self, node_id: str, predicate: str | None = None) -> tuple[Edge, ...]:
        return tuple(e for e in self.edges
                     if e.object == node_id and (predicate is None or e.predicate == predicate))

    def neighbours(self, node_id: str) -> tuple[str, ...]:
        out = [e.object for e in self.out_edges(node_id)]
        back = [e.subject for e in self.in_edges(node_id)]
        return tuple(dict.fromkeys(out + back))

    def path(self, start: str, end: str, *, max_depth: int = 6) -> tuple[tuple[str, ...], ...]:
        """所有简单路径（关系码序列）。用于回答"它和它是什么关系"。

        只走**已声明**的边，不做推断；深度上限是为了防止大图爆炸。
        """
        results: list[tuple[str, ...]] = []

        def walk(cur: str, trail_edges: tuple[str, ...], seen: set[str], depth: int):
            if depth > max_depth:
                return
            if cur == end and trail_edges:
                results.append(trail_edges)
                return
            for e in self.out_edges(cur):
                if e.object in seen:
                    continue
                walk(e.object, trail_edges + (e.predicate,), seen | {e.object}, depth + 1)

        walk(start, (), {start}, 0)
        return tuple(results)

    def unregistered_metrics(self) -> tuple[str, ...]:
        return tuple(n.node_id for n in self.nodes
                     if n.concept == "FIN:Metric" and not n.attr("registered", False))

    def orphans(self) -> tuple[str, ...]:
        linked = {e.subject for e in self.edges} | {e.object for e in self.edges}
        return tuple(n.node_id for n in self.nodes if n.node_id not in linked)

    # ------------------------------------------------------------------ 校验
    def validate(self, onto: Ontology | None = None) -> tuple[str, ...]:
        """按本体校验每条边：关系存在、方向合法、基数不破。"""
        onto = onto or ONTOLOGY
        problems: list[str] = []
        if self.ontology_fingerprint and onto.fingerprint() != self.ontology_fingerprint:
            problems.append(
                f"图记录的本体指纹 {self.ontology_fingerprint} 与当前本体 "
                f"{onto.fingerprint()} 不一致")
        by_id = self.by_id
        for n in self.nodes:
            if onto.concept(n.concept) is None:
                problems.append(f"节点 {n.node_id} 的类型 {n.concept} 未在本体登记")

        counts: dict[tuple[str, str], int] = {}
        for e in self.edges:
            prop = onto.props_by_code.get(e.predicate)
            if prop is None:
                problems.append(f"边 {e.subject}-[{e.predicate}]->{e.object}：关系未登记")
                continue
            s, o = by_id.get(e.subject), by_id.get(e.object)
            if s is None or o is None:
                missing = e.subject if s is None else e.object
                problems.append(f"边 {e.subject}-[{e.predicate}]->{e.object}："
                                f"端点 {missing} 不在图里")
                continue
            if not any(onto.is_a(s.concept, d) for d in prop.domain):
                problems.append(
                    f"边 {e.subject}-[{prop.code}]->{e.object}：主语类型 {s.concept} "
                    f"不在域 {list(prop.domain)} 内")
            if not any(onto.is_a(o.concept, r) for r in prop.range):
                problems.append(
                    f"边 {e.subject}-[{prop.code}]->{e.object}：宾语类型 {o.concept} "
                    f"不在值域 {list(prop.range)} 内")
            if prop.functional:
                key = (e.subject, prop.code)
                counts[key] = counts.get(key, 0) + 1
        for (subject, pred), n in sorted(counts.items()):
            if n > 1:
                problems.append(f"{subject} 在函数式关系 {pred} 上有 {n} 个宾语（应至多 1 个）")
        for prop, subject, kind, limit in onto.cardinality:
            if kind != "max":
                continue
            actual = counts.get((subject, prop), 0)
            if actual > limit:
                problems.append(f"基数约束：{subject}.{prop} 至多 {limit}，实际 {actual}")
        return tuple(problems)

    def consistency(self) -> dict:
        """图级一致性摘要：**只报结构事实，不判业务对错**。"""
        metrics: dict[str, int] = {}
        for e in self.out_edges_by_predicate("FIN:aboutMetric"):
            metrics[e.object] = metrics.get(e.object, 0) + 1
        return {
            "contract": CONTRACT,
            "nodes": len(self.nodes), "edges": len(self.edges),
            "unregistered_metrics": list(self.unregistered_metrics()),
            "orphans": list(self.orphans()),
            "facts_per_metric": dict(sorted(metrics.items())),
            "explain": "只统计结构；数值是否正确由计算与校验层负责，本图不判断",
        }

    def out_edges_by_predicate(self, predicate: str) -> tuple[Edge, ...]:
        return tuple(e for e in self.edges if e.predicate == predicate)

    # ------------------------------------------------------------------ 导出
    def triples(self) -> tuple[dict, ...]:
        return tuple(e.as_dict() for e in self.edges)

    def as_dict(self) -> dict:
        return {"contract": self.contract, "ontology_version": self.ontology_version,
                "ontology_fingerprint": self.ontology_fingerprint,
                "nodes": [n.as_dict() for n in self.nodes],
                "edges": [e.as_dict() for e in self.edges],
                "consistency": self.consistency()}


class _Builder:
    def __init__(self) -> None:
        self._nodes: dict[str, Node] = {}
        self._edges: list[Edge] = []

    def node(self, node_id: str, concept: str, **attrs) -> str:
        if not node_id:
            raise ValueError("节点 id 不能为空")
        clean = tuple((k, v) for k, v in attrs.items() if v is not None)
        if node_id in self._nodes:
            old = self._nodes[node_id]
            if old.concept != concept:
                # 子类与父类之间重复登记是合法的（`DisclosedFact` 就是
                # `NumericFact`），保留**更具体**的那个；互不相干的两个类
                # 指向同一 id 才是真错误，必须炸掉而不是悄悄覆盖。
                if ONTOLOGY.is_a(old.concept, concept):
                    concept = old.concept
                elif ONTOLOGY.is_a(concept, old.concept):
                    pass
                else:
                    raise ValueError(
                        f"节点 {node_id} 已作为 {old.concept} 登记，不能再登记为 "
                        f"{concept}（两者在本体中无父子关系）")
            merged = dict(old.attrs)
            merged.update(dict(clean))
            self._nodes[node_id] = Node(node_id, concept, tuple(sorted(merged.items())))
        else:
            self._nodes[node_id] = Node(node_id, concept, tuple(sorted(clean)))
        return node_id

    def edge(self, subject: str, predicate: str, obj: str) -> None:
        if not subject or not obj:
            return
        item = Edge(subject, predicate, obj)
        if item not in self._edges:
            self._edges.append(item)


def _period_node(b: _Builder, start, end, period_type) -> str:
    ptype = _jsonable(period_type) or "duration_ytd"
    ps = _jsonable(start) or ""
    pe = _jsonable(end) or ""
    node_id = f"PER-{ps}_{pe}_{ptype}"
    concept = "FIN:InstantPeriod" if ptype == "instant" else "FIN:DurationPeriod"
    b.node(node_id, concept, periodStart=ps, periodEnd=pe, periodType=ptype)
    return node_id


def _metric_node(b: _Builder, field_code: str, label: str | None = None) -> str:
    """指标节点：词表里有的用 `MTR-` 码，没有的用 `MTD-` 码并标未登记。"""
    for m in METRICS:
        if m.code == field_code or m.label == (label or field_code):
            b.node(m.code, "FIN:Metric", fieldCode=m.code, label=m.label,
                   registered=True, statement=m.statement, unitHint=m.unit_hint)
            return m.code
    node_id = f"MTD-{field_code}"
    b.node(node_id, "FIN:Metric", fieldCode=field_code,
           label=label or field_code, registered=False)
    return node_id


def build_graph(*, task, documents: Sequence = (), evidences: Sequence = (),
                facts: Sequence = (), calculations: Sequence = (),
                claims: Sequence = ()) -> Graph:
    """把一次核验任务的存储对象投影成图。

    参数都接受 Mapping 或带同名属性的对象；缺字段就少一条边，不猜值。
    """
    b = _Builder()
    task_id = _get(task, "task_id")
    if not task_id:
        raise ValueError("task 必须带 task_id")

    issuer_id = _get(task, "issuer_id")
    listing_id = _get(task, "listing_id")
    task_period = None
    if _get(task, "period_start") and _get(task, "period_end"):
        task_period = _period_node(b, _get(task, "period_start"),
                                   _get(task, "period_end"), _get(task, "period_type"))

    b.node(task_id, "FIN:ReviewTask", taskType=_get(task, "task_type"),
           state=_get(task, "state"), version=_get(task, "version"))
    if issuer_id:
        b.node(issuer_id, "FIN:Issuer")
        b.edge(task_id, "FIN:reportsOn", issuer_id)
    if listing_id:
        b.node(listing_id, "FIN:Listing")
        if issuer_id:
            b.edge(issuer_id, "FIN:listedUnder", listing_id)
    if task_period:
        b.edge(task_id, "FIN:coversPeriod", task_period)

    # ---- 文档 ------------------------------------------------------------
    for d in documents:
        doc_id = _get(d, "doc_id")
        if not doc_id:
            continue
        b.node(doc_id, "FIN:DisclosureDocument",
               fileSha256=_get(d, "file_sha256"), pageCount=_get(d, "page_count"),
               disclosureAt=_get(d, "disclosure_ts"),
               parseStatus=_get(d, "parse_status"),
               reportType=_get(d, "report_type"))
        b.edge(doc_id, "FIN:belongsToTask", task_id)
        d_issuer = _get(d, "issuer_id") or issuer_id
        if d_issuer:
            b.node(d_issuer, "FIN:Issuer")
            b.edge(doc_id, "FIN:hasIssuer", d_issuer)
        if _get(d, "period_start") and _get(d, "period_end"):
            p = _period_node(b, _get(d, "period_start"), _get(d, "period_end"),
                             _get(d, "period_type") or "duration_ytd")
            b.edge(doc_id, "FIN:coversPeriod", p)
        prev = _get(d, "supersedes_doc_id")
        if prev:
            b.node(prev, "FIN:DisclosureDocument")
            b.edge(doc_id, "FIN:supersedes", prev)

    # ---- 证据 ------------------------------------------------------------
    for e in evidences:
        evd = _get(e, "evidence_id")
        if not evd:
            continue
        b.node(evd, "FIN:Evidence", page=_get(e, "page"),
               quote=_get(e, "quote"), quoteSha256=_get(e, "quote_sha256"),
               blockType=_get(e, "block_type"))
        doc = _get(e, "doc_id")
        if doc:
            b.node(doc, "FIN:DisclosureDocument")
            b.edge(evd, "FIN:evidencedBy", doc)

    # ---- 事实 ------------------------------------------------------------
    for f in facts:
        fact_id = _get(f, "fact_id")
        key = _get(f, "key") or {}
        if not fact_id:
            continue
        concept = "FIN:DisclosedFact"
        if _get(f, "derived_from_calc") or _get(f, "derivedFromCalc"):
            concept = "FIN:DerivedValue"
        b.node(fact_id, concept,
               value=_get(f, "normalized_value", "normalizedValue"),
               unitCode=_get(f, "unit_code", "unitCode"),
               currency=_get(f, "currency"),
               literal=_get(f, "raw_value_str", "rawValueStr"),
               basis=_jsonable(_get(f, "basis") or _get(key, "basis")),
               adjustment=_jsonable(_get(f, "adjustment") or _get(key, "adjustment")))
        b.edge(fact_id, "FIN:belongsToTask", task_id)
        field_code = _get(f, "field_code", "fieldCode") or _get(key, "field_code")
        if field_code:
            mnode = _metric_node(b, str(field_code))
            b.edge(fact_id, "FIN:aboutMetric", mnode)
        entity = _get(f, "entity_id") or _get(key, "entity_id")
        if entity:
            b.node(entity, "FIN:Entity")
            b.edge(fact_id, "FIN:measuredFor", entity)
        ps = _get(f, "period_start") or _get(key, "period_start")
        pe = _get(f, "period_end") or _get(key, "period_end")
        if ps and pe:
            ptype = _jsonable(_get(f, "period_type") or _get(key, "period_type")
                              or "duration_ytd")
            p = _period_node(b, ps, pe, ptype)
            b.edge(fact_id, "FIN:appliesToPeriod", p)
        evd = _get(f, "evidence_id")
        if evd:
            b.node(evd, "FIN:Evidence")
            # 事实→原文用 `backedBy`，不能用 `cites`（后者只允许结论使用）；
            # 这个区分由本体 domain 强制，写错会在 validate 里报出来。
            b.edge(fact_id, "FIN:backedBy", evd)
        derived = _get(f, "derived_from_calc")
        if derived:
            b.node(derived, "FIN:DerivedValue")
            b.edge(fact_id, "FIN:derivedFrom", derived)

    # ---- 计算 ------------------------------------------------------------
    for c in calculations:
        calc_id = _get(c, "calc_id")
        if not calc_id:
            continue
        b.node(calc_id, "FIN:DerivedValue", value=_get(c, "result"),
               unitCode=_get(c, "unit_code"), specCode=_get(c, "spec_code"),
               formula=_get(c, "formula"), status=_jsonable(_get(c, "status")))
        b.edge(calc_id, "FIN:belongsToTask", task_id)
        for inp in _get(c, "inputs") or ():
            ref = _get(inp, "ref_id")
            if not ref:
                continue
            # 输入可能是事实，也可能是另一个计算：按 kind 决定类型，不一律当事实，
            # 否则同一节点会被登记成两种类型（构造函数会直接报错）。
            kind = _jsonable(_get(inp, "kind")) or "fact"
            b.node(ref, "FIN:DerivedValue" if kind == "calc" else "FIN:NumericFact")
            b.edge(calc_id, "FIN:derivedFrom", ref)

    # ---- 结论 ------------------------------------------------------------
    for cl in claims:
        claim_id = _get(cl, "claim_id")
        if not claim_id:
            continue
        ctype = _jsonable(_get(cl, "claim_type")) or "qualitative"
        concept = "FIN:NumericClaim" if ctype == "numeric" else "FIN:QualitativeClaim"
        b.node(claim_id, concept, claimType=ctype, claimText=_get(cl, "text"),
               reviewState=_jsonable(_get(cl, "review_state")),
               supportStatus=_jsonable(_get(cl, "support_status")))
        b.edge(claim_id, "FIN:belongsToTask", task_id)
        for ref in _get(cl, "refs") or ():
            rid = _get(ref, "ref_id")
            kind = _jsonable(_get(ref, "kind")) or ""
            if not rid:
                continue
            if kind == "fact":
                b.node(rid, "FIN:NumericFact")
                b.edge(claim_id, "FIN:asserts", rid)
            elif kind == "calc":
                b.node(rid, "FIN:DerivedValue")
                b.edge(claim_id, "FIN:asserts", rid)
            elif kind == "evidence":
                b.node(rid, "FIN:Evidence")
                b.edge(claim_id, "FIN:cites", rid)
            elif kind == "document":
                b.node(rid, "FIN:DisclosureDocument")
                b.edge(claim_id, "FIN:cites", rid)

    return Graph(ontology_version=ONTOLOGY.version,
                 ontology_fingerprint=ONTOLOGY.fingerprint(),
                 nodes=tuple(b._nodes[k] for k in sorted(b._nodes)),
                 edges=tuple(b._edges))


def describe(graph: Graph, node_id: str, *, label_map: Mapping[str, str] | None = None) -> dict:
    """单个节点的对外描述：它是什么、和谁有哪种关系。"""
    node = graph.by_id.get(node_id)
    if node is None:
        return {"found": False, "node_id": node_id}
    label_map = label_map or {}

    def name(x: str) -> str:
        if x in label_map:
            return label_map[x]
        n = graph.by_id.get(x)
        if n is not None:
            lab = ONTOLOGY.concept(n.concept)
            return f"{lab.label if lab else n.concept}({x})"
        return x

    out = []
    for e in graph.out_edges(node_id):
        prop = ONTOLOGY.props_by_code.get(e.predicate)
        out.append({"relation": prop.label if prop else e.predicate,
                    "relation_code": e.predicate, "target": name(e.object)})
    incoming = []
    for e in graph.in_edges(node_id):
        prop = ONTOLOGY.props_by_code.get(e.predicate)
        incoming.append({"relation": prop.label if prop else e.predicate,
                         "relation_code": e.predicate, "source": name(e.subject)})
    concept = ONTOLOGY.concept(node.concept)
    return {"found": True, "node_id": node_id,
            "type": concept.label if concept else node.concept,
            "type_code": node.concept,
            "attributes": {k: _jsonable(v) for k, v in node.attrs},
            "relations": out, "referenced_by": incoming,
            "explain": "只描述已登记的关系；图里没有的不等于业务上不存在"}


def dumps(graph: Graph) -> str:
    return json.dumps(graph.as_dict(), ensure_ascii=False, indent=2, default=str)


def stats() -> dict:
    return {"contract": CONTRACT, "metrics_in_terms": len(METRICS),
            "ontology": ONTOLOGY.stats()}
