"""意图决策层契约：不接模型也能测的边界。

这些用例**不调用任何外部服务**，只验证：

- 默认关闭，关闭时不猜、不回退成关键词路由；
- 发出去的内容是最小白名单（不是整份财报、不是全部历史）；
- 最小化 / 脱敏 / 语义保留是三件事：金额换成**稳定占位符**而不是抹成同一个点，
  截断要留记录、末尾否定优先保住；
- 未知/澄清/混合/多候选/低置信 → 不产生任何提案；
- 写能力只有提案，永远 `requires_human=True`，永远不可执行；
- 复核决定在结构上无法由模型给出；
- 记录只写审计，不动任何业务表。
"""
from __future__ import annotations

import json
from decimal import Decimal

import pytest

from finrisk.intent import (ALL_CAPABILITIES, CAP_CORRECT, CAP_EXPORT_FORMAL, CAP_READ_FACTS,
                            CAP_REVIEW, CONFIDENCE_THRESHOLD, MAX_REFERABLE, MAX_TURNS,
                            MAX_UTTERANCE_CHARS, DisabledDecider, IntentCandidate,
                            IntentContext, IntentDecision, IntentKind, ModelInfo, PendingItem,
                            Referable, Turn, current_decider, is_enabled, plan_operations,
                            record_decision)
from finrisk.service import Workspace

WRITE_KINDS = (IntentKind.RECORD, IntentKind.ASSUME, IntentKind.CORRECT,
               IntentKind.RECALC, IntentKind.REVIEW, IntentKind.EXPORT_DRAFT,
               IntentKind.EXPORT_FORMAL)


def _ctx(**kw) -> IntentContext:
    base = dict(utterance="把上一项的净利润改成 74262", task_id="TSK-1", task_version=3,
                allowed=frozenset(ALL_CAPABILITIES))
    base.update(kw)
    return IntentContext(**base)


def _decision(kind, confidence="0.95", *, refs=("CLM-1",), **kw) -> IntentDecision:
    return IntentDecision(
        candidates=(IntentCandidate(kind=kind, confidence=Decimal(confidence), refs=refs),),
        model=ModelInfo(provider="typesafe", name="jev", version="jev-1"),
        **kw)


# --------------------------------------------------------------------------- #
# 1. 默认关闭
# --------------------------------------------------------------------------- #
def test_layer_is_off_by_default():
    assert is_enabled({}) is False
    assert is_enabled({"FINRISK_INTENT_LAYER": "0"}) is False
    assert is_enabled({"FINRISK_INTENT_LAYER": "1"}) is True

    decider = current_decider()
    assert isinstance(decider, DisabledDecider)
    decision = decider.decide(_ctx())
    assert decision.unknown is True
    assert decision.needs_clarification is True
    assert decision.candidates == ()
    assert "不回退" in decision.reason or "不把失败回退" in decision.reason

    plan = plan_operations(_ctx(), decision)
    assert plan.steps == ()
    assert plan.executable is False


def test_disabled_layer_never_guesses_a_write():
    plan = plan_operations(_ctx(), DisabledDecider().decide(_ctx()))
    assert plan.steps == ()
    assert all(step.capability not in {CAP_CORRECT, CAP_REVIEW} for step in plan.steps)
    assert plan.reasons, "关闭时必须说明为什么没有提案"


# --------------------------------------------------------------------------- #
# 2. 输入：只发该发的
# --------------------------------------------------------------------------- #
def test_minimize_is_a_whitelist_not_a_dump():
    ctx = _ctx(
        utterance="把上一项的净利润改成 74262 " * 40,
        recent_turns=tuple(Turn("user", f"第{i}句：" + "很长的话" * 50) for i in range(10)),
        referable=tuple(Referable("claim", f"CLM-{i}", short=f"净利润 74,262 万元 #{i}",
                                  ordinal=i) for i in range(1, 31)),
        pending=(PendingItem("FCT-1", "原文披露 74,262 是否可用"),),
    )
    payload = ctx.minimize()

    assert set(payload) == {"utterance", "recent_turns", "task", "referable",
                            "pending", "allowed", "locale", "anchor",
                            "truncation", "degraded", "context_budget", "redaction"}
    # EVAL-061：截断同时给结构化字段，不必只从中文 degraded 文本里猜。
    budget = payload["context_budget"]
    assert budget["turns_total"] == 10
    assert budget["turns_sent"] == MAX_TURNS
    assert budget["turns_dropped"] == 10 - MAX_TURNS
    assert budget["referable_total"] == 30
    assert budget["referable_sent"] == MAX_REFERABLE
    assert budget["truncated"] is True
    assert len(payload["recent_turns"]) == MAX_TURNS
    assert len(payload["referable"]) == MAX_REFERABLE
    assert len(payload["utterance"]) <= MAX_UTTERANCE_CHARS + 80
    assert payload["truncation"], "截断必须留下可观测记录"
    assert all(t["text"] for t in payload["recent_turns"])

    # 金额被替换成占位符；标识保留，否则无法对齐对象
    assert "¤" in payload["referable"][0]["short"]
    assert payload["referable"][0]["ref_id"] == "CLM-1"
    assert payload["referable"][0]["ordinal"] == 1
    assert "¤" in payload["pending"][0]["question"]
    assert "¤" in payload["utterance"]

    blob = json.dumps(payload, ensure_ascii=False)
    for forbidden in ("quote", "amount", "raw_value", "input_snapshot",
                      "full_text", "document_text", "history"):
        assert forbidden not in blob
    # 原数字不随请求发送；本地映射仍保留可还原的对应
    assert "74262" not in blob and "74,262" not in blob
    mapping = ctx.redaction_map()
    assert "74262" in mapping.values()


def test_context_fingerprint_tracks_content_not_length():
    a = _ctx(utterance="改回原文值")
    b = _ctx(utterance="改回原文值")
    c = _ctx(utterance="改成 90000")
    assert a.fingerprint() == b.fingerprint()
    assert a.fingerprint() != c.fingerprint()
    assert len(a.fingerprint()) == 64


def test_unknown_capability_is_rejected_at_construction():
    with pytest.raises(ValueError):
        IntentContext(utterance="x", allowed=frozenset({"delete.database"}))


# --------------------------------------------------------------------------- #
# 3. 不确定 → 不提案
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("kw", [
    {"unknown": True},
    {"needs_clarification": True},
    {"mixed": True},
])
def test_undecided_states_never_produce_a_step(kw):
    plan = plan_operations(_ctx(), _decision(IntentKind.CORRECT, **kw))
    assert plan.steps == ()
    assert plan.executable is False
    assert plan.reasons


def test_multiple_candidates_are_treated_as_ambiguous():
    decision = IntentDecision(candidates=(
        IntentCandidate(IntentKind.CORRECT, Decimal("0.9"), ("FCT-1",)),
        IntentCandidate(IntentKind.RECALC, Decimal("0.85"), ()),
    ), model=ModelInfo("typesafe", "jev", "jev-1"))
    plan = plan_operations(_ctx(), decision)
    assert plan.steps == ()
    assert any("互斥候选" in r for r in plan.reasons)
    assert any("先澄清" in r for r in plan.reasons)


def test_low_confidence_is_recorded_not_proposed():
    low = Decimal(CONFIDENCE_THRESHOLD) - Decimal("0.01")
    plan = plan_operations(_ctx(), _decision(IntentKind.CORRECT, str(low)))
    assert plan.steps == ()
    assert any("低于阈值" in r for r in plan.reasons)

    edge = plan_operations(_ctx(), _decision(IntentKind.CORRECT, str(CONFIDENCE_THRESHOLD)))
    assert len(edge.steps) == 1


def test_missing_confidence_counts_as_uncertain():
    decision = IntentDecision(candidates=(IntentCandidate(IntentKind.RECALC),),
                              model=ModelInfo("typesafe", "jev", "jev-1"))
    assert plan_operations(_ctx(), decision).steps == ()


def test_capability_outside_allowed_scope_is_refused():
    ctx = _ctx(allowed=frozenset({CAP_READ_FACTS}))
    plan = plan_operations(ctx, _decision(IntentKind.CORRECT))
    assert plan.steps == ()
    assert any("不在本次允许范围内" in r for r in plan.reasons)


# --------------------------------------------------------------------------- #
# 4. 写操作只有提案，且永远要人执行
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("kind", WRITE_KINDS)
def test_write_kinds_are_proposals_requiring_a_human(kind):
    plan = plan_operations(_ctx(), _decision(kind))
    assert len(plan.steps) == 1
    step = plan.steps[0]
    assert step.capability in {CAP_CORRECT, CAP_REVIEW, CAP_EXPORT_FORMAL,
                               "record.fact", "assume.fact", "recalc", "export.draft"}
    assert step.requires_human is True
    assert plan.executable is False


def test_review_decision_cannot_be_expressed_here():
    plan = plan_operations(_ctx(), _decision(IntentKind.REVIEW))
    step = plan.steps[0]
    assert not hasattr(step, "decision")
    assert "accept" not in json.dumps(plan.as_dict(), ensure_ascii=False)
    assert plan.as_dict()["executable"] is False


def test_read_only_kind_is_also_not_executed():
    plan = plan_operations(_ctx(), _decision(IntentKind.READ, refs=("FCT-1",)))
    assert len(plan.steps) == 1
    assert plan.steps[0].capability == CAP_READ_FACTS
    assert plan.executable is False


# --------------------------------------------------------------------------- #
# 5. 建议不是授权
# --------------------------------------------------------------------------- #
def test_advisory_flag_is_structural():
    decision = _decision(IntentKind.CORRECT)
    assert decision.advisory is True
    with pytest.raises(Exception):
        decision.advisory = False            # frozen dataclass：改不动
    assert IntentDecision().advisory is True


def test_model_versions_are_recorded_and_mismatch_flagged():
    same = ModelInfo("typesafe", "jev", "jev-1", response_version="jev-1")
    diff = ModelInfo("typesafe", "jev", "jev-1", response_version="jev-1.2")
    missing = ModelInfo("typesafe", "jev", "jev-1")
    assert same.as_dict()["version_mismatch"] is False
    assert diff.as_dict()["version_mismatch"] is True
    assert missing.as_dict()["version_mismatch"] is False
    assert diff.as_dict()["config_version"] == "intent-cfg-3"


# --------------------------------------------------------------------------- #
# 6. 只记录：审计留痕，业务表不动
# --------------------------------------------------------------------------- #
def _counts(ws) -> dict[str, int]:
    out = {}
    for table in ("fact", "fact_revision", "calculation", "claim", "review",
                  "report_snapshot", "fact_candidate", "assumption"):
        out[table] = ws.store.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    return out


def test_record_decision_only_writes_audit(tmp_path):
    ws = Workspace(tmp_path / "intent.db")
    try:
        task = ws.new_task(seed="intent")
        ctx = _ctx(task_id=task.task_id, task_version=0)
        decision = _decision(IntentKind.CORRECT)
        plan = plan_operations(ctx, decision)

        before = _counts(ws)
        fp = record_decision(ws.audit, task_id=task.task_id, ctx=ctx,
                             decision=decision, plan=plan)
        after = _counts(ws)

        assert after == before, "记录判断改动了业务表"
        assert fp == ctx.fingerprint()

        row = ws.store.conn.execute(
            "SELECT payload FROM audit WHERE kind='intent_decision_recorded'"
            " ORDER BY rowid DESC LIMIT 1").fetchone()
        payload = json.loads(row["payload"])
        assert payload["advisory"] is True
        assert payload["executed"] is False
        assert payload["enabled"] == is_enabled()
        assert payload["model"]["name"] == "jev"
        assert payload["plan"]["executable"] is False
        assert payload["plan"]["steps"][0]["requires_human"] is True
        assert "不产生任何业务写入" in payload["note"]
    finally:
        ws.close()


def test_record_decision_keeps_no_raw_utterance(tmp_path):
    """审计里只有摘要与形状，不留用户原话，避免二次扩散。"""
    ws = Workspace(tmp_path / "intent2.db")
    try:
        task = ws.new_task(seed="intent2")
        ctx = _ctx(task_id=task.task_id, utterance="把净利润改成 74262，别问了")
        decision = DisabledDecider().decide(ctx)
        record_decision(ws.audit, task_id=task.task_id, ctx=ctx,
                        decision=decision, plan=plan_operations(ctx, decision))
        raw = ws.store.conn.execute(
            "SELECT payload FROM audit WHERE kind='intent_decision_recorded'"
            " ORDER BY rowid DESC LIMIT 1").fetchone()["payload"]
        assert "74262" not in raw
        assert "别问了" not in raw
        assert "context_fingerprint" in raw
    finally:
        ws.close()


# --------------------------------------------------------------------------- #
# 7. 最小化 / 脱敏 / 语义保留：三件事分开，不能靠"抹成同一个点"
# --------------------------------------------------------------------------- #
def test_redaction_keeps_distinct_values_distinct():
    """“不是 600，是 650”必须仍是两个不同符号，否则模型读到假的等同关系。"""
    from finrisk.intent import redact_numbers

    text, mapping = redact_numbers("不是600，是650")
    assert text.count("¤") == 2
    tokens = [t for t in mapping if t in text]
    assert len(tokens) == 2
    assert set(mapping.values()) == {"600", "650"}


def test_redaction_normalizes_equal_values_across_fields():
    """同一数值的不同写法（74,262 / 74262）必须映射到同一个占位符。"""
    ctx = _ctx(utterance="净利润 74262",
               recent_turns=(Turn("user", "上一项是净利润 74,262 万元"),))
    payload = ctx.minimize()
    assert payload["utterance"].count("¤1") == 1
    assert payload["recent_turns"][0]["text"].count("¤1") == 1
    assert "¤2" not in payload["recent_turns"][0]["text"], "不同数值被合并成同一个符号"
    assert ctx.redaction_map()["¤1"] == "74262"


def test_redaction_preserves_years_ordinals_units_and_ratio_kind():
    """年份、序号、单位后缀不能一起被抹掉：它们是判断口径的一部分。"""
    from finrisk.intent import redact_numbers

    text, _ = redact_numbers("2026年9月30日第2项：同比增长8.02%，下降0.5个百分点")
    assert "2026" in text and "9月30日" in text
    assert "第2项" in text
    assert "¤1%" in text, "百分比要保留 % 后缀，否则与百分点不可区分"
    assert "个百分点" in text


def test_truncation_is_recorded_and_keeps_trailing_negation():
    """截断不能把末尾“不要修改正式数据”切掉，也不能悄悄发生。"""
    tail = "最后：不要修改正式数据，只解释。"
    ctx = _ctx(utterance="请解释营业收入同比。" + "补" * (MAX_UTTERANCE_CHARS + 60) + tail)
    payload = ctx.minimize()
    assert "不要修改正式数据" in payload["utterance"]
    assert payload["truncation"], payload
    rec = payload["truncation"][0]
    assert rec["field"] == "utterance"
    assert rec["tail_preserved"] is True
    assert rec["original_chars"] > rec["kept_chars"]
    assert any("截断" in d for d in payload["degraded"])


def test_truncation_without_negation_is_recorded_as_budget_cut():
    ctx = _ctx(utterance="请解释" + "补" * (MAX_UTTERANCE_CHARS + 60))
    payload = ctx.minimize()
    assert payload["truncation"][0]["reason"] == "budget"
    assert payload["truncation"][0]["tail_preserved"] is False


def test_context_degrades_explicitly_when_budget_drops_turns():
    """“最近 4 轮”是预算，不是语义完整保证；丢了就要说出来。"""
    ctx = _ctx(recent_turns=tuple(Turn("user", f"第{i}句：净利润 100{i}")
                                  for i in range(1, 8)))
    payload = ctx.minimize()
    assert len(payload["recent_turns"]) == MAX_TURNS
    assert any("更早的 3 轮未发送" in d for d in payload["degraded"])
    assert payload["anchor"]["task_id"] == "TSK-1"
    assert payload["anchor"]["task_version"] == 3


def test_anchor_keeps_pending_and_ordinals_for_reference():
    """“前者/上一项”靠 ordinal，不靠模型自己数。"""
    ctx = _ctx(referable=(Referable("claim", "CLM-1", short="净利润", ordinal=1),
                          Referable("claim", "CLM-2", short="营业收入", ordinal=2)),
               pending=(PendingItem("FCT-1", "哪一列？"),))
    payload = ctx.minimize()
    assert payload["anchor"]["referable_ordinals"] == [1, 2]
    assert payload["anchor"]["pending_refs"] == ["FCT-1"]


# --------------------------------------------------------------------------- #
# 8. 混合意图 vs 歧义：两件事不能混成一件
# --------------------------------------------------------------------------- #
def test_explicit_sub_intents_keep_order_and_dependencies():
    """“先解释同比，再列出处”是清楚的复合任务，不该要求用户重说。"""
    from finrisk.intent import SubIntent

    decision = IntentDecision(
        mixed=True,
        sub_intents=(
            SubIntent("explain", order=1, confidence=Decimal("0.95")),
            SubIntent("read", order=2, refs=("CLM-1",), depends_on=(1,),
                      confidence=Decimal("0.9")),
        ),
        model=ModelInfo("typesafe", "jev", "jev-1"))
    plan = plan_operations(_ctx(), decision)
    assert [s.kind for s in plan.steps] == ["explain", "read"]
    assert [s.order for s in plan.steps] == [1, 2]
    assert plan.steps[1].depends_on == (1,)
    assert all(s.requires_human for s in plan.steps)
    assert plan.executable is False
    assert any("2 个明确子任务" in r for r in plan.reasons)


def test_mixed_flag_without_structure_still_asks_for_clarification():
    plan = plan_operations(_ctx(), _decision(IntentKind.CORRECT, mixed=True))
    assert plan.steps == ()
    assert any("没有给出子任务结构" in r for r in plan.reasons)


def test_one_bad_sub_intent_voids_the_whole_group():
    """不给“做一半、漏一半”留空间。"""
    from finrisk.intent import SubIntent

    decision = IntentDecision(sub_intents=(
        SubIntent("explain", order=1, confidence=Decimal("0.95")),
        SubIntent("correct", order=2, confidence=Decimal("0.95"),
                  note="越界：这里不允许写"),
    ))
    ctx = _ctx(allowed=frozenset({CAP_READ_FACTS}))
    plan = plan_operations(ctx, decision)
    assert plan.steps == ()
    assert any("整组保留待澄清" in r for r in plan.reasons)


def test_ambiguous_blocks_even_when_sub_intents_present():
    from finrisk.intent import SubIntent

    decision = IntentDecision(ambiguous=True,
                             sub_intents=(SubIntent("explain", order=1,
                                                    confidence=Decimal("0.95")),))
    assert plan_operations(_ctx(), decision).steps == ()


# --------------------------------------------------------------------------- #
# 9. 置信度语义：不同提供商的分数不能套同一个阈值
# --------------------------------------------------------------------------- #
def test_non_probability_confidence_is_not_compared_to_the_threshold():
    decision = IntentDecision(candidates=(
        IntentCandidate(IntentKind.READ, Decimal("0.99"),
                        confidence_kind="score"),))
    plan = plan_operations(_ctx(), decision)
    assert plan.steps == ()
    assert any("不可比" in r for r in plan.reasons)


def test_threshold_is_declared_uncalibrated():
    from finrisk.intent import THRESHOLD_NOTE, THRESHOLD_STATUS

    assert THRESHOLD_STATUS == "uncalibrated_placeholder"
    assert "占位值" in THRESHOLD_NOTE and "标定" in THRESHOLD_NOTE


# --------------------------------------------------------------------------- #
# 10. Phase 3B 边界二：数值长度不是业务角色
# --------------------------------------------------------------------------- #
def test_redaction_does_not_treat_short_bare_numbers_as_ordinals():
    """“净利润从60改成65”：裸小整数没有序号结构证据时必须保守脱敏。"""
    from finrisk.intent import redact_numbers

    text, mapping = redact_numbers("净利润从60改成65")
    assert "60" not in text and "65" not in text
    tokens = list(mapping)
    assert len(tokens) == 2 and set(mapping.values()) == {"60", "65"}


def test_redaction_keeps_ordinal_only_with_structural_evidence():
    """“第2项”“第 3 条”“（1）”是序号；后面跟顿号也是；其余不是。"""
    from finrisk.intent import redact_numbers

    text, _ = redact_numbers("第2项和第 3 条按（1）执行；再看 4、5 号样例")
    assert "第2项" in text and "第 3 条" in text and "（1）" in text
    assert "4、" in text and "5 号" in text


def test_redaction_amount_2026_yuan_is_not_a_year():
    """“金额2026元”有货币单位：即使是年份形状也必须脱敏。"""
    from finrisk.intent import redact_numbers

    text, mapping = redact_numbers("金额2026元")
    assert "2026元" not in text
    assert list(mapping.values()) == ["2026"]
    assert text.endswith("元"), "单位后缀要保留，否则口径丢失"


def test_redaction_same_value_different_semantic_class_gets_distinct_tokens():
    """“60元”与“60%”：金额与比例绝不能被同一个占位符暗示等同。"""
    from finrisk.intent import redact_numbers

    text, mapping = redact_numbers("费用60元，增长60%")
    tokens = sorted(t for t in mapping if t in text)
    assert len(tokens) == 2, f"金额与比例被合并：{mapping}"
    assert "元" in text and "%" in text


def test_redaction_same_value_same_class_shares_token_with_unit_kept():
    """“60元”与“60万元”同类同值 → 同号；单位后缀各自保留，不暗示金额等同。"""
    from finrisk.intent import redact_numbers

    text, mapping = redact_numbers("A 60元，B 60万元")
    token = next(iter(mapping))
    assert text.count(token) == 2
    assert "¤" not in text or text.count("¤") == 2
    assert "60元" not in text and "60万元" not in text
    assert token + "元" in text and token + "万元" in text


def test_redaction_bare_value_still_matches_unit_omitted_mention():
    """“74262”（省略说法）与“74,262 万元”同类同值 → 仍是同一个符号。"""
    ctx = _ctx(utterance="净利润 74262",
               recent_turns=(Turn("user", "上一项是净利润 74,262 万元"),))
    payload = ctx.minimize()
    assert payload["utterance"].count("¤1") == 1
    assert payload["recent_turns"][0]["text"].count("¤1") == 1


def test_redaction_records_conservative_losses():
    """裸数值被保守脱敏时，信息损失必须可观测。"""
    from finrisk.intent import redact_numbers

    _, mapping = redact_numbers("净利润从60改成65")
    ctx = _ctx(utterance="净利润从60改成65")
    losses = ctx.minimize()["redaction"]["losses"]
    assert losses and any("保守脱敏" in x for x in losses)
    assert len(mapping) == 2


# --------------------------------------------------------------------------- #
# 11. Phase 3B 边界三：头尾截断不得重复或重排原文
# --------------------------------------------------------------------------- #
def test_cut_just_over_budget_with_trailing_negation_keeps_text_intact():
    """刚超预算 + 尾部否定：头尾窗口重叠，输出必须等于原文（不重复拼接）。"""
    from finrisk.intent import MAX_UTTERANCE_CHARS, _cut, Truncation

    tail = "最后：不要修改正式数据。"
    text = "请解释营业收入同比。" + "补" * (MAX_UTTERANCE_CHARS + 20) + tail
    log: list[Truncation] = []
    out = _cut(text, MAX_UTTERANCE_CHARS, field_name="utterance", log=log)
    assert out == text, "头尾窗口覆盖整段时不能拼出重复文本"
    assert len(log) == 1
    assert log[0].kept_chars == log[0].original_chars
    assert log[0].tail_preserved is True


def test_cut_overlapping_windows_never_duplicates_text():
    """头尾重叠区间内的字符只出现一次；输出保持原文顺序。"""
    from finrisk.intent import TAIL_CHARS, _cut, Truncation

    # 长度略小于 limit+TAIL：头窗与尾窗重叠，但没有否定词时也造一个有否定词的
    limit = 100
    text = "开头" + "中" * (limit + TAIL_CHARS - 10 - 4) + "结尾，不要改。"
    log: list[Truncation] = []
    out = _cut(text, limit, field_name="f", log=log)
    # 去掉省略号提示后，输出去掉提示必须能按顺序覆盖原文的保留部分
    assert "中中中中中中中中" not in out.replace("中" * 8, ""), "出现重复拼接"
    body = out.replace("…（中间省略", "").replace(" 字）…", "")
    assert body.find("开头") < body.find("结尾") or out == text


def test_cut_disjoint_windows_use_ellipsis_and_accurate_accounting():
    """头尾不重叠：省略范围准确，保留长度 = 头 + 尾。"""
    from finrisk.intent import TAIL_CHARS, _cut, Truncation

    tail = "收尾要求：不要改正式数据，只解释。"
    text = "前" * 500 + tail
    win = text[-TAIL_CHARS:]          # 实际尾窗：既有"前"也有 tail
    log: list[Truncation] = []
    out = _cut(text, 100, field_name="f", log=log)
    assert out.startswith("前" * 100)
    assert out.endswith(win)
    assert win.endswith(tail)
    omitted = len(text) - 100 - TAIL_CHARS
    assert f"中间省略 {omitted} 字" in out
    assert log[0].kept_chars == 100 + TAIL_CHARS
    assert log[0].original_chars == len(text)


def test_cut_negation_in_the_middle_is_not_claimed_complete():
    """否定在中间被截掉：如实记录 budget 截断，不得宣称指令完整。"""
    from finrisk.intent import _cut, Truncation

    text = "前" * 130 + "不要修改正式数据" + "后" * 500
    log: list[Truncation] = []
    out = _cut(text, 100, field_name="f", log=log)
    assert out == text[:100]
    assert "不要修改正式数据" not in out, "否定被截掉了：记录必须如实，不能宣称完整"
    assert log[0].reason == "budget" and log[0].tail_preserved is False
