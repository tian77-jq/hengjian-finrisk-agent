"""Phase 4K：派发范围回归（EVAL-009 的「下一步」）。

背景：真实派发那次 `--focus M-REVENUE-YOY` 的请求实际带了整任务 **11 条事实、
6 项计算、8 段原文证据**。焦点只是解释对象，不是外发边界；回执里当时也没有
任何字段能看出这一点。本文件把两件事钉住：

1. 回执必须写出**实际派发范围**（事实/计算/证据条数 + 焦点不等同范围的标注）；
2. 显式范围（`all` / `refs:<id>`）必须真的收窄 messages；范围未通过代码校验
   时**派发前拒绝**，不得回退整任务。

全程 StubProvider 测试替身，不产生任何外发；断言对象是发给模型的 messages 与
派发元数据，不是模型语义质量。
"""
from __future__ import annotations

import json

import pytest

from finrisk import assistance, explain
from finrisk.explainprompt import SCHEMA_VERSION
from finrisk.modeladapter import ModelRuntime, StubProvider
from finrisk.modelconfig import for_tests

STUB = for_tests(mode="stub")


def _runtime(outcome):
    return ModelRuntime(STUB, StubProvider(outcome, config=STUB,
                                           label="scope-bound"))


def _valid_output(inp) -> str:
    """按本次输入的可见上下文造一份能过契约的输出（只用范围内引用）。"""
    ev = sorted(inp.ctx.evidence_ids)
    cal = sorted(inp.ctx.calc_ids)
    fids = sorted(inp.ctx.fact_ids)[:1]
    scope = inp.ctx.scope_of(fids[0]) if fids else None
    ent = scope["entity_id"] if scope else sorted(inp.ctx.entity_ids)[0]
    per = scope["period"] if scope else sorted(inp.ctx.periods)[0]
    unit = scope["unit_code"] if scope else sorted(inp.ctx.unit_codes)[0]
    item = {
        "item_id": "EI-1", "phenomenon": "范围内指标需要结合披露原文解释",
        "kind": "disclosure_fact", "fact_refs": fids,
        "calc_refs": cal[:1], "evidence_refs": ev[:1], "candidate_refs": [],
        "support_extent": "披露原文支持到已列示期间与合并口径",
        "possible_causes": [], "hypotheses": [], "insufficient": [],
        "cannot_conclude": [], "entity_id": ent, "period": per,
        "unit_code": unit,
        "value_ref": ({"calc_id": cal[0], "value": inp.ctx.calc_values[cal[0]]}
                      if cal else None),
    }
    body = {"schema_version": SCHEMA_VERSION, "task_id": inp.task_id,
            "explanation_items": [item], "global_gaps": [],
            "global_cannot_conclude": []}
    return json.dumps(body, ensure_ascii=False)


def _prepare(ws, task_id, *, scope=None, focus=()):
    inp = explain.build_explanation_input(ws, task_id, focus, scope=scope)
    runtime = _runtime(_valid_output)
    prepared, terminal = explain.prepare_generate(
        ws, task_id=task_id, focus=focus, config=STUB, runtime=runtime,
        scope=scope)
    return prepared, terminal, inp


def _all_fact_ids(ws, task_id) -> set[str]:
    return {fid for fid in ws.store.facts.list_facts(task_id)}


def test_receipt_records_dispatch_scope_and_marks_focus_as_focus(ws, task, doc, sample):
    """有焦点但没有范围：回执照实写「整任务材料」，焦点标注为焦点。"""
    prepared, terminal, inp = _prepare(ws, task.task_id, focus=("revenue",))
    assert terminal is None, "替换式失败会掩盖本次断言目标"
    summary = prepared.draft["request_summary"]["input_scope"]
    assert summary["focus"] == ["revenue"]
    assert summary["focus_is_dispatch_scope"] is False
    assert summary["scope_kind"] == "unspecified", \
        "未给范围记 unspecified，不能与显式 all 混为一谈"
    # 派发条数必须等于输入里实际装入的材料条数，不能是 0 或估算值
    assert summary["sent_counts"]["facts"] == len(inp.payload["facts"])
    assert summary["sent_counts"]["facts"] == len(_all_fact_ids(ws, task.task_id))
    assert summary["sent_counts"]["calculations"] == len(inp.payload["calculations"])
    assert summary["sent_counts"]["evidence"] == len(inp.payload["evidence"])


def test_explicit_refs_scope_narrows_the_dispatched_messages(ws, task, doc, sample):
    """显式 refs 范围：messages 只含目标事实与必要依赖，不含其它指标。"""
    target = str(sample["ocf_ytd_2026"].fact_id)
    others = sorted(_all_fact_ids(ws, task.task_id) - {target})
    assert others, "夹具必须包含至少一个范围外事实，否则断言无意义"

    scope = assistance.explicit_scope_for(ws, task, f"refs:{target}")
    assert scope.usable, scope.reason

    prepared, terminal, inp = _prepare(ws, task.task_id, scope=scope,
                                       focus=("revenue",))
    assert terminal is None
    summary = prepared.draft["request_summary"]["input_scope"]
    assert summary["scope_kind"] == "refs"
    assert summary["requested_refs"] == [target]
    assert summary["sent_counts"]["facts"] <= 1 + len(summary["dependency_refs"])
    assert summary["sent_counts"]["facts"] < len(_all_fact_ids(ws, task.task_id))

    # 发给模型的内容才是边界证据：先确认 messages 里嵌的就是这份 payload，
    # 再逐个核对材料清单。范围外 ID 只允许出现在 `scope.excluded_refs`
    # （审计说明），不得作为材料进入 facts/calculations/evidence。
    user = [dict(m) for m in prepared.req.messages if m.get("role") == "user"][-1]
    payload = inp.payload
    embedded = json.dumps(payload, ensure_ascii=False, indent=2)
    assert embedded in user["content"], "messages 必须原样嵌入本次 payload"
    sent = {f["fact_id"] for f in payload["facts"]}
    assert sent == {target}, f"派发材料应只有目标事实，实际 {sorted(sent)}"
    assert set(payload["scope"]["excluded_refs"]) >= set(others)
    material = json.dumps({"facts": payload["facts"],
                           "calculations": payload["calculations"],
                           "evidence": payload["evidence"]}, ensure_ascii=False)
    for fid in others:
        assert fid not in material, f"范围外事实 {fid} 不得进入派发材料"


def test_explicit_all_scope_is_recorded_as_all(ws, task, doc, sample):
    """显式 all：等同于整任务，但回执要写清楚是「显式整任务」而非未指定。"""
    scope = assistance.explicit_scope_for(ws, task, "all")
    assert scope.usable
    prepared, terminal, inp = _prepare(ws, task.task_id, scope=scope)
    assert terminal is None
    summary = prepared.draft["request_summary"]["input_scope"]
    assert summary["scope_kind"] == "all"
    assert summary["sent_counts"]["facts"] == len(_all_fact_ids(ws, task.task_id))


@pytest.mark.parametrize("requested, why", [
    ("refs:FCT-0000000000000000", "跨任务/未知引用"),
    ("refs:", "空范围"),
    ("nonsense", "非法范围种类"),
])
def test_unusable_scope_is_refused_before_dispatch(ws, task, doc, sample,
                                                   requested, why):
    """范围未通过代码校验 → 派发前拒绝，不回退整任务，外发 0 次。"""
    scope = assistance.explicit_scope_for(ws, task, requested)
    assert not scope.usable, why

    prepared, terminal, _ = _prepare(ws, task.task_id, scope=scope)
    assert prepared is None, "未裁定出可用范围时不得构造请求"
    assert terminal is not None
    assert terminal["status"] == "failed"
    assert terminal["failure"]["status"] == "scope_unresolved"
    assert terminal["request_summary"] is None, "拒绝路径不得留下请求摘要"
    # 未构造请求 → 不可能有调用回执
    assert not (explain._root(ws) / "calls.jsonl").exists()
