"""解释草稿「为什么没通过完整业务校验」的逐条结构化诊断（只读）。

责任边界：
- 只从**本次草稿已落盘**的 rejected_output / verification / failure / checks
  构造确定性元数据；不调用模型、不重新校验、不改 check.ok/partial、
  不产生发布资格或语义采信；
- 不回吐模型自由文本：只给 span 的 offset / length / 是否含数字等结构化
  元数据，以及服务端固定白名单原因文案（Phase 4I 口径）；
- 借鉴开源契约**思路**（未拷贝代码/数据集）：ALCE / FActScore 的逐条引用与
  span 对齐；FinQA / TAT-QA 的 answer-from 元数据与断言分离。

真实样本归因（.git-local/sol-research-completion-20261112/live-result.json，
引用既有报告未复验生成过程）：HTTP 200、structure=passed，但 EXP-1 的绑定
跨度 0:5 指向不含数字的文本、EXP-4 引用数为 0、EXP-2/3 无绑定契约，
因此 numeric=partial。根因是模型未按 numeric-mentions-v1 逐表达绑定，
不是校验器缺陷；本模块只让这个结论在产品入口**可核验**。
"""
from __future__ import annotations

import json
from typing import Any, Mapping

CONTRACT = "binding-diagnostics-v1"

_LAYER_HINTS: dict[str, str] = {
    "reference_scope_binding_valid": (
        "条目未引用任何带口径的事实/计算，或 (entity_id, period, unit_code) "
        "三元组不属于任何一条被引用对象；应从受信引用清单中选择，"
        "不得从全局合法值集合各挑一个拼接口径。"),
    "numeric_mention_bindings_valid": (
        "逐表达绑定的定位跨度未覆盖可核验数值，或该跨度片段的数值/期间/主体/单位"
        "与所引用 measure 不符；代码负责按跨度核验，不代模型猜测绑定。"
        "定位方式随契约版本演进（旧版要求模型给字符偏移，新版给原文片段、"
        "由代码定位），核验内容不变。"),
}


def _has_digit(text: str) -> bool:
    return any(ch.isdigit() for ch in text)


def _sources(draft: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    """产品草稿顶层 + 同份草稿的 answer artifact（只读，二者都是本地落盘件）。"""
    answer = draft.get("answer")
    return (draft, answer) if isinstance(answer, dict) else (draft,)


def _parse_raw(draft: Mapping[str, Any]) -> dict | None:
    """定位模型原始结构化输出；只解析成元数据，绝不回吐自由文本。"""
    for src in _sources(draft):
        ro = src.get("rejected_output")
        candidates = [ro.get("text") if isinstance(ro, dict) else None,
                      src.get("raw_response")]
        for text in candidates:
            if not isinstance(text, str) or not text.strip():
                continue
            try:
                parsed = json.loads(text)
            except (ValueError, TypeError):
                continue
            if isinstance(parsed, dict):
                return parsed
    return None


def _errors(draft: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    for src in _sources(draft):
        for key in ("verification", "failure"):
            block = src.get(key)
            if isinstance(block, dict):
                out.extend(str(e) for e in (block.get("errors") or [])
                           if isinstance(e, str))
    rejected = draft.get("rejected_items")
    if isinstance(rejected, list):
        for item in rejected:
            if isinstance(item, dict):
                out.extend(str(e) for e in (item.get("errors") or [])
                           if isinstance(e, str))
    # 同一条错误可能同时出现在 verification 与 rejected_items，去重不丢信息。
    return list(dict.fromkeys(out))


def _layer_of(error: str) -> str:
    if "口径碎片拼接" in error:
        return "reference_scope_binding_valid"
    if ("数值/期间/主体/单位不符" in error or "引用或跨度无效" in error
            or "仍有未逐项绑定" in error):
        return "numeric_mention_bindings_valid"
    return "unclassified"


def from_draft(draft: Mapping[str, Any]) -> dict:
    """只读诊断视图。返回结构不含任何模型自由文本字段。"""
    parsed = _parse_raw(draft)
    items: list[dict] = []
    if parsed is not None:
        raw_items = parsed.get("explanation_items")
        for it in (raw_items or []) if isinstance(raw_items, list) else []:
            if not isinstance(it, dict):
                continue
            refs: list[str] = []
            for key in ("fact_refs", "calc_refs"):
                v = it.get(key)
                if isinstance(v, (list, tuple)):
                    refs.extend(str(x) for x in v)
            nb = it.get("narrative_bindings")
            mentions: list[dict] = []
            if isinstance(nb, dict):
                raw_mentions = nb.get("mentions")
                for m in (raw_mentions or []) if isinstance(raw_mentions, list) else []:
                    if not isinstance(m, dict):
                        continue
                    field = m.get("field") if isinstance(m.get("field"), str) else None
                    text = it.get(field) if field else ""
                    if not isinstance(text, str):
                        text = ""
                    a, b = m.get("start"), m.get("end")
                    ok = (isinstance(a, int) and isinstance(b, int)
                          and not isinstance(a, bool) and not isinstance(b, bool))
                    in_bounds = bool(ok and 0 <= a < b <= len(text))
                    frag = text[a:b] if in_bounds else ""
                    ref = m.get("ref_id")
                    mentions.append({
                        "field": field,
                        "start": a if ok else None,
                        "end": b if ok else None,
                        "span_length": len(frag),
                        "span_has_digit": _has_digit(frag),
                        "span_in_bounds": in_bounds,
                        "ref_id": ref if isinstance(ref, str) else None,
                    })
            vr = it.get("value_ref")
            items.append({
                "item_id": it.get("item_id") if isinstance(it.get("item_id"), str) else None,
                "ref_count": len(refs),
                "has_binding_contract": isinstance(nb, dict),
                "mention_count": len(mentions),
                "mentions": mentions,
                "value_ref_bound": isinstance(vr, dict),
                "value_ref_calc_id": (vr.get("calc_id") if isinstance(vr, dict)
                                     and isinstance(vr.get("calc_id"), str) else None),
            })

    errors = _errors(draft)
    attribution = [{
        "error": e,
        "layer": _layer_of(e),
        "hint": _LAYER_HINTS.get(_layer_of(e),
                                "该错误未匹配到已登记的校验层；按原始错误串人工核对。"),
        "is_validator_defect": False,
    } for e in errors]

    checks_view: dict[str, Any] = {}
    for src in _sources(draft):
        candidate = src.get("checks")
        if isinstance(candidate, dict) and not checks_view:
            checks_view = {str(k): (v.get("status") if isinstance(v, dict) else None)
                           for k, v in candidate.items()}

    return {
        "contract": CONTRACT,
        "diagnostic_only": True,
        "does_not_change_verdict": True,
        "source": "draft_local_artifacts",
        "raw_output_available": parsed is not None,
        "validation_outcome": draft.get("validation_outcome"),
        "checks": checks_view,
        "item_count": len(items),
        "items_missing_binding_contract": [
            i["item_id"] for i in items if not i["has_binding_contract"]],
        "items_with_non_numeric_span": [
            i["item_id"] for i in items
            if any(not m["span_has_digit"] for m in i["mentions"])],
        "items": items,
        "errors": errors,
        "attribution": attribution,
        "note": ("只读结构化诊断：不含模型自由文本、不重新校验、"
                 "不授予发布资格或语义采信。"),
    }
