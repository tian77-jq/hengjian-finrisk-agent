"""第三业务线的身份层：理财产品不是证券，不能借用财报任务的身份结构。

为什么必须单独一层
------------------
任务书写明第 3 类业务「不允许以假股票代码、空发行人或哨兵日期复用财报任务
结构」。这句话翻译成代码就是四条硬约束：

1. **产品代码不能是证券代码的形态**。六位纯数字在 A 股是股票代码；如果拿它
   当产品代码，下游"按代码查行情"就会误命中一只股票。
2. **发行人不能为空，也不能是占位词**（'未知' / '待定' / 'N/A'）。空发行人
   会让"谁卖的这个产品"变成一句空话。
3. **成立日不能是哨兵值**。`1900-01-01`、`2099-12-31` 这类值在真实数据里
   几乎只代表"没填"，它会让"存续年限"算出荒唐结果。
4. **风险等级必须是 R1–R5**，不接受 '中低风险' 这类自由文本——自由文本无法
   与投资者承受能力做比较，比较不了就没法做适当性判断。

这四条都是**拒绝**，不是"提示后继续"。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Mapping

from .findings import Finding

CONTRACT = "wealth-identity-v1"

#: 产品类型：受控枚举。新增类型必须同时补 `elements.py` 的风险区间。
PRODUCT_TYPES: dict[str, str] = {
    "money_market": "货币市场型",
    "bond": "债券型",
    "fixed_income_plus": "固收+",
    "mixed": "混合型",
    "equity": "权益型",
    "index": "指数型",
    "qdii": "跨境（QDII）",
    "reits": "公募 REITs",
    "structured": "结构化",
}

#: 风险等级：数字越大风险越高。比较只在这一条刻度上做。
RISK_RATINGS: tuple[str, ...] = ("R1", "R2", "R3", "R4", "R5")

#: 真实数据里"没填"的常见写法。不是业务值，必须拒绝。
SENTINEL_DATES: frozenset[str] = frozenset({
    "1900-01-01", "1970-01-01", "2099-12-31", "9999-12-31", "0001-01-01",
})
PLACEHOLDER_WORDS: frozenset[str] = frozenset({
    "未知", "待定", "暂无", "无", "n/a", "na", "null", "none", "-", "--", "test",
})
#: 六位纯数字 = A 股证券代码形态。产品代码命中它一律拒绝。
_SECURITY_CODE = re.compile(r"^\d{6}$")
_PRODUCT_CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{3,31}$")


@dataclass(frozen=True, slots=True)
class ProductIdentity:
    """产品身份。字段少而硬：每一项都参与判定，没有"可选展示用"字段。"""

    product_code: str
    full_name: str
    issuer: str
    product_type: str
    risk_rating: str
    inception_date: str
    currency: str = "CNY"

    def as_dict(self) -> dict:
        return {
            "product_code": self.product_code, "full_name": self.full_name,
            "issuer": self.issuer, "product_type": self.product_type,
            "product_type_label": PRODUCT_TYPES.get(self.product_type, ""),
            "risk_rating": self.risk_rating, "inception_date": self.inception_date,
            "currency": self.currency,
        }


def _text(raw: object) -> str:
    return "" if raw is None else str(raw).strip()


def parse_identity(product: Mapping[str, object]) -> ProductIdentity:
    """只做**结构**解析，不判定对错；对错由 `check_identity` 给原因。"""
    return ProductIdentity(
        product_code=_text(product.get("product_code")),
        full_name=_text(product.get("full_name")),
        issuer=_text(product.get("issuer")),
        product_type=_text(product.get("product_type")),
        risk_rating=_text(product.get("risk_rating")).upper(),
        inception_date=_text(product.get("inception_date")),
        currency=_text(product.get("currency")) or "CNY",
    )


def check_identity(ident: ProductIdentity, *, today: date | None = None) -> list[Finding]:
    """返回**全部**问题，不是遇到第一个就返回——用户要一次看完。"""
    out: list[Finding] = []
    today = today or date.today()

    code = ident.product_code
    if not code:
        out.append(Finding("identity.code.empty", "block", "product_code",
                           "产品代码为空：没有身份就无法核对，也不能用任务编号顶替"))
    elif _SECURITY_CODE.match(code):
        out.append(Finding("identity.code.looks_like_security", "block", "product_code",
                           f"产品代码 {code} 是六位数字，与 A 股证券代码同形；"
                           "第三类业务不得借用证券身份，请使用产品登记代码"))
    elif not _PRODUCT_CODE.match(code):
        out.append(Finding("identity.code.format", "block", "product_code",
                           "产品代码须为 4–32 位字母数字（可含 . _ -），且以字母或数字开头"))

    if not ident.full_name:
        out.append(Finding("identity.name.empty", "block", "full_name",
                           "产品全称为空：正式材料必须使用登记全称"))
    elif len(ident.full_name) < 4:
        out.append(Finding("identity.name.too_short", "warn", "full_name",
                           f"产品全称只有 {len(ident.full_name)} 个字，"
                           "通常是简称而非登记名称，核对前请确认"))

    issuer = ident.issuer.strip().lower()
    if not issuer:
        out.append(Finding("identity.issuer.empty", "block", "issuer",
                           "发行人为空：不知道谁发行，就无法判断材料出自谁手"))
    elif issuer in PLACEHOLDER_WORDS:
        out.append(Finding("identity.issuer.placeholder", "block", "issuer",
                           f"发行人写成了占位词「{ident.issuer}」，不是真实机构"))

    if ident.product_type not in PRODUCT_TYPES:
        out.append(Finding("identity.type.unknown", "block", "product_type",
                           f"产品类型「{ident.product_type or '（空）'}」不在登记范围内："
                           f"{sorted(PRODUCT_TYPES)}"))

    if ident.risk_rating not in RISK_RATINGS:
        out.append(Finding("identity.rating.unknown", "block", "risk_rating",
                           f"风险等级「{ident.risk_rating or '（空）'}」不是 R1–R5；"
                           "自由文本（如「中低风险」）无法与投资者承受能力比较"))

    raw_date = ident.inception_date
    if not raw_date:
        out.append(Finding("identity.date.empty", "block", "inception_date",
                           "成立日为空：存续年限与「成立以来」类表述都失去基准"))
    elif raw_date in SENTINEL_DATES:
        out.append(Finding("identity.date.sentinel", "block", "inception_date",
                           f"成立日是哨兵值 {raw_date}，代表「未填」而不是真实日期"))
    else:
        try:
            parsed = date.fromisoformat(raw_date)
        except ValueError:
            out.append(Finding("identity.date.format", "block", "inception_date",
                               f"成立日「{raw_date}」不是 ISO 日期（YYYY-MM-DD）"))
        else:
            if parsed > today:
                out.append(Finding("identity.date.future", "block", "inception_date",
                                   f"成立日 {raw_date} 晚于今天，产品尚未成立"))
            elif (today - parsed).days > 365 * 40:
                out.append(Finding("identity.date.too_old", "warn", "inception_date",
                                   f"成立日 {raw_date} 距今超过 40 年，请确认不是录入错误"))

    if ident.currency.upper() != "CNY":
        out.append(Finding("identity.currency.unsupported", "block", "currency",
                           f"币种「{ident.currency}」暂不支持：首版只核对人民币产品，"
                           "外币产品的费用与基准口径不同，不做降级处理"))
    return out
