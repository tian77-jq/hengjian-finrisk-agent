"""本体与实例图的导出：JSON-LD（外部对齐）与 Turtle（给人看/给工具读）。

为什么两种格式都要
------------------
- JSON-LD 保留完整结构，供别的系统按 `@context` 对齐；它包含中文规范名，
  外部不必猜缩写。
- Turtle 更接近人读，评审时可以直接看出"谁和谁是哪种关系"。

边界：导出是**只读快照**，不含推断三元组；逆关系不重复展开（`inverse`
已在结构中声明，消费者可按需展开）。
"""
from __future__ import annotations

import json

from .catalog import ONTOLOGY
from .model import Ontology
from .instances import Graph

CONTRACT = "fin-ontology-export-v1"

#: 输出前缀：只用于 Turtle 的紧凑写法，不改变语义。
_NS = "https://finrisk.local/ontology#"


def _escape(text: str) -> str:
    return (text.replace("\\", "\\\\").replace('"', '\\"')
            .replace("\n", "\\n").replace("\r", "\\r"))


def _literal(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return '"' + _escape(str(value)) + '"'


def ontology_jsonld(onto: Ontology | None = None) -> dict:
    """本体目录的 JSON-LD 表示。"""
    onto = onto or ONTOLOGY
    graph: list[dict] = []
    for c in onto.concepts:
        item = {"@id": _NS + c.code.split(":", 1)[-1], "@type": "Class",
                "code": c.code, "label": c.label, "definition": c.definition,
                "abstract": c.abstract}
        if c.parent:
            item["subClassOf"] = _NS + c.parent.split(":", 1)[-1]
        if c.aliases:
            item["altLabel"] = list(c.aliases)
        if c.requires_provenance:
            item["requiresProvenance"] = True
        graph.append(item)
    for p in onto.object_properties:
        graph.append({
            "@id": _NS + p.code.split(":", 1)[-1], "@type": "ObjectProperty",
            "code": p.code, "label": p.label, "definition": p.definition,
            "domain": [_NS + d.split(":", 1)[-1] for d in p.domain],
            "range": [_NS + r.split(":", 1)[-1] for r in p.range],
            "inverseOf": (_NS + p.inverse.split(":", 1)[-1]) if p.inverse else None,
            "functional": p.functional,
        })
    for d in onto.data_properties:
        graph.append({
            "@id": _NS + d.code.split(":", 1)[-1], "@type": "DatatypeProperty",
            "code": d.code, "label": d.label, "definition": d.definition,
            "domain": [_NS + x.split(":", 1)[-1] for x in d.domain],
            "datatype": d.datatype, "required": d.required,
        })
    return {"@context": {"@vocab": _NS, "label": "http://www.w3.org/2000/01/rdf-schema#label",
                         "altLabel": "http://www.w3.org/2004/02/skos/core#altLabel",
                         "definition": "http://www.w3.org/2004/02/skos/core#definition"},
            "@id": _NS + "fin-ontology-" + onto.version,
            "contract": "fin-ontology-v1", "version": onto.version,
            "fingerprint": onto.fingerprint(),
            "cardinality": [list(x) for x in onto.cardinality],
            "notes": list(onto.notes),
            "@graph": graph}


def graph_jsonld(graph: Graph) -> dict:
    """实例图的 JSON-LD 表示。节点 id 就是存储层 id，便于回溯。"""
    nodes = []
    for n in graph.nodes:
        item = {"@id": n.node_id, "@type": n.concept, "attrs": {}}
        for k, v in n.attrs:
            item["attrs"][k] = (str(v) if not isinstance(v, (int, float, bool)) else v)
        nodes.append(item)
    rels = [{"subject": e.subject, "predicate": e.predicate,
             "predicate_label": (ONTOLOGY.props_by_code[e.predicate].label
                                 if e.predicate in ONTOLOGY.props_by_code else None),
             "object": e.object} for e in graph.edges]
    return {"@context": {"@vocab": _NS},
            "contract": graph.contract,
            "ontology_version": graph.ontology_version,
            "ontology_fingerprint": graph.ontology_fingerprint,
            "nodes": nodes, "relations": rels}


def graph_ttl(graph: Graph) -> str:
    """Turtle 快照：先声明节点，再逐条关系。"""
    lines: list[str] = [
        f"@prefix fin: <{_NS}> .",
        "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .",
        "",
        f"# contract: {graph.contract}  ontology: {graph.ontology_version}"
        f"  fingerprint: {graph.ontology_fingerprint}",
    ]
    for n in graph.nodes:
        short = n.concept.split(":", 1)[-1]
        lines.append(f"<{n.node_id}> a fin:{short} ;")
        attrs = list(n.attrs)
        for i, (k, v) in enumerate(attrs):
            sep = ";" if i < len(attrs) - 1 else "."
            lines.append(f"    fin:{k} {_literal(v)} {sep}")
        if not attrs:
            lines[-1] = f"<{n.node_id}> a fin:{short} ."
    lines.append("")
    for e in graph.edges:
        pred = e.predicate.split(":", 1)[-1]
        lines.append(f"<{e.subject}> fin:{pred} <{e.object}> .")
    return "\n".join(lines) + "\n"


def dumps_ontology(onto: Ontology | None = None) -> str:
    return json.dumps(ontology_jsonld(onto), ensure_ascii=False, indent=2)


def stats() -> dict:
    onto = ONTOLOGY
    return {"contract": CONTRACT, "triples_in_catalog":
            len(onto.concepts) + len(onto.object_properties) + len(onto.data_properties)}
