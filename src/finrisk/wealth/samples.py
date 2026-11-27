"""内置样例：只用于把入口跑通与做回归，**不是真实产品数据**。

页面上必须标明这一点；把它当客户案例是口径事故。
"""
from __future__ import annotations

CONTRACT = "wealth-samples-v1"

NOTE = "内置样例，用于演示与回归，不代表任何真实产品，不是客户案例"

SAMPLE_PRODUCT: dict = {
    "product_code": "WP-2026-001",
    "full_name": "衡鉴稳健增利债券型证券投资基金",
    "issuer": "示例基金管理有限公司",
    "product_type": "bond",
    "risk_rating": "R2",
    "inception_date": "2021-03-15",
    "currency": "CNY",
    "fees": {"subscription_fee": 0.8, "management_fee": 0.6,
             "custody_fee": 0.15, "service_fee": 0.2, "redemption_fee": 0.5},
    "benchmark": "中债综合全价（总值）指数收益率×90% + 一年期定存利率×10%",
    "open_frequency": "daily",
    "lockup_days": 0,
}

SAMPLE_INVESTOR: dict = {
    "tolerance": "C3",
    "horizon_years": 2,
    "liquidity_need": "low",
    "experience_years": 3,
}

#: 故意做坏的一份：用来演示"挡住"而不是"放过"。
BROKEN_PRODUCT: dict = {
    "product_code": "601328",                 # 六位数字 = 证券代码同形
    "full_name": "某某增利",
    "issuer": "未知",
    "product_type": "bond",
    "risk_rating": "R4",                      # 与债券型矛盾
    "inception_date": "2099-12-31",           # 哨兵日期
    "currency": "CNY",
    "fees": {"management_fee": -1.0, "custody_fee": 15.0},
    "benchmark": "预期收益 5%",                # 承诺冒充基准
    "open_frequency": "daily",
    "lockup_days": 90,                        # 每日开放却锁 90 天
}
