"""投研上下文契约：报告身份、研究上下文、比较关系（ResearchTaskContract.md）。

约束：

- `ReportIdentity` 表达「一份文件自己的主体/类型/报告期」；文件哈希只证明字节身份，
  文件名和用户选择只提供候选信息。确认状态单独记录（pending/ambiguous/confirmed_*），
  未确认的身份可以保存，但不得作为有效登记参与比较（保存 ≠ 使用）。
- `ResearchContext` 版本化：每次更新产生新版本，旧版本保留可回读；
  引用由服务端解析，跨任务、错主体、未知修订或不可用事实不得进入比较。
- `ResearchPair` 是「本期/基期的事实修订引用 + 比较关系」；现有 `ComparisonBasis`
  的三列时点比较语义保持不变，两期研究关系不塞进它的 change_column。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from .errors import InvalidInput

#: 报告身份确认状态（与事实确认状态分开：身份是「这份文件是什么」的判定）
IDENTITY_STATUSES = ("pending", "ambiguous", "confirmed_rule", "confirmed_human")

#: 比较关系受控枚举
PAIR_RELATIONS = ("same_period_last_year", "instant_vs_year_begin", "restatement_check")

#: 可比性判定
COMPARABILITY = ("comparable", "incomparable", "pending")

_REPORT_TYPES = ("annual", "semi", "q1", "q3")


@dataclass(frozen=True)
class ReportIdentity:
    issuer_id: str
    listing_id: str
    report_type: str
    period_start: date
    period_end: date
    #: 主体/报告期的真实来源定位（如「封面第1页」「合并利润表表头」），不用文件哈希顶替
    source_identity_refs: tuple[str, ...]
    status: str = "pending"
    confirmed_by: str | None = None

    def __post_init__(self) -> None:
        if not self.issuer_id or not self.listing_id:
            raise InvalidInput("报告身份必须有发行人与上市标的")
        if self.report_type not in _REPORT_TYPES:
            raise InvalidInput(
                f"未知报告类型：{self.report_type}；可选：{_REPORT_TYPES}")
        if self.period_start > self.period_end:
            raise InvalidInput("报告身份 period_start 晚于 period_end")
        if self.status not in IDENTITY_STATUSES:
            raise InvalidInput(
                f"未知身份确认状态：{self.status}；可选：{IDENTITY_STATUSES}")
        if self.status in ("confirmed_rule", "confirmed_human") and not self.source_identity_refs:
            raise InvalidInput("已确认的报告身份必须保留来源定位（不用文件哈希顶替）")
        if self.status == "confirmed_human" and not self.confirmed_by:
            raise InvalidInput("人工确认的报告身份必须记录确认方式")

    def as_dict(self) -> dict:
        return {
            "issuer_id": self.issuer_id,
            "listing_id": self.listing_id,
            "report_type": self.report_type,
            "period_start": self.period_start.isoformat(),
            "period_end": self.period_end.isoformat(),
            "source_identity_refs": list(self.source_identity_refs),
            "status": self.status,
            "confirmed_by": self.confirmed_by,
        }

    @classmethod
    def from_dict(cls, x: dict) -> "ReportIdentity":
        return cls(
            issuer_id=x["issuer_id"], listing_id=x["listing_id"],
            report_type=x["report_type"],
            period_start=date.fromisoformat(x["period_start"]),
            period_end=date.fromisoformat(x["period_end"]),
            source_identity_refs=tuple(x.get("source_identity_refs", ())),
            status=x.get("status", "pending"),
            confirmed_by=x.get("confirmed_by"),
        )


@dataclass(frozen=True)
class ResearchContext:
    task_id: str
    version: int
    question: str
    issuer_id: str
    report_identities: tuple[ReportIdentity, ...]
    selected_metric_codes: tuple[str, ...]
    data_asof: date

    def __post_init__(self) -> None:
        if not self.task_id.startswith("TSK-"):
            raise InvalidInput("研究上下文必须绑定任务")
        if self.version < 1:
            raise InvalidInput("研究上下文版本从 1 开始")
        if not self.question.strip():
            raise InvalidInput("研究问题不能为空")
        if not self.issuer_id:
            raise InvalidInput("研究上下文必须有发行人")
        issuers = {i.issuer_id for i in self.report_identities}
        if issuers - {self.issuer_id}:
            raise InvalidInput(
                f"报告身份的发行人 {sorted(issuers - {self.issuer_id})}"
                f" 与研究上下文发行人 {self.issuer_id} 不一致")
        if not self.selected_metric_codes:
            raise InvalidInput("研究上下文必须显式选择指标（允许空范围用显式空集语义另行提案）")

    def as_dict(self) -> dict:
        return {
            "task_id": self.task_id,
            "version": self.version,
            "question": self.question,
            "issuer_id": self.issuer_id,
            "report_identities": [i.as_dict() for i in self.report_identities],
            "selected_metric_codes": list(self.selected_metric_codes),
            "data_asof": self.data_asof.isoformat(),
        }

    @classmethod
    def from_dict(cls, x: dict) -> "ResearchContext":
        return cls(
            task_id=x["task_id"], version=x["version"], question=x["question"],
            issuer_id=x["issuer_id"],
            report_identities=tuple(ReportIdentity.from_dict(i)
                                    for i in x["report_identities"]),
            selected_metric_codes=tuple(x["selected_metric_codes"]),
            data_asof=date.fromisoformat(x["data_asof"]),
        )


@dataclass(frozen=True)
class ResearchPair:
    task_id: str
    pair_id: str
    metric_code: str
    relation: str
    #: 服务端解析出的当前期/基期事实引用（FactRef 同形：fact_id + revision_no）
    current_ref: tuple[str, int]
    base_ref: tuple[str, int]
    basis_hash: str
    comparability: str
    reasons: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.task_id.startswith("TSK-"):
            raise InvalidInput("比较关系必须绑定任务")
        if self.relation not in PAIR_RELATIONS:
            raise InvalidInput(f"未知比较关系：{self.relation}；可选：{PAIR_RELATIONS}")
        if self.comparability not in COMPARABILITY:
            raise InvalidInput(f"未知可比性判定：{self.comparability}；可选：{COMPARABILITY}")
        for label, ref in (("本期", self.current_ref), ("基期", self.base_ref)):
            if not (isinstance(ref, tuple) and len(ref) == 2
                    and isinstance(ref[0], str) and isinstance(ref[1], int) and ref[1] >= 1):
                raise InvalidInput(f"{label}引用必须是 (fact_id, revision_no)")
