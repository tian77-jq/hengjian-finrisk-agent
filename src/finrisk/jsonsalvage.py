"""从模型原始输出里**确定性地**取出 JSON 对象：只剥包装，不改内容。

为什么需要这个模块
------------------
模型经常把 JSON 包在 ```json 围栏里、或在前后多写一句「以下是结果」。
这不是内容错误，却会让 `json.loads` 一次失败、整份解释作废，用户看到
「本次输出不可用」。把「剥掉包装」这件事放在解析层用确定性代码做，
比在提示词里反复要求「只输出 JSON」可靠——提示词管不住模型，代码能。

三条边界（写进对外材料必须原样带上）
------------------------------------
1. **只提取，不修复**：不补引号、不补逗号、不猜被截断的内容、不做类型
   转换。剥完之后若仍不是合法 JSON，就按原来的失败路径如实失败。
2. **多个候选不猜**：文中有两个及以上可独立解析的对象时返回 `None`，
   宁可判失败，也不替用户挑一个"看起来对"的。
3. **不改内容**：返回的文本是原文的子串，一个字符都不加工；解析后的对象
   与直接 `json.loads` 完全一致，后续校验照旧全部重跑。
"""
from __future__ import annotations

import json

#: 单次最多尝试的起始花括号数量。防御异常长的垃圾输出（避免 O(n^2)）。
_MAX_CANDIDATES = 24

_FENCE = "```"


def _strip_bom(text: str) -> str:
    return text.lstrip("\ufeff")


def _decode_at(text: str, at: int):
    """从 `text[at]` 起解析一个 JSON 值；不是对象/数组或是坏 JSON 返回 None。"""
    try:
        value, end = json.JSONDecoder().raw_decode(text, at)
    except (json.JSONDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(value, (dict, list)):
        return None
    return end


def extract(raw: str) -> tuple[str | None, str]:
    """返回 `(可解析文本, 说明)`；无法提取时返回 `(None, 原因)`。

    说明取值：`as_is`（原样可解析）、`fence`（代码块内）、
    `embedded`（前后有说明文字）、`ambiguous`、`not_found`。
    """
    text = _strip_bom(raw or "")
    stripped = text.strip()
    if not stripped:
        return None, "not_found"

    # 1) 原样就是 JSON（含前后空白）
    if stripped.startswith(("{", "[")) and _decode_at(stripped, 0) is None:
        # 以括号开头却解析不了：交给 json.loads 报出精确的行/列/偏移，
        # 比这里笼统说"找不到对象"更有用（截断与语法错都从这里出）。
        return stripped, "as_is"
    if stripped.startswith(("{", "[")) and _decode_at(stripped, 0) is not None:
        end = _decode_at(stripped, 0)
        tail = stripped[end:].strip()
        if not tail:
            return stripped, "as_is"
        # 顶层对象后面还挂着 ```` ``` ```` 或说明文字：仍可安全去掉尾部
        if tail.lstrip("`").strip() == "":
            return stripped[:end], "as_is"

    # 2) markdown 围栏：取第一个围栏内的内容
    fence_start = stripped.find(_FENCE)
    if fence_start >= 0:
        body_start = stripped.find("\n", fence_start)
        if body_start >= 0:
            body_start += 1
            fence_end = stripped.find(_FENCE, body_start)
            body = stripped[body_start:fence_end if fence_end >= 0 else len(stripped)]
            body = body.strip()
            if body.startswith(("{", "[")):
                end = _decode_at(body, 0)
                if end is not None and not body[end:].strip():
                    return body, "fence"

    # 3) 前后有说明文字：逐个数得过来的 `{` 起始位置尝试解析
    candidates: list[tuple[int, int]] = []
    for at, ch in enumerate(stripped):
        if ch != "{":
            continue
        if len(candidates) >= _MAX_CANDIDATES:
            break
        end = _decode_at(stripped, at)
        if end is not None:
            candidates.append((at, end))
    if len(candidates) > 1:
        # 排序后若某个候选完全包住另一个，说明是嵌套命中，取最外层
        outermost: list[tuple[int, int]] = []
        for at, end in candidates:
            if any(start <= at and end <= stop for start, stop in outermost):
                continue
            outermost = [(s, e) for s, e in outermost if not (at <= s and e <= end)]
            outermost.append((at, end))
        if len(outermost) == 1:
            at, end = outermost[0]
            return stripped[at:end], "embedded"
        return None, "ambiguous"
    if len(candidates) == 1:
        at, end = candidates[0]
        return stripped[at:end], "embedded"
    return None, "not_found"
