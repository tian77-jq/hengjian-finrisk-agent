"""意图决策层：**可替换的 `IntentDecision` 契约**（默认关闭，本轮不接任何外部模型）。

三层职责不能混：

| 层 | 负责 | 不负责 |
|---|---|---|
| 意图决策（本模块，候选实现如 TypeSafe AI Jev） | 从最小上下文里给出**意图候选**、读写范围、混合/未知/需澄清标记 | 不是事实真值、不是执行授权、不解析业务对象 |
| 主模型 | 复杂上下文、开放式参数提案、澄清与解释 | 不写库、不判门禁、不代替人工复核 |
| 代码（既有内核） | 对象解析校验、单位/期间、计算、版本事务、权限、发布门禁 | 不猜用户意图 |

因此这里只有四件事：**描述输入**、**描述输出**、**约束计划**、**只记录不执行**。

### 三件容易混的事（本模块分开实现）

| 概念 | 本模块的做法 |
|---|---|
| 最小化（minimization） | 只发判断所需字段：白名单构造，不带财报全文、全部历史、输入快照 |
| 脱敏（redaction） | 金额/比例替换为**稳定占位符**（`¤1`、`¤2`…），同一数值同一符号，单位与"不是…是…"关系保留；映射只留本地 |
| 语义保留（semantic preservation） | 年份、序号、百分比/百分点后缀、否定与更正不丢；截断记录位置与原因，末尾否定优先保留 |

**不得**用"把所有数字抹成同一个点"充当这三件事：那会毁掉"600 不是 650"这类判断所需的差异。

### 关键不变量（有测试守着，见 `tests/unit/test_intent_contract.py`）

1. `IntentDecision.advisory` 恒为 `True`，没有可关闭的开关；
2. `OperationPlan.executable` 恒为 `False`——本阶段任何判断都不驱动正式动作；
3. 未知 / 需澄清 / 歧义（互斥候选） / 低置信 / 能力越界 → 不产出任何提案；
4. **多个明确子任务**（`sub_intents`）与**互斥候选**（`candidates`）是两件事：
   前者保留顺序与依赖、可形成多条待人工执行的提案；后者一律按歧义处理、要求澄清；
5. 写能力只有提案，且 `requires_human=True`；
6. `review` 能力**在结构上**无法携带 accept/reject：`ProposedStep` 没有决定字段；
7. 开关关闭 / 超时 / 接口失败 → 明确返回"未知 + 需澄清"，不回退成关键词路由。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field, replace
from decimal import Decimal
from enum import StrEnum
from typing import Mapping, Protocol, runtime_checkable

# --------------------------------------------------------------------------- #
# 能力范围：模型只能在这些名字里挑，不能自造操作
# --------------------------------------------------------------------------- #
CAP_EXPLAIN = "explain"
CAP_READ_FACTS = "read.facts"
CAP_READ_CLAIMS = "read.claims"
CAP_READ_REPORTS = "read.reports"
CAP_RECORD = "record.fact"
CAP_ASSUME = "assume.fact"
CAP_CORRECT = "correct.fact"
CAP_RECALC = "recalc"
CAP_REVIEW = "review.decide"
CAP_EXPORT_DRAFT = "export.draft"
CAP_EXPORT_FORMAL = "export.formal"

READ_CAPABILITIES = frozenset({CAP_EXPLAIN, CAP_READ_FACTS, CAP_READ_CLAIMS,
                               CAP_READ_REPORTS})
WRITE_CAPABILITIES = frozenset({CAP_RECORD, CAP_ASSUME, CAP_CORRECT, CAP_RECALC,
                               CAP_REVIEW, CAP_EXPORT_DRAFT, CAP_EXPORT_FORMAL})
ALL_CAPABILITIES = READ_CAPABILITIES | WRITE_CAPABILITIES


class IntentKind(StrEnum):
    """一层可读的意图名。只是**候选**，不是已经执行的动作。"""

    EXPLAIN = "explain"            # 只解释，不改任何状态
    READ = "read"                  # 查看事实/结论/产物
    RECORD = "record"              # 记录一条事实（仍要人工入口落库）
    ASSUME = "assume"              # 记一条分析假设（不进正式计算）
    CORRECT = "correct"            # 修正解析错误（追加修订，保留原文）
    RECALC = "recalc"              # 按当前有效事实重算
    REVIEW = "review"              # 走人工复核入口（决定只能由人给）
    EXPORT_DRAFT = "export_draft"
    EXPORT_FORMAL = "export_formal"
    CLARIFY = "clarify"            # 需要澄清，不允许任何写操作
    UNKNOWN = "unknown"            # 判断不了，不允许任何写操作


KIND_CAPABILITY: Mapping[str, str | None] = {
    IntentKind.EXPLAIN: CAP_EXPLAIN,
    IntentKind.READ: CAP_READ_FACTS,
    IntentKind.RECORD: CAP_RECORD,
    IntentKind.ASSUME: CAP_ASSUME,
    IntentKind.CORRECT: CAP_CORRECT,
    IntentKind.RECALC: CAP_RECALC,
    IntentKind.REVIEW: CAP_REVIEW,
    IntentKind.EXPORT_DRAFT: CAP_EXPORT_DRAFT,
    IntentKind.EXPORT_FORMAL: CAP_EXPORT_FORMAL,
    IntentKind.CLARIFY: None,
    IntentKind.UNKNOWN: None,
}

# --------------------------------------------------------------------------- #
# 置信度：阈值是**未标定的开发占位值**
# --------------------------------------------------------------------------- #
CONFIDENCE_THRESHOLD = Decimal("0.80")
THRESHOLD_STATUS = "uncalibrated_placeholder"
THRESHOLD_NOTE = (
    "0.80 是开发期占位值，没有任何实测标定依据：样本、真值、提供商返回语义都还没有。"
    "接模型前必须在验证集上按实际返回语义（概率 / 分数 / 对数几率）与操作风险重新标定，"
    "冻结后再测独立测试集；不得把不同提供商的 confidence 无区别套进同一个阈值。"
)

CONFIDENCE_PROBABILITY = "probability"
CONFIDENCE_SCORE = "score"
CONFIDENCE_LOGIT = "logit"
CONFIDENCE_UNKNOWN = "unknown"
CONFIDENCE_KINDS = (CONFIDENCE_PROBABILITY, CONFIDENCE_SCORE, CONFIDENCE_LOGIT,
                    CONFIDENCE_UNKNOWN)
#: 只有概率才能直接与阈值比较；其余语义未标定，一律按不确定处理。
COMPARABLE_CONFIDENCE = (CONFIDENCE_PROBABILITY,)

CONFIG_VERSION = "intent-cfg-3"        # scoped_only候选别名；阈值不变、真实增益未验证
MAX_TURNS = 4                          # 近期对话最多带几条
MAX_TURN_CHARS = 200
MAX_UTTERANCE_CHARS = 500
MAX_REFERABLE = 20
MAX_PENDING = 6
MAX_SHORT_CHARS = 40
TAIL_CHARS = 48                        # 截断时额外保留的尾部窗口

PLACEHOLDER = "¤"

# 末尾这些词一旦被截掉，输入就不再是用户的完整指令
_TAIL_MARKERS = ("不", "别", "勿", "非", "没有", "取消", "更正", "改成", "改为",
                 "而是", "不要", "只能", "仅", "保留", "撤销")

_NUMBER_UNIT = re.compile(
    r"(?P<num>[+-]?\d[\d,]*(?:\.\d+)?)\s*(?P<unit>%|％|个百分点|pp|倍|万元|亿元|元|股|天|年|月|日)?")
_YEAR = re.compile(r"^(19|20)\d{2}$")

#: 无单位数字的**序号结构信号**：前面是"第"，或后面紧跟条目量词/列表顿号/括号收尾。
#: 这判断的是"它在句子里扮演序号"的结构证据，不是数值长度。
_ORDINAL_AFTER = re.compile(r"^\s*(?:项|条|步|款|章|节|期|轮|批|号|类|\)|）|」|、)")

# 单位 → 语义类别。占位符按**语义类别 + 数值**共享编号：
# "60元"与"60万元"同类同值 → 同号（数值确实相同，单位保留在占位符后，不会暗示金额等同）；
# "60元"与"60%"不同类 → 异号（金额与比例绝不能被同一个符号暗示等同）；
# 裸数值保守归入金额类——这让它与"74,262 万元"这类省略说法仍能对上同一个符号。
_UNIT_CLASS = {"元": "monetary", "万元": "monetary", "亿元": "monetary",
               "%": "ratio", "％": "ratio", "个百分点": "ratio", "pp": "ratio",
               "股": "quantity", "倍": "quantity", "天": "quantity"}


def _classify(num: str, unit: str | None, *, before: str = "",
              after: str = "") -> str:
    """给数字定语义类别，决定"保留"还是"替换成占位符"。

    Phase 3B 边界二：**数值长度不是业务角色**。"净利润从60改成65"里的
    裸 60/65 不再因为只有两位就被当序号保留——没有序号结构证据（"第"前缀、
    条目量词、顿号列表、括号收尾）时，一律保守脱敏。
    """
    if unit in {"年", "月", "日"} or (unit is None and _YEAR.match(num.replace(",", ""))):
        return "date"                    # 年份/日期：语义必需，原样保留
    if unit is not None:
        return _UNIT_CLASS.get(unit, "amount")
    # 裸数字：只有存在序号结构信号才保留，否则保守按金额脱敏。
    if before.rstrip().endswith("第") or _ORDINAL_AFTER.match(after):
        return "ordinal"
    return "monetary"


class Redactor:
    """跨字段共享同一个占位符空间。

    这一点很关键：如果每段文本各自从 `¤1` 开始编号，原话里的 `¤1`（=74262）
    和上一轮里的 `¤1`（=90000）会撞成同一个符号，模型就会读到**假的等同关系**。
    """

    def __init__(self) -> None:
        self.seen: dict[str, str] = {}
        self.mapping: dict[str, str] = {}
        # 信息损失记录（Phase 3B 边界二）：保守脱敏了什么、为什么。
        self.losses: list[str] = []

    def redact(self, text: str) -> str:
        def sub(m: re.Match) -> str:
            num, unit = m.group("num"), m.group("unit")
            kind = _classify(num, unit, before=text[:m.start()], after=text[m.end():])
            if kind in {"date", "ordinal"}:
                return m.group(0)
            key = num.replace(",", "").lstrip("+")
            if key.startswith("0") and len(key) > 1 and "." not in key:
                key = key.lstrip("0") or "0"
            key = f"{kind}:{key}"        # 不同语义类别的数值不共享占位符
            if key not in self.seen:
                token = f"{PLACEHOLDER}{len(self.seen) + 1}"
                self.seen[key] = token
                self.mapping[token] = num
                if unit is None:
                    self.losses.append(
                        f"{token}：无单位的裸数值按金额保守脱敏"
                        "（可能实为序号或计数，结构证据不足，不猜）")
            token = self.seen[key]
            return f"{token}{unit}" if unit else token

        return _NUMBER_UNIT.sub(sub, text or "")


def redact_numbers(text: str) -> tuple[str, dict[str, str]]:
    """单段文本脱敏。多段文本请共用同一个 `Redactor`，否则占位符会撞号。

    保留年份、有序号结构证据的编号、单位后缀，以及"同一数值同一符号"的
    关系；不同语义类别（金额/比例/数量）的数值不共享占位符。映射只在本地
    保存；裸数值一律保守脱敏（损失记录见 `Redactor.losses`）。
    """
    r = Redactor()
    out = r.redact(text)
    return out, dict(r.mapping)


# --------------------------------------------------------------------------- #
# 输入
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class Turn:
    role: str                      # user | assistant
    text: str


@dataclass(frozen=True, slots=True)
class Referable:
    """当前可被指代的对象：只给标识、位置与脱敏短名。

    `ordinal` 是有序位置（1 基），用来支撑"前者""上一项"这类指代：
    指代解析由**代码**按 ordinal 落到具体对象，模型只说"第几个"。
    """

    kind: str                      # claim | fact | document | snapshot
    ref_id: str
    short: str = ""                # 便于人读的短名，发送前脱敏
    revision_no: int | None = None
    ordinal: int = 0


@dataclass(frozen=True, slots=True)
class PendingItem:
    ref_id: str
    question: str


@dataclass(frozen=True, slots=True)
class ContextBudget:
    """上下文预算。

    "最近 4 轮"只是**预算策略**，不是"语义完整"的保证：一旦因为预算丢了
    可能支撑指代/更正的内容，必须显式标为降级，让调用方决定澄清还是继续。
    """

    turns: int = MAX_TURNS
    turn_chars: int = MAX_TURN_CHARS
    utterance_chars: int = MAX_UTTERANCE_CHARS
    referable: int = MAX_REFERABLE
    pending: int = MAX_PENDING


@dataclass(frozen=True, slots=True)
class Truncation:
    """一次截断的可观测记录：截了哪里、为什么、尾部是否保住。"""

    field: str
    original_chars: int
    kept_chars: int
    reason: str                    # budget | head_tail
    tail_preserved: bool

    def as_dict(self) -> dict:
        return {"field": self.field, "original_chars": self.original_chars,
                "kept_chars": self.kept_chars, "reason": self.reason,
                "tail_preserved": self.tail_preserved}


def _cut(text: str, limit: int, *, field_name: str,
         log: list[Truncation]) -> str:
    """按预算截断；末尾带否定/更正的句子优先保留，并记录这次截断。

    三条硬约束（Phase 3B 边界三）：

    1. 输出必须是原文的**子序列拼接**——不重复、不重排；
    2. 截断记录里的原始长度、保留长度、省略范围必须与实际输出一致；
    3. 尾窗保住尾部否定 ≠ 指令完整：中间被截掉的内容照样可能改变语义，
       这一点只能靠 truncation 记录如实呈现，不能靠追加否定关键词弥补。
    """
    if limit <= 0 or len(text) <= limit:
        return text
    head = text[:limit]
    tail = text[-TAIL_CHARS:]
    needs_tail = any(marker in tail for marker in _TAIL_MARKERS)
    if needs_tail and tail not in head:
        overlap = limit + len(tail) - len(text)
        if overlap >= 0:
            # 头窗与尾窗重叠或恰好接上：两者合起来就是**整段原文**。
            # 直接返回原文——拼接 head+tail 会把重叠部分写两遍。
            log.append(Truncation(field_name, len(text), len(text),
                                  "tail_window", True))
            return text
        omitted = -overlap
        kept = f"{head}…（中间省略 {omitted} 字）…{tail}"
        # kept_chars 记**保留的原文长度**，不含提示文字
        log.append(Truncation(field_name, len(text), limit + len(tail),
                              "head_tail", True))
        return kept
    if needs_tail and tail in head:
        # 尾窗完整落在头窗内：保留 head 就保住了尾部，无需拼接。
        log.append(Truncation(field_name, len(text), len(head), "budget", False))
        return head
    log.append(Truncation(field_name, len(text), len(head), "budget", False))
    return head


@dataclass(frozen=True, slots=True)
class IntentContext:
    """判断所需的最小上下文；**不是**会话全文，也不是财报全文。"""

    utterance: str
    task_id: str | None = None
    task_version: int | None = None
    allowed: frozenset[str] = frozenset()
    recent_turns: tuple[Turn, ...] = ()
    referable: tuple[Referable, ...] = ()
    pending: tuple[PendingItem, ...] = ()
    locale: str = "zh-CN"
    budget: ContextBudget = ContextBudget()

    def __post_init__(self) -> None:
        unknown = set(self.allowed) - ALL_CAPABILITIES
        if unknown:
            raise ValueError(f"未知能力：{sorted(unknown)}；能力名必须来自 ALL_CAPABILITIES")

    # -- 脱敏（本地映射，不发送） -------------------------------------------
    def redaction_map(self) -> dict[str, str]:
        """`{占位符: 原数字}`。**只留本地**，用于把模型输出还原成可核对的引用。

        覆盖原话、近期对话、可引用短名与待确认问题；模型不得直接用占位符
        写正式数值——还原必须由代码在受控入口完成，并与原文片段比对。
        """
        red = Redactor()
        red.redact(self.utterance or "")
        for t in self.recent_turns:
            red.redact(t.text or "")
        for r in self.referable:
            red.redact(r.short or "")
        for p in self.pending:
            red.redact(p.question or "")
        return dict(red.mapping)

    # -- 真正会发出去的内容 -------------------------------------------------
    def minimize(self) -> dict:
        """白名单构造。分三步：截断（可观测）→ 脱敏（保关系）→ 组装。"""
        budget = self.budget
        log: list[Truncation] = []
        degraded: list[str] = []
        red = Redactor()          # 所有字段共享一个占位符空间

        utt = _cut(red.redact(self.utterance or "").strip(), budget.utterance_chars,
                   field_name="utterance", log=log)
        mapping = red.mapping

        turns: list[dict] = []
        kept_turns = self.recent_turns[-budget.turns:] if budget.turns else ()
        if len(self.recent_turns) > len(kept_turns):
            degraded.append(
                f"近期对话只发送最近 {len(kept_turns)} 轮，更早的 "
                f"{len(self.recent_turns) - len(kept_turns)} 轮未发送："
                "如果指代或更正落在这些轮里，判断可能不完整")
        for i, t in enumerate(kept_turns):
            text = _cut(red.redact(t.text or ""), budget.turn_chars,
                        field_name=f"recent_turns[{i}]", log=log)
            turns.append({"role": t.role, "text": text})

        refs = []
        visible = self.referable[:budget.referable]
        if len(self.referable) > len(visible):
            degraded.append(
                f"可引用对象只发送前 {len(visible)} 个（共 {len(self.referable)} 个）："
                "超出部分无法被指代")
        for r in visible:
            short = red.redact(r.short or "")
            refs.append({"ordinal": r.ordinal, "kind": r.kind, "ref_id": r.ref_id,
                         "revision_no": r.revision_no,
                         "short": _cut(short, MAX_SHORT_CHARS,
                                       field_name=f"referable[{r.ordinal}].short",
                                       log=log)})

        pending = []
        for p in self.pending[:budget.pending]:
            q = red.redact(p.question or "")
            pending.append({"ref_id": p.ref_id,
                            "question": _cut(q, 80, field_name="pending.question",
                                             log=log)})

        if log:
            degraded.append(f"发生 {len(log)} 处截断，详见 truncation 记录")

        return {
            "utterance": utt,
            "recent_turns": turns,
            "task": {"task_id": self.task_id, "version": self.task_version},
            "referable": refs,
            "pending": pending,
            "allowed": sorted(self.allowed),
            "locale": self.locale,
            "anchor": {                   # 当前操作锚点：不只靠最后一句话
                "task_id": self.task_id,
                "task_version": self.task_version,
                "pending_refs": [p["ref_id"] for p in pending],
                "referable_ordinals": [r["ordinal"] for r in refs],
            },
            "truncation": [t.as_dict() for t in log],
            "degraded": degraded,
            # 结构化上下文预算：把「发了多少轮、丢了多少轮」变成可断言的字段，
            # 而不是只写在 degraded 文本里。下游据此可判断指代是否可能落在被
            # 丢弃的轮次，从而选择澄清而非硬猜。fingerprint 覆盖本字段，保证
            # 「发出去的是什么」可事后证明。
            "context_budget": {
                "turns_total": len(self.recent_turns),
                "turns_sent": len(kept_turns),
                "turns_dropped": len(self.recent_turns) - len(kept_turns),
                "referable_total": len(self.referable),
                "referable_sent": len(visible),
                "referable_dropped": len(self.referable) - len(visible),
                "truncated": bool(log),
                "truncation_count": len(log),
            },
            "redaction": {"placeholders": len(mapping), "scheme": "stable-index",
                          "losses": sorted(set(red.losses)),
                          "note": "原数字与占位符的对应只保留在本地，不随请求发送"},
        }

    def fingerprint(self) -> str:
        """发送内容的摘要：事后能证明"发出去的是什么"，但不留原文。"""
        return hashlib.sha256(
            json.dumps(self.minimize(), ensure_ascii=False, sort_keys=True)
            .encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# 输出
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class ModelInfo:
    provider: str
    name: str
    version: str                        # 请求时**固定**的模型版本
    response_version: str | None = None  # 服务端实际回传的版本（不一致要记）
    config_version: str = CONFIG_VERSION

    def as_dict(self) -> dict:
        return {"provider": self.provider, "name": self.name, "version": self.version,
                "response_version": self.response_version,
                "config_version": self.config_version,
                "version_mismatch": bool(self.response_version
                                         and self.response_version != self.version)}


@dataclass(frozen=True, slots=True)
class IntentCandidate:
    """一个**互斥**候选：多个候选 = 模型在几种解释之间摇摆，不是多个任务。"""

    kind: str
    confidence: Decimal | None = None
    refs: tuple[str, ...] = ()
    note: str = ""
    confidence_kind: str = CONFIDENCE_PROBABILITY

    @property
    def capability(self) -> str | None:
        return KIND_CAPABILITY.get(self.kind)

    def as_dict(self) -> dict:
        return {"kind": self.kind, "capability": self.capability,
                "refs": list(self.refs),
                "confidence": None if self.confidence is None else str(self.confidence),
                "confidence_kind": self.confidence_kind, "note": self.note}


@dataclass(frozen=True, slots=True)
class SubIntent:
    """一个**明确子任务**：与其它子任务并存，有顺序与依赖。

    这才是"先解释收入同比，再列出原文出处"的表达方式；把它塞进 `candidates`
    会让契约把"清楚的两件事"误判成"说不清的一件事"。
    """

    kind: str
    order: int = 1
    capability: str | None = None
    refs: tuple[str, ...] = ()
    depends_on: tuple[int, ...] = ()
    confidence: Decimal | None = None
    confidence_kind: str = CONFIDENCE_PROBABILITY
    note: str = ""

    @property
    def resolved_capability(self) -> str | None:
        return self.capability or KIND_CAPABILITY.get(self.kind)

    def as_dict(self) -> dict:
        return {"kind": self.kind, "order": self.order,
                "capability": self.resolved_capability,
                "refs": list(self.refs), "depends_on": list(self.depends_on),
                "confidence": None if self.confidence is None else str(self.confidence),
                "confidence_kind": self.confidence_kind, "note": self.note}


@dataclass(frozen=True, slots=True)
class IntentDecision:
    """模型的**建议**。`advisory` 是结构性的 True，没有开关能把它变成授权。"""

    candidates: tuple[IntentCandidate, ...] = ()
    sub_intents: tuple[SubIntent, ...] = ()
    model: ModelInfo | None = None
    unknown: bool = False
    needs_clarification: bool = False
    mixed: bool = False
    ambiguous: bool = False
    reason: str = ""
    latency_ms: int | None = None
    usage: Mapping[str, object] = field(default_factory=dict)
    analysis_depth: Mapping[str, object] = field(default_factory=dict)
    #: Phase 4H T1：受限目标选择答案（结构化，代码还要做权威校验）
    target_scope: Mapping[str, object] = field(default_factory=dict)
    #: Phase 4I I1：**本次调用**的可信诊断视图。由服务端按本次结果构造，
    #: 模型返回的自由文本不能提供或覆盖其中任何字段。
    triage_diagnostic: Mapping[str, object] = field(default_factory=dict)
    #: Phase 4J J3：逐问题的**归一化答案**最小视图（status/type/choice/
    #: selected_probability/noul/confidence_provider_returned）。
    #: 目的：验收时能把"意图选择概率、澄清判断、对象选择、深度判断"分开核对，
    #: 而不是只看到一个布尔。只留结构化字段，不放模型自由文本。
    answer_view: Mapping[str, object] = field(default_factory=dict)

    @property
    def advisory(self) -> bool:
        return True

    @property
    def top(self) -> IntentCandidate | None:
        return self.candidates[0] if self.candidates else None

    def as_dict(self) -> dict:
        return {"advisory": True, "unknown": self.unknown,
                "needs_clarification": self.needs_clarification,
                "mixed": self.mixed, "ambiguous": self.ambiguous,
                "reason": self.reason, "latency_ms": self.latency_ms,
                "usage": dict(self.usage),
                "model": None if self.model is None else self.model.as_dict(),
                "candidates": [c.as_dict() for c in self.candidates],
                "sub_intents": [s.as_dict() for s in self.sub_intents],
                **({"analysis_depth": dict(self.analysis_depth)} if self.analysis_depth else {}),
                **({"target_scope": dict(self.target_scope)} if self.target_scope else {}),
                **({"answer_view": {k: dict(v) for k, v in self.answer_view.items()}}
                   if self.answer_view else {}),
                **({"triage_diagnostic": dict(self.triage_diagnostic)}
                   if self.triage_diagnostic else {})}


#: 允许进入审计视图的逐问题字段。**白名单**：模型自由文本（reason 等）
#: 一律不落盘，避免把模型说法当成证据，也避免把原文写进审计。
ANSWER_VIEW_FIELDS = ("status", "type", "choice", "selected_probability",
                      "noul", "confidence_provider_returned")


def compact_answers(answers: Mapping[str, object]) -> dict:
    """把逐问题归一化答案压成可审计的最小视图。

    Phase 4J J3：验收要求分别核对"意图选择概率、澄清判断、对象选择/排除结果、
    深度判断"。此前只在形成候选时保留概率，`q_intent=unknown` 与澄清概率都被
    丢成布尔，失败用例因此无法归因。本函数只做**投影**，不改判定、不加推断。
    """
    view: dict[str, dict] = {}
    for qid, item in (answers or {}).items():
        if not isinstance(item, Mapping):
            continue
        row = {k: item[k] for k in ANSWER_VIEW_FIELDS if item.get(k) is not None}
        if row:
            view[str(qid)] = row
    return view


# --------------------------------------------------------------------------- #
# 可替换的判定器
# --------------------------------------------------------------------------- #
@runtime_checkable
class IntentDecider(Protocol):
    """替换点：Jev / 其他分类器 / 本地小模型都实现这一个方法。

    实现者只能返回 `IntentDecision`，拿不到 `Workspace`，因此在本接口层面
    无法写库。注意：这是**接口约束**，不是对任意 Python 实现的物理沙箱；
    真正的执行边界由服务端与权限控制保证。
    """

    name: str

    def decide(self, ctx: IntentContext) -> IntentDecision: ...


class DisabledDecider:
    """默认实现：不调用任何外部服务，也不猜。"""

    name = "disabled"
    provider = "none"

    def decide(self, ctx: IntentContext) -> IntentDecision:
        from . import triage
        return IntentDecision(
            unknown=True, needs_clarification=True,
            reason=("意图决策层未启用（默认关闭）。本实现不做关键词猜测，"
                    "也不把失败回退成规则路由；请在既有入口明确指定操作。"),
            model=ModelInfo(provider=self.provider, name=self.name, version="n/a"),
            triage_diagnostic=triage.make(source="config", status="disabled",
                                          model_identity="none/disabled"))


ENV_FLAG = "FINRISK_INTENT_LAYER"
_TRUTHY = {"1", "on", "true", "yes"}

# --------------------------------------------------------------------------- #
# Phase 4E：Jev 问题构造（官方线协议：question_id → 类型化问题对象 map）
# --------------------------------------------------------------------------- #
_INTENT_KIND_DESC = {
    IntentKind.EXPLAIN: "解释现有事实或计算，保持正式数据不变",
    IntentKind.READ: "查看事实、结论或历史产物，不修改任何状态",
    IntentKind.RECORD: "提出事实记录请求，仍必须由原有人工入口确认",
    IntentKind.ASSUME: "提出条件假设，不修改披露原文及正式事实",
    IntentKind.CORRECT: "提出事实更正请求，仍必须由原有人工入口确认",
    IntentKind.RECALC: "按当前有效事实发起重算请求",
    IntentKind.REVIEW: "请求走人工复核入口，决定只能由人给出",
    IntentKind.EXPORT_DRAFT: "请求生成草稿导出预览",
    IntentKind.EXPORT_FORMAL: "请求正式导出（资格仍由门禁判定）",
}
_KIND_DESC_MIXED = ("原话包含多个明确子任务，无法用单一类别表达；"
                    "需要拆解后再逐项判断")
_KIND_DESC_UNKNOWN = "请求不属于当前候选，或信息不足，不能可靠选择"
# Phase 4J：仅限定处理范围的请求（「只看第二项」「第一项和第三项」「只要某一项」）
# 这是已有 read 的显式候选别名，不是新的执行权限。历史 c1/c3 未保留完整
# q_intent 答案，不能把它们的失败断言为“缺少此选项”；真实增益尚待验证。
SCOPED_ONLY_CHOICE = "scoped_only"
_KIND_DESC_SCOPED_ONLY = (
    "用户本轮仅请求查看指定对象（如「只看第二项」「只看第一项和第三项」），"
    "没有要求解释、修改或导出，也没有沿用上下文中尚待完成的其他操作；按只读处理。"
    "范围只是解释/修改等任务的限定条件时仍选择相应任务，不选此项；"
    "对象或上下文不清楚时选unknown，不能仅因选中了对象就选此项")


def build_jev_questions(allowed: frozenset[str], *, include_depth: bool = False,
                        registry=(), registry_hash: str = "") -> tuple[dict, dict[str, str]]:
    """按**当前允许能力**构造 Jev 正式线协议问题（不硬编码完整产品能力）。

    返回 (questions, kind_map)：questions 是 question_id → 问题对象；
    kind_map 是选项名 → 能力（choice 答案据此映射回合法 IntentKind）。
    - q_intent：Choice，选项由 allowed 能力经 KIND_CAPABILITY 反查的合法
      IntentKind 组成，外加 mixed / unknown；产品入口有对象清单且允许读取时
      加 `scoped_only`（仅请求查看范围，固定归一化为 read）；
    - q_applicable / q_needs_clarification：Noul（是否问题，不用 Noul 回答
      开放式文本问题）。
    """
    kind_map: dict[str, str] = {}
    criteria: dict[str, str] = {}
    for cap in sorted(allowed):
        for kind, kcap in KIND_CAPABILITY.items():
            if kcap == cap and kind not in (IntentKind.CLARIFY, IntentKind.UNKNOWN):
                name = kind.value
                if name not in criteria:
                    criteria[name] = _INTENT_KIND_DESC.get(kind, "")
                    kind_map[name] = cap
    criteria["mixed"] = _KIND_DESC_MIXED
    criteria["unknown"] = _KIND_DESC_UNKNOWN
    if include_depth and registry and CAP_READ_FACTS in allowed:
        criteria[SCOPED_ONLY_CHOICE] = _KIND_DESC_SCOPED_ONLY
        kind_map[SCOPED_ONLY_CHOICE] = CAP_READ_FACTS
    questions = {
        "q_intent": {
            "type": "choice",
            "instructions": "根据 state 判断主要请求类型；不得把假设或引用"
                            "升级为正式修改；包含多个明确子任务时选 mixed。",
            "criteria": criteria,
        },
        "q_applicable": {
            "type": "noul",
            "instructions": "当前请求是否确实适用 q_intent 中某个业务候选，"
                            "而非勉强匹配？",
        },
        "q_needs_clarification": {
            "type": "noul",
            "instructions": "执行任何提案前，是否仍缺目标对象、期间或操作"
                            "范围等必要信息？",
        },
    }
    if include_depth:
        questions["q_intent"]["instructions"] = (
            "判断用户本轮实际要求完成的主要任务。否定、禁止、引用的操作不算要执行的任务；"
            "只读解释或生成待复核解释草稿都属于explain，不属于导出或正式修改。"
            "请求查看已有数据属于read。只有多个实际要求执行的任务才选mixed；不能确认选unknown。")
        questions["q_needs_clarification"]["instructions"] = (
            "本入口已有state.task.task_id选定的单公司单份报告任务，可引用字段见referable。"
            "用户要求解释当前任务某指标或查看全部已有事实时，是否仍存在会阻止只读处理的"
            "对象/意图歧义？材料缺少成因证据可在解释中列缺口，不因此要求用户补齐证据才能生成草稿。"
            "不要把正式改值/复核所需的授权强加给只读请求；这一项不对等目标不清的指代仍需澄清。")
        questions["q_analysis_depth"] = {
            "type": "choice",
            "instructions": "仅判断本轮解释任务所需深度。不要作财务结论、不要替人复核。"
                            "单项解释、摘要或概念说明选daily；明确要求综合多个指标、"
                            "比较竞争假设、辨析口径冲突或深入论证选deep；非解释或无法确定选unknown。",
            "criteria": {"daily": "解释已计算的一项指标/数值关系或摘要，包括说明其证据边界；不需比较竞争成因",
                         "deep": "明确需要比较竞争成因假设与反证、多处证据综合推理或不同报表口径辨析",
                         "unknown": "非解释请求或信息不足"}}
    if registry:
        # Phase 4H T1：目标选择仍在同一**一次** Jev 请求内完成；question_id 绑定
        # 呈现清单指纹，过期序号答案会因 ID 不匹配而按未知处理。
        from . import scope as _scope
        if not registry_hash:
            raise ValueError("带目标注册表的问题集必须绑定 registry_hash")
        questions.update(_scope.build_target_questions(tuple(registry), registry_hash))
    return questions, kind_map


class JevIntentDecider:
    """Phase 4D/4E：Jev 受限判断实现（实现 `IntentDecider` 契约）。

    职责边界（与 `DisabledDecider` 相同的诚实语义）：
    - **不写库**：实现者只返回 `IntentDecision`，拿不到 `Workspace`；
    - `advisory` 结构性 True、`OperationPlan.executable` 恒 False；
    - 每次判断都先过 `decide_route()`（purpose=intent_only → role=JEV）与
      预算账本；门禁不放行或适配器未就绪时返回 `unknown=True`，**绝不回退
      关键词猜测**，也不把失败伪装成可靠判断；
    - **Phase 4E 线协议**：state 发送 `ctx.minimize()` 白名单快照（不是原话
      直传；脱敏映射只留本地）；payload_hash 用内容摘要（sha256，不用进程
      随机 hash）；request_id 每次尝试用 uuid；questions 为类型化对象 map，
      答案按 question_id 关联；必需问题未解决不得形成可靠业务判断；
    - confidence 是分布集中度（provider 原值只记录），候选置信用选中的
      `selected_probability`（概率语义），阈值仍为未标定占位值。
    """

    name = "jev-intent"
    provider = "typesafe/jev"

    def __init__(self, config=None, *, runtime=None, policy=None, include_depth=False,
                 target_registry_hash: str = ""):
        from .modelconfig import ModelConfig as _MC
        if not isinstance(config, _MC):
            from .routing import ModelRole, load_role_config
            config = load_role_config(ModelRole.JEV, policy=policy)
        self.config = config
        self.runtime = runtime
        self.policy = policy
        self.include_depth = include_depth
        #: 由服务层按「同一份呈现清单」计算的指纹；空表示本次不判断目标范围。
        self.target_registry_hash = target_registry_hash

    def _unknown(self, reason: str, *, usage=None,
                 diagnostic=None) -> IntentDecision:
        from . import triage
        identity = f"{self.provider}/{self.config.model_id or 'n/a'}"
        return IntentDecision(
            unknown=True, needs_clarification=True, reason=reason,
            model=ModelInfo(provider=self.provider, name=self.name,
                            version=self.config.model_id or "n/a"),
            usage=dict(usage or {}),
            triage_diagnostic=dict(diagnostic or triage.semantic(
                status="unknown", model_identity=identity)))

    def decide(self, ctx: IntentContext) -> IntentDecision:
        import uuid as _uuid

        from . import triage
        from .modeladapter import STATUS_OK, ModelRequest
        from .routing import (ModelRole, Purpose, RouteContext, decide_route,
                              load_policy)
        identity = f"{self.provider}/{self.config.model_id or 'n/a'}"
        pol = self.policy or load_policy()
        if self.config.is_off:
            # I1：本地关闭是 config，不是上游故障，也不是用户没说清楚。
            # 仍如实说明「本次判断未成功、按不确定处理」：关闭不等于有结论。
            return self._unknown(
                "意图决策层未启用（默认关闭）：Jev 判断未成功，按不确定处理；"
                "不做关键词猜测，请在既有入口明确指定操作",
                diagnostic=triage.make(source="config", status="disabled",
                                       model_identity=identity))
        route = decide_route(RouteContext(
            mode=self.config.mode,
            provider=self.config.provider if self.config.is_real else "",
            strategy=pol.strategy, purpose=Purpose.INTENT_ONLY,
            evidence_ready=True, task_id=ctx.task_id or ""), pol)
        if route.blocks_real_call or route.role is not ModelRole.JEV:
            return self._unknown(
                f"路由门禁未放行 Jev（{route.reason}）；不做关键词猜测，"
                "请在既有入口明确指定操作",
                diagnostic=triage.make(source="policy", status="route_blocked",
                                       model_identity=identity))
        if self.runtime is None:
            from .modeladapter import ModelRuntime, build_adapter
            try:
                adapter = build_adapter(self.config)
            except Exception as exc:                    # noqa: BLE001
                return self._unknown(
                    f"Jev 适配器构造失败：{exc}",
                    diagnostic=triage.make(
                        source="config", status="adapter_unavailable",
                        model_identity=identity))
            runtime = ModelRuntime(self.config, adapter)
        else:
            runtime = self.runtime

        # Phase 4E：只序列化已经 minimize 的白名单内容；原始映射留本地。
        minimized = ctx.minimize()
        from . import scope as _scope
        scope_refs = tuple(_scope.ScopeRef(
            ordinal=r.ordinal, kind=r.kind, ref_id=r.ref_id,
            revision_no=r.revision_no, short=r.short) for r in ctx.referable)
        fp = self.target_registry_hash or (
            _scope.registry_fingerprint(ctx.task_id or "", ctx.task_version, scope_refs)
            if scope_refs else "")
        questions, kind_map = build_jev_questions(
            ctx.allowed, include_depth=self.include_depth,
            registry=scope_refs if fp else (), registry_hash=fp)
        req = ModelRequest(
            request_id="REQ-JEV-" + _uuid.uuid4().hex,
            messages=(), max_output_tokens=self.config.max_output_tokens,
            timeout_seconds=self.config.timeout_seconds,
            payload_hash=ctx.fingerprint(),      # 内容身份（sha256，跨进程稳定）
            prompt_version=("jev-intent-depth-v5" if SCOPED_ONLY_CHOICE in kind_map else
                            "jev-intent-depth-v4" if fp else
                            ("jev-intent-depth-v3" if self.include_depth
                             else "jev-intent-v1")), schema_version="jev-state-v1",
            task_id=ctx.task_id or "",
            jev_state=minimized, jev_questions=questions)
        result, _rec = runtime.invoke(req)
        if result.status != STATUS_OK or not result.raw_text:
            return self._unknown(
                f"Jev 判断未成功（{result.status}）：{result.error or '未返回内容'}；"
                "按不确定处理", usage=result.usage,
                diagnostic=triage.from_result(result, model_identity=identity))
        try:
            parsed = json.loads(result.raw_text)
            answers = parsed.get("answers")
            if not isinstance(answers, dict):
                raise ValueError("answers 不是按 question_id 组织的对象")
        except ValueError as exc:
            return self._unknown(
                f"Jev 响应解析失败：{exc}；按不确定处理",
                usage=result.usage,
                diagnostic=triage.from_result(
                    result, source="provider", status="invalid_format",
                    model_identity=identity))

        response_version = str(parsed.get("model") or "") or None
        model = ModelInfo(provider=self.provider, name=self.name,
                          version=self.config.model_id or "n/a",
                          response_version=response_version)

        # q_intent：必需问题——未解决不得形成可靠业务判断
        intent_ans = answers.get("q_intent") or {}
        cand: IntentCandidate | None = None
        unknown = True
        mixed = False
        if intent_ans.get("status") == "ok" and intent_ans.get("type") == "choice":
            choice = str(intent_ans.get("choice") or "")
            selected = intent_ans.get("selected_probability")
            provider_conf = intent_ans.get("confidence_provider_returned")
            if choice == "unknown":
                unknown = True
            elif choice == "mixed":
                unknown = False
                mixed = True
            elif choice in kind_map:
                unknown = False
                cand = IntentCandidate(
                    kind=(IntentKind.READ.value
                          if choice == SCOPED_ONLY_CHOICE else choice),
                    confidence=(None if selected is None
                                else Decimal(str(selected))),
                    note=f"Jev Choice 判断；provider confidence（分布集中度）"
                         f"{provider_conf!r} 仅记录不当正确率；0.80 阈值仍为"
                         "未标定占位值",
                    confidence_kind=CONFIDENCE_PROBABILITY)
            else:
                unknown = True        # 非法 kind（如任务类型冒充意图）→ 不采纳
        needs_clarification = unknown
        reasons: list[str] = []
        if cand is None and not mixed:
            reasons.append("意图判断未解决或选择不可靠；不做关键词猜测")

        applicable = answers.get("q_applicable") or {}
        if applicable.get("status") != "ok":
            needs_clarification = True
            reasons.append("适用性判断（q_applicable）未解决")
        elif cand is not None and float(applicable.get("noul") or 0.0) < 0.5:
            needs_clarification = True
            reasons.append("适用性概率低于 0.5（是否判断的对称分界，非业务标定）")

        clarify = answers.get("q_needs_clarification") or {}
        if clarify.get("status") != "ok":
            needs_clarification = True
            reasons.append("澄清需求判断（q_needs_clarification）未解决")
        elif clarify.get("noul") is not None and float(clarify["noul"]) >= 0.5:
            needs_clarification = True
            reasons.append("模型判断仍缺必要信息，需澄清")

        depth = answers.get("q_analysis_depth") or {}
        depth_view = ({"choice": depth.get("choice") if depth.get("status") == "ok" else "unknown",
                       "probability": depth.get("selected_probability"),
                       "policy_version": "task-depth-3", "threshold_status": THRESHOLD_STATUS}
                      if self.include_depth else
                      # J3：未请求深度判断也要**显式记录**，不能留空让人误读成
                      # "判断过但没结论"。这不是故障，是本次入口没问这个问题。
                      {"status": "not_requested", "policy_version": "task-depth-3",
                       "note": "本次入口未请求深度判断（未启用 q_analysis_depth）"})
        # Phase 4H T1：目标选择答案只做**结构化归一化 + 清单内解析**；成员资格、
        # 类型、当前修订与最终过滤仍由服务端 resolve_scope 用真实工作区裁定。
        target_view: dict = {}
        if fp:
            target = _scope.parse_target_answers(parsed.get("answers") or {},
                                                 scope_refs, fp)
            target_view = target.as_dict()
            if cand is not None and target.scope == _scope.ScopeKind.REFS.value:
                cand = replace(cand, refs=tuple(
                    dict.fromkeys(r.ref_id for r in target.picks)))
            if cand is not None and intent_ans.get("choice") == SCOPED_ONLY_CHOICE:
                # 别名不能把“目标似乎选中了”升级成可靠意图；完整范围验证后才
                # 形成只读提案。服务入口仍会用真实当前工作区再次验证同一范围。
                resolved = _scope.resolve_scope(
                    task_id=ctx.task_id or "", task_version=ctx.task_version,
                    refs=scope_refs, answer=target,
                    live_refs={r.ref_id: {"kind": r.kind,
                                         "revision_no": r.revision_no}
                               for r in scope_refs})
                if target.reason or not resolved.usable:
                    needs_clarification = True
                    reasons.append("仅查看范围的候选未取得完整有效的对象范围，需澄清")
        # I1：上游 200 且线协议有效，但语义仍可能 unknown。来源必须是
        # semantic/ok，不能与 provider 故障或本地 config 关闭混为一类。
        if unknown and cand is None:
            diagnostic = triage.semantic(
                status="unknown", model_identity=identity,
                request_id=result.request_id, test_double=result.test_double,
                http_status=result.http_status)
        elif needs_clarification:
            diagnostic = triage.semantic(
                status="needs_clarification", model_identity=identity,
                request_id=result.request_id, test_double=result.test_double,
                http_status=result.http_status)
        else:
            diagnostic = triage.ok(
                model_identity=identity, request_id=result.request_id,
                test_double=result.test_double, http_status=result.http_status)
        return IntentDecision(
            candidates=(cand,) if cand is not None else (),
            unknown=unknown and cand is None,
            needs_clarification=needs_clarification,
            mixed=mixed,
            reason="；".join(reasons) or
                   "Jev 受限判断完成（advisory，仅记录）；不修改事实、计算、"
                   "复核或发布资格",
            model=model,
            analysis_depth=depth_view,
            target_scope=target_view,
            answer_view=compact_answers(answers),
            usage=dict(result.usage or {}),
            triage_diagnostic=diagnostic)


def is_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """开关只影响"是否记录判断"，不影响任何执行路径。默认关闭。"""
    return (environ or os.environ).get(ENV_FLAG, "").strip().lower() in _TRUTHY


def current_decider() -> IntentDecider:
    """工厂：默认 DisabledDecider；`FINRISK_INTENT_LAYER` 开启时用 Jev 实现。

    Phase 4E：Jev 配置经 `load_role_config(ModelRole.JEV)` 读取**显式本地
    角色配置**（`FINRISK_ROLE_JEV_*`），默认仍是模板 off——Key 存在不自动
    启用。`JevIntentDecider` 自身仍受路由门禁与预算约束：未配置凭据/预算时
    返回 `unknown=True` 的诚实判断，不会发起任何调用，也不会回退关键词猜测。
    产品入口（CLI/HTTP）应通过 actions 服务注入绑定工作区持久账本的
    Runtime，而不是依赖本工厂的内存账本。
    """
    if is_enabled():
        return JevIntentDecider()
    return DisabledDecider()


# --------------------------------------------------------------------------- #
# 计划：提案可以，执行不行
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class ProposedStep:
    """一条**提案**。没有 decision/accept/reject 字段——复核决定无法由这里给出。"""

    kind: str
    capability: str
    refs: tuple[str, ...] = ()
    requires_human: bool = True
    note: str = ""
    order: int = 1
    depends_on: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class OperationPlan:
    steps: tuple[ProposedStep, ...] = ()
    reasons: tuple[str, ...] = ()

    @property
    def executable(self) -> bool:
        """本阶段恒为 False：判断不驱动正式动作。"""
        return False

    def as_dict(self) -> dict:
        return {"executable": False,
                "steps": [{"kind": s.kind, "capability": s.capability,
                           "refs": list(s.refs),
                           "requires_human": s.requires_human,
                           "order": s.order, "depends_on": list(s.depends_on),
                           "note": s.note} for s in self.steps],
                "reasons": list(self.reasons)}


def _confidence_gate(value: Decimal | None, kind: str,
                     limit: Decimal | None) -> str | None:
    """返回拦截原因；None 表示可以继续。阈值为 None 时不比阈值。"""
    if value is None:
        return "没有给出置信度：按不确定处理，只记录"
    if kind not in COMPARABLE_CONFIDENCE:
        return (f"置信度语义为 {kind}，与未标定的概率阈值不可比：按不确定处理"
                "（阈值必须在验证集上按实际返回语义重新标定）")
    if limit is not None and value < limit:
        return f"置信度 {value} 低于阈值 {limit}：只记录，不提案"
    return None


def plan_operations(ctx: IntentContext, decision: IntentDecision, *,
                    threshold: Decimal | str | None = CONFIDENCE_THRESHOLD) -> OperationPlan:
    """把建议翻译成"待人工执行的提案"。

    - 未知 / 需澄清 / 歧义 / 混合但没有子任务结构 → 零提案；
    - 多个**明确子任务** → 按顺序给出多条提案，保留依赖，仍全部 `executable=False`；
    - 单个候选 → 一条提案（低置信、能力越界都拒绝）。
    """
    limit = None if threshold is None else Decimal(str(threshold))

    # 1) 明确子任务：这是"多件事"，不是"说不清"
    if decision.sub_intents:
        blockers: list[str] = []
        if decision.unknown:
            blockers.append("判定为未知意图")
        if decision.needs_clarification:
            blockers.append("需要澄清后才能继续")
        if decision.ambiguous:
            blockers.append("存在互斥解释，先澄清再看子任务")
        if blockers:
            return OperationPlan((), tuple(blockers) + ("本阶段不执行任何动作",))

        steps: list[ProposedStep] = []
        problems: list[str] = []
        orders = {s.order for s in decision.sub_intents}
        for s in sorted(decision.sub_intents, key=lambda x: x.order):
            cap = s.resolved_capability
            if cap is None:
                problems.append(f"子任务 {s.order}（{s.kind}）没有对应能力：需澄清")
                continue
            if cap not in ctx.allowed:
                problems.append(f"子任务 {s.order} 的能力 {cap} 不在本次允许范围内")
                continue
            why = _confidence_gate(s.confidence, s.confidence_kind, limit)
            if why is not None:
                problems.append(f"子任务 {s.order}：{why}")
                continue
            missing = [d for d in s.depends_on if d not in orders]
            if missing:
                problems.append(f"子任务 {s.order} 依赖不存在的子任务 {missing}")
                continue
            steps.append(ProposedStep(
                kind=s.kind, capability=cap, refs=s.refs, requires_human=True,
                order=s.order, depends_on=tuple(s.depends_on),
                note=("模型提案：必须由人在既有入口执行，并携带 version 与依据摘要"
                      if cap in WRITE_CAPABILITIES
                      else "只读提案：仍由代码解析对象后才可读取")))

        if problems:
            # 一条子任务不合格就整组不提案：不给"做一半、漏一半"留空间
            return OperationPlan((), tuple(problems) + ("整组保留待澄清，不执行其中任何一步",))
        if not steps:
            return OperationPlan((), ("没有可执行的子任务",))
        return OperationPlan(tuple(steps),
                             (f"识别到 {len(steps)} 个明确子任务，按顺序保留；"
                              "本阶段只记录，不自动执行",))

    # 2) 互斥候选（或没有候选）
    if not decision.candidates:
        return OperationPlan((), ("没有意图候选：只记录判断，不产生操作",))

    blockers = []
    if decision.unknown:
        blockers.append("判定为未知意图")
    if decision.needs_clarification:
        blockers.append("需要澄清后才能继续")
    if decision.ambiguous:
        blockers.append("存在互斥解释（歧义），先澄清")
    if len(decision.candidates) > 1:
        blockers.append("多个互斥候选：这是不确定，不是多个任务，先澄清")
    if decision.mixed:
        blockers.append("声明为混合意图但没有给出子任务结构：先澄清")
    if blockers:
        return OperationPlan((), tuple(blockers) + ("本阶段不执行任何动作",))

    top = decision.candidates[0]
    if top.capability is None:
        return OperationPlan((), (f"意图 {top.kind} 没有对应能力：需澄清",))
    if top.capability not in ctx.allowed:
        return OperationPlan((), (f"能力 {top.capability} 不在本次允许范围内",))
    why = _confidence_gate(top.confidence, top.confidence_kind, limit)
    if why is not None:
        return OperationPlan((), (why,))

    step = ProposedStep(
        kind=top.kind, capability=top.capability, refs=top.refs, requires_human=True,
        note=("模型提案：必须由人在既有入口执行，并携带 version 与依据摘要"
              if top.capability in WRITE_CAPABILITIES
              else "只读提案：仍由代码解析对象后才可读取"))
    tail = ("写操作只能由人工入口执行；本阶段不自动执行"
            if top.capability in WRITE_CAPABILITIES else "")
    return OperationPlan((step,), (tail,) if tail else ())


# --------------------------------------------------------------------------- #
# 只记录：审计留痕，且显式标记"未执行"
# --------------------------------------------------------------------------- #
def record_decision(audit, *, task_id: str | None, ctx: IntentContext,
                    decision: IntentDecision, plan: OperationPlan,
                    enabled: bool | None = None) -> str:
    """写一条审计事件。**不碰** fact / calc / claim / review / snapshot。"""
    fp = ctx.fingerprint()
    minimized = ctx.minimize()
    audit.write("intent_decision_recorded", task_id=task_id, payload={
        "enabled": is_enabled() if enabled is None else enabled,
        "advisory": True,
        "executed": False,
        "model": None if decision.model is None else decision.model.as_dict(),
        "decision": {"unknown": decision.unknown,
                     "needs_clarification": decision.needs_clarification,
                     "mixed": decision.mixed,
                     "ambiguous": decision.ambiguous,
                     "reason": decision.reason,
                     "candidates": [c.as_dict() for c in decision.candidates],
                     "sub_intents": [s.as_dict() for s in decision.sub_intents],
                     # Phase 4J J3：把"对象选择/排除结果、深度判断、逐问题答案、
                     # 本次调用诊断"一并留痕。此前审计只留布尔与候选，导致真实
                     # 失败无法回溯"选择对了但意图没判出来"这类分叉。
                     "target_scope": dict(decision.target_scope),
                     "analysis_depth": dict(decision.analysis_depth),
                     "answer_view": {k: dict(v) for k, v in decision.answer_view.items()},
                     "triage_diagnostic": dict(decision.triage_diagnostic)},
        "plan": plan.as_dict(),
        "context_fingerprint": fp,
        "context_shape": sorted(minimized),
        # 只留"发生了多少处截断/多少个占位符"，不留原文、不留映射值
        "context_quality": {"truncations": len(minimized["truncation"]),
                            "placeholders": minimized["redaction"]["placeholders"],
                            "degraded": len(minimized["degraded"])},
        "threshold": {"value": str(CONFIDENCE_THRESHOLD), "status": THRESHOLD_STATUS},
        "note": "建议不等于授权：本条记录不产生任何业务写入",
    })
    return fp
