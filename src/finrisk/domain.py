"""领域对象。

关键设计（见 docs/DomainModel.md）：
- 事实身份 = 任务内语义键；内容 = 只追加的不可变修订；
- 披露原文、抽取字面量、标准化值、计算结果分层保存；
- 计算必须显式引用 `(fact_id, revision_no)`，禁止"跟随当前值"。
"""
from __future__ import annotations

from .comparison import ComparisonBasis

from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256

from .enums import (Adjustment, Basis, CalcReason, CalcStatus, ClaimType, Confirmation,
                    FactOrigin, FactStatus, ModelMode, PeriodType, RefKind, ReviewState,
                    SupportStatus, UnitCode)
from .errors import InvalidInput
from .ids import calc_id as make_calc_id
from .ids import fact_id as make_fact_id
from .ids import revision_id as make_revision_id
from .numfmt import family


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


# --------------------------------------------------------------------------- #
# 任务与文档
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class Task:
    task_id: str
    task_type: str
    issuer_id: str
    listing_id: str
    period_start: date
    period_end: date
    period_type: PeriodType
    report_type: str
    focus: tuple[str, ...]
    data_asof: date
    state: str
    version: int = 0
    created_at: datetime = field(default_factory=utcnow)

    def __post_init__(self) -> None:
        if not self.task_id.startswith("TSK-"):
            raise InvalidInput("task_id 必须以 TSK- 开头")
        if self.period_start > self.period_end:
            raise InvalidInput("period_start 晚于 period_end")


@dataclass(frozen=True, slots=True)
class Document:
    doc_id: str
    task_id: str
    listing_id: str
    report_type: str
    period_start: date
    period_end: date
    variant_no: int
    file_id: str | None
    file_sha256: str | None
    byte_size: int | None
    page_count: int | None
    source_url: str | None
    announcement_id: str | None
    disclosure_ts: datetime | None
    audit_status: str | None
    parse_status: str            # ok | partial | failed
    parser_name: str | None
    parser_version: str | None
    obtained_at: datetime | None
    supersedes_doc_id: str | None = None


@dataclass(frozen=True, slots=True)
class Evidence:
    evidence_id: str
    task_id: str
    doc_id: str
    page: int
    block_type: str
    quote: str
    quote_sha256: str
    bbox: tuple[float, float, float, float] | None = None
    section_title: str | None = None
    locator_hint: str | None = None
    obtained_at: datetime = field(default_factory=utcnow)

    @staticmethod
    def hash_quote(quote: str) -> str:
        return sha256(quote.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# 事实与修订
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class FactKey:
    """事实身份。不含 doc_id / 列头 / 修订号，因此新文档版本重抽产生"同一事实的新修订"。"""

    field_code: str
    entity_id: str
    basis: Basis
    adjustment: Adjustment
    period_start: date
    period_end: date
    period_type: PeriodType
    unit_code: UnitCode
    currency: str

    def __post_init__(self) -> None:
        if self.period_start > self.period_end:
            raise InvalidInput("事实期间起点晚于终点")
        if self.period_type is PeriodType.INSTANT and self.period_start != self.period_end:
            raise InvalidInput("时点型事实的 period_start 必须等于 period_end")
        if family(self.unit_code) == "money" and not self.currency:
            raise InvalidInput("金额型事实必须声明币种")

    def canonical(self) -> str:
        return "|".join([
            self.field_code, self.entity_id, self.basis.value, self.adjustment.value,
            f"{self.period_start.isoformat()}~{self.period_end.isoformat()}",
            self.period_type.value, self.unit_code.value, self.currency,
        ])

    def fact_id(self, task: str) -> str:
        return make_fact_id(task, self.canonical())


@dataclass(frozen=True, slots=True)
class FactRevision:
    """不可变内容层。status 可变（active/superseded/rejected），其余字段写入后不改。"""

    revision_id: str
    fact_id: str
    task_id: str
    revision_no: int
    origin: FactOrigin
    raw_text: str | None
    raw_value_str: str | None
    normalized_value: Decimal | None
    unit_code: UnitCode
    currency: str
    doc_id: str | None = None
    column_label: str | None = None
    evidence_id: str | None = None
    status: FactStatus = FactStatus.ACTIVE
    confirmation: Confirmation = Confirmation.UNCONFIRMED
    ambiguity_flags: tuple[str, ...] = ()
    derived_from_calc: str | None = None
    note: str | None = None
    supersedes: str | None = None
    comparison: ComparisonBasis | None = None
    created_at: datetime = field(default_factory=utcnow)

    def __post_init__(self) -> None:
        if self.revision_no < 1:
            raise InvalidInput("revision_no 从 1 开始")
        if family(self.unit_code) == "money" and not self.currency:
            raise InvalidInput("金额型事实修订必须声明币种")
        if self.origin in (FactOrigin.DISCLOSURE, FactOrigin.RE_EXTRACT) and self.doc_id is None:
            raise InvalidInput("披露来源的修订必须带 doc_id")

    @property
    def revision_hash(self) -> str:
        parts = [
            self.fact_id, str(self.revision_no), self.origin.value,
            self.raw_text or "", self.raw_value_str or "",
            str(self.normalized_value) if self.normalized_value is not None else "",
            self.unit_code.value, self.currency, self.doc_id or "",
            self.column_label or "", self.evidence_id or "",
            self.derived_from_calc or "", ",".join(self.ambiguity_flags),
        ]
        if self.comparison is not None:
            import json
            parts.append(json.dumps(self.comparison.as_dict(), sort_keys=True))
        return sha256("|".join(parts).encode("utf-8")).hexdigest()

    def requires_confirmation(self) -> tuple[str, ...]:
        """哪些情况必须走人工/规则确认（不按字段名一刀切，按风险与证据）。"""
        reasons: list[str] = []
        if self.origin in (FactOrigin.MANUAL_CORRECTION, FactOrigin.MANUAL_OVERRIDE):
            reasons.append("manual_origin")
        for flag in self.ambiguity_flags:
            reasons.append(f"ambiguity:{flag}")
        if self.evidence_id is None:
            reasons.append("evidence_missing")
        if self.normalized_value is None:
            reasons.append("value_missing")
        if self.derived_from_calc is not None:
            reasons.append("derived_value")
        if self.unit_code is None:  # 防御：类型上不可为 None
            reasons.append("unit_unknown")
        return tuple(reasons)

    def usable_in_calc(self) -> bool:
        """can_use_in_calc 的事实层判定。"""
        if self.status is not FactStatus.ACTIVE:
            return False
        if self.normalized_value is None:
            return False
        if self.derived_from_calc is not None:
            return False  # 推导值不得冒充已核实输入
        return self.confirmation in (Confirmation.CONFIRMED_RULE, Confirmation.CONFIRMED_HUMAN)


@dataclass(frozen=True, slots=True)
class Fact:
    fact_id: str
    task_id: str
    key: FactKey
    created_at: datetime = field(default_factory=utcnow)


# --------------------------------------------------------------------------- #
# 计算
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class CalcInput:
    """计算输入的**完整口径快照**。

    `value` / `unit_code` 是本次计算实际使用的（可能已做单位标准化的）值；
    `source_value` / `source_unit_code` 保留事实原始披露值，便于回溯"换算前后各是什么"。
    """

    role: str
    kind: RefKind
    ref_id: str
    revision_no: int | None
    value: Decimal
    unit_code: UnitCode
    currency: str
    entity_id: str
    period_start: date
    period_end: date
    period_type: PeriodType
    source_value: Decimal | None = None
    source_unit_code: UnitCode | None = None

    @property
    def normalized(self) -> bool:
        """是否发生过单位标准化。"""
        return (self.source_unit_code is not None
                and self.source_unit_code is not self.unit_code)


@dataclass(frozen=True, slots=True)
class Calculation:
    calc_id: str
    task_id: str
    spec_code: str
    spec_version: str
    formula: str
    result: Decimal | None
    unit_code: UnitCode | None
    precision: int
    rounding: str
    status: CalcStatus
    reason: CalcReason | None
    inputs: tuple[CalcInput, ...]
    tolerance: dict | None = None
    code_version: str = "unknown"
    created_at: datetime = field(default_factory=utcnow)
    invalidated: bool = False
    historical: bool = False
    input_snapshot: str = "complete"     # complete | legacy_incomplete

    @property
    def applied(self) -> bool:
        return self.status is CalcStatus.APPLIED

    @property
    def publishable(self) -> bool:
        return self.applied and not self.invalidated and not self.historical


def build_calc_id(task: str, spec_code: str, spec_version: str,
                  inputs: tuple[CalcInput, ...]) -> str:
    return make_calc_id(task, spec_code, spec_version,
                        [(i.role, i.ref_id, i.revision_no) for i in inputs])


# --------------------------------------------------------------------------- #
# 断言与复核
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class ClaimRef:
    kind: RefKind
    ref_id: str
    revision_no: int | None = None


@dataclass(frozen=True, slots=True)
class ModelMeta:
    provider: str | None = None
    model_id: str | None = None
    mode: ModelMode = ModelMode.NONE
    prompt_version: str | None = None

    @property
    def invoked(self) -> bool:
        return self.mode in (ModelMode.REAL, ModelMode.STUB)


@dataclass(frozen=True, slots=True)
class Claim:
    claim_id: str
    task_id: str
    claim_type: ClaimType
    text: str
    refs: tuple[ClaimRef, ...]
    support_status: SupportStatus = SupportStatus.NO_EVIDENCE
    review_state: ReviewState = ReviewState.PENDING
    model_meta: ModelMeta = field(default_factory=ModelMeta)
    seq: int = 1
    created_at: datetime = field(default_factory=utcnow)
    superseded_by: str | None = None
    metric_code: str | None = None      # 对应的确定性指标（按指标原子化）


@dataclass(frozen=True, slots=True)
class Review:
    """复核是**可追加的审计事件**：同一线索可以有多个决定，全部保留。

    `seq` 是任务内稳定递增序，排序只依赖它，不依赖可能相同的时间戳。
    `source` 记录事件来源，**只有 human 能构成正式人工复核资格**。
    """

    review_id: str
    task_id: str
    claim_id: str
    claim_version: int
    review_basis_hash: str
    decision: str
    reviewer: str
    note: str | None = None
    created_at: datetime = field(default_factory=utcnow)
    stale: bool = False
    seq: int = 1
    source: str = "human"

    @property
    def is_human(self) -> bool:
        return self.source == "human"


@dataclass(frozen=True, slots=True)
class ReportSnapshot:
    """一次导出的发布快照：冻结"这次报告纳入了什么、依据是什么"。"""

    snapshot_id: str
    task_id: str
    kind: str                 # draft | formal
    task_version: int
    digest: str
    included: tuple[dict, ...]
    excluded: tuple[dict, ...]
    documents: tuple[dict, ...]
    review_sources: tuple[str, ...]
    status: str
    file_path: str | None = None
    created_at: datetime = field(default_factory=utcnow)
    published_at: datetime | None = None
    #: 生成这份产物时的工作区模式（v4）。`unknown` = 生成于模式隔离之前。
    workspace_mode: str = "unknown"


@dataclass(frozen=True, slots=True)
class FactCandidate:
    """重抽结果与人工结果冲突时留下的待处理候选；不自动覆盖、不自动丢弃。"""

    candidate_id: str
    task_id: str
    fact_id: str
    field_code: str
    candidate_value: Decimal | None
    candidate_raw: str | None
    reason: str
    status: str = "pending"
    doc_id: str | None = None
    created_at: datetime = field(default_factory=utcnow)


@dataclass(frozen=True, slots=True)
class Assumption:
    """分析假设：独立记录，不覆盖披露事实、不进入正式计算与导出。"""

    assumption_id: str
    task_id: str
    fact_id: str
    base_revision: int
    base_value: Decimal | None
    assumed_value: Decimal
    reason: str
    author: str
    created_at: datetime = field(default_factory=utcnow)


# --------------------------------------------------------------------------- #
# 事务
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class NewFactRevision:
    """Patch 的一种变更：给既有事实追加一条修订。"""

    fact_id: str
    origin: FactOrigin
    normalized_value: Decimal | None
    unit_code: UnitCode
    currency: str
    raw_text: str | None = None
    raw_value_str: str | None = None
    doc_id: str | None = None
    column_label: str | None = None
    evidence_id: str | None = None
    confirmation: Confirmation = Confirmation.UNCONFIRMED
    ambiguity_flags: tuple[str, ...] = ()
    note: str | None = None


@dataclass(frozen=True, slots=True)
class TaskFieldChange:
    field: str
    value: object


@dataclass(frozen=True, slots=True)
class PatchSpec:
    task_id: str
    reason: str
    payload_hash: str
    changes: tuple[NewFactRevision | TaskFieldChange, ...]
    expected_version: int
    changed_fields: tuple[str, ...]
    preserved_fields: tuple[str, ...] = ()
    idem_key: str | None = None
    origin_utterance: str | None = None

    def __post_init__(self) -> None:
        if not self.changes:
            raise InvalidInput("Patch 必须至少包含一项变更")


@dataclass(frozen=True, slots=True)
class PatchResult:
    patch_id: str
    task_version: int
    applied: tuple[str, ...]
    invalidated_calcs: tuple[str, ...]
    stale_reviews: tuple[str, ...]
    replayed: bool = False


# --------------------------------------------------------------------------- #
# 工具执行
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class ToolExecution:
    exec_id: str
    run_id: str
    task_id: str
    node: str
    tool_id: str
    params_redacted: dict
    started_at: datetime
    ended_at: datetime | None
    status: str
    error_class: str | None = None
    retry_of: str | None = None
    result_ref: str | None = None


def with_supersede(rev: FactRevision, new_revision_no: int) -> FactRevision:
    return replace(rev, revision_no=new_revision_no,
                   revision_id=make_revision_id(rev.fact_id, new_revision_no))
