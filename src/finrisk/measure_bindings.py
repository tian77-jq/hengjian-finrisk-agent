"""Versioned, explicit per-mention numeric binding. No prose-role inference.

The model selects a reference and a character span. Code resolves the trusted
measure and checks the span; this establishes identity, never entailment.
"""
import unicodedata
from datetime import date
from decimal import Decimal

from .numrefs import classify_numbers
from .periods import TrustedPeriod, same_period, scan as scan_periods

CONTRACT = "numeric-mentions-v2"
SCHEMA = {
    "type": "object", "required": ["contract", "mentions"], "additionalProperties": False,
    "properties": {
        "contract": {"const": CONTRACT},
        "mentions": {"type": "array", "minItems": 1, "items": {
            "type": "object", "required": ["field", "ref_id"],
            "additionalProperties": False, "properties": {
                "field": {"enum": ["phenomenon", "support_extent"]},
                "literal": {
                    "type": "string", "minLength": 1,
                    "description": ("推荐写法：把你所指的是哪段原文**照抄**进来（包含该数值"
                                    "及其单位词的那几个字），字符偏移由服务端计算。只在同一"
                                    "字段出现多次时补 occurrence（0 起）。"),
                },
                "occurrence": {
                    "type": "integer",
                    "description": "literal 在同一字段第几次出现（0 起）；literal 唯一时可省略。",
                },
                "start": {
                    "type": "integer",
                    "description": "兼容旧写法：字符起始偏移。给了 literal 时以 literal 为准。",
                },
                "end": {
                    "type": "integer",
                    "description": "兼容旧写法：字符结束偏移（不含）。",
                },
                "ref_id": {"type": "string"}}}}}}

_UNITS = {"人民币百万元": "CNY_MM", "CNY_MM": "CNY_MM", "百万元": "CNY_MM",
          "人民币元/股": "CNY_PER_SHARE", "CNY_PER_SHARE": "CNY_PER_SHARE",
          "元/股": "CNY_PER_SHARE", "万元": "CNY_10K", "元": "CNY",
          "PCT": "PCT", "%": "PCT", "％": "PCT", "倍": "TIMES", "TIMES": "TIMES"}


def _unit_matches(text, expected):
    occupied = set()
    for literal in sorted(_UNITS, key=len, reverse=True):
        at = text.find(literal)
        while at >= 0:
            indices = set(range(at, at + len(literal)))
            if not indices & occupied:
                if _UNITS[literal] != expected:
                    return False
                occupied |= indices
            at = text.find(literal, at + len(literal))
    return True


def _fold(text: str) -> tuple[str, list[int]]:
    """折叠成「可比串」并保留每个字符回到原文的下标。

    折叠的只有**书写形式**，不动任何语义：NFKC 把全角数字/百分号拉成半角
    （`１９９６４５` → `199645`、`％` → `%`），空白字符整体丢弃（模型照抄时
    常在中英文之间多一个空格）。数字、汉字、运算符一个不少，因此折叠后
    找到的片段切回原文仍是同一处内容，不会被换掉。
    """
    out: list[str] = []
    idx: list[int] = []
    for at, ch in enumerate(text):
        if ch.isspace():
            continue
        for folded in unicodedata.normalize("NFKC", ch):
            if folded.isspace():
                continue
            out.append(folded)
            idx.append(at)
    return "".join(out), idx


def _occurrences(haystack: str, needle: str) -> list[int]:
    found: list[int] = []
    at = haystack.find(needle)
    while at >= 0:
        found.append(at)
        at = haystack.find(needle, at + len(needle))
    return found


def _locate(text: str, literal: str, occurrence: int | None, taken=()):
    """在 `text` 里定位 `literal`，先逐字找，再按书写形式折叠找。

    返回 `((start, end), note)`；找不到返回 `(None, reason)`。

    **同一片段出现多次且模型没给 occurrence 时，按"第一个未占用出现位置"定位**。
    理由：候选片段的文字完全相同，切出来的内容也就完全相同，下游的数值来源、
    单位、期间三项核对结果必然一致；此时候选集之间唯一的差别是"有没有被本条
    目别的提及占用"。把这个占用状态交给代码，比让模型数第几次可靠——真实
    复验里 `literal 多次出现，需给 occurrence` 一直是主要拒绝原因之一。
    模型**显式**给了 occurrence 时仍按它的指定来，越界照样报错（那是模型错，不兜底）。
    """
    exact = _occurrences(text, literal)
    if exact:
        return _pick(text, exact, len(literal), occurrence, taken, "exact")

    folded_text, index_map = _fold(text)
    folded_literal, _ = _fold(literal)
    if not folded_literal:
        return None, "literal 折叠后为空"
    hits = _occurrences(folded_text, folded_literal)
    if not hits:
        return None, "literal 不在该字段中"
    spans = [(index_map[h], index_map[h + len(folded_literal) - 1] + 1) for h in hits]
    return _pick(text, [s for s, _ in spans], None, occurrence, taken, "folded", spans)


def _pick(text, starts, width, occurrence, taken, note, spans=None):
    """从候选起点里选一个：显式 occurrence 优先，否则取第一个未占用的。"""
    if occurrence is not None:
        if occurrence >= len(starts):
            return None, "occurrence 超出 literal 出现次数"
        span = (starts[occurrence], starts[occurrence] + width) if spans is None else spans[occurrence]
        return span, note
    candidates = spans or [(at, at + width) for at in starts]
    for span in candidates:
        if not any(span[0] < end and start < span[1] for start, end in taken):
            return span, note
    if len(candidates) == 1:
        return None, "片段已被本条目其它提及占用"
    return None, "literal 多次出现且位置均已被占用"


def _resolve_span(text: str, mention: dict, taken=()):
    """把一次提及定位到字符区间：`literal` 优先，`start`/`end` 兼容。

    修前只接受模型自己数出来的字符偏移。中文长句里这件事模型做不可靠
    （EVAL-050 S03-attempt5 实测：想指 `199645` 却给出 24-30，切出
    「，合并口径披」），一次错位就让整条解释作废 —— 把确定性的「定位」
    交给模型是分工错误。现在模型只需照抄它指的那段原文，偏移由代码算；
    定位到的片段仍要过数值来源、单位、期间三项核对，不因定位方式改变。

    照抄也不逐字苛求：全角数字、多打的空格属于**书写差异**，不是内容差异。
    先逐字找，找不到再折叠书写形式找（`_locate`），命中后仍切回原文核对，
    因此不会把「199645」认成「199646」这类真差异放过去。
    """
    literal = mention.get("literal")
    if literal:
        occurrence = mention.get("occurrence")
        if occurrence is not None and (not isinstance(occurrence, int)
                                       or isinstance(occurrence, bool)
                                       or occurrence < 0):
            return None, "occurrence 非法"
        return _locate(text, literal, occurrence, taken)
    a, b = mention.get("start"), mention.get("end")
    if a is None or b is None:
        return None, "缺少定位（literal 或 start/end）"
    return (a, b), ""


def item_scope_matches(owner, scope, ref_scopes) -> bool:
    """条目级口径声明是否涵盖本条这一度量的受信口径。

    修前的实现要求条目级 `entity_id`/`period`/`unit_code` **逐字等于**该度量
    的受信口径。这在结构上只对"一条 item 一个度量"成立：同一个现象同时给
    金额与比率（营业收 133368 百万元、同比 6.73%）时，条目级只能填一个
    unit_code，另一个度量必然不符，整条被拒 —— 这是契约表达力不足造成的
    系统性误杀，不是模型写错（EVAL-050 S09 实测，登记 BC-026）。

    现在的判据分两种情形，都不放宽数值来源：
    - 主体 `entity_id` 始终必须与该度量口径一致（一条现象不跨主体）；
    - 单位 `unit_code`：单度量条目必须逐字相等；多度量条目只要属于
      **本条引用口径之一**即可 —— 同一现象同时给金额与比率时，条目级
      unit_code 只能填一个，这是契约表达力不足而非模型写错。
      每个度量自己的单位由 mention 跨度对其**自己的**引用核对
      （`_unit_matches`，未变），因此不会放过"把百万元写成元"。

    **期间不在这里判**：同一段落并列两期数据（本期 215653、上期 199645）
    是合法表达，条目级期间只能写一个。期间由调用方按各自语义处理：
    mention 级要求「片段自己写明该度量的期间」或「条目期间等于该度量期间」
    （`explicit_period or inherited_period`）；锚点选择
    （`_numeric_anchor`）额外要求条目期间与该度量一致。
    """
    if not scope:
        return False
    if scope.get("entity_id") != owner.get("entity_id"):
        return False
    unit = owner.get("unit_code")
    scoped = [s for s in ref_scopes if s]
    if len(scoped) <= 1:
        return unit == scope.get("unit_code")
    return unit in {s.get("unit_code") for s in scoped}


def inspect(owner, ctx):
    """Return (errors, fields with all business-number mentions bound).

    An absent contract deliberately retains the old fail-closed verification;
    the separate answer artifact still displays its complete unverified prose.
    """
    packet = owner.get("narrative_bindings")
    if packet is None:
        return [], set()
    errors, covered, spans = [], set(), {}
    refs = set(owner["fact_refs"] + owner["calc_refs"])
    ref_scopes = [s for s in (ctx.scope_of(r) for r in refs) if s]
    for mention in packet["mentions"]:
        field, ref = mention["field"], mention["ref_id"]
        text = owner[field]
        previous = spans.setdefault(field, [])
        # 同字段已用掉的跨度交给定位器：同一片段出现多次时用它消歧，
        # 避免两条提及都落在同一处（覆盖会被下面的重叠检查判无效）。
        span, locate_error = _resolve_span(text, mention, tuple(previous))
        if span is None:
            errors.append(f"{owner['item_id']}:{field}:{locate_error}")
            continue
        a, b = span
        scope = ctx.scope_of(ref)
        if a == b:
            # 空跨度（start==end）：模型声明了引用但没有给字符区间。
            # 不回退到「哪句话属于哪个数」的语义猜测（本模块不做 prose-role
            # inference），改为**条目级严格覆盖**：该字段内所有业务数值与期间
            # 都必须能由本条自己声明的引用解释。解释不了仍按未绑定处理。
            # 同字段已有其它跨度时，空跨度无法与其它跨度共同定位，按无效处理。
            if previous or not refs or (ctx.numeric_values_by_ref or {}) is None:
                errors.append(f"{owner['item_id']}:{field}:引用或跨度无效")
                continue
            values = set()
            for rid in refs:
                raw = (ctx.numeric_values_by_ref or {}).get(rid)
                if raw is None:
                    continue
                try:
                    values.add(Decimal(str(raw)))
                except (ArithmeticError, ValueError):
                    continue
            if not values:
                errors.append(f"{owner['item_id']}:{field}:空跨度且引用无可核对数值")
                continue
            whole = classify_numbers(text, allowed_values=values,
                                     periods=ctx.trusted_periods or None,
                                     allowed_ref_ids=refs,
                                     period_hint=owner.get("period"),
                                     comparison_hint=ctx.task_period,
                                     strict_sources=True)
            if whole.unsourced or whole.period_issues or not whole.matched:
                errors.append(f"{owner['item_id']}:{field}:空跨度且本条数值不能由声明引用解释")
                continue
            # 整段已被条目级覆盖校验吃掉，后续余量检查不再重复计费。
            previous.append((0, len(text)))
            continue
        if (ref not in refs or ref not in (ctx.numeric_values_by_ref or {}) or not scope
                or not 0 <= a < b <= len(text)
                or any(a < end and start < b for start, end in previous)):
            errors.append(f"{owner['item_id']}:{field}:引用或跨度无效")
            continue
        fragment = text[a:b]
        try:
            left, right = scope["period"].split("~")
            period = TrustedPeriod(date.fromisoformat(left), date.fromisoformat(right),
                                   "referenced_measure", frozenset({ref}))
        except (ValueError, KeyError):
            errors.append(f"{ref}:受信期间不完整")
            continue
        ps = scan_periods(fragment, periods=(period,), allowed_ref_ids={ref},
                          period_hint=scope["period"], comparison_hint=ctx.task_period)
        ns = classify_numbers(fragment, allowed_values={Decimal(ctx.numeric_values_by_ref[ref])},
                              periods=(period,), allowed_ref_ids={ref}, strict_sources=True,
                              period_hint=scope["period"], comparison_hint=ctx.task_period)
        explicit_period = any(s.is_sourced and same_period(s.normalized, scope["period"])
                              for s in ps.spans)
        inherited_period = same_period(owner.get("period"), scope["period"])
        if (ns.unsourced or ns.period_issues or len(ns.matched) != 1
                or not (explicit_period or inherited_period)
                or not item_scope_matches(owner, scope, ref_scopes)
                or not _unit_matches(fragment, scope["unit_code"])):
            errors.append(f"{owner['item_id']}:{field}:{ref}:数值/期间/主体/单位不符")
            continue
        previous.append((a, b))
    if errors:
        return errors, covered
    for field, entries in spans.items():
        remainder = list(owner[field])
        for a, b in entries:
            remainder[a:b] = " " * (b - a)
        ns = classify_numbers("".join(remainder), allowed_values=set(),
                              periods=ctx.trusted_periods, allowed_ref_ids=refs,
                              period_hint=owner.get("period"), comparison_hint=ctx.task_period,
                              strict_sources=True)
        if ns.matched or ns.unsourced or ns.period_issues:
            errors.append(f"{owner['item_id']}:{field}:仍有未逐项绑定的数值或期间")
        else:
            covered.add(field)
    return errors, covered
