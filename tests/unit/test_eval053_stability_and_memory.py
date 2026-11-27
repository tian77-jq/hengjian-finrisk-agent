"""EVAL-053：稳定性 / 循环 / 记忆三处的回归用例。

覆盖四件事，每件都有正例与反例（只有正例等于没验）：

1. `jsonsalvage` 只剥包装、不修内容：围栏/前后说明能取出来，两个候选不猜，
   截断的 JSON 不补。
2. `validate_output` 接受被围栏包住但内容完整的响应；内容错仍然失败。
3. `_locate` 折叠书写差异（全角数字、多打空格），但真差异（digit 不同、
   片段根本不存在）仍然不定位。
4. 记忆：同一作用域同一内容只占一行；简称扩展只在查询侧生效，且不跨任务。
"""
from __future__ import annotations

import json

from finrisk import jsonsalvage
from finrisk.capability.memory import MemoryStore
from finrisk.explainprompt import ValidationContext, validate_output
from finrisk.measure_bindings import _locate


# --------------------------------------------------------------------------- #
# 1. jsonsalvage：只提取，不修复
# --------------------------------------------------------------------------- #
def test_salvage_accepts_plain_json_as_is():
    body, note = jsonsalvage.extract('{"a": 1}')
    assert note == "as_is" and json.loads(body) == {"a": 1}


def test_salvage_strips_markdown_fence():
    raw = "```json\n{\"a\": 1}\n```"
    body, note = jsonsalvage.extract(raw)
    assert note == "fence" and json.loads(body) == {"a": 1}


def test_salvage_extracts_object_after_prose():
    raw = "以上是结果：\n{\"a\": 1}\n如需调整请告知。"
    body, note = jsonsalvage.extract(raw)
    assert note == "embedded" and json.loads(body) == {"a": 1}


def test_salvage_does_not_guess_between_two_objects():
    raw = '说明一 {"a": 1} 说明二 {"b": 2}'
    body, note = jsonsalvage.extract(raw)
    assert body is None and note == "ambiguous", (body, note)


def test_salvage_never_repairs_truncated_json():
    raw = '{"a": 1, "b": [1, 2'
    body, note = jsonsalvage.extract(raw)
    assert body == raw and note == "as_is", "截断内容必须原样交给解析器报错，不能补括号"
    # 原样交给 json.loads 后仍然失败，且能给出精确位置
    from finrisk.explainprompt import ValidationContext, validate_output
    check = validate_output(raw, ValidationContext(
        task_id="TSK", fact_ids=frozenset(), calc_ids=frozenset(),
        evidence_ids=frozenset(), candidate_ids=frozenset(),
        entity_ids=frozenset(), periods=frozenset(), unit_codes=frozenset(),
        calc_values={}, allowed_values=frozenset(), allowed_tokens=frozenset()))
    assert check.ok is False and check.json_error is not None


def test_salvage_rejects_non_object_payload():
    body, note = jsonsalvage.extract("这是一段纯文字")
    assert body is None and note == "not_found"


# --------------------------------------------------------------------------- #
# 2. validate_output：包装能剥，内容仍要过校验
# --------------------------------------------------------------------------- #
def _ctx() -> ValidationContext:
    return ValidationContext(
        task_id="TSK", fact_ids=frozenset(), calc_ids=frozenset(),
        evidence_ids=frozenset(), candidate_ids=frozenset(),
        entity_ids=frozenset({"ENT"}),
        periods=frozenset({"2026-01-01~2026-09-30"}),
        unit_codes=frozenset({"PCT"}), calc_values={},
        allowed_values=frozenset(), allowed_tokens=frozenset(),
        numeric_values_by_ref={})


def _minimal_payload() -> dict:
    return {
        "schema_version": "n5-explain-schema-v1",
        "task_id": "TSK",
        "explanation_items": [{
            "item_id": "EXP-1", "phenomenon": "该指标本期未披露具体数值。",
            "kind": "disclosure_gap", "fact_refs": [], "calc_refs": [],
            "evidence_refs": [], "candidate_refs": [], "support_extent": "无",
            "possible_causes": [], "hypotheses": [], "insufficient": [],
            "cannot_conclude": [], "entity_id": "ENT",
            "period": "2026-01-01~2026-09-30",
            "unit_code": "PCT", "value_ref": None,
        }],
        "global_gaps": [], "global_cannot_conclude": [],
    }


def test_validate_output_parses_fenced_but_complete_json():
    raw = "```json\n" + json.dumps(_minimal_payload(), ensure_ascii=False) + "\n```"
    check = validate_output(raw, _ctx())
    assert check.salvage == "fence"
    assert check.checks.get("json_parseable") is True
    assert check.parsed is not None


def test_fenced_wrapper_does_not_rescue_wrong_content():
    payload = _minimal_payload()
    payload["explanation_items"][0]["cannot_conclude"] = "错误的类型"
    raw = "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"
    check = validate_output(raw, _ctx())
    assert check.ok is False, "剥包装不等于放水：内容不合契约仍必须失败"


def test_plain_json_keeps_salvage_marker_as_is():
    raw = json.dumps(_minimal_payload(), ensure_ascii=False)
    check = validate_output(raw, _ctx())
    assert check.salvage == "as_is"


# --------------------------------------------------------------------------- #
# 3. _locate：折叠书写差异，不折叠内容差异
# --------------------------------------------------------------------------- #
def test_locate_matches_full_width_digits():
    text = "本期营业收入１９９６４５百万元，同比上升。"
    span, note = _locate(text, "199645", None)
    assert span is not None and note == "folded"
    assert text[span[0]:span[1]] == "１９９６４５"


def test_locate_tolerates_extra_spaces():
    text = "营业收入 133 368 百万元"
    span, note = _locate(text, "133368", None)
    assert span is not None and note == "folded"


def test_locate_still_rejects_a_different_number():
    text = "营业收入 133,368 百万元"
    span, note = _locate(text, "133369", None)
    assert span is None and "不在该字段中" in note


def test_locate_auto_picks_first_unoccupied_occurrence():
    """重复片段未给 occurrence：按未占用位置消歧，而不是整条拒绝。"""
    text = "199645 与 199645"
    first, note = _locate(text, "199645", None)
    assert first is not None and first[0] == 0, (first, note)
    second, _ = _locate(text, "199645", None, taken=(first,))
    assert second is not None and second[0] == text.rfind("199645")
    exhausted, reason = _locate(text, "199645", None, taken=(first, second))
    assert exhausted is None and "占用" in reason


def test_locate_still_honours_explicit_occurrence_out_of_range():
    text = "199645 与 199645"
    span, reason = _locate(text, "199645", 5)
    assert span is None and "occurrence 超出" in reason


# --------------------------------------------------------------------------- #
# 4. 记忆：去重 + 查询侧同义扩展 + 作用域隔离
# --------------------------------------------------------------------------- #
def test_memory_same_content_in_same_scope_is_one_row(tmp_path):
    with MemoryStore(tmp_path / "m.sqlite") as store:
        first = store.remember("营业收入 133368 百万元", kind="fact_anchor", task_id="T1")
        second = store.remember("营业收入  133368 百万元", kind="fact_anchor", task_id="T1")
        assert first == second, "仅书写差异（多空格）应视为同一条"
        assert store.stats()["items"] == 1


def test_memory_same_content_in_different_tasks_stays_separate(tmp_path):
    with MemoryStore(tmp_path / "m.sqlite") as store:
        a = store.remember("营业收入 133368 百万元", kind="fact_anchor", task_id="T1")
        b = store.remember("营业收入 133368 百万元", kind="fact_anchor", task_id="T2")
        assert a != b and store.stats()["items"] == 2


def test_memory_alias_expansion_helps_recall_and_is_disclosed(tmp_path):
    with MemoryStore(tmp_path / "m.sqlite") as store:
        store.remember("交通银行2026年前三季度营业收入 133,368 百万元",
                       kind="fact_anchor", task_id="T1")
        narrow = store.recall("营收", task_id="T1", expand=False)
        wide = store.recall("营收", task_id="T1", expand=True)
        assert narrow["hits"] == [], "不扩展时简称召回不到，这一组必须如实报"
        assert wide["hits"], "扩展后应能召回"
        assert wide["expansions"] == [{"short": "营收", "expanded": "营业收入"}]


def test_memory_expansion_never_crosses_task_scope(tmp_path):
    with MemoryStore(tmp_path / "m.sqlite") as store:
        store.remember("招商银行2025年营业收入 339,123 百万元",
                       kind="fact_anchor", task_id="T2")
        assert store.recall("营收", task_id="T1", expand=True)["hits"] == []
