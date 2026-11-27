"""Phase 4D/4E：三套 provider 协议适配器（按已核实官方协议编码）。

协议来源（`var/threemodel/official-docs-verification.json` + 2026-11-07 本轮
对官方页面的第一手抓取，见 `var/phase4e/checklist.md`）：
- HY4 / TokenHub Chat Completions：endpoint `tokenhub.tencentmaas.com/v1/chat/
  completions`、Bearer 鉴权、`model=hy4`；官方指南含「结构化输出」一节
  （`response_format: json_schema`），**本项目完整 schema 的兼容性仍需真实联调确认**。
- DeepSeek（`deepseek/deepseek-flash`，TokenHub 渠道）：JSON Output 用
  `response_format={"type":"json_object"}`；官方明确警告**即使
  `finish_reason=stop` 也可能返回空白 content**——空白一律判失败，不判成功。
  Phase 4E：非 stop 结束（length/content_filter/tool_calls/缺失）一律拒绝。
- Jev（`jev-1.14.0`，docs.typesafe.ai 已核实）：请求 `state + questions`，
  **questions 是 question_id → 类型化问题对象的 map**（choice：type/instructions/
  criteria；noul：type/instructions）；响应 `answers` 也是按 question_id 组织的
  map——Choice 答案 = `choice` + 覆盖每个选项、和为 1 的 `probabilities` +
  `confidence`（分布集中度，不是正确率）；Noul 答案 = 0–1 数值 `noul`、无
  confidence；Score 答案 = `score` + `legend` + 序号键概率；usage =
  `input_tokens`/`output_tokens`。不套用 messages/content，不按位置猜答案。

诚实边界：
- 本模块只做「编码请求 → 解码响应 → 分类错误」，不理解财报业务；
- 响应 `model` 字段缺失或与配置 `model_id` 不一致时判 `invalid_format`；
- 价目表只用于**保守预留估计**（标 estimate，不是账单金额）；账单金额仍以
  provider 实际返回为准，两者分开记录、不相加；保守策略写在 note，不改写价目。
"""
from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
import socket
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit
from dataclasses import dataclass, replace
from decimal import Decimal
from functools import partial
from threading import Timer

from .errors import InvalidInput
from .modeladapter import (STATUS_AUTH_FAILED, STATUS_INVALID_FORMAT,
                           STATUS_OK, STATUS_RATE_LIMITED,
                           STATUS_TIMEOUT, STATUS_UPSTREAM_ERROR,
                           ModelRequest, ModelResult)
from .modelconfig import ModelConfig
from .credentials import read_credential

# --------------------------------------------------------------------------- #
# 已核实价目（保守预留用；估计值，不是账单）
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class PriceEstimate:
    currency: str
    input_per_m: float      # 每百万输入 token（目录价）
    output_per_m: float     # 每百万输出 token
    note: str = ""


PRICE_TABLE: dict[str, PriceEstimate] = {
    # 目录价 6/18 元/百万 tokens（腾讯云价目页 2026-11-05 核实）；五折期内
    # 实际结算更低——按**目录价**预留不会低估，折扣收益不做预占抵扣。
    "hy4": PriceEstimate("CNY", 6.0, 18.0,
                         "TokenHub Hy4 目录价（6/18 元/百万 tokens，价目页 2026-11-05"
                         " 核实）；五折至 2026-12-31 实际更低，按目录价保守预留"),
    # 原厂直供空闲 1/4、高峰 2/8；按**高峰价**预留（空闲实际更低，保守不减）。
    "deepseek/deepseek-flash": PriceEstimate("CNY", 2.0, 8.0,
                                             "DeepSeek-Flash 高峰价；空闲更低，按高峰价保守预留"),
    # Jev 输入 $0.042/百万，输出免费。
    "jev-1.14.0": PriceEstimate("USD", 0.042, 0.0,
                                "Jev 输入 $0.042/M；输出免费"),
}


def price_for(model_id: str) -> PriceEstimate | None:
    return PRICE_TABLE.get((model_id or "").strip().lower())


def _wire_chars(req: ModelRequest) -> int:
    """完整请求 wire 内容的字符数上界（覆盖 messages、schema、state 与
    有类型问题对象；中文按 1 字 1 token 高估安全）。"""
    n = 0
    for m in req.messages:
        n += len(json.dumps(m, ensure_ascii=False))
    if req.response_schema is not None:
        n += len(json.dumps(req.response_schema, ensure_ascii=False))
    if req.jev_state is not None:
        n += len(json.dumps(req.jev_state, ensure_ascii=False))
    if req.jev_questions:
        n += len(json.dumps(dict(req.jev_questions), ensure_ascii=False))
    return n


def _usage_tokens(usage: dict) -> tuple[float, float] | None:
    """正规化 usage token 数：兼容 prompt/completion 与 input/output 两套
    字段名（Jev 官方为 input_tokens/output_tokens）。非法值返回 None。"""
    pt = usage.get("prompt_tokens", usage.get("input_tokens"))
    ct = usage.get("completion_tokens", usage.get("output_tokens"))
    for v in (pt, ct):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None
        if not math.isfinite(float(v)) or v < 0:
            return None
    return float(pt), float(ct)


# 输出预算不由本地限制（max_output_tokens=0）时的**预留估算**假设上限。
# 它不进入请求体，只用于事前费用预留；实际费用仍按上游 usage 估计并标 estimate。
ASSUMED_OUTPUT_TOKENS = 8192


def estimate_request_cost(config: ModelConfig, req: ModelRequest
                          ) -> tuple[float, str] | None:
    """请求前的保守预留估计：(金额, 币种)；价目未知返回 None。

    ``max_output_tokens=0`` 表示不由本地限制、请求不带 max_tokens；此时费用预留
    必须按**假设上限**估，否则会把整段输出计入 0 元、让预算门禁形同虚设。
    """
    price = price_for(config.model_id)
    if price is None:
        return None
    output_tokens = req.max_output_tokens if req.max_output_tokens > 0 else ASSUMED_OUTPUT_TOKENS
    amount = (_wire_chars(req) * price.input_per_m
              + output_tokens * price.output_per_m) / 1_000_000
    return round(amount, 8), price.currency


def estimate_usage_cost(config: ModelConfig, usage) -> tuple[float, str] | None:
    """按实际 usage token 数 × 已核实价目估计费用（标 estimate）。"""
    price = price_for(config.model_id)
    if price is None or not isinstance(usage, dict):
        return None
    tokens = _usage_tokens(usage)
    if tokens is None:
        return None
    pt, ct = tokens
    amount = (pt * price.input_per_m + ct * price.output_per_m) / 1_000_000
    return round(amount, 8), price.currency


# --------------------------------------------------------------------------- #
# 协议注册表：request_mapping_version -> 角色协议（服务端核对用）
# --------------------------------------------------------------------------- #
ROLE_PROTOCOL: dict[str, str] = {
    "hy4": "tokenhub-hy4-json-v1",
    "deepseek": "deepseek-flash-json-v1",
    "jev": "jev-state-v1",
}

#: 响应读取大小上限：防止异常响应耗尽内存；超过即拒（不读取后续字节）。
MAX_RESPONSE_BYTES = 4 * 1024 * 1024


def _response_http_status(resp) -> int | None:
    """Phase 4I I1：只取本次 HTTP 响应的真实 status，取不到就是 None。

    不给未观测的响应默认填 200；不从中文错误文案反推 HTTP 码。
    """
    value = getattr(resp, "status", None)
    if value is None:
        try:
            value = resp.getcode()
        except Exception:                               # noqa: BLE001
            value = None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value

#: Choice 概率总和容差（显式配置）：官方概率以 2–3 位小数返回，舍入误差
#: 按此容差判定；不按容差「补齐」缺失概率。
PROB_SUM_TOLERANCE = Decimal("0.005")


def _finite_unit_prob(value) -> Decimal | None:
    """概率值校验：数值、非布尔、有限、0–1；非法返回 None。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    if not math.isfinite(f) or not 0.0 <= f <= 1.0:
        return None
    return Decimal(str(value))


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    """拒绝一切 HTTP 重定向（含同主机）。

    urllib 默认会跟随 3xx 并把原请求头（含 Authorization）带到新地址——若上游
    或中间人把 endpoint 指向未批准主机，Key 就会外流。这里直接返回 None，
    urllib 改为抛 HTTPError(3xx)，**不向重定向目标发任何请求**。
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _interrupt_response(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # A completed or closed response already released the socket.


class _DeadlineResponse(http.client.HTTPResponse):
    """Interrupt connected response I/O, including headers before opener returns."""

    def __init__(self, sock, *args, deadline, **kwargs):
        super().__init__(sock, *args, **kwargs)
        self._deadline = deadline
        self._timer = Timer(max(0, deadline - time.monotonic()), _interrupt_response, args=(sock,))
        self._timer.daemon = True
        self._timer.start()

    def begin(self):
        try:
            super().begin()
        except (OSError, http.client.HTTPException):
            if time.monotonic() >= self._deadline:
                raise TimeoutError("response header deadline exceeded") from None
            raise
        if time.monotonic() >= self._deadline:
            raise TimeoutError("response header deadline exceeded")

    def close(self):
        timer = getattr(self, "_timer", None)
        if timer is not None:
            timer.cancel()
        super().close()


def _deadline_connection(connection_type, host, *, timeout, **kwargs):
    connection = connection_type(host, timeout=timeout, **kwargs)
    if isinstance(timeout, (int, float)) and math.isfinite(timeout) and timeout > 0:
        connection.response_class = partial(_DeadlineResponse, deadline=time.monotonic() + timeout)
    return connection


class _DeadlineHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, request):
        return self.do_open(partial(_deadline_connection, http.client.HTTPConnection), request)


class _DeadlineHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, request):
        return self.do_open(partial(_deadline_connection, http.client.HTTPSConnection), request,
                            context=self._context)


_REDIRECT_REFUSING_OPENER = urllib.request.build_opener(
    _RefuseRedirect, _DeadlineHTTPHandler, _DeadlineHTTPSHandler)

#: 已知凭据来源的变量名。值只在内存里比对，绝不参与展示或日志。
DEFAULT_CREDENTIAL_ENVS = ("TYPESAFE_API_KEY", "FINRISK_TOKENHUB_API_KEY")


def _default_urlopen(request, timeout=None):
    """默认真实传输入口：拒绝重定向（测试可注入自己的 opener）。"""
    return _REDIRECT_REFUSING_OPENER.open(request, timeout=timeout)


def redact_secrets(text: str, *credential_envs: str, limit: int | None = 300, secret_values=()) -> str:
    """错误/日志文本抹除凭据值并限长（H4：异常不得把 Key 回显出去）。"""
    out = str(text or "")
    for value in secret_values:
        if value:
            out = out.replace(value, "[redacted]")
    names = tuple(n for n in credential_envs if n) + DEFAULT_CREDENTIAL_ENVS
    for name in dict.fromkeys(names):
        value = os.environ.get(name, "")
        if value and value in out:
            out = out.replace(value, "[redacted]")
    if limit is not None and len(out) > limit:
        out = out[:limit] + "…（已截断）"
    return out


def rejected_output_diagnostics(content: str, finish: str,
                                *credential_envs: str,
                                secret_values=()) -> dict:
    """被拒输出的**结构诊断**：只够定位「它到底写了什么、写多长、是不是 JSON」。

    不落大段自由文本，也不因此判成功；供失败草稿回执与下一轮归因使用。
    """
    text = str(content or "")
    # 必须先对完整内容脱敏，再切首尾；先切会留下跨边界凭据的片段。
    safe = redact_secrets(text, *credential_envs, limit=None,
                          secret_values=secret_values)
    diag = {
        "finish_reason": redact_secrets(finish, *credential_envs, limit=64,
                                         secret_values=secret_values) or None,
        "content_chars": len(text),
        "content_sha256": hashlib.sha256(safe.encode("utf-8")).hexdigest(),
        "content_hash_basis": "redacted_content",
        "head": safe[:160],
        "tail": safe[-80:],
        "starts_with_code_fence": text.lstrip().startswith("```"),
        "json_parsable": False,
        "json_top_keys": [],
    }
    try:
        parsed = json.loads(safe)
        diag["json_parsable"] = True
    except (ValueError, TypeError, RecursionError):
        parsed = None
    if isinstance(parsed, dict):
        # 未知顶层键也是不可信自由文本，不可绕过首尾限长直接落入诊断。
        known = {"schema_version", "task_id", "explanation_items",
                 "global_gaps", "global_cannot_conclude"}
        diag["json_top_keys"] = sorted(known.intersection(parsed))
        diag["unknown_top_key_count"] = len(set(parsed) - known)
    return diag


def empty_body_diagnostics(payload: dict) -> dict:
    """空正文的结构诊断：正文 0 字符时，思考通道是否写了东西。

    两种空正文的成因不同，必须分得开：`reasoning_chars > 0` 说明输出全落在
    思考通道（未关闭思考）；`reasoning_chars == 0` 且 completion_tokens > 0
    说明模型确实生成了 token 却全是空白（JSON 模式被此前的助手轮带偏）。
    只记结构特征与哈希，不落自由文本。
    """
    message = ((payload.get("choices") or [{}])[0] or {}).get("message") or {}
    reasoning = str(message.get("reasoning_content") or "")
    return {
        "empty_content": True,
        "reasoning_chars": len(reasoning),
        "reasoning_sha256": (hashlib.sha256(reasoning.encode("utf-8")).hexdigest()
                             if reasoning else ""),
        "message_keys": sorted(message),
    }


def validate_transport_endpoint(config: ModelConfig, *, injected: bool = False):
    """Only explicit in-process test transports may use non-production endpoints."""
    if injected:
        return
    url = urlsplit(config.endpoint)
    allowed = ({"api.typesafe.ai"} if "jev" in config.provider.lower()
               else {"api.deepseek.com", "tokenhub.tencentmaas.com"}
               if "deepseek" in config.provider.lower() else {"tokenhub.tencentmaas.com"})
    try:
        valid = (url.scheme == "https" and url.hostname in allowed and url.port in (None, 443)
                 and not url.username and not url.password and not url.query and not url.fragment)
    except ValueError:
        valid = False
    if not valid:
        raise InvalidInput("真实模型端点必须是已核对官方主机的HTTPS地址，不允许URL凭据、查询参数或重定向")


class _ChatCompletionsBase:
    """TokenHub/DeepSeek 共用的 chat completions 传输层（零网络依赖，可注入 opener）。

    构造前提与 `HttpJsonProvider` 一致：协议已核实、endpoint/model/凭据齐全。
    本类只负责传输与错误分类；请求体的协议差异由子类 `build_body()` 决定。
    """

    is_test_double = False

    def __init__(self, config: ModelConfig, *, opener=None):
        if not config.provider_contract_verified:
            raise InvalidInput("provider 协议未核实（provider_contract_verified=False），"
                               "禁止构造真实 HTTP 适配器")
        if not config.endpoint or not config.model_id:
            raise InvalidInput("真实调用必须提供 endpoint 与 model ID")
        if not config.credential_available:
            raise InvalidInput("凭据来源不可用，禁止发起真实调用")
        self.config = config
        validate_transport_endpoint(config, injected=opener is not None)
        self._opener = opener or _default_urlopen

    # -- 子类协议差异 -------------------------------------------------------
    def build_body(self, req: ModelRequest) -> dict:
        raise NotImplementedError

    def expected_model(self) -> str:
        return self.config.model_id

    # -- 传输 ---------------------------------------------------------------
    def _post(self, body: dict, req: ModelRequest
              ) -> tuple[dict | None, ModelResult | None]:
        identity = f"{self.config.provider}/{self.config.model_id}"
        secret = read_credential(self.config)
        if not secret:
            from .modeladapter import STATUS_UNAVAILABLE
            return None, ModelResult(request_id=req.request_id, status=STATUS_UNAVAILABLE,
                                     error="credential_not_available")
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json",
                   self.config.auth_header:
                       f"{self.config.auth_scheme} {secret}".strip()}
        t0 = time.monotonic()
        http_status = None
        try:
            request = urllib.request.Request(self.config.endpoint, data=data,
                                             headers=headers, method="POST")
            with self._opener(request, timeout=req.timeout_seconds) as resp:
                http_status = _response_http_status(resp)
                # 单次 read(amt) 会一直读到 amt 或 EOF：上游滴流时 socket timeout
                # 每次都能满足，总时长却可能远超配置（实测一轮挂 878s / 配置 90s）。
                # 真实 HTTPResponse 支持 read1（至多一次 recv），用它分片读并加
                # **总墙钟上限**；测试替身/其他 opener 无 read1 时保持原语义。
                read1 = getattr(resp, "read1", None)
                if read1 is None:
                    raw_bytes = resp.read(MAX_RESPONSE_BYTES + 1)
                else:
                    deadline = t0 + max(1.0, float(req.timeout_seconds))
                    buffer = bytearray()
                    while len(buffer) <= MAX_RESPONSE_BYTES:
                        if time.monotonic() > deadline:
                            raise TimeoutError(
                                f"响应读取超过单次调用总时长 {req.timeout_seconds}s")
                        chunk = read1(65536)
                        if not chunk:
                            break
                        buffer.extend(chunk)
                    raw_bytes = bytes(buffer)
                if time.monotonic() >= t0 + req.timeout_seconds:
                    raise TimeoutError("response deadline exceeded")
        except urllib.error.HTTPError as exc:
            code = getattr(exc, "code", 0)
            if code in (401, 403):
                status, detail = STATUS_AUTH_FAILED, f"HTTP {code}：鉴权失败"
            elif code == 402:
                # 官方计费文档语义：402 = 未开通/额度不足；不与鉴权/参数错误混同。
                status, detail = STATUS_UPSTREAM_ERROR, \
                    "HTTP 402：账号未开通或额度不足（按官方计费文档语义区分）"
            elif code == 429:
                status, detail = STATUS_RATE_LIMITED, "HTTP 429：限流"
            elif code == 451:
                # Phase4H Codex 独立复验：TypeSafe/Jev 地域封锁，与凭据/额度/本地网络无关。
                status, detail = STATUS_UPSTREAM_ERROR, \
                    "HTTP 451：上游地域不可用（region_unavailable）；不重试、不伪造判断"
            else:
                status, detail = STATUS_UPSTREAM_ERROR, f"HTTP {code}"
            return None, ModelResult(request_id=req.request_id, status=status,
                                     model_identity=identity, error=detail,
                                     http_status=(code if isinstance(code, int)
                                                  and code > 0 else None))
        except (TimeoutError, socket.timeout):
            return None, ModelResult(request_id=req.request_id,
                                     status=STATUS_TIMEOUT,
                                     model_identity=identity,
                                     error="provider 调用超时", http_status=http_status)
        except Exception as exc:                       # noqa: BLE001 - 如实分类
            return None, ModelResult(request_id=req.request_id,
                                     status=STATUS_UPSTREAM_ERROR,
                                     model_identity=identity,
                                     error=redact_secrets(
                                         exc, self.config.credential_env, secret_values=(secret,)))
        latency = int((time.monotonic() - t0) * 1000)
        if len(raw_bytes) > MAX_RESPONSE_BYTES:
            return None, ModelResult(request_id=req.request_id,
                                     status=STATUS_INVALID_FORMAT,
                                     model_identity=identity, latency_ms=latency,
                                     http_status=http_status,
                                     error=f"响应超过大小上限（>{MAX_RESPONSE_BYTES} 字节），拒绝读取")
        raw = raw_bytes.decode("utf-8", errors="replace")
        if secret in raw:
            return None, ModelResult(request_id=req.request_id, status=STATUS_INVALID_FORMAT,
                                     error="上游响应含凭据，已拒绝并隐藏内容", http_status=http_status)
        try:
            payload = json.loads(raw)
        except ValueError as exc:
            return None, ModelResult(request_id=req.request_id,
                                     status=STATUS_INVALID_FORMAT,
                                     model_identity=identity,
                                     latency_ms=latency,
                                     http_status=http_status,
                                     error=f"响应不是合法 JSON：{exc}")
        if not isinstance(payload, dict):
            return None, ModelResult(request_id=req.request_id,
                                     status=STATUS_INVALID_FORMAT,
                                     model_identity=identity,
                                     latency_ms=latency,
                                     http_status=http_status,
                                     error="响应顶层不是 JSON 对象")
        if secret in json.dumps(payload, ensure_ascii=False):
            return None, ModelResult(request_id=req.request_id, status=STATUS_INVALID_FORMAT,
                                     error="解码响应含凭据，已拒绝并隐藏内容", http_status=http_status)
        return {"payload": payload, "latency_ms": latency, "http_status": http_status}, None

    def _identity_check(self, payload: dict) -> str | None:
        """响应 model 字段缺失或与配置不一致 → 拒绝（不冒充成功）。"""
        returned = payload.get("model")
        if returned is None or not str(returned).strip():
            return "响应缺少 model 字段，无法确认身份，拒绝判成功"
        if str(returned).strip().lower() != self.expected_model().strip().lower():
            return (f"model_identity_mismatch: 响应声明 {returned!r}，"
                    f"配置为 {self.config.model_id!r}")
        return None

    @staticmethod
    def _usage_of(payload: dict) -> dict | None:
        u = payload.get("usage")
        return u if isinstance(u, dict) else None

    @staticmethod
    def _choice(payload: dict) -> tuple[str, str] | None:
        """返回 (content, finish_reason)；结构异常返回 None。"""
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            return None
        c0 = choices[0]
        if not isinstance(c0, dict):
            return None
        msg = c0.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, str):
            content = ""
        return content, str(c0.get("finish_reason", ""))


_RECORDED_FINISH_REASONS = frozenset({"stop", "length", "content_filter", "tool_calls",
                                      "insufficient_system_resource", "function_call"})


class TokenHubJsonSchemaProvider(_ChatCompletionsBase):
    """HY4：chat completions + `response_format: json_schema` 结构化输出。

    官方指南含「结构化输出」一节（2026-11-04 更新）；本适配器按其示例编码。
    注意：把**工具入参 schema** 当最终响应 schema 是错的——这里必须传本项目
    完整输出契约（`explainprompt.OUTPUT_SCHEMA`），由派发层负责注入。
    """

    protocol = "tokenhub-hy4-json-v1"

    def build_body(self, req: ModelRequest) -> dict:
        if req.response_schema is None:
            raise InvalidInput("HY4 结构化输出调用必须携带 response_schema"
                               "（本项目完整输出契约，不是工具入参 schema）")
        if self.config.thinking_mode == "enabled":
            # 2026-11-07 本项目当前配置下的两次真实样本（输出预算分别
            # 6,000/6,000 与 16,000/16,000 全部计入 reasoning_tokens）：
            # json_schema 结构化输出与 enabled 同时使用，正文 content 均为空，
            # 单次耗时数分钟。这是本项目这一组合在该时点的实测失败，不是
            # 厂商协议"永远不支持"或该组合"必然失败"的结论。
            # 当前策略：发送前 fail-closed、不做猜测重试；保持 disabled + 8192。
            # 后续若取得厂商有界推理预算的协议证据，再按证据调整门禁。
            raise InvalidInput(
                "HY4 当前策略拒绝 enabled 思考模式 + json_schema 组合：本项目两次样本"
                "均出现输出预算全部计入推理、正文为空；本次请求未发送。请设 "
                "FINRISK_ROLE_HY4_THINKING_MODE=disabled；如后续核实厂商有界"
                "推理预算协议，再按证据调整门禁")
        body = {
            "model": self.config.model_id,
            "messages": [dict(m) for m in req.messages],
            "stream": False,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "finrisk_n5_explain",
                    "strict": True,
                    "schema": req.response_schema,
                },
            },
        }
        # 0 = 不由本地限制：不发送 max_tokens，交给上游按模型上限处理。
        if req.max_output_tokens > 0:
            body["max_tokens"] = req.max_output_tokens
        if self.config.thinking_mode:
            body["thinking"] = {"type": self.config.thinking_mode}
        return body

    def invoke(self, req: ModelRequest) -> ModelResult:
        identity = f"{self.config.provider}/{self.config.model_id}"
        try:
            body = self.build_body(req)
        except InvalidInput as exc:
            # 请求构造失败（如缺 response_schema）也是「未成功的外发尝试」：
            # 如实返回 invalid_format，不抛异常打断调用方对账。
            return ModelResult(request_id=req.request_id,
                               status=STATUS_INVALID_FORMAT,
                               model_identity=identity,
                                     error=redact_secrets(
                                         exc, self.config.credential_env))
        got, err = self._post(body, req)
        if err is not None:
            return err
        return replace(self._decode_response(req, got), http_status=got.get("http_status"))

    def _decode_response(self, req: ModelRequest, got: dict) -> ModelResult:
        identity = f"{self.config.provider}/{self.config.model_id}"
        payload, latency = got["payload"], got["latency_ms"]
        if bad := self._identity_check(payload):
            return ModelResult(request_id=req.request_id,
                               status=STATUS_INVALID_FORMAT,
                               model_identity=identity, latency_ms=latency,
                               error=bad)
        choice = self._choice(payload)
        if choice is None:
            return ModelResult(request_id=req.request_id,
                               status=STATUS_INVALID_FORMAT,
                               model_identity=identity, latency_ms=latency,
                               error="响应缺少 choices[0].message.content")
        content, finish = choice
        finish_reason = finish if finish in _RECORDED_FINISH_REASONS else None
        if finish and finish != "stop":
            return ModelResult(request_id=req.request_id,
                               status=STATUS_INVALID_FORMAT,
                               model_identity=identity, latency_ms=latency,
                               error=f"finish_reason={finish!r}（截断/异常结束），不判成功",
                               usage=self._usage_of(payload), finish_reason=finish_reason,
                               received_text=redact_secrets(content, self.config.credential_env, limit=None),
                               output_diagnostics=rejected_output_diagnostics(
                                   content, finish, self.config.credential_env))
        if not content.strip():
            return ModelResult(request_id=req.request_id,
                               status=STATUS_INVALID_FORMAT,
                               model_identity=identity, latency_ms=latency,
                               error="结构化输出返回空白 content，不判成功",
                               usage=self._usage_of(payload), finish_reason=finish_reason,
                               empty_content=True,
                               output_diagnostics=empty_body_diagnostics(payload))
        return ModelResult(request_id=req.request_id, status=STATUS_OK,
                           raw_text=content, model_identity=identity,
                           latency_ms=latency, usage=self._usage_of(payload),
                           finish_reason=finish_reason)


class DeepSeekJsonProvider(_ChatCompletionsBase):
    """DeepSeek-Flash：JSON Output（json_object）。

    官方明确警告：思考模式默认开启时，**即使 `finish_reason=stop` 也可能只有
    空白 content**——空白一律 `invalid_format`，绝不判成功。
    """

    protocol = "deepseek-flash-json-v1"

    def build_body(self, req: ModelRequest) -> dict:
        body = {
            "model": self.config.model_id,
            "messages": [dict(m) for m in req.messages],
            "stream": False,
            "response_format": {"type": "json_object"},
        }
        # 0 = 不由本地限制：不发送 max_tokens（见 ModelConfig.max_output_tokens）。
        if req.max_output_tokens > 0:
            body["max_tokens"] = req.max_output_tokens
        if self.config.thinking_mode:
            body["thinking"] = {"type": self.config.thinking_mode}
        return body

    def invoke(self, req: ModelRequest) -> ModelResult:
        identity = f"{self.config.provider}/{self.config.model_id}"
        got, err = self._post(self.build_body(req), req)
        if err is not None:
            return err
        return replace(self._decode_response(req, got), http_status=got.get("http_status"))

    def _decode_response(self, req: ModelRequest, got: dict) -> ModelResult:
        identity = f"{self.config.provider}/{self.config.model_id}"
        payload, latency = got["payload"], got["latency_ms"]
        if bad := self._identity_check(payload):
            return ModelResult(request_id=req.request_id,
                               status=STATUS_INVALID_FORMAT,
                               model_identity=identity, latency_ms=latency,
                               error=bad)
        choice = self._choice(payload)
        if choice is None:
            return ModelResult(request_id=req.request_id,
                               status=STATUS_INVALID_FORMAT,
                               model_identity=identity, latency_ms=latency,
                               error="响应缺少 choices[0].message.content")
        content, finish = choice
        finish_reason = finish if finish in _RECORDED_FINISH_REASONS else None
        if finish != "stop":
            # Phase 4E：length/content_filter/tool_calls/缺失等非正常结束一律
            # 拒绝——内容看起来像合法 JSON 也不能忽略截断/过滤标志。
            return ModelResult(request_id=req.request_id,
                               status=STATUS_INVALID_FORMAT,
                               model_identity=identity, latency_ms=latency,
                               error=f"finish_reason={finish!r}（非正常结束），不判成功",
                               usage=self._usage_of(payload), finish_reason=finish_reason,
                               received_text=redact_secrets(content, self.config.credential_env, limit=None),
                               output_diagnostics=rejected_output_diagnostics(
                                   content, finish, self.config.credential_env))
        if not content.strip():
            # 官方警告场景：finish_reason=stop 也可能空白 → 必须校验并重试
            return ModelResult(request_id=req.request_id,
                               status=STATUS_INVALID_FORMAT,
                               model_identity=identity, latency_ms=latency,
                               error="JSON 模式返回空白 content"
                                     f"（finish_reason={finish or 'unspecified'}），不判成功",
                               usage=self._usage_of(payload), finish_reason=finish_reason,
                               empty_content=True,
                               output_diagnostics=empty_body_diagnostics(payload))
        return ModelResult(request_id=req.request_id, status=STATUS_OK,
                           raw_text=content, model_identity=identity,
                           latency_ms=latency, usage=self._usage_of(payload),
                           finish_reason=finish_reason)


JEV_QUESTION_TYPES = frozenset({"choice", "score", "noul"})


def validate_jev_questions(questions) -> str | None:
    """请求侧问题对象校验（发送前）：结构不符返回原因，符合返回 None。

    官方协议：questions 是 question_id → 问题对象的 map；choice 需
    instructions + criteria（选项名→描述的 map，≤255 项）；score 需
    instructions + criteria 列表；noul 需 instructions。
    """
    if not isinstance(questions, dict) or not questions:
        return "questions 必须是按 question_id 组织的非空对象（官方线协议）"
    for qid, q in questions.items():
        if not isinstance(qid, str) or not qid.strip():
            return "question_id 必须是非空字符串"
        if not isinstance(q, dict):
            return f"{qid}: 问题必须是对象"
        qtype = q.get("type")
        if qtype not in JEV_QUESTION_TYPES:
            return (f"{qid}: 问题类型 {qtype!r} 不受支持"
                    f"（允许 {sorted(JEV_QUESTION_TYPES)}；box 为图像原语不适用）")
        instr = q.get("instructions")
        if not isinstance(instr, str) or not instr.strip():
            return f"{qid}: 缺少 instructions"
        if qtype == "choice":
            criteria = q.get("criteria")
            if not isinstance(criteria, dict) or not criteria:
                return f"{qid}: choice 问题需要 criteria 选项 map"
            if len(criteria) > 255:
                return f"{qid}: choice 选项超过官方上限 255"
        elif qtype == "score":
            criteria = q.get("criteria")
            if not isinstance(criteria, list) or not criteria:
                return f"{qid}: score 问题需要 criteria 列表"


class JevStateProvider:
    """Jev：`state + questions → answers` 协议（docs.typesafe.ai 已核实）。

    线协议（2026-11-07 第一手抓取 Quickstart/Choice 原语页）：
    - 请求 `{"model", "state", "questions"}`，questions 为 question_id →
      类型化问题对象的 map；
    - 响应 `{"model", "answers", "usage"}`，answers 也按 question_id 组织：
      Choice = `choice` + 覆盖每个选项、和为 1 的 `probabilities` +
      `confidence`（分布集中度）；Noul = 0–1 数值 `noul`、无 confidence；
      Score = `score` + `legend` + 序号键概率；usage = input/output_tokens。
    解析按 **question_id 与声明类型关联，不按位置猜**；缺答案、类型不符、
    选项越界、概率缺项/越界/非有限/总和异常 → 该问题 unresolved，不默认补
    可靠判断。顶层线协议失败（answers 不是 map）→ invalid_format；个别问题
    未解决保留在归一化结果里，由调用方区分「传输成功 / 部分未解决 / 理解成功」。
    """

    protocol = "jev-state-v1"
    is_test_double = False

    def __init__(self, config: ModelConfig, *, opener=None):
        if not config.provider_contract_verified:
            raise InvalidInput("provider 协议未核实，禁止构造真实 HTTP 适配器")
        if not config.endpoint or not config.model_id:
            raise InvalidInput("真实调用必须提供 endpoint 与 model ID")
        if not config.credential_available:
            raise InvalidInput("凭据来源不可用，禁止发起真实调用")
        if not config.model_id.startswith("jev-"):
            raise InvalidInput(f"Jev 协议要求 jev-* 模型标识，当前 {config.model_id!r}")
        self.config = config
        validate_transport_endpoint(config, injected=opener is not None)
        self._opener = opener or _default_urlopen

    def invoke(self, req: ModelRequest) -> ModelResult:
        identity = f"{self.config.provider}/{self.config.model_id}"
        http_status: int | None = None

        def fail(error: str, *, latency_ms: int | None = None) -> ModelResult:
            # I1：本次响应的真实 status（若有），绝不从中文错误文案反推。
            return self._fail(req, identity, error, latency_ms=latency_ms,
                              http_status=http_status)

        if req.jev_state is None:
            return fail("Jev 调用必须携带 state")
        if (bad := validate_jev_questions(req.jev_questions)) is not None:
            return fail(bad)
        secret = read_credential(self.config)
        if not secret:
            from .modeladapter import STATUS_UNAVAILABLE
            return ModelResult(request_id=req.request_id, status=STATUS_UNAVAILABLE,
                               error="credential_not_available")
        body = {"model": self.config.model_id,
                "state": req.jev_state,
                "questions": dict(req.jev_questions)}
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json",
                   self.config.auth_header:
                       f"{self.config.auth_scheme} {secret}".strip()}
        t0 = time.monotonic()
        try:
            request = urllib.request.Request(self.config.endpoint, data=data,
                                             headers=headers, method="POST")
            with self._opener(request, timeout=req.timeout_seconds) as resp:
                http_status = _response_http_status(resp)
                # 单次 read(amt) 会一直读到 amt 或 EOF：上游滴流时 socket timeout
                # 每次都能满足，总时长却可能远超配置（实测一轮挂 878s / 配置 90s）。
                # 真实 HTTPResponse 支持 read1（至多一次 recv），用它分片读并加
                # **总墙钟上限**；测试替身/其他 opener 无 read1 时保持原语义。
                read1 = getattr(resp, "read1", None)
                if read1 is None:
                    raw_bytes = resp.read(MAX_RESPONSE_BYTES + 1)
                else:
                    deadline = t0 + max(1.0, float(req.timeout_seconds))
                    buffer = bytearray()
                    while len(buffer) <= MAX_RESPONSE_BYTES:
                        if time.monotonic() > deadline:
                            raise TimeoutError(
                                f"响应读取超过单次调用总时长 {req.timeout_seconds}s")
                        chunk = read1(65536)
                        if not chunk:
                            break
                        buffer.extend(chunk)
                    raw_bytes = bytes(buffer)
        except urllib.error.HTTPError as exc:
            code = getattr(exc, "code", 0)
            if code in (401, 403):
                status, detail = STATUS_AUTH_FAILED, f"HTTP {code}：鉴权失败"
            elif code == 402:
                status, detail = STATUS_UPSTREAM_ERROR, \
                    "HTTP 402：账号未开通或额度不足（按官方计费文档语义区分）"
            elif code == 429:
                status, detail = STATUS_RATE_LIMITED, "HTTP 429：限流"
            elif code == 451:
                # Phase4H Codex 独立复验：TypeSafe/Jev 地域封锁，与凭据/额度/本地网络无关。
                status, detail = STATUS_UPSTREAM_ERROR, \
                    "HTTP 451：上游地域不可用（region_unavailable）；不重试、不伪造判断"
            else:
                status, detail = STATUS_UPSTREAM_ERROR, f"HTTP {code}"
            return ModelResult(request_id=req.request_id, status=status,
                               model_identity=identity, error=detail,
                               http_status=(code if isinstance(code, int)
                                            and code > 0 else None))
        except (TimeoutError, socket.timeout):
            return ModelResult(request_id=req.request_id, status=STATUS_TIMEOUT,
                               model_identity=identity, error="provider 调用超时")
        except Exception as exc:                       # noqa: BLE001
            return ModelResult(request_id=req.request_id,
                               status=STATUS_UPSTREAM_ERROR,
                               model_identity=identity,
                                     error=redact_secrets(
                                         exc, self.config.credential_env, secret_values=(secret,)))
        latency = int((time.monotonic() - t0) * 1000)
        if len(raw_bytes) > MAX_RESPONSE_BYTES:
            return fail(f"响应超过大小上限（>{MAX_RESPONSE_BYTES} 字节）",
                        latency_ms=latency)
        if secret in raw_bytes.decode("utf-8", errors="replace"):
            return fail("上游响应含凭据，已拒绝并隐藏内容")
        try:
            payload = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        except ValueError as exc:
            return fail(f"响应不是合法 JSON：{exc}", latency_ms=latency)
        if not isinstance(payload, dict):
            return fail("响应顶层不是 JSON 对象", latency_ms=latency)
        if secret in json.dumps(payload, ensure_ascii=False):
            return fail("解码响应含凭据，已拒绝并隐藏内容")
        returned = payload.get("model")
        if returned is None or not str(returned).strip():
            return fail("响应缺少 model 字段，无法确认身份", latency_ms=latency)
        if str(returned).strip().lower() != self.config.model_id.strip().lower():
            return fail(f"model_identity_mismatch: 响应声明 {returned!r}，"
                        f"配置为 {self.config.model_id!r}", latency_ms=latency)
        answers, problems = self._parse_answers(payload, req)
        if answers is None:
            return fail(problems[0] if problems else "answers 线协议结构不符",
                        latency_ms=latency)
        normalized = json.dumps({"model": returned,
                                 "answers": answers,
                                 "parse_problems": problems},
                                ensure_ascii=False, sort_keys=True)
        return ModelResult(request_id=req.request_id, status=STATUS_OK,
                           raw_text=normalized, model_identity=identity,
                           latency_ms=latency, usage=self._usage_of(payload),
                           http_status=http_status)

    def _fail(self, req: ModelRequest, identity: str, error: str,
              *, latency_ms: int | None = None,
              http_status: int | None = None) -> ModelResult:
        return ModelResult(request_id=req.request_id,
                           status=STATUS_INVALID_FORMAT,
                           model_identity=identity,
                           latency_ms=latency_ms, error=error,
                           http_status=http_status)

    @staticmethod
    def _usage_of(payload: dict) -> dict | None:
        u = payload.get("usage")
        return u if isinstance(u, dict) else None

    # -- 解析 ----------------------------------------------------------------
    def _parse_answers(self, payload: dict, req: ModelRequest
                       ) -> tuple[dict | None, list[str]]:
        """严格语义解析：以请求 question_id 与声明类型关联，不按位置猜。

        返回 (answers_dict, problems)；answers_dict 为 None 表示**顶层线协议
        失败**（answers 缺失或不是 map），由 invoke 判 invalid_format。
        """
        answers = payload.get("answers")
        problems: list[str] = []
        if not isinstance(answers, dict):
            return None, ["answers 缺失或不是按 question_id 组织的对象（官方线协议）"]
        out: dict[str, dict] = {}
        for qid, question in req.jev_questions.items():
            qtype = question.get("type")
            answer = answers.get(qid)
            if not isinstance(answer, dict):
                out[qid] = {"question_id": qid, "type": qtype,
                            "status": "unresolved",
                            "reason": "缺少请求中对应问题的答案"}
                problems.append(f"{qid}: 缺少答案")
                continue
            if answer.get("type") != qtype:
                out[qid] = {"question_id": qid, "type": qtype,
                            "status": "unresolved",
                            "reason": f"答案类型 {answer.get('type')!r} 与请求"
                                      f" {qtype!r} 不一致"}
                problems.append(f"{qid}: 答案类型不一致")
                continue
            if qtype == "choice":
                out[qid] = self._parse_choice(qid, question, answer, problems)
            elif qtype == "noul":
                out[qid] = self._parse_noul(qid, answer, problems)
            else:
                out[qid] = self._parse_score(qid, question, answer, problems)
        return out, problems

    def _parse_choice(self, qid: str, question: dict, answer: dict,
                      problems: list[str]) -> dict:
        criteria: dict = question.get("criteria") or {}
        choice_val = answer.get("choice")
        probs = answer.get("probabilities")
        item: dict = {"question_id": qid, "type": "choice"}
        if conf := answer.get("confidence"):
            # confidence 是分布集中度（官方），只保留原值，不当正确率用
            item["confidence_provider_returned"] = conf
        if not isinstance(choice_val, str) or choice_val not in criteria:
            item.update(status="unresolved",
                        reason=f"choice {choice_val!r} 不在请求的 criteria 选项内")
            problems.append(f"{qid}: choice 不在 criteria 内")
            return item
        if not isinstance(probs, dict):
            item.update(status="unresolved", reason="probabilities 缺失或不是对象")
            problems.append(f"{qid}: probabilities 缺失")
            return item
        missing = [k for k in criteria if k not in probs]
        extra = [k for k in probs if k not in criteria]
        bad = [k for k, v in probs.items()
               if k in criteria and _finite_unit_prob(v) is None]
        if missing or bad:
            item.update(status="unresolved",
                        reason=f"概率缺项 {missing} / 越界或非有限 {bad}；不补齐")
            problems.append(f"{qid}: 概率缺项/越界")
            return item
        total = sum((_finite_unit_prob(v) for k, v in probs.items()
                     if k in criteria), Decimal("0"))
        if abs(total - Decimal("1")) > PROB_SUM_TOLERANCE:
            item.update(status="unresolved",
                        reason=f"概率总和 {total} 偏离 1 超出容差"
                               f" {PROB_SUM_TOLERANCE}（官方要求覆盖每个选项且和为 1）")
            problems.append(f"{qid}: 概率总和异常")
            return item
        item.update(choice=choice_val,
                    probabilities={k: float(probs[k]) for k in criteria},
                    selected_probability=float(probs[choice_val]),
                    status="ok")
        if extra:
            item["extra_probability_keys"] = sorted(extra)
            problems.append(f"{qid}: 出现 criteria 之外的选项 {sorted(extra)}")
        return item

    def _parse_noul(self, qid: str, answer: dict,
                    problems: list[str]) -> dict:
        item: dict = {"question_id": qid, "type": "noul", "confidence": None}
        if conf := answer.get("confidence"):
            # 官方 Noul 不返回 confidence；即便返回也只留原值不采用
            item["confidence_provider_returned"] = conf
        value = answer.get("noul")
        dec = _finite_unit_prob(value)
        if dec is None:
            # 字符串 Noul（如"无需澄清"）、bool、越界、NaN 都不是可靠 Noul
            item.update(status="unresolved",
                        reason=f"noul {value!r} 不是 0–1 的有限数值")
            problems.append(f"{qid}: noul 值非法")
            return item
        item.update(noul=float(dec), status="ok")
        return item

    def _parse_score(self, qid: str, question: dict, answer: dict,
                     problems: list[str]) -> dict:
        criteria: list = question.get("criteria") or []
        item: dict = {"question_id": qid, "type": "score"}
        if conf := answer.get("confidence"):
            item["confidence_provider_returned"] = conf
        legend = answer.get("legend")
        if not isinstance(legend, dict) or not legend:
            item.update(status="unresolved", reason="score 答案缺少 legend")
            problems.append(f"{qid}: legend 缺失")
            return item
        value = answer.get("score")
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(float(value)) or not (0 <= value < len(criteria)):
            item.update(status="unresolved",
                        reason=f"score {value!r} 不在 0..{len(criteria) - 1} 范围")
            problems.append(f"{qid}: score 越界")
            return item
        probs = answer.get("probabilities")
        expected_keys = {str(i) for i in range(len(criteria))}
        if not isinstance(probs, dict) or set(probs) != expected_keys:
            item.update(status="unresolved",
                        reason="score 概率键必须是覆盖全部档位的序号字符串")
            problems.append(f"{qid}: score 概率键不符")
            return item
        bad = [k for k, v in probs.items() if _finite_unit_prob(v) is None]
        if bad:
            item.update(status="unresolved", reason=f"概率越界或非有限 {bad}")
            problems.append(f"{qid}: score 概率非法")
            return item
        total = sum((_finite_unit_prob(v) for v in probs.values()), Decimal("0"))
        if abs(total - Decimal("1")) > PROB_SUM_TOLERANCE:
            item.update(status="unresolved", reason=f"概率总和 {total} 偏离 1")
            problems.append(f"{qid}: score 概率总和异常")
            return item
        item.update(score=float(value), legend=dict(legend),
                    probabilities={k: float(v) for k, v in probs.items()},
                    status="ok")
        return item


# request_mapping_version -> 适配器类；`build_adapter` 按此选择，未注册即拒绝。
# 置于文件尾部：类定义在前，避免前向引用。
PROTOCOL_ADAPTERS: dict[str, type] = {
    "tokenhub-hy4-json-v1": TokenHubJsonSchemaProvider,
    "deepseek-flash-json-v1": DeepSeekJsonProvider,
    "jev-state-v1": JevStateProvider,
}
