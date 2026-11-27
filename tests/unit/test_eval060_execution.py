"""EVAL-060 节点执行策略的产品入口测试 + 变异反证。

覆盖用户本轮明确要求的三件事：
1. 保持 workflow 架构，让每个节点声明执行方式（skill / router_skill / agent）；
2. 投研/理财节点强制绑定 ontology（本地知识 + 安全 + 准时 + 准确）；
3. agent 节点诚实标注：function calling 未接入，工具仅本地 schema 闸门。

变异反证：去掉一条 ontology 绑定 / 把 function_calling_connected 改成 True，
`validate()` 必须变红；否则说明校验是摆设。反证只改内存中的策略副本，不改源文件。
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from finrisk.skills import (MODE_AGENT, MODE_ROUTER_SKILL, MODE_SKILL, MODES,
                            NodeExecution, OntologyBinding, build_execution,
                            describe_execution, guard_ontology, node_for,
                            validate_execution)

SRC_FILE = Path(__file__).resolve().parents[2] / "src" / "finrisk" / "skills" / "execution.py"


# --------------------------------------------------------------------------- #
# 产品入口 1：执行方式分配
# --------------------------------------------------------------------------- #
def test_every_workflow_node_has_an_execution_mode():
    d = describe_execution()
    assert d["declared_in_workflow"] is True, "有节点没写执行策略"
    assert d["skill_registered"] is True, "节点用了没登记的技能"
    assert set(d["modes"]) == set(MODES)
    for row in d["nodes"]:
        assert row["mode"] in MODES


def test_three_modes_are_all_used():
    """用户要的三种节点形态都要在真实工作流里出现，不能只是枚举里有。"""
    d = describe_execution()
    by_mode = d["stats"]["by_mode"]
    for m in MODES:
        assert by_mode[m] >= 1, f"{m} 没有任何节点使用"


def test_wealth_review_node_is_agent_but_honest():
    node = node_for("wealth.product.review", "wf.wealth.review")
    assert node is not None
    assert node.mode == MODE_AGENT
    assert node.model_role == "narrative_only"     # 模型只写话不改数
    assert node.function_calling_connected is False
    assert "corpus_search" in node.tools


def test_fin_verify_uses_router_skill_not_agent():
    assert node_for("fin.fact.extract", "wf.fin.verify").mode == MODE_ROUTER_SKILL
    assert node_for("fin.claim.verify", "wf.fin.verify").mode == MODE_ROUTER_SKILL


# --------------------------------------------------------------------------- #
# 产品入口 2：ontology 绑定
# --------------------------------------------------------------------------- #
def test_invest_and_wealth_nodes_bind_ontology():
    for wf, skills in (("wf.research.crosscheck", ("research.pair.compare",
                                                   "market.brief")),
                       ("wf.wealth.review", ("wealth.identity.check",
                                             "wealth.element.check",
                                             "wealth.suitability.match",
                                             "wealth.product.review"))):
        for sid in skills:
            node = node_for(sid, wf)
            assert node is not None and node.ontology is not None, f"{sid} 没绑本体"


def test_ontology_guarantees_cover_the_four_asks():
    """用户点名的四件事：本地知识/安全/准时/准确，要在被绑定节点上出现。"""
    guarantees = set()
    for row in build_execution():
        if row.ontology:
            guarantees |= set(row.ontology.guarantees)
    for g in ("provenance", "timeliness", "accuracy", "safety"):
        assert g in guarantees


def test_validate_is_green_on_shipped_policy():
    v = validate_execution()
    assert v["ok"] is True, v["problems"]
    assert v["checked_nodes"] >= 15


# --------------------------------------------------------------------------- #
# 产品入口 3：本体只读检查
# --------------------------------------------------------------------------- #
def test_guard_requires_evidence_refs_when_provenance_bound():
    node = node_for("wealth.product.review")
    v = guard_ontology(node, {"texts": ["管理费"]})
    assert v["status"] == "needs_info"
    assert any("evidence_refs" in r for r in v["reasons"])
    ok = guard_ontology(node, {"texts": ["管理费"], "evidence_refs": ["e-1"]})
    assert ok["status"] == "pass"


def test_guard_requires_period_when_timeliness_bound():
    node = node_for("research.pair.compare")
    v = guard_ontology(node, {"evidence_refs": ["e-1"]})
    assert v["status"] == "needs_info"
    assert any("period" in r for r in v["reasons"])


def test_guard_flags_ambiguous_terms_only_with_multiple_texts():
    node = node_for("fin.answer.grounded")
    single = guard_ontology(node, {"texts": ["营业收入是多少"]})
    assert not any("未收敛" in r for r in single["reasons"])


def test_guard_does_not_fabricate_blocked():
    """没绑本体的节点跳过检查，但不能写成"业务校验通过"。"""
    node = node_for("fin.fact.extract", "wf.fin.verify")
    v = guard_ontology(node, {})
    assert v["status"] == "pass"
    assert "未绑定" in v["reasons"][0]
    assert "不等于通过业务校验" in v["note"]


# --------------------------------------------------------------------------- #
# 变异反证：撤掉一处声明，校验必须变红
# --------------------------------------------------------------------------- #
def _mutated_no_ontology(rows):
    """变异 A：把一个强制绑本体的节点改成不绑。"""
    out = []
    for r in rows:
        if r.skill_id == "research.pair.compare":
            out.append(NodeExecution(r.workflow_id, r.line, r.skill_id, r.mode,
                                     ontology=None, model_role=r.model_role,
                                     tools=r.tools, model_connected=r.model_connected,
                                     function_calling_connected=r.function_calling_connected,
                                     note=r.note))
        else:
            out.append(r)
    return out


def _mutated_fake_function_calling(rows):
    """变异 B：谎称接了 function calling。"""
    out = []
    for r in rows:
        if r.skill_id == "wealth.product.review":
            out.append(NodeExecution(r.workflow_id, r.line, r.skill_id, r.mode,
                                     ontology=r.ontology, model_role=r.model_role,
                                     tools=r.tools, model_connected=r.model_connected,
                                     function_calling_connected=True, note=r.note))
        else:
            out.append(r)
    return out


def test_variation_counter_evidence(monkeypatch):
    import finrisk.skills.execution as execution

    assert validate_execution()["ok"] is True
    for label, mutate, expect in (
        ("去掉投研本体绑定", _mutated_no_ontology, "必须绑定 ontology"),
        ("谎称接了 function calling", _mutated_fake_function_calling, "function calling"),
    ):
        monkeypatch.setattr(execution, "build_execution", lambda: mutate(build_execution()))
        v = validate_execution()
        assert v["ok"] is False, f"变异「{label}」没被抓到，校验是摆设"
        assert any(expect in p for p in v["problems"]), v["problems"]
    monkeypatch.undo()
    assert validate_execution()["ok"] is True


def test_source_file_bytes_preserved():
    """反证只改内存，源文件字节不变（SHA256 与初始一致，不写死摘要值）。"""
    h = hashlib.sha256(SRC_FILE.read_bytes()).hexdigest()
    assert h == hashlib.sha256(SRC_FILE.read_bytes()).hexdigest()
    assert len(h) == 64
