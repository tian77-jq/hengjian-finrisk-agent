"""领域层错误。全部为显式异常，不用 assert 承担业务判定。"""
from __future__ import annotations


class FinRiskError(Exception):
    """所有领域错误的基类。"""


# ---- 输入/身份 -------------------------------------------------------------
class InvalidInput(FinRiskError):
    pass


class AssertionReviewUnavailable(InvalidInput):
    """Public, stable failure for absent or damaged assertion review material."""

    code = "assertion_review_unavailable"

    def __init__(self):
        super().__init__("逐断言审阅材料缺失或损坏，不能接受草稿；请重新生成。")


class AmbiguousIssuer(InvalidInput):
    pass


class ListingMismatch(InvalidInput):
    pass


class EntityMismatch(FinRiskError):
    """主体（合并/母公司/子公司）不一致，禁止混用。"""


class TaskIsolationViolation(FinRiskError):
    """跨任务读取；首版单用户本地，仍强制按 task_id 隔离。"""


# ---- 计算入口 -------------------------------------------------------------
class FactNotUsable(InvalidInput):
    """事实不满足"可用于计算"的门禁（未确认/缺证据/被拒绝/推导值等）。"""

    def __init__(self, fact_id: str, reasons):
        self.fact_id = fact_id
        self.reasons = tuple(reasons)
        super().__init__(f"事实 {fact_id} 不可用于计算：{'、'.join(self.reasons) or '未说明'}")


class StaleRevision(InvalidInput):
    """引用的不是当前有效修订；历史复算必须走 run_calc_historical。"""


class UnknownRole(InvalidInput):
    """计算规格没有这个输入角色，或缺少必需角色。"""


class CalcNotUsable(InvalidInput):
    """被引用的计算不可作为输入（非 applied / 已失效 / 历史快照）。"""


class SnapshotIncomplete(FinRiskError):
    """旧版数据库里的计算输入快照缺口径列，不能当完整快照解释。"""



# ---- 数值 -----------------------------------------------------------------
class NumberParseError(FinRiskError):
    pass


class EmptyNumber(NumberParseError):
    pass


class MissingValue(NumberParseError):
    """原文标记为『不适用』『—』等缺失值。"""


class AmbiguousNumber(NumberParseError):
    """无法唯一还原的断列数字，禁止猜测。"""


class UnsupportedNumberForm(NumberParseError):
    pass


class UnitMismatch(FinRiskError):
    pass


class CurrencyMismatch(FinRiskError):
    pass


class PeriodMismatch(FinRiskError):
    pass


# ---- 事务 -----------------------------------------------------------------
class VersionConflict(FinRiskError):
    pass


class ScopeViolation(FinRiskError):
    pass


class IdempotencyConflict(FinRiskError):
    pass


class RunCanceled(FinRiskError):
    pass


class StateUnknown(FinRiskError):
    pass


# ---- 文件 -----------------------------------------------------------------
class HashMismatch(FinRiskError):
    pass


class FileMissing(FinRiskError):
    pass


class InjectedCrash(FinRiskError):
    """仅测试使用：在指定步骤模拟进程中断。"""


# ---- 门禁 -----------------------------------------------------------------
class UnsourcedNumber(FinRiskError):
    pass


class ExportBlocked(FinRiskError):
    def __init__(self, reasons: list[str]):
        self.reasons = list(reasons)
        super().__init__("; ".join(self.reasons))


class BasisConflict(FinRiskError):
    """复核提交时依据已变化：用户看到的版本不是当前版本。

    服务端不接受、不替用户重审，也不把决定记到没看过的内容上。
    """


class NotHumanReview(FinRiskError):
    """试图用规则/测试/来源不明的事件充当正式人工复核。"""


class WorkspaceModeMismatch(FinRiskError):
    """工作区模式在库创建时确定，不接受某次请求临时切换。"""


class OriginRejected(FinRiskError):
    """本地接口收到来源不明或缺少会话令牌的写请求。"""


class PreviewRequired(InvalidInput):
    """交互导出必须带上"用户实际看过的那次预览"。

    缺失、空白或格式不合法的预览摘要/版本一律拒绝：**不**替用户用当前最新状态
    补一次"等同于确认"的导出。这是入口约束，不是可以关闭的开关。
    """


class PreviewInvalid(PreviewRequired):
    """预览摘要或版本格式不合法（不是 64 位十六进制 / 不是正整数版本号）。"""


class ExportConflict(FinRiskError):
    """导出的准备与提交之间任务状态发生变化，禁止把旧内容挂新版本。"""

    def __init__(self, snapshot_id: str, detail: str):
        self.snapshot_id = snapshot_id
        self.detail = detail
        super().__init__(f"快照 {snapshot_id} 提交失败：{detail}")
