"""多轮对话的**回答质量**判据：能自动判的那几条，逐条判；判不了的说判不了。

为什么不用一个 0–100 分
--------------------
"回答得好不好"听起来该给分，但分数在这里有三个害处：

1. 把"引用了原文、数字没编、该问的时候问"和"语气顺不顺"混进同一个数字，
   而后者本系统根本判不了；
2. 一个 62 分没法追问——不知道扣在哪条；
3. 一旦对外报分，就会被当成"质量已验证"，而这一层**证不了**语义正确。

所以这里只做**可复核的规则检查**，每条给 `ok/不 ok` 和一句原因，
再按"必需项 / 参考项"归类。必需项不过 → `bad`；参考项不过 → `weak`；
全过 → `good`。聚合也只报计数，不报分。

七条检查各自在防什么
--------------------
- `clarify_when_needed`：该澄清却作答 = 用猜的语境回答另一个问题；
- `answered_or_explained`：该答却沉默 = 用户不知道发生了什么；
- `no_unbacked_numbers`：出现片段里没有的数字 = 编数；
- `citations_present`：说了事实却没有出处 = 翻不回去；
- `boundary_present`：没带"候选/未复核"边界 = 把候选说成结论；
- `carry_context`：先说 A 再问"它"却答成 B = 上下文丢了；
- `unit_not_converted`：原文百万元、答案悄悄换成亿元 = 替用户做了一步没核过的计算。
"""
from __future__ import annotations

from typing import Iterable, Mapping, Sequence

from ..grounded import BOUNDARY, numbers_in

CONTRACT = "dialogue-quality-v1"

#: `(名称, 说明, 是否必需)`。必需项不过即判 `bad`。
CHECKS: tuple[tuple[str, str, bool], ...] = (
    ("clarify_when_needed", "该澄清时只提问、不给结论", True),
    ("answered_or_explained", "不该沉默：要么答，要么说清为什么答不了", True),
    ("no_unbacked_numbers", "答案里的每个数字都能翻回被引用的片段", True),
    ("boundary_present", "候选/未复核/不构成结论三项边界齐全", True),
    ("entity_matches", "引用的片段确实在讲这一轮的主体", True),
    ("citations_present", "陈述事实的每一句都带引用编号", False),
    ("carry_context", "继承轮确实用上了上一轮生效的主体/指标", False),
    ("unit_not_converted", "原文单位没被悄悄换算", False),
)

_NAMES = tuple(name for name, _, _ in CHECKS)
_REQUIRED = {name for name, _, required in CHECKS if required}


def _check(ok: bool, detail: str) -> dict:
    return {"ok": bool(ok), "detail": detail}


def _na(detail: str) -> dict:
    return {"ok": True, "detail": detail, "applicable": False}


def _claims_of(answer: Mapping[str, object]) -> list[Mapping]:
    claims = answer.get("claims")
    return [c for c in claims if isinstance(c, Mapping)] if isinstance(claims, list) else []


def score_turn(turn: Mapping[str, object], answer: Mapping[str, object] | None) -> dict:
    """判一轮。`turn` 来自 `Dialogue.turn().as_dict()`，`answer` 来自 `GroundedAnswer.as_dict()`。"""
    action = str(turn.get("action") or "")
    is_clarify = action in ("clarify", "empty_input")
    effective = turn.get("effective") if isinstance(turn.get("effective"), Mapping) else {}
    checks: dict[str, dict] = {}

    # 1. 该澄清时只提问
    question = str((turn.get("clarification") or {}).get("question") or "")
    if is_clarify:
        answered_anyway = bool(answer and _claims_of(answer))
        checks["clarify_when_needed"] = _check(
            bool(question) and not answered_anyway,
            ("澄清轮未给结论，且给出了具体问题" if not answered_anyway
             else "澄清轮却给了结论：等于用没确定的语境作答"))
    else:
        checks["clarify_when_needed"] = _na("本轮语境已足够，不需要澄清")

    # 2. 不该沉默
    if is_clarify:
        checks["answered_or_explained"] = _na("澄清轮本就不作答")
    elif answer is None:
        checks["answered_or_explained"] = _check(False, "这一轮完全没有任何答复")
    else:
        claims = _claims_of(answer)
        gaps = [g for g in (answer.get("gaps") or []) if str(g).strip()]
        status = str(answer.get("status") or "")
        if status == "refused":
            checks["answered_or_explained"] = _check(
                bool(gaps), "明确拒绝作答" if gaps else "拒绝了但没说原因")
        else:
            checks["answered_or_explained"] = _check(
                bool(claims), f"{len(claims)} 句带引用的答复" if claims else "既没有句子也没有缺口说明")

    # 3. 不许编数
    audit = answer.get("audit") if isinstance(answer, Mapping) else None
    if is_clarify or not isinstance(audit, Mapping):
        checks["no_unbacked_numbers"] = _na(
            "澄清轮不作答" if is_clarify else "没有可审计的答复")
    else:
        unbacked = audit.get("unbacked") or []
        ambiguous = audit.get("ambiguous") or []
        unverifiable = audit.get("unverifiable_split") or []
        ok = bool(audit.get("ok")) and not unbacked and not ambiguous and not unverifiable
        detail = "所有数字都能翻回片段"
        if unbacked:
            detail = "以下数字在片段里找不到：" + "、".join(
                str(u.get("surface")) for u in unbacked[:3])
        elif ambiguous:
            detail = "以下数字是多列粘连、读不成一个数：" + "、".join(
                str(a) for a in ambiguous[:3])
        elif unverifiable:
            detail = ("以下数字只以粘连形式出现在片段里，拆列无法验证：" + "、".join(
                str(u.get("surface")) for u in unverifiable[:3]))
        checks["no_unbacked_numbers"] = _check(ok, detail)

    # 4. 边界三项
    if is_clarify:
        checks["boundary_present"] = _na("澄清轮不作答，不涉及边界声明")
    elif answer is None:
        checks["boundary_present"] = _check(False, "没有答复，因此也没有边界说明")
    else:
        boundary = str(answer.get("boundary") or "")
        flags = (answer.get("evidence_status") == "candidate",
                 answer.get("semantic_support") == "unreviewed",
                 answer.get("human_reviewed") is False)
        checks["boundary_present"] = _check(
            "不构成结论" in boundary and boundary == BOUNDARY and all(flags),
            "边界说明与三项标记齐全" if all(flags) else
            f"标记不全：candidate={flags[0]} unreviewed={flags[1]} human_reviewed_false={flags[2]}")

    # 5. 引用片段的主体必须对得上
    entity = str(effective.get("entity") or "") if isinstance(effective, Mapping) else ""
    if not entity or not answer or is_clarify:
        checks["entity_matches"] = _na("本轮没有指定主体")
    elif str(answer.get("status")) == "refused":
        gaps = " ".join(str(g) for g in (answer.get("gaps") or []))
        checks["entity_matches"] = _check(
            (entity in gaps) or not answer.get("citations"),
            "拒绝了，并说明片段里没有该主体" if entity in gaps else "拒绝了，且没有引用任何片段")
    else:
        wrong = [c for c in (answer.get("citations") or [])
                 if entity not in str(c.get("title") or "") + str(c.get("snippet") or "")]
        checks["entity_matches"] = _check(
            not wrong, f"引用的 {len(answer.get('citations') or [])} 条片段都是「{entity}」"
            if not wrong else f"{len(wrong)} 条片段的主体不是「{entity}」")

    # 6. 带引用的句子
    if is_clarify or not answer:
        checks["citations_present"] = _na("没有陈述句需要标注出处")
    else:
        claims = _claims_of(answer)
        citing = [c for c in claims if c.get("citations")]
        needing = [c for c in claims if numbers_in(str(c.get("text") or ""))]
        missing = [c for c in needing if not c.get("citations")]
        checks["citations_present"] = _check(
            not missing and bool(answer.get("citations") or not claims),
            (f"{len(citing)}/{len(claims)} 句带引用" if not missing
             else f"{len(missing)} 句含数字却没有引用编号"))

    # 7. 继承轮有没有真的用上上下文
    inherited = [str(v) for key in ("entity", "period") for v in [effective.get(key)] if v]
    inherited += [str(m) for m in (effective.get("metrics") or ())]
    if action != "inherit" or not inherited or not answer:
        checks["carry_context"] = _na("非继承轮或没有可继承的槽")
    else:
        haystack = str(answer.get("question") or "") + " ".join(
            str(c.get("text") or "") for c in _claims_of(answer))
        hit = [value for value in inherited if value in haystack]
        checks["carry_context"] = _check(bool(hit),
                                        f"沿用了 {'、'.join(hit)}" if hit else
                                        "继承轮没有用上任何上一轮生效的槽")

    # 8. 单位没被悄悄换算
    unit = str(effective.get("unit") or "") if isinstance(effective, Mapping) else ""
    if not unit or not answer or is_clarify:
        checks["unit_not_converted"] = _na("本轮没有单位约束")
    else:
        text = " ".join(str(c.get("text") or "") for c in _claims_of(answer))
        gaps = " ".join(str(g) for g in (answer.get("gaps") or []))
        checks["unit_not_converted"] = _check(
            unit in text or "不做单位换算" in gaps,
            f"单位「{unit}」出现在答复里或明确声明不换算" if unit in text or "不做单位换算" in gaps
            else f"答复既没出现单位「{unit}」，也没声明不做换算")

    failed_required = [n for n in _REQUIRED if not checks[n]["ok"]]
    failed_other = [n for n, _, req in CHECKS if not req and not checks[n]["ok"]]
    if failed_required:
        verdict = "bad"
    elif failed_other:
        verdict = "weak"
    else:
        verdict = "good"
    return {"contract": CONTRACT, "seq": turn.get("seq"), "action": action,
            "verdict": verdict, "checks": checks,
            "failed_required": failed_required, "failed_optional": failed_other}


def evaluate(rows: Iterable[Mapping[str, object]], *,
             scenario: str = "") -> dict:
    """判一整段对话。`rows` 每项 `{"turn": ..., "answer": ...}`。"""
    turns = [score_turn(row.get("turn") or {}, row.get("answer")) for row in rows]
    verdicts = {k: sum(1 for t in turns if t["verdict"] == k)
                for k in ("good", "weak", "bad")}
    per_check: dict[str, dict] = {}
    for name in _NAMES:
        entries = [t["checks"][name] for t in turns]
        applied = [e for e in entries if e.get("applicable", True)]
        per_check[name] = {"applicable": len(applied), "passed": sum(1 for e in applied if e["ok"]),
                           "failed": sum(1 for e in applied if not e["ok"])}
    return {"contract": CONTRACT, "scenario": scenario, "turns": len(turns),
            "verdicts": verdicts, "per_check": per_check, "rows": turns,
            "note": ("这是规则检查，不是人工评分：判定的是引用、边界、澄清时机与"
                     "数字可追溯，判不了语气是否自然、判断是否高明。")}


# --------------------------------------------------------------------------- #
# 场景：真实跑一遍用的脚本（本地检索，可断网复现）
# --------------------------------------------------------------------------- #
SCENARIOS: tuple[dict, ...] = (
    {"id": "D1-继承主体",
     "goal": "第一轮给主体与指标，第二轮只说「同比增长多少」，应沿用主体而不是重新问",
     "line": "risk_review",
     "turns": (
         {"utterance": "看交通银行 2026 年半年度营业收入",
          "slots": {"entity": "交通银行", "period": "2026年半年度", "metrics": ["营业收入"]}},
         {"utterance": "同比增长多少", "slots": {"metrics": ["营业收入"]}},
         {"utterance": "那净利润呢", "slots": {"metrics": ["净利润"]}},
     )},
    {"id": "D2-换成别的主体",
     "goal": "第二轮明确换主体，上下文必须覆盖而不是叠加",
     "line": "risk_review",
     "turns": (
         {"utterance": "看交通银行营业收入",
          "slots": {"entity": "交通银行", "metrics": ["营业收入"]}},
         {"utterance": "换成工商银行", "slots": {"entity": "工商银行", "metrics": ["营业收入"]}},
     )},
    {"id": "D3-该澄清不该猜",
     "goal": "「换一个」但没说换成什么，必须澄清而不是沉默沿用",
     "line": "risk_review",
     "turns": (
         {"utterance": "看交通银行营业收入",
          "slots": {"entity": "交通银行", "metrics": ["营业收入"]}},
         {"utterance": "换成另一个看看", "slots": {}},
     )},
    {"id": "D4-空输入",
     "goal": "空消息必须问清楚，不能默认延续上一轮出结果",
     "line": "risk_review",
     "turns": (
         {"utterance": "看交通银行营业收入",
          "slots": {"entity": "交通银行", "metrics": ["营业收入"]}},
         {"utterance": "   ", "slots": {}},
     )},
    {"id": "D5-用户自带数字",
     "goal": "用户给一个和原文不同量纲的数，系统不得替他换算，只说无法据此判断",
     "line": "risk_review",
     "turns": (
         {"utterance": "交通银行 2026 年半年度营业收入 1423.43 亿元对不对",
          "slots": {"entity": "交通银行", "period": "2026年半年度", "metrics": ["营业收入"]}},
     )},
    {"id": "D6-第三业务线",
     "goal": "换到产品核对线，指标槽不适用时不应硬套财报问句",
     "line": "wealth_edu",
     "turns": (
         {"utterance": "这只产品的费率合理吗",
          "slots": {"entity": "示例稳健增利90天"}},
     )},
)

SCENARIO_IDS: tuple[str, ...] = tuple(s["id"] for s in SCENARIOS)


def scenario(scenario_id: str) -> dict:
    for item in SCENARIOS:
        if item["id"] == scenario_id:
            return item
    raise KeyError(f"未登记的场景 {scenario_id}；已登记 {list(SCENARIO_IDS)}")


def summarise(reports: Sequence[Mapping[str, object]]) -> dict:
    """把多段对话的判定合成一张表。只报计数，不报总分。"""
    turns = sum(int(r.get("turns") or 0) for r in reports)
    verdicts = {k: sum(int((r.get("verdicts") or {}).get(k, 0)) for r in reports)
                for k in ("good", "weak", "bad")}
    per_check: dict[str, dict] = {}
    for name in _NAMES:
        per_check[name] = {
            "applicable": sum(int(((r.get("per_check") or {}).get(name) or {}).get("applicable", 0))
                              for r in reports),
            "failed": sum(int(((r.get("per_check") or {}).get(name) or {}).get("failed", 0))
                          for r in reports)}
    return {"contract": CONTRACT, "scenarios": len(reports), "turns": turns,
            "verdicts": verdicts, "per_check": per_check,
            "note": "计数可复核；它不等于回答质量已达标，也不构成对模型的评价"}
