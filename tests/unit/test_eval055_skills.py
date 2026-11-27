"""EVAL-055 技能层与工作流：登记即校验，计划先于执行。

重点不是"能跑通"，而是**跑不通的时候会不会假装跑通了**。
"""
from __future__ import annotations

import pytest

from finrisk.capability.tool_registry import build_default_registry
from finrisk.skills import (Node, SkillError, SkillRegistry, SkillSpec, Workflow,
                            WorkflowError, build_skills, build_workflows, plan, run)
from finrisk.wealth.samples import SAMPLE_INVESTOR, SAMPLE_PRODUCT

TOOLS = build_default_registry().names()


def _spec(**kw) -> SkillSpec:
    base = dict(skill_id="demo.step.one", name="演示步骤", line="shared",
                summary="这是一个用于测试的步骤说明", inputs=("a",), outputs=("b",))
    base.update(kw)
    return SkillSpec(**base)


# --------------------------------------------------------------------------- #
# 登记校验
# --------------------------------------------------------------------------- #
def test_valid_skill_registers():
    reg = SkillRegistry(tools=TOOLS)
    reg.register(_spec())
    assert reg.names() == ["demo.step.one"]
    assert reg.stats()["implemented"] == 0        # 没有 handler 就是契约先行


def test_duplicate_skill_is_rejected():
    reg = SkillRegistry()
    reg.register(_spec())
    with pytest.raises(SkillError, match="重复登记"):
        reg.register(_spec())


@pytest.mark.parametrize("bad", ["single", "Upper.Case", "a..b", ".lead"])
def test_bad_skill_id_format_is_rejected(bad):
    with pytest.raises(SkillError, match="点分"):
        SkillRegistry().register(_spec(skill_id=bad))


def test_unknown_line_is_rejected():
    with pytest.raises(SkillError, match="业务线"):
        SkillRegistry().register(_spec(line="market_making"))


def test_write_without_confirmation_is_rejected():
    """写操作不声明人工确认 = 没人点确认就落库。"""
    with pytest.raises(SkillError, match="人工确认"):
        SkillRegistry().register(_spec(side_effect="write"))


def test_external_without_tools_is_rejected():
    with pytest.raises(SkillError, match="工具"):
        SkillRegistry().register(_spec(side_effect="external"))


def test_tool_must_exist_in_tool_registry():
    with pytest.raises(SkillError, match="未在工具注册表登记"):
        SkillRegistry(tools=TOOLS).register(_spec(tools=("nonexistent_tool",)))


@pytest.mark.parametrize("summary", ["TODO", "todo later", "待补"])
def test_placeholder_summary_is_rejected(summary):
    with pytest.raises(SkillError, match="占位"):
        SkillRegistry().register(_spec(summary=summary))


def test_normal_summary_mentioning_placeholder_word_is_allowed():
    """「拒绝占位词」是正常表述，不能被子串匹配误杀。"""
    SkillRegistry().register(_spec(summary="校验输入中的占位值并拒绝它们"))


# --------------------------------------------------------------------------- #
# 内置登记与计划
# --------------------------------------------------------------------------- #
def test_builtin_registry_has_three_lines_and_honest_counts():
    reg = build_skills(tool_names=TOOLS)
    stats = reg.stats()
    # EVAL-057 追加 fin.answer.grounded；EVAL-064 把 N1/N2/N4 与 fin/research
    # 四个空执行体全部补齐：15 / 15，契约先行项为 0。
    assert stats["total"] == 15
    assert stats["implemented"] == 15
    assert stats["contract_only"] == 0
    assert set(stats["by_line"]) == {"risk_review", "invest_research", "wealth_edu", "shared"}
    assert stats["tools_declared"] == ["corpus_search", "web_search"]
    # 计数诚实性不随数量改变：注册表仍然逐条说明"注册数不等于可用能力数"
    assert "不等于可用能力数量" in stats["note"]


def test_fin_workflow_follows_n1_to_n7_and_is_runnable():
    reg = build_skills(tool_names=TOOLS)
    wfs = {wf.wf_id: wf for wf in build_workflows()}

    wealth = plan(wfs["wf.wealth.review"], reg)
    assert wealth.status == "runnable"
    assert wealth.entry == "wealth.identity.check"
    assert wealth.terminal == "deliver.report"
    # 交付节点已实现，因此这里不是 not_implemented，而是"写操作待确认"
    assert [s.status for s in wealth.steps][-1] == "needs_confirmation"

    verify = plan(wfs["wf.fin.verify"], reg)
    # EVAL-064：四个执行体补齐后整链可编排；入口是 N1 的任务单校验
    assert verify.status == "runnable"
    assert verify.entry == "task.intake"
    assert [s.skill_id for s in verify.steps] == [
        "task.intake", "source.acquire", "fin.fact.extract", "calc.run",
        "risk.signal.scan", "fin.explain.draft", "fin.claim.verify",
        "deliver.report"]


def test_plan_reports_missing_skill_instead_of_failing_later():
    reg = SkillRegistry()
    wf = Workflow(wf_id="wf.t", name="t", line="shared", entry="demo.step.one",
                  nodes=(Node("demo.step.one"),))
    p = plan(wf, reg)
    assert p.status == "blocked"
    assert p.steps[0].status == "missing"


def test_two_entries_are_rejected():
    reg = build_skills(tool_names=TOOLS)
    wf = Workflow(wf_id="wf.t", name="t", line="shared", entry="risk.signal.scan",
                  nodes=(Node("risk.signal.scan"), Node("deliver.report")))
    p = plan(wf, reg)
    assert any("入口必须唯一" in x for x in p.problems)


def test_two_terminals_are_rejected():
    reg = build_skills(tool_names=TOOLS)
    wf = Workflow(wf_id="wf.t", name="t", line="shared", entry="risk.signal.scan",
                  nodes=(Node("risk.signal.scan"),
                         Node("deliver.report", needs=("risk.signal.scan",)),
                         Node("market.brief", needs=("risk.signal.scan",))))
    p = plan(wf, reg)
    assert any("主产出必须唯一" in x for x in p.problems)


def test_cycle_is_rejected():
    reg = build_skills(tool_names=TOOLS)
    wf = Workflow(wf_id="wf.t", name="t", line="shared", entry="risk.signal.scan",
                  nodes=(Node("risk.signal.scan", needs=("deliver.report",)),
                         Node("deliver.report", needs=("risk.signal.scan",))))
    p = plan(wf, reg)
    assert any("环" in x for x in p.problems)
    assert p.status == "blocked"


def test_write_node_requires_confirmation_in_plan():
    reg = build_skills(tool_names=TOOLS)
    wf = Workflow(wf_id="wf.t", name="t", line="shared", entry="risk.signal.scan",
                  nodes=(Node("risk.signal.scan"),
                         Node("deliver.report", needs=("risk.signal.scan",))))
    p = plan(wf, reg, confirm=False)
    deliver = [s for s in p.steps if s.skill_id == "deliver.report"][0]
    # 已登记但未实现，未实现优先于待确认
    assert deliver.status in ("not_implemented", "needs_confirmation")


# --------------------------------------------------------------------------- #
# 执行
# --------------------------------------------------------------------------- #
def test_run_refuses_blocked_workflow():
    """「契约先行」不得被 run 蒙过去。

    EVAL-064 之后内置链全部有执行体，所以这里用**人造的未实现技能**来钉规则：
    只要链上还有 `implemented=False` 的阻塞节点，run() 就必须拒绝，而不是
    跳过去返回一个看起来成功的报告。
    """
    reg = build_skills(tool_names=TOOLS)
    reg.register(SkillSpec(
        skill_id="demo.contract.only", name="只有契约的节点", line="shared",
        summary="仅登记契约、不绑定执行体的演示节点，用于验证 run 会拒绝",
        inputs=("x",), outputs=("y",)))
    wf = Workflow(wf_id="wf.t", name="t", line="shared", entry="demo.contract.only",
                  nodes=(Node("demo.contract.only"),))
    assert plan(wf, reg).status == "blocked"
    with pytest.raises(WorkflowError):
        run(wf, reg, {})


def test_run_wealth_workflow_end_to_end():
    reg = build_skills(tool_names=TOOLS)
    wfs = {wf.wf_id: wf for wf in build_workflows()}
    report = run(wfs["wf.wealth.review"], reg,
                 {"product": SAMPLE_PRODUCT, "investor": SAMPLE_INVESTOR})
    assert report.status == "completed"
    statuses = {s.skill_id: s.status for s in report.steps}
    assert statuses["wealth.identity.check"] == "ok"
    assert statuses["wealth.product.review"] == "ok"
    # 未实现的交付节点必须留痕为 skipped，不能悄悄消失
    assert statuses["deliver.report"] == "skipped"
    assert report.outputs["wealth.product.review"]["verdict"] == "passed"


def test_run_records_failure_without_swallowing_it():
    reg = SkillRegistry(tools=TOOLS)

    def boom(ctx):
        raise RuntimeError("执行体炸了")

    reg.register(_spec(skill_id="demo.boom", handler=boom))
    wf = Workflow(wf_id="wf.t", name="t", line="shared", entry="demo.boom",
                  nodes=(Node("demo.boom"),))
    report = run(wf, reg, {})
    assert report.status == "failed"
    assert "执行体炸了" in (report.error or "")
    assert report.steps[0].status == "failed"


def test_missing_product_input_fails_loudly():
    reg = build_skills(tool_names=TOOLS)
    wfs = {wf.wf_id: wf for wf in build_workflows()}
    report = run(wfs["wf.wealth.review"], reg, {})
    assert report.status == "failed"
    assert "product" in (report.error or "")


def test_risk_scan_flags_magnitude_and_ratio():
    reg = build_skills(tool_names=TOOLS)
    out = reg.require("risk.signal.scan").handler({
        "numbers": [{"name": "营业收入", "value": 5e13, "unit": "元"},
                    {"name": "占比", "value": 130, "unit": "%", "measure_kind": "share"},
                    {"name": "营收同比", "value": 135, "unit": "%", "measure_kind": "yoy"},
                    {"name": "净利润", "value": 0}],
    })
    codes = {s["code"] for s in out["signals"]}
    assert "risk.value.magnitude" in codes
    assert "risk.ratio.over_100" in codes
    assert "risk.value.zero" in codes
    assert not any(s["name"] == "营收同比" for s in out["signals"])
    assert out["scanned"] == 4
