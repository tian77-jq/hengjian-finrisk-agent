"""业务规则表：任务类型 → 允许的输入、指标、计算规格与状态。

设计约束（ResearchTaskContract.md §业务规则表）：

- **有限显式注册表**：只允许选择本表登记的内容；
  执行请求传来的任意函数名、任意公式、动态 import 或文件路径一律拒绝。
- **状态区分**：任务类型存在（`entry_open`）、接口已实现（`implemented`）、
  支持哪些字段（`supported_metrics`）、模型当前是否可用（`model_available`）、
  真实任务是否已验收（`real_task_accepted`）。不允许用一个布尔值掩盖这些差异。
- `wealth_edu` **不复用财报任务结构**：它没有证券代码、没有报告期、没有
  报表勾稽，靠的是产品要素与适当性。因此它的 `entry_mode="standalone"`：
  有独立的成品入口（`cli wealth-review`、`/wealth`），但**不开放**统一
  `new_task` 入口——那条入口建出来的任务必然带发行人/证券/期间，
  等于用假身份冒充第三类业务。
"""
from __future__ import annotations

from dataclasses import dataclass

from .enums import TaskType
from .errors import InvalidInput


@dataclass(frozen=True)
class TaskProfile:
    task_type: str
    display_name: str
    #: 服务层是否允许创建该类型任务；不代表页面或 CLI 已开放
    entry_open: bool
    #: 服务端接口是否已实现（创建任务、上下文、导入、比较、解释、导出）
    implemented: bool
    #: 允许的研究指标（受控枚举；不从字段后缀猜测）
    supported_metrics: tuple[str, ...]
    #: 允许的计算规格（必须已在 calc.specs 注册）
    calc_specs: tuple[str, ...]
    #: 允许的文档角色（受控枚举，用于研究上下文的报告身份集合）
    document_roles: tuple[str, ...]
    #: 模型链路当前是否可用（按真实证据更新；不可用不阻断本地资料核对）
    model_available: bool
    #: 真实任务是否已验收（只有真实验收证据能把它改成 True）
    real_task_accepted: bool
    #: 未开放/未实现时必须给出的具体原因
    status_note: str
    #: 入口形态：`task` = 可走统一任务接口；`standalone` = 有独立成品入口但
    #: 不走统一任务结构；`closed` = 无入口。三者不能互相冒充。
    entry_mode: str = "task"

    def __post_init__(self) -> None:
        if self.entry_mode not in ("task", "standalone", "closed"):
            raise ValueError(f"entry_mode 非法：{self.entry_mode!r}")
        if self.entry_mode == "standalone" and self.entry_open:
            raise ValueError("standalone 入口不得同时声明 entry_open=True："
                             "那会让统一任务接口建出假身份任务")


TASK_PROFILES: dict[str, TaskProfile] = {
    TaskType.RISK_REVIEW.value: TaskProfile(
        task_type="risk_review",
        display_name="财报核验",
        entry_open=True,
        implemented=True,
        supported_metrics=("revenue",),
        calc_specs=("SPEC-001", "SPEC-002A", "SPEC-002B", "SPEC-003", "SPEC-004",
                    "SPEC-005", "SPEC-006"),
        document_roles=(),
        model_available=True,
        real_task_accepted=False,   # EVAL-037 真实小样停在检查点；真人逐断言 0 条
        status_note="首轮单报告核验；完整业务验收链未通过，逐项人工复核待做",
    ),
    TaskType.INVEST_RESEARCH.value: TaskProfile(
        task_type="invest_research",
        display_name="投研资料核对",
        entry_open=True,
        implemented=True,
        supported_metrics=("revenue_ytd", "net_profit_parent_ytd", "ocf_ytd"),
        calc_specs=("SPEC-004", "SPEC-R01"),   # SPEC-R01：两期直接披露值同比（B3）
        document_roles=("primary_report", "prior_period_report"),
        model_available=False,      # 研究链路的真实模型任务尚未验收（B4/B7）
        real_task_accepted=False,
        status_note="限定两期收入：创建、导入、比较、解释复核及资料包接口已接通；真实人工验收未完成",
    ),
    TaskType.WEALTH_EDU.value: TaskProfile(
        task_type="wealth_edu",
        display_name="产品资料核对与投教",
        # 统一任务接口仍不开放：新任务必然带发行人/证券/期间，那会把第三类
        # 业务伪装成第一类。它有自己的成品入口，见 entry_mode。
        entry_open=False,
        implemented=True,
        supported_metrics=(),          # 它核对的是产品要素，不是财务指标
        calc_specs=(),                 # 它不跑财报计算规格
        document_roles=("product_prospectus",),
        model_available=False,         # 判定全为确定性代码，不需要模型
        real_task_accepted=False,      # 真实产品材料尚未做人工验收
        status_note=("独立成品入口已实现（`cli wealth-review`、`/wealth`、"
                     "`capability.skills` 的 `wf.wealth.review`）：身份校验 + 要素核对 + "
                     "适当性匹配 + 边界说明；**不做**原文逐字比对、不做合规审查、"
                     "真人验收 0 条"),
        entry_mode="standalone",
    ),
}


def get_profile(task_type: str) -> TaskProfile:
    """未知类型在实际服务层拒绝，不默认成 risk_review。"""
    if task_type not in TASK_PROFILES:
        raise InvalidInput(
            f"未知任务类型：{task_type}；已登记类型：{sorted(TASK_PROFILES)}")
    return TASK_PROFILES[task_type]


def require_open_entry(task_type: str) -> TaskProfile:
    profile = get_profile(task_type)
    if not profile.entry_open:
        raise InvalidInput(
            f"任务类型 {task_type} 的成品入口未开放：{profile.status_note}")
    return profile
