"""第三业务线的一次完整核对：身份 + 要素 + 适当性 + 边界说明。

产物是**四段式**，不允许压成一个"通过/不通过"：

1. `identity`：产品是谁（代码、全称、发行人、类型、等级、成立日）
2. `elements`：材料内部有没有自相矛盾
3. `suitability`：这个人能不能承受这个等级
4. `boundary`：这次核对**没有**覆盖什么

`verdict` 只有三种，且顺序固定：任一 `block` → `blocked`；信息不足 →
`needs_info`；否则 `passed`。`passed` 的含义被刻意收窄为"要素自洽 + 适当性
匹配"，它**不是**合规审查通过，也**不是**"这个产品可以买"。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from .elements import ElementReport, check_elements
from .findings import blocking
from .identity import ProductIdentity, check_identity, parse_identity
from .suitability import SuitabilityResult, evaluate

CONTRACT = "wealth-product-review-v1"

VERDICTS = ("blocked", "needs_info", "passed")

#: 固定边界说明。换措辞要同步改测试，避免"说法漂移"。
BOUNDARY: tuple[str, ...] = (
    "只判断产品要素是否自洽、适当性硬约束是否满足；不是合规审查，也不评价产品优劣",
    "费率与基准取自输入的要素表，未与说明书原文逐字比对（原文比对属投研核对链路）",
    "适当性结论不替代销售机构的正式适当性流程，也不构成任何购买建议",
    "不预测收益、不做业绩排名；材料里出现承诺性表述会被判为缺陷而不是采纳",
)


@dataclass(frozen=True, slots=True)
class ProductReview:
    verdict: str
    identity: ProductIdentity
    identity_findings: tuple
    elements: ElementReport
    suitability: SuitabilityResult
    boundary: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.verdict not in VERDICTS:
            raise ValueError(f"verdict 必须是 {VERDICTS} 之一")

    @property
    def passed(self) -> bool:
        return self.verdict == "passed"

    def all_findings(self) -> tuple:
        return tuple(self.identity_findings) + tuple(self.elements.findings)

    def as_dict(self) -> dict:
        findings = self.all_findings()
        return {
            "contract": CONTRACT,
            "verdict": self.verdict,
            "identity": self.identity.as_dict(),
            "identity_findings": [f.as_dict() for f in self.identity_findings],
            "elements": self.elements.as_dict(),
            "suitability": self.suitability.as_dict(),
            "summary": {
                "block": sum(1 for f in findings if f.level == "block"),
                "warn": sum(1 for f in findings if f.level == "warn"),
                "info": sum(1 for f in findings if f.level == "info"),
            },
            "boundary": list(self.boundary),
        }

    def headline(self) -> str:
        labels = {"blocked": "不能出核对结论", "needs_info": "信息不足，暂不下结论",
                  "passed": "要素自洽且适当性匹配"}
        return f"{self.identity.full_name or self.identity.product_code}：{labels[self.verdict]}"


def review(product: Mapping[str, object],
           investor: Mapping[str, object] | None = None) -> ProductReview:
    """一次核对。输入是要素表式 dict，**不读库、不调模型、不发外网**。"""
    ident = parse_identity(product)
    ident_findings = tuple(check_identity(ident))
    elements = check_elements(product)
    suitability = evaluate(risk_rating=ident.risk_rating, investor=investor,
                           lockup_days=product.get("lockup_days"))

    if blocking(ident_findings) or elements.blocked or suitability.verdict == "mismatch":
        verdict = "blocked"
    elif suitability.verdict == "insufficient":
        verdict = "needs_info"
    else:
        verdict = "passed"
    return ProductReview(verdict=verdict, identity=ident,
                         identity_findings=ident_findings, elements=elements,
                         suitability=suitability, boundary=BOUNDARY)
