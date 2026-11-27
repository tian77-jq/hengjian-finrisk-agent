"""用户画像层：把"已确认的偏好"从记忆里**结构化**出来，供提示词使用。

与另外两层的分工
----------------
- `memory.py`：存**原始记录**（文字 + payload），可检索，内容寻址去重；
- 本模块：把记忆里带结构的偏好条目**收拢成字段**，产出"现在确认了什么"；
- `memory_bridge.py`：把画像与召回条目装进**有预算的上下文块**，交给会话。

为什么必须分"已确认 / 待确认 / 冲突"三档
----------------------------------------
"用户说过"不等于"用户同意按这个来"。如果模型从一句闲聊里提炼出"他偏好
营业收入"，然后自动固化成每次都要遵守的默认值，用户会得到一个**自己没批准
过的默认设置**——而且此后每个回答都带着它，很难发现是何时变的。

所以：
- `applied`（会进提示词）：只收 `confirmation=confirmed_human` 的条目；
- `pending`（只在侧栏展示，不进提示词）：`proposed` / 缺 confirmation 的；
- `conflicted`（既不进提示词也不静默选一个）：同一字段出现**多个不同的已确认
  值**。此时给一句澄清问题，让人来定，代码不替用户选。

字段是**白名单**：`payload.field` 不在白名单里的条目一律忽略并计数，避免
"随手塞一个字段进去就影响所有回答"。加字段先改 `FIELDS`，再改测试。

边界（对外材料必须原样带上）
--------------------------
- 画像**不含事实**：它是"怎么回答"的偏好，不是"数是多少"的结论。数字仍然
  只能来自 `service.record_fact` / 服务端计算。
- 不做自动遗忘、不做置信度推断；过期靠条目自身的 `expires_at`。
- 冲突只报不判：不猜哪个更新、不猜哪个更重要。
"""
from __future__ import annotations

from typing import Iterable, Mapping

CONTRACT = "user-profile-v1"

#: 允许进入画像的字段白名单：字段名 → 中文标签（用于澄清问题与页面展示）。
FIELDS: dict[str, str] = {
    "preferred_metrics": "优先指标",
    "excluded_entities": "排除主体",
    "unit_policy": "单位口径",
    "verbosity": "回答长度",
    "period_default": "默认期间",
    "basis_default": "默认合并口径",
}

#: 视为"偏好类"的记忆类型。`policy` 是历史遗留类型名，一并纳入以免漏读。
PROFILE_KINDS: tuple[str, ...] = ("preference", "constraint", "policy")

#: 唯一能让字段进入提示词的确认级别。
CONFIRMED = "confirmed_human"


def _value_key(value: object) -> str:
    """把字段值折成一个可比较的键：列表按元素顺序，其余按字符串。"""
    if isinstance(value, (list, tuple)):
        return "|".join(str(v).strip() for v in value)
    return str(value).strip()


def _norm_value(value: object) -> object:
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    return str(value).strip()


def build(store, *, task_id: str | None = None,
          kinds: Iterable[str] = PROFILE_KINDS) -> dict:
    """从记忆库读出画像。`store` 需提供 `items(...)`（`MemoryStore` 满足）。"""
    rows = store.items(kinds=tuple(kinds), task_id=task_id)
    applied: dict[str, object] = {}
    pending: dict[str, object] = {}
    conflicted: dict[str, dict] = {}
    evidence: dict[str, list[dict]] = {}
    ignored: list[dict] = []

    confirmed_values: dict[str, dict[str, list[dict]]] = {}

    for row in rows:
        payload = dict(row.payload or {})
        field = str(payload.get("field") or "").strip()
        if not field:
            ignored.append({"item_id": row.item_id,
                            "reason": "缺少 field，无法结构化"})
            continue
        if "value" not in payload:
            ignored.append({"item_id": row.item_id, "field": field,
                            "reason": "字段值为空"})
            continue
        if field not in FIELDS:
            ignored.append({"item_id": row.item_id, "field": field,
                            "reason": "字段不在白名单，忽略以免悄悄影响回答"})
            continue
        value = _norm_value(payload.get("value"))
        if value in ("", [], None):
            ignored.append({"item_id": row.item_id, "field": field,
                            "reason": "字段值为空"})
            continue
        confirmation = str(payload.get("confirmation") or "proposed")
        record = {"item_id": row.item_id, "field": field, "value": value,
                  "confirmation": confirmation, "source": row.source,
                  "created_at": row.created_at, "scope": row.scope}
        evidence.setdefault(field, []).append(record)
        if confirmation == CONFIRMED:
            confirmed_values.setdefault(field, {}).setdefault(
                _value_key(value), []).append(record)
        else:
            # 待确认只留最后一条展示用，但**不进入** applied。
            pending[field] = value

    questions: list[str] = []
    for field, by_value in confirmed_values.items():
        if len(by_value) == 1:
            only = next(iter(by_value.values()))[0]
            applied[field] = only["value"]
            continue
        # 多个互相矛盾的已确认值：既不选、也不丢，交给人决定。
        # **按值排序**而不是按读库顺序：同秒写入的两条 created_at 相同，排序
        # 会退化到内容哈希，导致同一份库每次给出不同顺序的澄清问题。
        ordered_keys = sorted(by_value, key=lambda k: k)
        options = [by_value[k][0]["value"] for k in ordered_keys]
        conflicted[field] = {
            "field": field, "label": FIELDS.get(field, field),
            "values": options,
            "item_ids": [by_value[k][0]["item_id"] for k in ordered_keys],
            "reason": "同一字段存在多个已确认且互不相同的值，代码不替你选",
        }
        questions.append(
            f"「{FIELDS.get(field, field)}」有 {len(options)} 个已确认但不同的值"
            f"（{' / '.join(str(o) for o in options)}），按哪一个？")

    return {"contract": CONTRACT,
            "applied": applied,
            "pending": pending,
            "conflicted": conflicted,
            "questions": questions,
            "evidence": {k: v for k, v in evidence.items()},
            "counts": {"read": len(rows), "applied": len(applied),
                       "pending": len(pending), "conflicted": len(conflicted),
                       "ignored": len(ignored)},
            "ignored": ignored,
            "task_id": task_id,
            "note": ("只有 confirmed_human 的字段会进入提示词；proposed 只在待确认区展示；"
                     "冲突字段既不进提示词也不自动取值，必须由人指定")}


def as_prompt_hints(profile: Mapping) -> dict:
    """把画像压成**提示词可用**的最小结构：只有 applied，外加冲突告警。

    刻意不把 `pending` 与 `evidence` 放进提示词：模型不需要看到"候选偏好"，
    看到就会忍不住按它回答，等于绕过人工确认。
    """
    return {"preferred": dict(profile.get("applied") or {}),
            "unresolved": [c.get("label") for c in (profile.get("conflicted") or {}).values()],
            "note": "preferred 是用户已确认的偏好，可以照做；"
                    "unresolved 表示该偏好尚未确定，不得自行假定取值"}
