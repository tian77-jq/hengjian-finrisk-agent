"""EVAL-038：partial 保留的集成契约。

覆盖本轮修复的两处产物层缺陷：
1. 顶层校验已投影的文档必须用于逐项复核，否则同一条目被重复判失败、
   `partial` 永不触发（结构通过、仅数值未绑定的草稿会整体变为 failed）。
2. 含未绑定数值的片段必须扣留，不能既原样展示又判失败。

同时钉死三条不许放宽的边界：核心断言原文不得被校验器原地替换；
被隔离条目不得重复计入已扣留段数；内容不完整时 accept 仍须显式确认。
"""
import json
from pathlib import Path

import pytest

from finrisk import actions, api, explain, explainprompt, scope
from finrisk.modeladapter import ModelRuntime, StubProvider
from finrisk.modelconfig import for_tests

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def material(ws, task):
    from datetime import date

    from finrisk.extract import extract_report
    from finrisk.extract.persist import persist_report
    from finrisk.extract.verify import build_claims, run_plan

    p = ROOT / "var/sources/files/44/442abf9f2b92f22a66b645ee40661b6f356dfe5ec82ff227f7f4177ae29c0d1f.pdf"
    report = extract_report(p.read_bytes(), file_name="sample.pdf",
                           start=date(2026, 1, 1), end=date(2026, 9, 30))
    persist_report(ws, task, report)
    build_claims(ws, task, run_plan(ws, task))
    return {x["field_code"]: x for x in api.fact_rows(ws, task) if x["field_code"] != "total_assets"}


def revenue_ytd_refs(ws, task):
    rows = {(f["field_code"], f["period"]["start"]): f["fact_id"]
            for f in api.fact_rows(ws, task)}
    return [rows[k] for k in (("revenue", "2026-01-01"), ("revenue", "2025-01-01"),
                              ("revenue_yoy", "2026-01-01"))]


def _scope_for(ws, task, refs):
    registry = actions.referable_registry(ws, task.task_id)
    return scope.explicit_scope(
        task_id=task.task_id, task_version=ws.store.tasks.version(task.task_id),
        refs=registry, requested=tuple(refs),
        live_refs={r.ref_id: {"kind": r.kind, "revision_no": r.revision_no,
                              "short": r.short} for r in registry},
        kind="refs")


def _inp(ws, task, refs):
    return explain.build_explanation_input(ws, task.task_id, (), (), _scope_for(ws, task, refs))


def _item(inp, facts, item_id, refs, text, kind="disclosure_fact"):
    anchor = refs[0] if refs else next(iter(facts))
    return dict(item_id=item_id, kind=kind, phenomenon=text,
                fact_refs=refs, calc_refs=[], value_ref=None,
                evidence_refs=[facts[r]["evidence_id"] for r in refs],
                candidate_refs=[], support_extent="待复核原文。",
                possible_causes=[], hypotheses=[], insufficient=[],
                cannot_conclude=[], **inp.ctx.scope_of(anchor))


LEVELS_TEXT = ("2026年1月1日至9月30日累计营业收入215,653百万元，"
               "2025年同期累计营业收入199,645百万元。")


def _doc(inp, facts, items):
    return dict(schema_version=explainprompt.SCHEMA_VERSION,
                task_id=inp.task_id, explanation_items=items,
                global_gaps=[], global_cannot_conclude=[])


def test_unbound_multi_ref_item_is_isolated_not_document_failure(ws, task, material):
    """多引用未逐表达绑定只隔离该条，不得把整份文档判成 failed。"""
    refs = revenue_ytd_refs(ws, task)
    inp = _inp(ws, task, refs)
    facts = {f["fact_id"]: f for f in inp.payload["facts"]}
    current, prior, rate = refs

    doc = _doc(inp, facts, [
        _item(inp, facts, "levels", [current, prior], LEVELS_TEXT),
        _item(inp, facts, "rate-only", [rate], "原文披露同比口径可直接引用。"),
    ])
    check = explainprompt.validate_output(json.dumps(doc, ensure_ascii=False), inp.ctx)

    assert not check.ok and check.partial, check.errors
    assert check.checks["core_numeric_prose_bound"] is False
    # 可核验条目保留，不可核验条目隔离且带 item_id/原因
    assert [i["item_id"] for i in check.parsed["explanation_items"]] == ["rate-only"]
    assert len(check.rejected_items) == 1
    row = check.rejected_items[0]
    assert row["index"] == 0 and row["item_id"] == "levels"
    assert row["reasons"] == ["core_numeric_prose_bound"]
    assert row["errors"]


def test_isolated_item_prose_is_not_rewritten_by_validator(ws, task, material):
    """核心断言不得被替换成校验器提示句：原文留在扣留记录与原始回执中。"""
    refs = revenue_ytd_refs(ws, task)
    inp = _inp(ws, task, refs)
    facts = {f["fact_id"]: f for f in inp.payload["facts"]}
    current, prior, rate = refs

    doc = _doc(inp, facts, [
        _item(inp, facts, "levels", [current, prior], LEVELS_TEXT),
        _item(inp, facts, "rate-only", [rate], "原文披露同比口径可直接引用。"),
    ])
    check = explainprompt.validate_output(json.dumps(doc, ensure_ascii=False), inp.ctx)

    placeholder = "该段含未逐项绑定的数值"
    # 保留部分不得混入被隔离条目的原文
    kept = json.dumps(check.parsed["explanation_items"], ensure_ascii=False)
    assert LEVELS_TEXT not in kept and placeholder not in kept
    # 原文不得因为投影而被改写成占位句：清洗后的投影里没有该条，
    # 说明它是被整体隔离，而不是被就地替换后冒充通过。
    ids = [i["item_id"] for i in check.parsed["explanation_items"]]
    assert "levels" not in ids


def test_isolated_item_withheld_is_not_double_counted(ws, task, material):
    """被隔离条目的叙述已由 rejected_items 记录，不再重复计入已扣留段数。"""
    refs = revenue_ytd_refs(ws, task)
    inp = _inp(ws, task, refs)
    facts = {f["fact_id"]: f for f in inp.payload["facts"]}
    current, prior, rate = refs

    doc = _doc(inp, facts, [
        _item(inp, facts, "levels", [current, prior], LEVELS_TEXT),
        _item(inp, facts, "rate-only", [rate], "原文披露同比口径可直接引用。"),
    ])
    check = explainprompt.validate_output(json.dumps(doc, ensure_ascii=False), inp.ctx)

    assert check.partial
    closed_ids = {row["item_id"] for row in check.rejected_items}
    assert not [w for w in check.withheld_narrative if w.get("item_id") in closed_ids]


def test_unbound_supplement_is_withheld_consistently(ws, task, material):
    """含未绑定数值的补充说明整体扣留，不再「展示出来又判失败」。"""
    refs = revenue_ytd_refs(ws, task)
    inp = _inp(ws, task, refs)
    facts = {f["fact_id"]: f for f in inp.payload["facts"]}
    _current, _prior, rate = refs

    good = _item(inp, facts, "rate-only", [rate], "原文披露同比口径可直接引用。")
    good["support_extent"] = "该口径在本表直接列示，另有 9.99% 等其他口径未在范围内。"
    doc = _doc(inp, facts, [good])
    check = explainprompt.validate_output(json.dumps(doc, ensure_ascii=False), inp.ctx)

    # 仅补充说明被扣留、没有任何条目被隔离时，产品保持 failed（更保守），
    # 不因为主体仍可用就降级为 partial。
    assert not check.ok, check.errors
    withheld = [w for w in check.withheld_narrative if w.get("item_id") == "rate-only"]
    assert withheld and all(w["reason"] == "unbound_numeric_prose" for w in withheld)
    assert "9.99" not in json.dumps(check.parsed["explanation_items"], ensure_ascii=False)


def test_all_items_unbound_stays_failed_not_partial(ws, task, material):
    """没有任何可核验条目时不得降级为 partial。"""
    refs = revenue_ytd_refs(ws, task)
    inp = _inp(ws, task, refs)
    facts = {f["fact_id"]: f for f in inp.payload["facts"]}
    current, prior, _rate = refs

    doc = _doc(inp, facts, [_item(inp, facts, "levels", [current, prior], LEVELS_TEXT)])
    check = explainprompt.validate_output(json.dumps(doc, ensure_ascii=False), inp.ctx)
    assert not check.ok and not check.partial


def test_partial_draft_exposes_assertions_and_still_requires_consent(ws, task, material):
    """完整链路：部分保留草稿可用断言审阅，但内容不完整时 accept 仍被拒。"""
    refs = revenue_ytd_refs(ws, task)
    inp = _inp(ws, task, refs)
    facts = {f["fact_id"]: f for f in inp.payload["facts"]}
    current, prior, rate = refs

    doc = _doc(inp, facts, [
        _item(inp, facts, "levels", [current, prior], LEVELS_TEXT),
        _item(inp, facts, "rate-only", [rate], "原文披露同比口径可直接引用。"),
    ])
    raw = json.dumps(doc, ensure_ascii=False)
    cfg = for_tests(mode="stub")
    runtime = ModelRuntime(cfg, StubProvider(raw, config=cfg, label="eval038-partial"))
    draft = explain.generate_draft(ws, task_id=task.task_id, config=cfg, runtime=runtime,
                                   scope=_scope_for(ws, task, refs))
    view = explain.draft_view(draft)

    assert draft["status"] == "generated" and draft["validation_outcome"] == "partial"
    assert [i["item_id"] for i in draft["items"]] == ["rate-only"]
    assert draft["rejected_items"][0]["item_id"] == "levels"
    # 完整原文（含被隔离条目）保留在原始回执里，可被界面展开查看
    assert LEVELS_TEXT in (draft["answer_artifact"])["raw_response"]
    # 逐断言审阅材料可用，但语义结论仍为空
    assert view["assertion_review_status"] == "available"
    assert view["assertion_review"]["assertions"]
    assert draft["checks"]["semantic_support"]["status"] == "unreviewed"
    assert draft["checks"]["human_decision"]["status"] == "pending"
    # 内容不完整：未显式确认必须拒绝（先拦隔离条目，再拦扣留段）
    with pytest.raises(ValueError, match="隔离|扣留"):
        explain.record_review(ws, draft_id=draft["draft_id"], decision="accept",
                              reviewer="eval038-probe", expect_basis=draft["basis_hash"],
                              assertion_reviews=None, expect_assertions="")


def test_swapped_comparison_still_rejected_after_fix(ws, task, material):
    """两期对调仍必须被拒，确认本轮修复没有放宽数值绑定。"""
    refs = revenue_ytd_refs(ws, task)
    inp = _inp(ws, task, refs)
    facts = {f["fact_id"]: f for f in inp.payload["facts"]}
    current, prior, rate = refs

    swapped = _item(inp, facts, "swapped", [current, prior],
                    "本期 199,645 百万元，上年同期 215,653 百万元。")
    doc = _doc(inp, facts, [swapped, _item(inp, facts, "rate-only", [rate], "原文披露。")])
    check = explainprompt.validate_output(json.dumps(doc, ensure_ascii=False), inp.ctx)
    assert not check.ok and check.partial
    assert [r["item_id"] for r in check.rejected_items] == ["swapped"]
    assert "swapped" not in [i["item_id"] for i in check.parsed["explanation_items"]]
