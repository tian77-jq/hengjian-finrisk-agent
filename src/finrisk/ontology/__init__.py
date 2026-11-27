"""财报核验域本体（`fin-ontology-v1`）。

模块划分
--------
- `model`    ：类/关系/数据属性的元模型与全量校验；
- `catalog`  ：本体的**手工目录**（写死的类、关系、槽位、基数）；
- `terms`    ：指标受控词表与表述归一（一致性落在这里）；
- `instances`：把域对象投影成实例图并可校验；
- `exports`  ：JSON-LD / Turtle 导出。

这个包解决什么问题
------------------
1. **说法一致**：同一概念只有一个规范名，别名只用于归一；跨模型表述能被
   折到同一组规范名上（`terms.consistency_report`）。
2. **关系有语义**：不只是"有外键"，而是"是哪种关系"——`导致`/`先于`/
   `产生义务`/`源自`/`与…矛盾`/`取代`。方向由本体约束，写反会报错。
3. **可回溯**：图节点 id 直接复用存储层 id（`TSK-`/`DOC-`/`FCT-`），
   从结论可以沿 `asserts → derivedFrom → cites → evidencedBy` 走回原文。

边界（对外材料必须原样带上）
------------------------------
- 手工维护的小本体，不声称覆盖整个金融域；未登记术语一律 `unknown`。
- **不做自动推理**：只有显式给出的关系才有边，相邻不等于因果。
- **不产生事实、不计算数值**；数值正确性由计算与校验层负责。
- 一致性指**术语归一**，不是语义等价；跨语言与长句改写仍会失败。
"""
from __future__ import annotations

from .catalog import ONTOLOGY, VERSION, ontology
from .exports import (dumps_ontology, graph_jsonld, graph_ttl, ontology_jsonld)
from .instances import (CONTRACT as GRAPH_CONTRACT, Edge, Graph, Node,
                        build_graph, describe, dumps)
from .model import (CONTRACT, Concept, DataProperty, ObjectProperty, Ontology,
                    OntologyError)
from .terms import (AMBIGUOUS, CONTRACT as TERMS_CONTRACT, METRICS, Metric,
                    MetricHit, aliases_for_memory, canon, consistency_report,
                    find_ambiguous, find_metrics, fold, stats as terms_stats)

__all__ = [
    "ONTOLOGY", "VERSION", "ontology",
    "CONTRACT", "Concept", "DataProperty", "ObjectProperty", "Ontology",
    "OntologyError",
    "Graph", "Node", "Edge", "build_graph", "describe", "dumps", "GRAPH_CONTRACT",
    "METRICS", "Metric", "MetricHit", "AMBIGUOUS", "TERMS_CONTRACT",
    "canon", "find_metrics", "find_ambiguous", "consistency_report",
    "aliases_for_memory", "fold", "terms_stats",
    "ontology_jsonld", "graph_jsonld", "graph_ttl", "dumps_ontology",
]
