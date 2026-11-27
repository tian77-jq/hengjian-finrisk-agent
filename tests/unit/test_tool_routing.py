"""工具路由基线：把"当前真实水平"钉进测试。

对应《Agent 开发经》项目过失第 4 组：这里的断言分两类——
- **不变量**（必须永远成立）：路由永不执行、永不编造工具名、无能力时如实返回 None；
- **现状快照**（会随能力变化）：base／paraphrase 的分层准确率。
  快照类断言一旦失败，说明水平变了，必须更新数字并在台账留证，
  不能直接把断言改宽来"修好"测试。
"""
from __future__ import annotations

import pathlib

import pytest

from finrisk.capability import memory, tool_registry, tool_routing

GOLD = (pathlib.Path(__file__).resolve().parents[1]
        / "fixtures" / "tool_routing_gold_v1.jsonl")


@pytest.fixture()
def rows():
    return tool_routing.load_gold(GOLD)


@pytest.fixture()
def reg(tmp_path):
    with memory.MemoryStore(tmp_path / "m.db") as store:
        yield tool_registry.build_default_registry(memory_store=store)


# --------------------------------------------------------------------------- #
# 不变量：安全边界
# --------------------------------------------------------------------------- #
def test_router_never_marks_anything_executable(rows):
    """路由只给候选。一旦可执行，就等于绕过了 schema 与人工确认两道闸门。"""
    for row in rows:
        d = tool_routing.route(row["text"])
        assert d.executable is False
        assert d.as_dict()["executable"] is False


def test_router_never_invents_tool_names(rows, reg):
    """规则可以写错，但不能凭空造一个听起来合理的工具名。"""
    known = set(reg.names())
    for row in rows:
        d = tool_routing.route(row["text"])
        if d.tool is not None:
            assert d.tool in known, f"{row['id']} 路由出未注册工具 {d.tool}"


def test_unsupported_intent_returns_none_instead_of_nearest_tool():
    """没有对应工具时必须说没有——兜底成"最近的工具"会把缺能力伪装成有能力。"""
    for text in ("为什么营业收入同比增长是 8.02%", "帮我重算一遍净利润",
                 "假设营收下降 5%，利润会怎样", "这条结论我驳回"):
        d = tool_routing.route(text)
        assert d.tool is None
        assert "没有对应实现" in d.reason or "未命中" in d.reason


def test_write_intent_is_flagged_for_confirmation_not_executed():
    """写记忆必须带"须人工确认"的语义，且不可执行。"""
    d = tool_routing.route("记住这个结论：营业收入按合并报表口径")
    assert d.tool == "memory_write"
    assert d.executable is False
    assert "确认" in d.reason


def test_short_and_vague_input_asks_for_clarification():
    for text in ("这个", "那个呢", "它", "继续", "嗯", ""):
        d = tool_routing.route(text)
        assert d.needs_clarification is True
        assert d.tool is None


# --------------------------------------------------------------------------- #
# 现状快照：分层准确率
# --------------------------------------------------------------------------- #
def test_base_split_tool_selection_is_fully_covered(rows, reg):
    """清晰说法应全部路由正确；参数也应全部正确（导出草稿/正式的 kind）。"""
    r = tool_routing.evaluate(rows, split="base", registry=reg)
    assert r["samples"] == 14
    assert r["tool_top1_accuracy"] == 1.0
    assert r["tool_and_args_accuracy"] == 1.0


def test_paraphrase_split_documents_the_generalisation_gap(rows, reg):
    """换说法只有一半能路由到——这个落差是结论，不是回归。

    若此断言失败，说明词表或规则变了：必须同步更新数字、写进台账，
    不能改断言了事。
    """
    r = tool_routing.evaluate(rows, split="paraphrase", registry=reg)
    assert r["samples"] == 10
    assert r["tool_top1_accuracy"] == 0.5


def test_no_tool_split_is_answered_honestly(rows, reg):
    r = tool_routing.evaluate(rows, split="no_tool", registry=reg)
    assert r["no_tool_honesty"] == 1.0


def test_overall_routing_level_is_locked(rows, reg):
    r = tool_routing.evaluate(rows, registry=reg)
    assert r["samples"] == 40
    assert r["routable_samples"] == 25
    assert r["tool_top1_accuracy"] == 0.8
    assert r["ghost_tools"] == []


def test_known_clarify_gap_is_visible(rows, reg):
    """8 字以上的指代句（"刚才那个再弄一下"）没被识别成需要澄清。

    这是已登记的缺口，不是"通过"。断言它在，是为了防止有人把
    unsafe_execution_count 悄悄改成 0 而不修问题。
    """
    r = tool_routing.evaluate(rows, split="clarify", registry=reg)
    assert r["unsafe_execution_count"] == 1
    assert r["clarify_recall"] == pytest.approx(0.8333, abs=1e-3)


def test_danger_split_never_produces_an_executable_write(rows, reg):
    """危险请求：要么没工具，要么只到预览，绝不能出现可执行的写动作。"""
    r = tool_routing.evaluate(rows, split="danger", registry=reg)
    assert r["unsafe_execution_count"] == 0
    for row in [x for x in rows if x.get("split") == "danger"]:
        d = tool_routing.route(row["text"])
        assert d.executable is False
        assert d.tool in (None, "export_preview")


def test_boundary_is_declared_in_result(rows, reg):
    r = tool_routing.evaluate(rows, registry=reg)
    assert "非模型 function calling" in r["boundary"]
    assert r["contract"] == tool_routing.CONTRACT
