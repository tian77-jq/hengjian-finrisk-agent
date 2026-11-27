"""第三业务线：产品资料核对与投教（`wealth_edu`）。

它不是"把股票换成基金"的财报核验：理财产品没有报表勾稽，但有一整套
**产品要素 + 适当性**的硬约束。这层只做确定性判定，不调模型。
"""
from __future__ import annotations

from .elements import (ANNUAL_FEE_WARN_PCT, CONTRACT as ELEMENTS_CONTRACT,
                       FEE_FIELDS, OPEN_FREQUENCIES, TYPE_RISK_RANGE,
                       ElementReport, check_benchmark, check_elements, check_fees,
                       check_liquidity, check_type_risk)
from .findings import Finding, blocking, summarize
from .identity import (CONTRACT as IDENTITY_CONTRACT, PRODUCT_TYPES, RISK_RATINGS,
                       ProductIdentity, check_identity, parse_identity)
from .review import BOUNDARY, ProductReview, review
from .suitability import (CONTRACT as SUITABILITY_CONTRACT, LIQUIDITY_NEEDS,
                          TOLERANCES, InvestorProfile, SuitabilityResult, evaluate)

CONTRACT = "wealth-domain-v1"

__all__ = [
    "ANNUAL_FEE_WARN_PCT", "BOUNDARY", "CONTRACT", "ELEMENTS_CONTRACT",
    "FEE_FIELDS", "Finding", "IDENTITY_CONTRACT", "InvestorProfile",
    "LIQUIDITY_NEEDS", "OPEN_FREQUENCIES", "PRODUCT_TYPES", "ProductIdentity",
    "ProductReview", "RISK_RATINGS", "SUITABILITY_CONTRACT", "SuitabilityResult",
    "TOLERANCES", "TYPE_RISK_RANGE", "ElementReport", "blocking",
    "check_benchmark", "check_elements", "check_fees", "check_identity",
    "check_liquidity", "check_type_risk", "evaluate", "parse_identity",
    "review", "summarize",
]
