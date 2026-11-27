"""Phase 4I / I1：本次调用的失败归因（只读诊断，不参与业务裁决）。

责任边界：
- 诊断只描述**这一次**调用：取自本次 ModelResult / runtime 状态或本次请求
  上下文，绝不读取历史回执、账本或"最近一次成功"来推断当前健康；
- `http_status` 只能由捕获 HTTPError 时的 `exc.code` 或 HTTP 响应的真实
  status 传入，不从中文错误文本正则反推，也不给所有响应默认填 200；
- 模型返回的自由文本不能提供或覆盖任何字段；`safe_message` 是服务端固定
  白名单文案，不含 Key、鉴权头、完整敏感原话或上游错误原文；
- 该对象是展示与排障用的**诊断视图**，不是授权、不是发布资格、不是语义采信。
"""
from __future__ import annotations

from typing import Any, Mapping

from .modeladapter import (STATUS_BUDGET_EXCEEDED, STATUS_CANCELLED,
                           STATUS_DISABLED, STATUS_UNAVAILABLE)

SOURCES = frozenset({"config", "provider", "policy", "semantic", "context", "ok"})

SAFE_MESSAGES: Mapping[str, str] = {
    "config": "本地自动理解配置不可用或未启用，本次未发起该调用；"
              "可手动选择范围后使用日常解释或深入分析",
    "provider": "自动理解服务本次不可用；"
                "可手动选择范围后使用日常解释或深入分析",
    "policy": "本次自动理解调用被本地策略拦截；"
              "可手动选择范围后使用日常解释或深入分析",
    "semantic": "当前表述不足以可靠判断目标；请点名指标或本次列表中的序号，"
                "或改用手动范围选择",
    "context": "本次上下文不完整或任务依据已变化；请基于当前材料重新请求",
    "ok": "",
}

SOURCE_LABELS: Mapping[str, str] = {
    "config": "本地配置不可用",
    "provider": "自动理解服务故障",
    "policy": "本地策略拦截",
    "semantic": "语义需澄清",
    "context": "上下文或依据变化",
    "ok": "本次判断可用",
}

_CONFIG_STATUSES = frozenset({STATUS_DISABLED, STATUS_UNAVAILABLE})
_POLICY_STATUSES = frozenset({STATUS_BUDGET_EXCEEDED, STATUS_CANCELLED})

# HTTP 451：TypeSafe/Jev 对中国大陆出口的明确地域封锁（Phase4H Codex 独立复验
# 与 EVAL-020 两次真实回执一致）。它不是模型判断错误、不是凭据/额度问题、
# 也不是笼统「网络不通」；诊断须给出结构化原因码，且不重试、不伪造判断。
REGION_UNAVAILABLE_REASON = "upstream_region_unavailable"
REASON_CODES = frozenset({REGION_UNAVAILABLE_REASON})
REGION_UNAVAILABLE_MESSAGE = (
    "上游明确返回地域不可用（HTTP 451），与凭据、额度及本地网络无关；"
    "本次不重试、不伪造判断，请手动选择范围；代理出口须在合规前提下按角色显式配置。")


def _http_status(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def make(*, source: str, status: str, http_status: int | None = None,
         model_identity: str = "", request_id: str | None = None,
         test_double: bool = False, safe_message: str | None = None,
         reason_code: str | None = None) -> dict:
    """构造一次调用的可信诊断；字段全部由服务端本次状态给出。

    `reason_code` 是可选的**结构化**原因码，只对已登记的确定性原因出现；
    不从模型自由文本或中文错误文案反推（I1）。
    """
    if source not in SOURCES:
        raise ValueError(f"未知诊断来源：{source!r}")
    if reason_code is not None and reason_code not in REASON_CODES:
        raise ValueError(f"未登记的诊断原因码：{reason_code!r}")
    out = {
        "source": source,
        "status": str(status or "unknown"),
        "http_status": _http_status(http_status),
        "model_identity": str(model_identity or ""),
        "request_id": request_id,
        "test_double": bool(test_double),
        "safe_message": (SAFE_MESSAGES[source] if safe_message is None
                         else str(safe_message)),
    }
    if reason_code is not None:
        out["reason_code"] = reason_code
    return out


def classify_status(status: str) -> str:
    """按本次 ModelResult 状态判定责任来源（不读历史）。"""
    if status in _CONFIG_STATUSES:
        return "config"
    if status in _POLICY_STATUSES:
        return "policy"
    return "provider"


def from_result(result, *, source: str | None = None,
                model_identity: str = "", status: str | None = None) -> dict:
    """从**本次** ModelResult 生成诊断；替身标记与 http_status 原样继承。

    HTTP 451 由本次响应的真实 status 触发结构化原因码（I1：不从中文文案反推），
    归属 provider，并附固定白名单文案；不读历史回执、不暗示重试或语义结论。
    """
    raw_status = str(getattr(result, "status", "") or "unknown")
    resolved_source = source or classify_status(raw_status)
    hs = _http_status(getattr(result, "http_status", None))
    region = hs == 451 and resolved_source == "provider"
    return make(
        source=resolved_source,
        status=status or raw_status,
        http_status=hs,
        model_identity=model_identity or str(getattr(result, "model_identity", "") or ""),
        request_id=getattr(result, "request_id", None),
        test_double=bool(getattr(result, "test_double", False)),
        safe_message=(SAFE_MESSAGES[resolved_source] + "；" + REGION_UNAVAILABLE_MESSAGE
                      if region else None),
        reason_code=REGION_UNAVAILABLE_REASON if region else None,
    )


def semantic(*, status: str, model_identity: str = "",
             request_id: str | None = None, test_double: bool = False,
             http_status: int | None = None) -> dict:
    """上游有效响应、但目标/深度仍不明确：与 provider 故障明确分源。"""
    return make(source="semantic", status=status, model_identity=model_identity,
                request_id=request_id, test_double=test_double,
                http_status=http_status)


def ok(*, status: str = "ok", model_identity: str = "",
       request_id: str | None = None, test_double: bool = False,
       http_status: int | None = None) -> dict:
    return make(source="ok", status=status, http_status=http_status,
                model_identity=model_identity, request_id=request_id,
                test_double=test_double)


def label(diagnostic: Mapping[str, object] | None) -> str:
    d = dict(diagnostic or {})
    return SOURCE_LABELS.get(str(d.get("source") or ""), "本次状态未分类")
