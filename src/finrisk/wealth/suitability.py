"""适当性匹配：只回答「这个风险等级的产品，这个人能不能承受」。

**它不给建议。** 输出里没有"推荐"「适合购买」「建议配置」这类词，因为产品一旦
说出这句话，就从"核对工具"变成了"销售环节"，责任性质完全不同。这里只给三种
状态：

- `matched`：承受能力不低于产品风险等级，且流动性与期限不冲突
- `mismatch`：任一条硬约束不满足（不是"建议谨慎"，是"不匹配"）
- `insufficient`：关键字段缺失，**不猜默认值**，直接把缺口列出来

为什么 `insufficient` 不能默认成 `matched`：默认放行等于用"没填"换"通过"，
这正是适当性管理里最危险的失效方式。
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Mapping

from .findings import Finding

CONTRACT = "wealth-suitability-v1"

#: 投资者风险承受能力，数字越大越能承受。
TOLERANCES: tuple[str, ...] = ("C1", "C2", "C3", "C4", "C5")
#: 流动性需求：high 表示短期内可能要用这笔钱。
LIQUIDITY_NEEDS: tuple[str, ...] = ("low", "medium", "high")

VERDICTS = ("matched", "mismatch", "insufficient")


def _rating_no(rating: str) -> int | None:
    if rating and rating[0] in ("R", "C") and rating[1:].isdigit():
        n = int(rating[1:])
        return n if 1 <= n <= 5 else None
    return None


@dataclass(frozen=True, slots=True)
class InvestorProfile:
    tolerance: str
    horizon_years: float
    liquidity_need: str
    experience_years: float = 0.0

    def as_dict(self) -> dict:
        return {"tolerance": self.tolerance, "horizon_years": self.horizon_years,
                "liquidity_need": self.liquidity_need,
                "experience_years": self.experience_years}


@dataclass(frozen=True, slots=True)
class SuitabilityResult:
    verdict: str
    product_rating: str
    tolerance: str
    reasons: tuple[Finding, ...]
    gaps: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.verdict not in VERDICTS:
            raise ValueError(f"verdict 必须是 {VERDICTS} 之一")

    @property
    def ok(self) -> bool:
        return self.verdict == "matched"

    def as_dict(self) -> dict:
        return {"verdict": self.verdict, "product_rating": self.product_rating,
                "tolerance": self.tolerance, "ok": self.ok,
                "reasons": [f.as_dict() for f in self.reasons],
                "gaps": list(self.gaps)}

    def one_line(self) -> str:
        """给界面用的一句话结论。**不含推荐语**，测试对此有反向断言。"""
        if self.verdict == "matched":
            return (f"承受能力 {self.tolerance} 不低于产品风险等级 {self.product_rating}，"
                    "硬约束未发现冲突")
        if self.verdict == "mismatch":
            return f"不匹配：{self.reasons[0].message}" if self.reasons else "不匹配"
        return "无法判断：" + "、".join(self.gaps)


def evaluate(*, risk_rating: str, investor: Mapping[str, object] | None,
             lockup_days: object = 0) -> SuitabilityResult:
    """一次适当性判断。`investor=None` 走 `insufficient`，不套默认画像。"""
    rating = (risk_rating or "").strip().upper()
    rating_no = _rating_no(rating)

    gaps: list[str] = []
    if investor is None:
        gaps.append("未提供投资者信息")
        return SuitabilityResult("insufficient", rating, "", (), tuple(gaps))

    tolerance = str(investor.get("tolerance") or "").strip().upper()
    if tolerance not in TOLERANCES:
        gaps.append(f"风险承受能力「{tolerance or '（空）'}」不在 C1–C5 内")

    horizon_raw = investor.get("horizon_years")
    horizon: float | None = None
    if horizon_raw is None or horizon_raw == "":
        gaps.append("投资期限未填")
    else:
        try:
            horizon = float(horizon_raw)          # type: ignore[arg-type]
        except (TypeError, ValueError):
            gaps.append(f"投资期限「{horizon_raw}」不是数字")
        else:
            if not isfinite(horizon) or horizon <= 0:
                gaps.append(f"投资期限 {horizon} 年不是正数")
                horizon = None

    need = str(investor.get("liquidity_need") or "").strip().lower()
    if need not in LIQUIDITY_NEEDS:
        gaps.append("请提供流动性需求（低、中、高）")

    if rating_no is None:
        gaps.append(f"产品风险等级「{rating or '（空）'}」不是 R1–R5")

    tolerance_no = _rating_no(tolerance) if tolerance in TOLERANCES else None

    reasons: list[Finding] = []
    try:
        lockup = int(lockup_days) if lockup_days not in (None, "") else 0
    except (TypeError, ValueError):
        lockup = 0

    if rating_no is not None and tolerance_no is not None and rating_no > tolerance_no:
        reasons.append(Finding(
            "suitability.rating_exceeds", "block", "risk_rating",
            f"产品风险等级 {rating} 高于投资者承受能力 {tolerance}"))
    if rating_no is not None and rating_no >= 4:
        if horizon is not None and horizon < 1:
            reasons.append(Finding(
                "suitability.horizon_short", "block", "horizon_years",
                f"投资期限 {horizon:g} 年短于高风险产品的波动周期，"
                f"期限与 {rating} 级产品不匹配"))
        experience = investor.get("experience_years")
        try:
            experience_no = float(experience) if experience not in (None, "") else None
        except (TypeError, ValueError):
            experience_no = None
        if experience_no is None or not isfinite(experience_no) or experience_no < 0:
            gaps.append("高风险产品核对所需的投资经验年限缺失或无效")
        elif experience_no < 1:
            reasons.append(Finding(
                "suitability.experience_thin", "block", "experience_years",
                f"投资经验不足 1 年，却匹配 {rating} 级产品，属超风险承受范围"))
    if need == "high" and lockup > 30:
        reasons.append(Finding(
            "suitability.liquidity_conflict", "block", "lockup_days",
            f"流动性需求为高，但产品锁定期 {lockup} 天，资金可能取不出来"))

    verdict = "mismatch" if any(r.level == "block" for r in reasons) else ("insufficient" if gaps else "matched")
    return SuitabilityResult(verdict, rating, tolerance, tuple(reasons), tuple(gaps))
