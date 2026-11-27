"""EVAL-054：财报域本体的回归用例。

覆盖五件事，每件都有正例与反例（只有正例等于没验）：

1. 本体导入即全量校验：别名跨概念重名、父类缺失、逆关系不成对、
   数据类型越界，必须在**构造时**炸掉，而不是运行期兜底。
2. 子类语义：`DisclosedFact is_a NumericFact`，`is_a` 自反，环被拒。
3. 术语归一：最长优先、歧义不猜、全角与空格折叠。
4. 实例图：合法图校验通过、写反方向被拦、未登记指标单独列出、
   结论能沿关系走回原文。
5. 一致性：表述收敛判定，以及记忆扩展与词表**同一真相源**。
"""
from __future__ import annotations

import pytest

from finrisk.capability.memory import _ALIASES
from finrisk.ontology import (ONTOLOGY, Concept, ObjectProperty, OntologyError,
                              build_graph, canon, consistency_report, describe,
                              find_ambiguous, find_metrics, ontology,
                              ontology_jsonld, graph_ttl)
from finrisk.ontology.model import build as build_ontology
from finrisk.ontology.terms import search_hints


# --------------------------------------------------------------------------- #
# 1. 本体校验：定义错误必须在导入时炸掉
# --------------------------------------------------------------------------- #
def test_catalog_imports_and_is_self_consistent():
    problems = ONTOLOGY.validate()
    assert problems == ()
    assert ONTOLOGY.stats()["concepts"] >= 30
    assert ONTOLOGY.stats()["object_properties"] >= 30


def test_fingerprint_is_deterministic():
    again = ontology()
    assert again.fingerprint() == ONTOLOGY.fingerprint()


def test_alias_shared_by_two_concepts_is_rejected():
    """同一说法指向两个概念必须报错：这是"一致性"的硬约束。"""
    with pytest.raises(OntologyError, match="术语"):
        build_ontology(version="t",
                       concepts=[Concept("FIN:A", "甲", "x", aliases=("共名",)),
                                 Concept("FIN:B", "乙", "y", aliases=("共名",))],
                       object_properties=[])


def test_duplicate_label_is_rejected():
    with pytest.raises(OntologyError, match="规范名重复"):
        build_ontology(version="t",
                       concepts=[Concept("FIN:A", "同名", "x"),
                                 Concept("FIN:B", "同名", "y")],
                       object_properties=[])


def test_missing_parent_is_rejected():
    with pytest.raises(OntologyError, match="父类"):
        build_ontology(version="t",
                       concepts=[Concept("FIN:A", "甲", "x", parent="FIN:NOPE")],
                       object_properties=[])


def test_parent_cycle_is_rejected():
    with pytest.raises(OntologyError, match="环"):
        build_ontology(version="t",
                       concepts=[Concept("FIN:A", "甲", "x", parent="FIN:B"),
                                 Concept("FIN:B", "乙", "y", parent="FIN:A")],
                       object_properties=[])


def test_one_sided_inverse_is_rejected():
    """逆关系必须成对登记，只有单边声明说明建模漏了一半。"""
    with pytest.raises(OntologyError, match="逆关系"):
        build_ontology(version="t",
                       concepts=[Concept("FIN:A", "甲", "x"), Concept("FIN:B", "乙", "y")],
                       object_properties=[
                           ObjectProperty("FIN:p", "指向", "x", domain=("FIN:A",),
                                          range=("FIN:B",), inverse="FIN:q"),
                           ObjectProperty("FIN:q", "回指", "y", domain=("FIN:B",),
                                          range=("FIN:A",))])


def test_unknown_datatype_is_rejected():
    from finrisk.ontology.model import DataProperty
    with pytest.raises(OntologyError, match="数据类型"):
        build_ontology(version="t",
                       concepts=[Concept("FIN:A", "甲", "x")],
                       object_properties=[],
                       data_properties=[DataProperty("FIN:v", "值", "x",
                                                     domain=("FIN:A",),
                                                     datatype="blob")])


# --------------------------------------------------------------------------- #
# 2. 子类语义
# --------------------------------------------------------------------------- #
def test_subclass_relation_and_reflexivity():
    assert ONTOLOGY.is_a("FIN:DisclosedFact", "FIN:NumericFact")
    assert ONTOLOGY.is_a("FIN:NumericFact", "FIN:NumericFact")      # 自反
    assert not ONTOLOGY.is_a("FIN:NumericFact", "FIN:DisclosedFact")  # 不反向
    assert "FIN:NumericFact" in ONTOLOGY.ancestors("FIN:DisclosedFact")


def test_descendants_and_properties_for():
    kids = ONTOLOGY.descendants("FIN:NumericFact")
    assert "FIN:DisclosedFact" in kids and "FIN:DerivedValue" in kids
    props = ONTOLOGY.properties_for("FIN:DisclosedFact")
    assert "FIN:aboutMetric" in props and "FIN:backedBy" in props


# --------------------------------------------------------------------------- #
# 3. 术语归一
# --------------------------------------------------------------------------- #
def test_longest_match_wins():
    hits = find_metrics("经营现金流为正，现金流整体承压")
    labels = [h.metric.label for h in hits]
    assert labels == ["经营活动现金流量净额"]
    # 「现金流」剩下的那处才是歧义
    assert [a.surface for a in find_ambiguous("现金流整体承压")] == ["现金流"]


def test_longest_match_wins_across_metrics():
    """跨指标的包含关系是真风险：「净利润」是「归母净利润」的子串。

    按长度优先才能命中「归母净利润」；一旦退回字典序，这条会被切成
    「净利润」+ 残留「归母」，等于把母公司口径的归属搞错。
    """
    hits = find_metrics("归母净利润 133,368 万元")
    assert [h.metric.label for h in hits] == ["归母净利润"]
    assert hits[0].metric.code == "MTR-NET-PROFIT-PARENT"


def test_ambiguous_not_reported_inside_longer_metric():
    """「经营现金流」已被长指标覆盖，其中的「现金流」不该再报歧义。"""
    assert find_ambiguous("经营现金流为正") == []


def test_ambiguous_term_is_not_guessed():
    amb = find_ambiguous("公司利润同比下滑")
    assert len(amb) == 1 and len(amb[0].candidates) >= 3
    assert find_metrics("公司利润同比下滑") == []


def test_fold_handles_fullwidth_and_spaces():
    assert canon("ＲＯＥ") == "净资产收益率"
    assert canon("E P S") == "基本每股收益"
    assert canon("不良率") == "不良贷款率"


def test_unknown_term_stays_unknown():
    assert canon("玄学指标") is None


def test_consistency_report_converges():
    report = consistency_report([
        "本期营业收入 133,368 万元，同比增长 6.73%",
        "营收 133,368 万元，增幅 6.73%",
        "营业额本年 13.34 亿元，增幅 6.73%",
    ])
    assert report["converged"] is True
    assert report["common_metrics"] == ["营业收入"]


def test_consistency_report_detects_divergence():
    report = consistency_report([
        "营业收入同比增长",
        "净利润同比增长",
    ])
    assert report["converged"] is False
    assert set(report["all_metrics"]) == {"营业收入", "净利润"}


def test_memory_aliases_come_from_same_source():
    """检索扩展与对外表述共用一张表，不能各自维护。"""
    assert _ALIASES == search_hints()
    table = dict(_ALIASES)
    assert table["营收"] == ("营业收入",)


# --------------------------------------------------------------------------- #
# 4. 实例图
# --------------------------------------------------------------------------- #
TASK = {"task_id": "TSK-t", "task_type": "risk_review",
        "issuer_id": "ISS-1", "listing_id": "LST-SH:601328",
        "period_start": "2026-01-01", "period_end": "2026-09-30",
        "period_type": "duration_ytd", "state": "in_progress", "version": 1}
DOC = {"doc_id": "DOC-1", "issuer_id": "ISS-1",
       "period_start": "2026-01-01", "period_end": "2026-09-30",
       "period_type": "duration_ytd", "parse_status": "ok"}
EVD = {"evidence_id": "EVD-1", "doc_id": "DOC-1", "page": 12,
       "quote": "营业收入 133,368", "quote_sha256": "b" * 64}
FACT = {"fact_id": "FCT-1",
        "key": {"field_code": "MTR-REVENUE", "entity_id": "ENT-1",
                "basis": "consolidated", "adjustment": "na",
                "period_start": "2026-01-01", "period_end": "2026-09-30",
                "period_type": "duration_ytd"},
        "normalized_value": "133368", "unit_code": "CNY_THOUSAND",
        "currency": "CNY", "raw_value_str": "133,368", "evidence_id": "EVD-1"}
CALC = {"calc_id": "CAL-1", "result": "6.7295", "unit_code": "PCT",
        "spec_code": "growth_yoy", "formula": "(a-b)/b", "status": "applied",
        "inputs": [{"ref_id": "FCT-1", "kind": "fact"}]}
CLAIM = {"claim_id": "CLM-1", "claim_type": "numeric",
         "text": "营业收入同比增长 6.73%", "review_state": "pending",
         "support_status": "supported",
         "refs": [{"ref_id": "FCT-1", "kind": "fact"},
                  {"ref_id": "CAL-1", "kind": "calc"},
                  {"ref_id": "EVD-1", "kind": "evidence"}]}


def _graph():
    return build_graph(task=TASK, documents=[DOC], evidences=[EVD],
                       facts=[FACT], calculations=[CALC], claims=[CLAIM])


def test_graph_validates_clean():
    g = _graph()
    assert g.validate() == ()
    assert g.nodes and g.edges


def test_graph_path_reaches_original_text():
    """结论必须能沿关系走回原文——这是"翻得回原文"的可查证据。"""
    g = _graph()
    paths = g.path("CLM-1", "DOC-1")
    assert paths
    assert all(p[-1] == "FIN:evidencedBy" for p in paths)


def test_graph_rejects_reversed_relation():
    from finrisk.ontology import Edge, Graph
    g = _graph()
    broken = Graph(ontology_fingerprint=g.ontology_fingerprint, nodes=g.nodes,
                   edges=g.edges + (Edge("CLM-1", "FIN:evidencedBy", "DOC-1"),))
    problems = broken.validate()
    assert problems and any("不在域" in p for p in problems)


def test_graph_flags_unregistered_metric():
    fact = dict(FACT, key=dict(FACT["key"], field_code="未登记指标"))
    g = build_graph(task=TASK, facts=[fact])
    assert g.unregistered_metrics() == ("MTD-未登记指标",)


def test_graph_subclass_registration_is_compatible():
    """同一节点既是 DisclosedFact 又在计算输入里当 NumericFact：应兼容而非报错。"""
    g = _graph()
    node = g.by_id["FCT-1"]
    assert node.concept == "FIN:DisclosedFact"


def test_describe_lists_typed_relations():
    g = _graph()
    d = describe(g, "CLM-1")
    assert d["found"] is True and d["type"] == "数值结论"
    labels = [r["relation"] for r in d["relations"]]
    assert "断言对象" in labels and "引用" in labels


def test_exports_contain_core_identifiers():
    g = _graph()
    ttl = graph_ttl(g)
    assert "CLM-1" in ttl and "fin:asserts" in ttl
    ld = ontology_jsonld()
    assert ld["fingerprint"] == ONTOLOGY.fingerprint()
    assert any(item["code"] == "FIN:NumericFact" for item in ld["@graph"])
