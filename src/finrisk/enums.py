"""枚举：所有状态都有显式取值，禁止默认值兜底（F08 失败不冒充成功）。"""
from __future__ import annotations

from enum import StrEnum


class TaskType(StrEnum):
    RISK_REVIEW = "risk_review"
    INVEST_RESEARCH = "invest_research"   # 第 2 类投研（本轮最小范围，见 task_profiles.py 与 ResearchTaskContract.md）
    WEALTH_EDU = "wealth_edu"             # 第 3 类：产品要素与适当性；独立入口，不复用财报任务结构


class TaskState(StrEnum):
    CREATED = "created"
    IN_PROGRESS = "in_progress"
    AWAITING_REVIEW = "awaiting_review"
    REVIEWED = "reviewed"
    EXPORTED = "exported"
    CANCELED = "canceled"
    FAILED = "failed"


class RunStatus(StrEnum):
    RUNNING = "running"
    COMMITTED = "committed"
    CANCELED = "canceled"
    FAILED = "failed"


class ReportType(StrEnum):
    ANNUAL = "annual"
    SEMI = "semi"
    Q1 = "q1"
    Q3 = "q3"


class PeriodType(StrEnum):
    INSTANT = "instant"          # 时点（期末余额）
    DURATION_YTD = "duration_ytd"  # 期间累计（年初至期末）
    DURATION_Q = "duration_q"      # 单季


class Basis(StrEnum):
    CONSOLIDATED = "consolidated"
    PARENT = "parent"


class Adjustment(StrEnum):
    BEFORE = "before"
    AFTER = "after"
    NOT_APPLICABLE = "na"


class UnitCode(StrEnum):
    CNY = "CNY"
    CNY_THOUSAND = "CNY_THOUSAND"
    CNY_MM = "CNY_MM"
    CNY_100MM = "CNY_100MM"
    CNY_PER_SHARE = "CNY_PER_SHARE"
    PCT = "PCT"
    PP = "PP"
    TIMES = "TIMES"


MONEY_UNITS = frozenset({UnitCode.CNY, UnitCode.CNY_THOUSAND, UnitCode.CNY_MM, UnitCode.CNY_100MM})
RATIO_UNITS = frozenset({UnitCode.PCT, UnitCode.PP, UnitCode.TIMES})


class FactOrigin(StrEnum):
    DISCLOSURE = "disclosure"          # 原文抽取
    RE_EXTRACT = "re_extract"          # 新文档版本重抽
    MANUAL_CORRECTION = "manual_correction"  # 人工纠正
    MANUAL_OVERRIDE = "manual_override"      # 人工覆盖（不引用原文）


class FactStatus(StrEnum):
    ACTIVE = "active"
    SUPERSEDED = "superseded"
    REJECTED = "rejected"


class Confirmation(StrEnum):
    UNCONFIRMED = "unconfirmed"
    AMBIGUOUS = "ambiguous"
    CONFIRMED_RULE = "confirmed_rule"
    CONFIRMED_HUMAN = "confirmed_human"


class CalcStatus(StrEnum):
    APPLIED = "applied"
    SKIPPED = "skipped"
    NOT_SUPPORTED = "not_supported"
    BLOCKED = "blocked"
    FAILED = "failed"


class CalcReason(StrEnum):
    ZERO_DENOMINATOR = "zero_denominator"
    NEGATIVE_BASE = "negative_base"
    MISSING_INPUT = "missing_input"
    INCOMPARABLE = "incomparable"
    UNIT_MISMATCH = "unit_mismatch"
    CURRENCY_MISMATCH = "currency_mismatch"
    PERIOD_MISMATCH = "period_mismatch"
    ENTITY_MISMATCH = "entity_mismatch"
    INSUFFICIENT_SAMPLE = "insufficient_sample"
    OUT_OF_SCOPE = "out_of_scope"
    TOLERANCE_UNDEFINED = "tolerance_undefined"
    CONSISTENCY = "consistency"


class GrowthComparison(StrEnum):
    SAME_PERIOD_LAST_YEAR = "same_period_last_year"   # 同比
    VS_YEAR_BEGIN = "vs_year_begin"                   # 较年初
    QOQ = "qoq"                                       # 环比（Phase 1 未实现计算）


class SupportStatus(StrEnum):
    SUPPORTED = "supported"
    PARTIAL = "partial"
    UNSUPPORTED = "unsupported"
    NO_EVIDENCE = "no_evidence"


class SupportDimension(StrEnum):
    ENTITY = "entity"
    FIELD = "field"
    VALUE = "value"
    UNIT = "unit"
    PERIOD = "period"
    SCOPE = "scope"
    NEGATION = "negation"
    VERSION = "version"


class ReviewState(StrEnum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    QUESTIONED = "questioned"
    REJECTED = "rejected"
    STALE = "stale"


class ReviewDecision(StrEnum):
    ACCEPT = "accept"
    QUESTION = "question"
    REJECT = "reject"


class ReviewSource(StrEnum):
    """复核事件的来源。**只有 HUMAN 能构成正式人工复核资格。**

    - HUMAN：本地入口里明确的人工操作（reviewer 只是审计标签，不做身份认证）；
    - TEST：自动化脚本驱动的状态机验证，必须显式标注为测试事件；
    - RULE：规则/阈值自动判定，如 Phase 2A 的 `rule:phase2a`；
    - SYSTEM：迁移或维护写入，来源不明确定；
    - UNKNOWN：旧库未标注来源的存量事件（保守处理，不予放行）。
    """

    HUMAN = "human"
    TEST = "test"
    RULE = "rule"
    SYSTEM = "system"
    UNKNOWN = "unknown"


class RevisionKind(StrEnum):
    """人工修改的三种语义，不能互相冒称。"""

    CORRECTION = "correction"    # 修正解析错误：值仍应忠于已定位原文
    ASSUMPTION = "assumption"    # 分析假设：独立记录，不覆盖披露事实
    OVERRIDE = "override"        # 其他人工覆盖：明确标记，不得冒称原文值


class ExportKind(StrEnum):
    DRAFT = "draft"      # 诊断草稿：可含待复核/失败/缺口，非正式
    FORMAL = "formal"    # 正式核验报告：只含通过统一门禁的结论


class SnapshotStatus(StrEnum):
    PREPARED = "prepared"        # 已冻结，未落文件
    PUBLISHED = "published"      # 已落文件且提交时校验通过
    CONFLICT = "conflict"        # 提交前发现状态变化，拒绝发布
    SUPERSEDED = "superseded"    # 当前状态已不再支持该快照（历史产物）


class WorkspaceMode(StrEnum):
    """工作区/运行模式：决定"什么能构成正式发布的复核资格"。

    模式由受控启动配置在**建库时**写入 `workspace_meta`，之后只读；
    不接受某次请求用参数临时切换。
    """

    NORMAL = "normal"    # 正常工作区：正式报告只认当前有效的**人工**复核
    DRILL = "drill"      # 测试/演练工作区：允许脚本模拟人审，产物标为演练样例


class ReportQualification(StrEnum):
    """产物资格：草稿、正式核验报告、演练样例，三者不互相冒充。"""

    DRAFT = "draft"
    FORMAL = "formal"
    DRILL = "drill"


class ExecutionStatus(StrEnum):
    OK = "ok"
    FAILED = "failed"
    TIMEOUT = "timeout"
    SKIPPED = "skipped"
    UNAUTHORIZED = "unauthorized"
    NOT_INVOKED = "not_invoked"   # 模型未调用，不得计入模型成绩


class ModelMode(StrEnum):
    NONE = "none"           # Phase 1 恒为该值
    STUB = "stub"
    MANUAL_SESSION = "manual_session"
    REAL = "real"


class FileState(StrEnum):
    STAGED = "staged"
    PREPARED = "prepared"
    PUBLISHED = "published"
    FAILED = "failed"
    MISSING = "missing"


class ClaimType(StrEnum):
    NUMERIC = "numeric"
    CONSISTENCY = "consistency"
    QUALITATIVE = "qualitative"


class RefKind(StrEnum):
    FACT = "fact"
    CALC = "calc"
    EVIDENCE = "evidence"
    DOCUMENT = "document"
