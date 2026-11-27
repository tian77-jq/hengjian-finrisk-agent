"""产品要素核对：同一份材料里的几项内容是否自相矛盾。

它判的不是"这个产品好不好"，而是**材料自己能不能对上自己**：

- 类型与风险等级是否矛盾（货币市场型写 R4，几乎一定是抄错了）
- 费率是否齐全、量级是否合理（把 ‰ 填成 % 会把费率放大十倍）
- 业绩比较基准是否真的写成了基准（写成"预期收益 5%"就是把承诺当基准）
- 开放频率与锁定期是否打架（每日开放却锁 90 天）

**不判对错的地方也要说清楚**：费率高低本身不是缺陷，只在越过量级阈值时提示，
因为"贵"是商业判断，不是核对结论。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from .findings import Finding
from .identity import PRODUCT_TYPES, RISK_RATINGS

CONTRACT = "wealth-elements-v1"

#: 类型 → 允许的风险等级。区间来自产品分类的通行做法，**是登记表不是推理**。
TYPE_RISK_RANGE: dict[str, tuple[str, ...]] = {
    "money_market": ("R1",),
    "bond": ("R1", "R2", "R3"),
    "fixed_income_plus": ("R2", "R3"),
    "mixed": ("R2", "R3", "R4"),
    "equity": ("R3", "R4", "R5"),
    "index": ("R3", "R4", "R5"),
    "qdii": ("R3", "R4", "R5"),
    "reits": ("R3", "R4", "R5"),
    "structured": ("R3", "R4", "R5"),
}

#: 费用项 → 中文名。缺管理费视为未披露。
FEE_FIELDS: dict[str, str] = {
    "subscription_fee": "认购/申购费",
    "management_fee": "管理费",
    "custody_fee": "托管费",
    "service_fee": "销售服务费",
    "redemption_fee": "赎回费",
}
#: 年化持续费率（管理 + 托管 + 销售服务）超过此值只提示，不判缺陷。
ANNUAL_FEE_WARN_PCT = 3.0
#: 任一项费率超过此值，几乎一定是单位填错（‰ 当成了 %）。
FEE_MAGNITUDE_PCT = 10.0

OPEN_FREQUENCIES: dict[str, str] = {
    "daily": "每个开放日",
    "weekly": "每周",
    "monthly": "每月",
    "quarterly": "每季",
    "annual": "每年",
    "closed": "封闭运作",
}

#: 基准里出现这些词，说明写的是"预期收益/承诺"，不是比较基准。
_PROMISE_WORDS = ("预期收益", "预计收益", "保证收益", "保本", "承诺收益", "固定收益")


def _num(raw: object) -> float | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    try:
        return float(str(raw).strip().rstrip("%"))
    except ValueError:
        return None


def check_fees(fees: Mapping[str, object] | None) -> list[Finding]:
    """费率核对。缺项按"未披露"处理，不按 0 处理——0 和没说不是一回事。"""
    if not fees:
        return [Finding("elements.fees.missing", "block", "fees",
                        "没有费率要素：费用是产品的核心条款，缺了不能出核对结论")]
    out: list[Finding] = []
    values: dict[str, float] = {}
    for key, label in FEE_FIELDS.items():
        if key not in fees:
            if key == "management_fee":
                out.append(Finding("elements.fees.management_missing", "block", "fees.management_fee",
                                   "管理费未披露：这是必披露项，不能留空"))
            elif key in ("custody_fee",):
                out.append(Finding("elements.fees.custody_missing", "warn", "fees.custody_fee",
                                   "托管费未披露：若产品无托管人应显式写明「无托管」"))
            continue
        value = _num(fees.get(key))
        if value is None:
            out.append(Finding("elements.fees.not_a_number", "block", f"fees.{key}",
                               f"{label}「{fees.get(key)}」不是数字（百分比请填数值，如 1.5）"))
            continue
        values[key] = value
        if value < 0:
            out.append(Finding("elements.fees.negative", "block", f"fees.{key}",
                               f"{label}为负值 {value}，费率不能为负"))
        elif value > FEE_MAGNITUDE_PCT:
            out.append(Finding("elements.fees.magnitude", "block", f"fees.{key}",
                               f"{label}为 {value}%，量级异常：常见错误是把 ‰ 填成 %"))
        elif value == 0:
            out.append(Finding("elements.fees.zero", "info", f"fees.{key}",
                               f"{label}为 0，需确认是「免收」而不是「未填」"))

    annual = sum(values.get(k, 0.0) for k in ("management_fee", "custody_fee", "service_fee"))
    if annual > ANNUAL_FEE_WARN_PCT:
        out.append(Finding("elements.fees.annual_high", "warn", "fees",
                           f"年化持续费率合计 {annual:.2f}%，高于常见区间；"
                           "这是提示不是缺陷，费用高低属商业判断"))
    return out


def check_benchmark(benchmark: object) -> list[Finding]:
    """业绩比较基准：必须是一把"尺子"，不能是一句承诺。"""
    text = "" if benchmark is None else str(benchmark).strip()
    if not text:
        return [Finding("elements.benchmark.missing", "block", "benchmark",
                        "业绩比较基准为空：若产品确实不设基准，应显式写「无业绩比较基准」")]
    if text in ("无", "无业绩比较基准", "不设基准"):
        return [Finding("elements.benchmark.none", "info", "benchmark",
                        "产品明确不设业绩比较基准；后续任何「跑赢基准」的说法都不成立")]
    hits = [w for w in _PROMISE_WORDS if w in text]
    if hits:
        return [Finding("elements.benchmark.promise", "block", "benchmark",
                        f"基准表述含「{'、'.join(hits)}」，这是收益承诺不是比较基准；"
                        "承诺性表述不得进入核对结论")]
    return []


def check_type_risk(product_type: str, risk_rating: str) -> list[Finding]:
    """类型与风险等级的矛盾判定。两者都在受控枚举内才比较。"""
    if product_type not in PRODUCT_TYPES or risk_rating not in RISK_RATINGS:
        return []          # 枚举外的问题由 identity 层报，这里不重复
    allowed = TYPE_RISK_RANGE[product_type]
    if risk_rating in allowed:
        return []
    return [Finding("elements.type_risk.conflict", "block", "risk_rating",
                    f"{PRODUCT_TYPES[product_type]}通常对应 {'/'.join(allowed)}，"
                    f"材料写的是 {risk_rating}；类型与风险等级矛盾，须以登记文件为准修正")]


def check_liquidity(open_frequency: object, lockup_days: object) -> list[Finding]:
    """开放频率与锁定期的一致性。"""
    freq = "" if open_frequency is None else str(open_frequency).strip()
    out: list[Finding] = []
    if freq not in OPEN_FREQUENCIES:
        out.append(Finding("elements.liquidity.frequency_unknown", "block", "open_frequency",
                           f"开放频率「{freq or '（空）'}」不在登记范围内："
                           f"{sorted(OPEN_FREQUENCIES)}"))
        return out
    raw = lockup_days
    if raw is None or raw == "":
        out.append(Finding("elements.liquidity.lockup_missing", "warn", "lockup_days",
                           "锁定期未填：按 0 天出结论会把「锁 90 天」的产品说成随时可赎"))
        return out
    try:
        days = int(raw)
    except (TypeError, ValueError):
        out.append(Finding("elements.liquidity.lockup_not_int", "block", "lockup_days",
                           f"锁定期「{raw}」不是整数天数"))
        return out
    if days < 0:
        out.append(Finding("elements.liquidity.lockup_negative", "block", "lockup_days",
                           f"锁定期为负值 {days} 天"))
        return out
    if freq == "daily" and days > 0:
        out.append(Finding("elements.liquidity.daily_but_locked", "block", "lockup_days",
                           f"开放频率写「每个开放日」，却设 {days} 天锁定期，两者矛盾"))
    if freq == "closed" and days == 0:
        out.append(Finding("elements.liquidity.closed_no_lockup", "warn", "lockup_days",
                           "封闭运作却未写锁定期：封闭期的起止必须能从材料里读到"))
    if freq != "daily" and days > 365:
        out.append(Finding("elements.liquidity.long_lockup", "warn", "lockup_days",
                           f"锁定期 {days} 天超过一年，流动性影响须在结论旁明示"))
    return out


@dataclass(frozen=True, slots=True)
class ElementReport:
    findings: tuple[Finding, ...]
    checked: tuple[str, ...]

    @property
    def blocked(self) -> bool:
        return any(f.level == "block" for f in self.findings)

    def as_dict(self) -> dict:
        return {"blocked": self.blocked, "checked": list(self.checked),
                "findings": [f.as_dict() for f in self.findings]}


def check_elements(product: Mapping[str, object]) -> ElementReport:
    """把四类要素检查合并成一次报告；顺序固定，便于比对两轮结果。"""
    findings: list[Finding] = []
    checked: list[str] = []

    findings.extend(check_type_risk(str(product.get("product_type") or ""),
                                    str(product.get("risk_rating") or "").upper()))
    checked.append("type_risk")

    findings.extend(check_fees(product.get("fees")))            # type: ignore[arg-type]
    checked.append("fees")

    findings.extend(check_benchmark(product.get("benchmark")))
    checked.append("benchmark")

    findings.extend(check_liquidity(product.get("open_frequency"),
                                    product.get("lockup_days")))
    checked.append("liquidity")
    return ElementReport(findings=tuple(findings), checked=tuple(checked))
