"""Phase 4A：可替换模型适配器（产品后端，不是 WorkBuddy 开发工具通道）。

职责边界：
- 本模块只负责「把一次结构化请求送到 provider 并如实回报结果」；
- 不理解财报业务、不构造提示词、不校验解释内容、不改任何正式状态；
- 真实 / 模拟 / 关闭三模式严格区分，**任何失败都不静默降级为模板**；
- 调用记录只含身份、时间、状态、耗时与实际返回的 usage；不含密钥、
  不含消息正文；provider 未返回 usage 就是 None，**不编造费用**。

关键诚实约束：已提交的 HY4/TokenHub 协议尚未核实，因此
`PROVIDER_MAPPINGS` 当前为空注册表，`real` 模式在条件不齐时只会返回
`status="unavailable"` + 具体缺失项，不会伪造一次调用或一段解释。
协议经官方文档确认后，只需注册一个 `ProviderMapping` 即可替换调用方式，
无需重写事实、计算、复核内核。
"""
from __future__ import annotations

import json
import math
import os
import socket
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import asdict, dataclass, field, replace
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from string import Template
from typing import Callable, Mapping, Protocol

from .errors import InvalidInput
from .modelconfig import ModelConfig, ModelMode

STATUS_OK = "ok"
STATUS_UNAVAILABLE = "unavailable"
STATUS_AUTH_FAILED = "auth_failed"
STATUS_RATE_LIMITED = "rate_limited"
STATUS_TIMEOUT = "timeout"
STATUS_UPSTREAM_ERROR = "upstream_error"
STATUS_INVALID_FORMAT = "invalid_format"
STATUS_BUDGET_EXCEEDED = "budget_exceeded"
STATUS_DISABLED = "disabled"
STATUS_CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class WorkspaceBudget:
    """工作区级预算（独立于任何单一角色）：按角色隔离之外的总量约束。

    角色 cap 由 `config.max_calls_total` / `config.cost_budget`（按币种）表达；
    工作区 cap 来自本对象，二者**互不推导**——这是修复「角色 cap 与 workspace
    cap 共用字段」的核心：默认全 0 表示「未设置额外工作区总限额」，此时仅角色
    硬上限生效。值为 0 / 缺省对应检查跳过，不把角色上限 0 解释成无限或自动填大数。
    """

    max_calls_total: int = 0
    cost_budget_by_currency: dict[str, float] = field(default_factory=dict)

    def __post_init__(self):
        if type(self.max_calls_total) is not int or self.max_calls_total < 0:
            raise InvalidInput("工作区调用上限必须为非负整数")
        for cur, amount in self.cost_budget_by_currency.items():
            if (not isinstance(cur, str) or not cur or cur != cur.upper()
                    or isinstance(amount, bool) or not isinstance(amount, (int, float))
                    or not math.isfinite(amount) or amount < 0):
                raise InvalidInput("工作区币种预算必须为有限非负数")


@dataclass(frozen=True, slots=True)
class ModelRequest:
    request_id: str
    messages: tuple[dict[str, str], ...]
    max_output_tokens: int
    timeout_seconds: float
    payload_hash: str            # 幂等键：同一逻辑请求可重放
    prompt_version: str
    schema_version: str
    task_id: str = ""            # Phase 4B：单任务调用上限的归属键
    # Phase 4D：协议扩展字段（Jev 不使用 messages；结构化输出需完整 schema）
    response_schema: dict | None = None     # HY4 json_schema 用：本项目完整输出契约
    jev_state: dict | None = None           # Jev state（只 ingest 一次）
    # Phase 4E：官方线协议——question_id → 类型化问题对象的 map
    #（choice: type/instructions/criteria；noul: type/instructions），不是字符串列表。
    jev_questions: Mapping[str, Mapping[str, object]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ModelResult:
    request_id: str
    status: str
    raw_text: str = ""
    model_identity: str = ""
    latency_ms: int | None = None
    usage: dict | None = None      # 仅记录 provider 实际返回；None = 未返回
    error: str = ""
    missing: tuple[str, ...] = ()
    test_double: bool = False     # True = 测试替身，绝不冒充真实调用
    # Phase 4I I1：本次 HTTP 状态，仅由捕获 HTTPError 时的 code 或响应真实
    # status 写入；None 表示本次没有可核验的 HTTP 状态（超时、本地关闭等）。
    http_status: int | None = None
    # Phase 4J：非正常结束（截断/过滤）时的**被拒输出诊断**。旧实现只留一句
    # finish_reason，原始内容直接丢弃，导致「1200 token 为什么不够」只能靠猜。
    # 这里只放结构特征与首尾片段（已脱敏、限长），既不能判成功，也不当证据用。
    output_diagnostics: dict | None = None
    received_text: str = ""  # complete received content, including non-stop/incomplete responses
    finish_reason: str | None = None  # provider protocol enum, not inferred from usage
    # 结构化“空正文”标记：provider 已确认 HTTP 200 / finish=stop 但 content 为
    # 纯空白（JSON 模式已知退化）。调用方要按此字段做定向降级，不得靠匹配
    # 中文错误文案——文案一改，降级就静默失效。
    empty_content: bool = False

    @property
    def ok(self) -> bool:
        return self.status == STATUS_OK and bool(self.raw_text)


@dataclass(frozen=True, slots=True)
class ModelCallRecord:
    request_id: str
    called_at: str
    model_identity: str
    status: str
    latency_ms: int | None
    usage: dict | None
    prompt_version: str
    schema_version: str
    payload_hash: str
    mode: str
    test_double: bool
    error: str = ""
    missing: tuple[str, ...] = ()
    budget: dict | None = None     # Phase 4B：本次调用后的预算账本快照
    http_status: int | None = None  # Phase 4I I1：本次调用回执同源携带
    task_id: str | None = None
    role: str | None = None
    finish_reason: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)


class ProviderAdapter(Protocol):
    def invoke(self, req: ModelRequest) -> ModelResult: ...


@dataclass(frozen=True, slots=True)
class ProviderMapping:
    """由**已核实的官方文档**落盘的请求/响应映射，代码不内置任何厂商格式。"""
    version: str
    request_template: str          # string.Template：$model / $messages / $max_tokens
    response_text_path: str        # 点分路径，支持列表下标，如 choices.0.message.content
    usage_path: str = ""
    content_type: str = "application/json"


# 空注册表：HY4/TokenHub 协议未核实，禁止猜测、禁止默认兼容其他提供商。
PROVIDER_MAPPINGS: dict[str, ProviderMapping] = {}


def register_mapping(mapping: ProviderMapping) -> None:
    """协议经官方文档核实后由开发者调用；本轮不注册任何映射。"""
    if not mapping.version:
        raise InvalidInput("ProviderMapping.version 不能为空")
    PROVIDER_MAPPINGS[mapping.version] = mapping


def _dig(obj, path: str):
    cur = obj
    for part in path.split("."):
        if part == "":
            continue
        if isinstance(cur, list):
            cur = cur[int(part)]
        elif isinstance(cur, dict):
            cur = cur[part]
        else:
            raise KeyError(path)
    return cur


class DisabledProvider:
    """off 模式：不发起任何调用。"""

    def __init__(self, config: ModelConfig):
        self.config = config

    def invoke(self, req: ModelRequest) -> ModelResult:
        return ModelResult(
            request_id=req.request_id, status=STATUS_DISABLED,
            model_identity=f"{self.config.provider}/{self.config.model_id or 'unset'}",
            error="模型模式为 off：本次未发起任何模型调用，也不生成模板解释")


class UnconfiguredProvider:
    """real 模式但前置条件不满足：如实报 unavailable，绝不伪造调用。"""

    def __init__(self, config: ModelConfig, missing: tuple[str, ...]):
        self.config = config
        self.missing = tuple(missing)

    def invoke(self, req: ModelRequest) -> ModelResult:
        return ModelResult(
            request_id=req.request_id, status=STATUS_UNAVAILABLE,
            model_identity=f"{self.config.provider}/{self.config.model_id or 'unset'}",
            error="真实模型调用未执行：前置条件未满足",
            missing=self.missing)


class StubProvider:
    """离线测试替身。**只允许在 stub 模式注入**，结果永久带 test_double=True。

    outcome 可为：ModelResult / str(成功正文) / Exception(故障注入) /
    Callable[[ModelRequest], ModelResult | str | Exception]。
    """

    is_test_double = True         # 复用身份判据：替身结果永不被真实请求复用

    def __init__(self, outcome, *, config: ModelConfig,
                 label: str = "explicit-test-double"):
        self.outcome = outcome
        self.config = config
        self.label = label

    def invoke(self, req: ModelRequest) -> ModelResult:
        value = self.outcome(req) if callable(self.outcome) else self.outcome
        identity = f"stub/{self.label}"
        if isinstance(value, Exception):
            return ModelResult(request_id=req.request_id,
                               status=_classify_exception(value),
                               model_identity=identity, error=str(value),
                               test_double=True)
        if isinstance(value, ModelResult):
            return ModelResult(**{**asdict(value), "request_id": req.request_id,
                                  "test_double": True,
                                  "model_identity": identity})
        return ModelResult(request_id=req.request_id, status=STATUS_OK,
                           raw_text=str(value), model_identity=identity,
                           test_double=True)


class HttpJsonProvider:
    """协议无关的通用 HTTP JSON 适配器。

    构造前提：`provider_contract_verified=True` 且映射已注册。
    本轮 HY4/TokenHub 协议未核实，因此该类**没有被实例化为产品配置**；
    保留它是为了让后续接入只替换调用方式，不改业务内核。
    """

    def __init__(self, config: ModelConfig, mapping: ProviderMapping,
                 *, opener=None):
        if not config.provider_contract_verified:
            raise InvalidInput("provider 协议未核实，禁止构造真实 HTTP 适配器")
        if not config.endpoint or not config.model_id:
            raise InvalidInput("真实调用必须提供 endpoint 与 model ID")
        if not config.credential_available:
            raise InvalidInput("凭据来源不可用，禁止发起真实调用")
        self.config = config
        self.mapping = mapping
        from .providers import _default_urlopen, validate_transport_endpoint
        validate_transport_endpoint(config, injected=opener is not None)
        self._opener = opener or _default_urlopen

    def invoke(self, req: ModelRequest) -> ModelResult:
        identity = f"{self.config.provider}/{self.config.model_id}"
        from .credentials import read_credential
        secret = read_credential(self.config)
        try:
            # 模板是固定 JSON 文本，无法按条件删除字段；0（不由本地限制）在
            # 这条路径退回模板默认上限 6000，并在请求回执里如实体现。
            # 产品主链路走 providers.build_body，那里会真的省略 max_tokens。
            body = Template(self.mapping.request_template).safe_substitute(
                model=self.config.model_id,
                messages=json.dumps(list(req.messages), ensure_ascii=False),
                max_tokens=str(req.max_output_tokens or 6000))
            data = body.encode("utf-8")
            headers = {"Content-Type": self.mapping.content_type,
                       self.config.auth_header:
                           f"{self.config.auth_scheme} {secret}".strip()}
            t0 = time.monotonic()
            request = urllib.request.Request(self.config.endpoint, data=data,
                                             headers=headers, method="POST")
            with self._opener(request, timeout=req.timeout_seconds) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            latency = int((time.monotonic() - t0) * 1000)
        except urllib.error.HTTPError as exc:
            code = getattr(exc, "code", 0)
            status = (STATUS_AUTH_FAILED if code in (401, 403)
                      else STATUS_RATE_LIMITED if code == 429
                      else STATUS_UPSTREAM_ERROR)
            return ModelResult(request_id=req.request_id, status=status,
                               model_identity=identity, error=f"HTTP {code}")
        except (TimeoutError, socket.timeout):
            return ModelResult(request_id=req.request_id, status=STATUS_TIMEOUT,
                               model_identity=identity, error="provider 调用超时")
        except Exception as exc:                       # noqa: BLE001 - 如实分类
            from .providers import redact_secrets
            return ModelResult(request_id=req.request_id,
                               status=_classify_exception(exc),
                               model_identity=identity,
                               error=redact_secrets(exc, self.config.credential_env, secret_values=(secret,)))
        try:
            payload = json.loads(raw)
            text = str(_dig(payload, self.mapping.response_text_path))
            usage = None
            if self.mapping.usage_path:
                try:
                    u = _dig(payload, self.mapping.usage_path)
                    usage = u if isinstance(u, dict) else None
                except (KeyError, IndexError, TypeError, ValueError):
                    usage = None     # 未返回 usage 就不编造
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            return ModelResult(request_id=req.request_id,
                               status=STATUS_INVALID_FORMAT,
                               model_identity=identity, latency_ms=latency,
                               error=f"响应解析失败：{exc}")
        return ModelResult(request_id=req.request_id, status=STATUS_OK,
                           raw_text=text, model_identity=identity,
                           latency_ms=latency, usage=usage)


def _classify_exception(exc: Exception) -> str:
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return STATUS_TIMEOUT
    if isinstance(exc, PermissionError):
        return STATUS_AUTH_FAILED
    return STATUS_UPSTREAM_ERROR


def _role_proxy_opener(config: ModelConfig):
    """按角色读取 FINRISK_ROLE_<ROLE>_PROXY，构造走代理的 opener；未设返回 None。

    仅用于地域受限的上游（当前为 Jev）：目标 host 仍受
    ``validate_transport_endpoint`` 白名单约束，代理只替换出口；复用
    ``_RefuseRedirect`` 护栏，避免代理链路被改道到未知主机。
    """
    role = (config.role or "").upper()
    raw = (os.environ.get(f"FINRISK_ROLE_{role}_PROXY", "").strip() if role else "")
    if not raw:
        return None
    from .providers import _RefuseRedirect
    if raw.lower().startswith("socks"):
        raise InvalidInput(
            "socks 代理暂未接入；请在 VPS 上用 HTTP 代理（例如 gost -L http://:8080），"
            "并设置 FINRISK_ROLE_JEV_PROXY=http://[user:pass@]<host>:<port>")
    from urllib.parse import urlsplit
    invalid_proxy = "代理地址格式非法（需 http://[user:pass@]<host>:<port>）"
    try:
        u = urlsplit(raw)
        hostname, port = u.hostname, u.port
    except ValueError:
        raise InvalidInput(invalid_proxy) from None
    if not hostname or not port:
        raise InvalidInput(invalid_proxy)
    hostport = f"{hostname}:{port}"
    handlers = [urllib.request.ProxyHandler({"http": hostport, "https": hostport})]
    if u.username:
        auth = urllib.request.ProxyBasicAuthHandler()
        auth.add_password(None, hostport, u.username, u.password or "")
        handlers.append(auth)
    handlers.append(_RefuseRedirect)
    # 返回可调用对象（与 _default_urlopen 同签名），而非 OpenerDirector 本身。
    return urllib.request.build_opener(*handlers).open


def build_adapter(config: ModelConfig, *, stub: StubProvider | None = None
                  ) -> ProviderAdapter:
    """按模式选择适配器。real 模式条件不齐时返回 UnconfiguredProvider。

    Phase 4D：协议注册表由 `providers.py` 提供（`ROLE_PROTOCOL` /
    `PROTOCOL_ADAPTERS`），按 `request_mapping_version` 选择按官方文档编码的
    具体适配器；未注册版本仍返回 `UnconfiguredProvider`，不猜测格式。
    """
    if config.is_off:
        return DisabledProvider(config)
    if config.is_stub:
        if stub is None:
            raise InvalidInput("stub 模式必须显式注入测试替身，禁止隐式默认响应")
        return stub
    missing = config.preflight()
    if missing:
        return UnconfiguredProvider(config, missing)
    from .providers import PROTOCOL_ADAPTERS, validate_transport_endpoint
    proxy_opener = _role_proxy_opener(config)
    if proxy_opener is not None:
        # 代理只换出口；目标 host 仍必须在官方白名单内，不能借注入 opener 绕过。
        validate_transport_endpoint(config)
    adapter_cls = PROTOCOL_ADAPTERS.get(config.request_mapping_version)
    if adapter_cls is not None:
        try:
            if proxy_opener is not None:
                return adapter_cls(config, opener=proxy_opener)
            return adapter_cls(config)
        except InvalidInput as exc:
            return UnconfiguredProvider(
                config, missing + (f"adapter_construction_failed: {exc}",))
    mapping = PROVIDER_MAPPINGS.get(config.request_mapping_version)
    if mapping is None:
        return UnconfiguredProvider(
            config, missing + ("provider_mapping_unregistered: "
                               "该协议映射未落盘，禁止猜测请求格式",))
    return HttpJsonProvider(config, mapping)


def _usage_cost(usage) -> float | None:
    """只取 provider 实际返回的数值费用；未返回就是 None，绝不估算或编造。"""
    if not isinstance(usage, dict):
        return None
    for key in ("total_cost", "cost_usd", "total_cost_usd", "cost"):
        value = usage.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
            return float(value)
    nested = usage.get("cost")
    if isinstance(nested, dict):
        for key in ("total", "amount", "usd"):
            value = nested.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
                return float(value)
    return None


def _currency_of(config: ModelConfig) -> str:
    return (getattr(config, "currency", "") or "CNY").strip().upper()


# --------------------------------------------------------------------------- #
# 持久账本存储：sqlite3 事务（Phase 4E，替换 4D 的区域锁 + O_TRUNC 直写）
# --------------------------------------------------------------------------- #
# 选择 sqlite3 的理由（相对保留 JSON）：
# - 单条事务（BEGIN IMMEDIATE）同时提供**跨进程互斥**与**崩溃原子性**：
#   进程在写入中途退出，sqlite 回滚日志保证读到旧完整状态或新完整状态，
#   不存在「截断到写完之间」的窗口，也不需要独立锁文件（4D 的锁文件方案
#   被环境层批量删除保护拦截；4D 改用的超 EOF 区域锁只解决互斥，save 的
#   O_TRUNC 直写仍有短写窗口）；
# - 只维护**一份**权威余额：所有读写都经 sqlite；内存 dict 仅作 path=None
#   的显式测试形态，不与磁盘账本并存互写。
# 不关闭环境保护。初始化/旧版本迁移使用独立SQLite协调库；正常余额仍只有一份。
_SQLITE_MAGIC = b"SQLite format 3\x00"


def _connect_ledger(path: Path, *, timeout: float = 5.0):
    import sqlite3
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True,
                           timeout=max(timeout, 0.05),
                           isolation_level=None)
    conn.execute(f"PRAGMA busy_timeout = {int(max(timeout, 0.05) * 1000)}")
    return conn


@contextmanager
def _windows_migration_lock(path: Path):
    """Serialize cold initialization and legacy conversion on the local host."""
    import ctypes
    from ctypes import wintypes

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    api.CreateMutexW.restype = wintypes.HANDLE
    api.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    api.WaitForSingleObject.restype = wintypes.DWORD
    api.ReleaseMutex.argtypes = api.CloseHandle.argtypes = (wintypes.HANDLE,)
    api.ReleaseMutex.restype = api.CloseHandle.restype = wintypes.BOOL

    key = sha256(os.path.normcase(str(path.resolve())).encode("utf-8")).hexdigest()
    mutex = api.CreateMutexW(None, False, "Global\\FinRiskBudgetMigration-" + key)
    if not mutex:
        raise InvalidInput(f"无法打开预算初始化锁：{path}（WinError {ctypes.get_last_error()}）")
    try:
        wait = api.WaitForSingleObject(mutex, 5000)
        if wait == 0x102:  # WAIT_TIMEOUT
            raise InvalidInput(f"预算初始化锁等待超时：{path}")
        if wait not in (0, 0x80):  # WAIT_OBJECT_0 or WAIT_ABANDONED, both own the mutex
            raise InvalidInput(f"预算初始化锁等待失败：{path}（WinError {ctypes.get_last_error()}）")
        try:
            # Callers recheck the active file and its persisted state under the lock.
            yield
        finally:
            api.ReleaseMutex(mutex)
    finally:
        api.CloseHandle(mutex)


@contextmanager
def _migration_guard(path: Path):
    """Serialize publication and legacy migration across processes."""
    import sqlite3

    # On Windows, simultaneous opens of a fresh SQLite coordinator have both
    # entered BEGIN IMMEDIATE before either process published the active file.
    if os.name == "nt":
        with _windows_migration_lock(path):
            yield
        return
    try:
        conn = sqlite3.connect(str(path) + ".migration-lock.sqlite3", timeout=5,
                               isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield
            conn.execute("COMMIT")
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise InvalidInput("预算迁移被占用或失败，拒绝重置历史") from exc


def _write_state_file(path: Path, state: dict):
    import sqlite3
    conn = sqlite3.connect(str(path))
    try:
        with conn:
            conn.execute("CREATE TABLE ledger_state (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)")
            conn.execute("INSERT INTO ledger_state VALUES(1, ?)",
                         (json.dumps(state, ensure_ascii=False, allow_nan=False),))
    finally:
        conn.close()  # a SQLite transaction context manager does not close the connection


@dataclass
class BudgetLedger:
    """持久化调用预算账本 v3：跨 Runtime / CLI 进程 / 重启仍守住上限。

    Phase 4E 增量（相对 4D v2）：
    - **崩溃原子性**：持久路径改 sqlite3 单事务（BEGIN IMMEDIATE 提交）——
      互斥与原子性同源，进程中途退出后读到旧完整状态或新完整状态，绝不把
      历史余额当 0；空白文件、部分 JSON、无版本、非法数值一律 `InvalidInput`
      fail-closed，严格区分首次初始化与截断丢失；
    - **角色约束真正生效**：调用数与金额按 role 独立计数（`calls_by_role` /
      `by_role` / 角色预占），角色 cap 与工作区 cap **同时**检查取更严——
      DeepSeek 的消耗不再错误占用 HY4 的独立额度；
    - **幂等对账**：reservation_id 用 uuid（不再按毫秒生成可碰撞）；同一
      settlement 重复到达不重复计次/计费；
    - **usage 正规化**：兼容 prompt/completion_tokens 与 Jev 的 input/output
      tokens；费用币种与预占币种冲突时不入账、保留预占保守处理；
    - **诚实迁移**：v1/v2 JSON 迁移后原字节改名保留；v1 未记录币种/角色的
      金额标 `legacy_unallocated`，不猜 CNY 或角色，且在有未归属金额时对
      真实派发 fail-closed（需人工确认归属后才继续）。
    """
    path: Path | None = None
    total_calls: int = 0
    task_calls: dict[str, int] = field(default_factory=dict)
    calls_by_role: dict[str, int] = field(default_factory=dict)             # 4E
    spent_by_currency: dict[str, float] = field(default_factory=dict)      # 账单
    estimated_spent_by_currency: dict[str, float] = field(default_factory=dict)  # 价目估计/保守预占
    reserved_by_currency: dict[str, float] = field(default_factory=dict)   # 在途预占
    reserved_calls: int = 0
    reservations: dict[str, dict] = field(default_factory=dict)
    by_role: dict[str, dict[str, float]] = field(default_factory=dict)     # role -> {currency: 累计}
    settled: dict[str, dict] = field(default_factory=dict)                 # 4E：幂等回执
    legacy_unallocated: bool = False                                        # 4E：存在未归属历史金额
    legacy_role_calls_unknown: bool = False                                 # 4E：历史角色调用数不可知
    cost_unobserved_calls: int = 0
    entries: list[dict] = field(default_factory=list)
    version: int = 3
    # 工作区总预算（独立于角色的额外约束）：来自 RoutePolicy，不持久化（属配置，
    # 非累计状态）。默认值 0 表示「未设置额外工作区总限额」，此时仅角色硬上限生效。
    workspace_budget: WorkspaceBudget = field(default_factory=WorkspaceBudget)

    # -- 兼容属性：单币种视图（跨币种账本上使用会明确报错，不无声相加） --------
    @property
    def _currencies(self) -> set[str]:
        return (set(self.spent_by_currency) | set(self.estimated_spent_by_currency)
                | set(self.reserved_by_currency))

    def spent(self, currency: str | None = None) -> float:
        """某币种的累计支出（账单 + 估计）。不传币种且账本只有一个币种时可用。"""
        cur = (currency or "").strip().upper()
        if not cur:
            curs = self._currencies
            if len(curs) != 1:
                raise InvalidInput(
                    f"账本含多个币种 {sorted(curs)}，必须指定币种后取数")
            cur = next(iter(curs)) if curs else "CNY"
        return (round(self.spent_by_currency.get(cur, 0.0), 8)
                + round(self.estimated_spent_by_currency.get(cur, 0.0), 8))

    # -- 状态序列化（sqlite 单事务的载荷） ------------------------------------
    def _state_payload(self) -> dict:
        return {"version": self.version, "total_calls": self.total_calls,
                "task_calls": self.task_calls,
                "calls_by_role": self.calls_by_role,
                "spent_by_currency": self.spent_by_currency,
                "estimated_spent_by_currency": self.estimated_spent_by_currency,
                "reserved_by_currency": self.reserved_by_currency,
                "reserved_calls": self.reserved_calls,
                "reservations": self.reservations,
                "by_role": self.by_role,
                "settled": self.settled,
                "legacy_unallocated": self.legacy_unallocated,
                "legacy_role_calls_unknown": self.legacy_role_calls_unknown,
                "cost_unobserved_calls": self.cost_unobserved_calls,
                "entries": self.entries[-500:]}

    @classmethod
    def _from_state(cls, path: Path | None, raw: dict) -> "BudgetLedger":
        """Validate persisted v3 state without manufacturing missing history."""
        required = set(cls()._state_payload())
        if not isinstance(raw, dict) or not required <= raw.keys() or type(raw.get("version")) is not int or raw["version"] != 3:
            raise InvalidInput("预算账本版本或必要状态字段缺失，拒绝补零")

        def count(v):
            if type(v) is not int or v < 0:
                raise InvalidInput("预算账本调用计数必须为非负整数")
            return v

        def amount(v):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
                raise InvalidInput("预算账本金额必须为有限非负数")
            return float(v)

        def mapping(v):
            if not isinstance(v, dict) or any(not isinstance(k, str) or not k for k in v):
                raise InvalidInput("预算账本映射结构非法")
            return v

        led = cls(path=path)
        for name in ("total_calls", "reserved_calls", "cost_unobserved_calls"):
            setattr(led, name, count(raw[name]))
        for name in ("task_calls", "calls_by_role"):
            setattr(led, name, {k: count(v) for k, v in mapping(raw[name]).items()})
        for name in ("spent_by_currency", "estimated_spent_by_currency", "reserved_by_currency"):
            values = mapping(raw[name])
            if any(k != k.upper() for k in values):
                raise InvalidInput("预算账本币种非法")
            setattr(led, name, {k: amount(v) for k, v in values.items()})
        led.by_role = {r: {c: amount(v) for c, v in mapping(cur).items()}
                       for r, cur in mapping(raw["by_role"]).items()}
        if any(c != c.upper() for values in led.by_role.values() for c in values):
            raise InvalidInput("预算角色币种非法")
        led.reservations = {}
        sums = {}
        for rid, item in mapping(raw["reservations"]).items():
            if not isinstance(item, dict) or not {"currency", "amount", "task_id", "role"} <= item.keys():
                raise InvalidInput("预算预占明细缺失")
            cur, task, role = item["currency"], item["task_id"], item["role"]
            if not isinstance(cur, str) or not cur or cur != cur.upper() or not isinstance(task, str) or not isinstance(role, str):
                raise InvalidInput("预算预占身份非法")
            value = amount(item["amount"])
            sums[cur] = sums.get(cur, 0.0) + value
            led.reservations[rid] = dict(item)
        if led.reserved_calls != len(led.reservations) or any(
                not math.isclose(sums.get(c, 0), led.reserved_by_currency.get(c, 0), abs_tol=1e-8, rel_tol=0)
                for c in sums.keys() | led.reserved_by_currency.keys()):
            raise InvalidInput("预算预占合计与明细不一致")
        if sum(led.calls_by_role.values()) > led.total_calls or sum(led.task_calls.values()) > led.total_calls:
            raise InvalidInput("预算分项调用数超过总量")
        for name in ("legacy_unallocated", "legacy_role_calls_unknown"):
            if type(raw[name]) is not bool:
                raise InvalidInput("预算历史标志非法")
            setattr(led, name, raw[name])
        led.settled = {}
        for rid, receipt in mapping(raw["settled"]).items():
            if not isinstance(receipt, dict) or not {"request_id", "status", "counted", "at"} <= receipt.keys():
                raise InvalidInput("预算结算回执不完整")
            led.settled[rid] = dict(receipt)
        if not isinstance(raw["entries"], list) or any(not isinstance(e, dict) for e in raw["entries"]):
            raise InvalidInput("预算审计明细非法")
        led.entries = list(raw["entries"])
        return led

    def _ensure_initialized(self):
        """Publish a complete initial SQLite without replacing an existing file."""
        import sqlite3

        if self.path.is_file():
            return
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".init-" + uuid.uuid4().hex + ".tmp")
        try:
            # Prepare independently; only the active-file check and publication
            # need the lock. A waiter discards its candidate if a peer won.
            _write_state_file(temp, self._state_payload())
            with _migration_guard(path):
                if path.is_file():
                    return
                if (any(path.parent.glob(path.name + ".legacy-v*.json"))
                        or any(path.parent.glob(path.stem + ".migrate-*.tmp"))):
                    raise InvalidInput("预算迁移历史存在但active缺失，需核验恢复，拒绝新建零余额")
                os.replace(temp, path)  # guarded, complete-state publication; never exposes an empty active
        except (OSError, sqlite3.Error) as exc:
            raise InvalidInput(
                f"预算账本初始化失败（{type(exc).__name__}: {exc}）；"
                "拒绝在不确定状态下继续") from exc
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass  # An orphan .init file is ignored by load; preserve the primary error.

    @classmethod
    def load(cls, path: Path | None) -> "BudgetLedger":
        if path is None:
            return cls()
        path = Path(path)
        if not path.is_file():
            led = cls(path=path)
            # Do not create a file on read; recovery artifacts forbid guessing first use.
            if list(path.parent.glob(path.name + ".legacy-v*.json")) or list(path.parent.glob(path.stem + ".migrate-*.tmp")):
                raise InvalidInput("预算迁移历史存在但active缺失，拒绝新建零余额")
            return led
        head = path.read_bytes()[:16]
        if not head:
            raise InvalidInput("预算账本为空白，拒绝当新账本重置")
        if not head.startswith(_SQLITE_MAGIC):
            with _migration_guard(path):
                original = path.read_bytes()
                if original.startswith(_SQLITE_MAGIC):
                    return cls.load(path)  # another migrating process already installed it
                try:
                    raw = json.loads(original.decode("utf-8"))
                except (ValueError, UnicodeError) as exc:
                    raise InvalidInput("预算账本损坏，禁止静默重置；拒绝迁移") from exc
                if not isinstance(raw, dict) or type(raw.get("version")) is not int or raw["version"] not in (1, 2):
                    raise InvalidInput("预算账本旧版本非法")
                led = cls._import_legacy(path, raw, raw["version"])
                cls._from_state(path, led._state_payload())
                temp = path.with_name(path.stem + ".migrate-" + uuid.uuid4().hex + ".tmp")
                # Keep the source active throughout preparation. No restart window can see absent history.
                cls(path=temp, **led._state_payload()).save()
                cls.load(temp)
                backup = _reserve_legacy_name(path, raw["version"])
                with backup.open("xb") as fh:
                    fh.write(original)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(temp, path)
                return cls.load(path)
        import sqlite3
        try:
            conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
            try:
                row = conn.execute("SELECT payload FROM ledger_state WHERE id=1").fetchone()
            finally:
                conn.close()
            if row is None:
                raise InvalidInput("预算账本状态缺失，拒绝补零")
            state = json.loads(row[0])
        except (sqlite3.Error, ValueError) as exc:
            raise InvalidInput("预算账本状态损坏或缺失，拒绝补零") from exc
        return cls._from_state(path, state)

    @classmethod
    def _import_legacy(cls, path: Path, raw: dict, ver) -> "BudgetLedger":
        """v1/v2 → v3 迁移：记录金额按原样保留；不知道币种/角色时标
        legacy_unallocated，不猜 CNY 或角色。"""
        def nonnegative(v):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
                raise InvalidInput("旧预算账本金额非法，拒绝转换")
        for name in ("total_calls", "reserved_calls", "cost_unobserved_calls"):
            if name in raw and (type(raw[name]) is not int or raw[name] < 0):
                raise InvalidInput("旧预算账本调用计数非法")
        for name in ("task_calls", "calls_by_role"):
            values = raw.get(name, {})
            if not isinstance(values, dict) or any(type(v) is not int or v < 0 for v in values.values()):
                raise InvalidInput("旧预算账本分项计数非法")
        for name in ("spent_by_currency", "estimated_spent_by_currency", "reserved_by_currency"):
            values = raw.get(name, {})
            if not isinstance(values, dict):
                raise InvalidInput("旧预算账本金额结构非法")
            for v in values.values():
                nonnegative(v)
        if not isinstance(raw.get("by_role", {}), dict):
            raise InvalidInput("旧预算角色分账非法")
        for values in raw.get("by_role", {}).values():
            if not isinstance(values, dict):
                raise InvalidInput("旧预算角色分账非法")
            for v in values.values():
                nonnegative(v)
        if ver == 1:
            nonnegative(raw.get("spent", 0))
        led = cls(path=path,
                  total_calls=int(raw.get("total_calls", 0)),
                  task_calls={str(k): int(v) for k, v in raw.get("task_calls", {}).items()},
                  cost_unobserved_calls=int(raw.get("cost_unobserved_calls", 0)),
                  entries=list(raw.get("entries", ())))
        if ver == 1:
            # v1 只有单币种 `spent`，未记录币种与角色：不猜 CNY，
            # 标 legacy_unallocated（真实派发在此期间 fail-closed，待人工归属）。
            amount = float(raw.get("spent", 0.0))
            if amount > 0:
                led.spent_by_currency["LEGACY"] = amount
                led.by_role.setdefault("legacy_unallocated", {})["LEGACY"] = amount
                led.legacy_unallocated = True
        else:
            led.spent_by_currency = {str(k).upper(): float(v) for k, v in
                                     raw.get("spent_by_currency", {}).items()}
            led.estimated_spent_by_currency = {str(k).upper(): float(v) for k, v in
                                               raw.get("estimated_spent_by_currency", {}).items()}
            led.reserved_by_currency = {str(k).upper(): float(v) for k, v in
                                        raw.get("reserved_by_currency", {}).items()}
            led.reserved_calls = int(raw.get("reserved_calls", 0))
            led.reservations = {str(k): dict(v) for k, v in
                                raw.get("reservations", {}).items()}
            for res in led.reservations.values():
                res.setdefault("role", "")  # v2 did not always identify the role
            led.by_role = {str(r): {str(k).upper(): float(v) for k, v in cur.items()}
                           for r, cur in raw.get("by_role", {}).items()}
            # v2 未按角色记录调用数：保守标记，角色 cap 检查按上界处理
            led.legacy_role_calls_unknown = led.total_calls > 0 and not led.calls_by_role
        led.legacy_unallocated = led.legacy_unallocated or any(
            k.upper() == "LEGACY" for k in led.spent_by_currency)
        return led

    def refresh(self) -> "BudgetLedger":
        """在**执行点**重读持久账本，丢弃可能已过期的内存快照。"""
        if self.path is None:
            return self
        fresh = type(self).load(self.path)
        self._absorb(fresh)
        return self

    def _absorb(self, fresh: "BudgetLedger") -> None:
        self.total_calls = fresh.total_calls
        self.task_calls = dict(fresh.task_calls)
        self.calls_by_role = dict(fresh.calls_by_role)
        self.spent_by_currency = dict(fresh.spent_by_currency)
        self.estimated_spent_by_currency = dict(fresh.estimated_spent_by_currency)
        self.reserved_by_currency = dict(fresh.reserved_by_currency)
        self.reserved_calls = fresh.reserved_calls
        self.reservations = dict(fresh.reservations)
        self.by_role = {r: dict(cur) for r, cur in fresh.by_role.items()}
        self.settled = dict(fresh.settled)
        self.legacy_unallocated = fresh.legacy_unallocated
        self.legacy_role_calls_unknown = fresh.legacy_role_calls_unknown
        self.cost_unobserved_calls = fresh.cost_unobserved_calls
        self.entries = list(fresh.entries)

    def _read_write(self, *, timeout: float, mutate) -> dict:
        """锁内（BEGIN IMMEDIATE）读最新状态 → mutate() → 原子提交。

        返回 mutate() 的结果；占用超时或事务失败一律 InvalidInput fail-closed。
        """
        import sqlite3
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_initialized()
        conn = _connect_ledger(self.path, timeout=timeout)
        try:
            conn.execute("BEGIN IMMEDIATE")           # 跨进程互斥点
            row = conn.execute(
                "SELECT payload FROM ledger_state WHERE id = 1").fetchone()
            if row is None:
                raise InvalidInput("预算账本状态缺失，拒绝补零")
            try:
                state = json.loads(row[0])
            except ValueError as exc:
                raise InvalidInput("预算账本状态损坏，拒绝补零") from exc
            self._absorb(type(self)._from_state(self.path, state))
            out = mutate()
            payload = json.dumps(self._state_payload(), ensure_ascii=False)
            conn.execute("INSERT OR REPLACE INTO ledger_state (id, payload) "
                         "VALUES (1, ?)", (payload,))
            conn.execute("COMMIT")
            return out
        except sqlite3.OperationalError as exc:
            try:
                conn.execute("ROLLBACK")
            except Exception:                          # noqa: BLE001
                pass
            raise InvalidInput(
                f"预算账本被其他进程占用或写入失败，拒绝无锁继续：{self.path}（{exc}）")
        except InvalidInput:
            try:
                conn.execute("ROLLBACK")
            except Exception:                          # noqa: BLE001
                pass
            raise
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:                          # noqa: BLE001
                pass
            raise
        finally:
            conn.close()

    # -- 判定（调用方在锁内使用；锁外只做预检） -----------------------------
    def _role_reserved(self, role: str, currency: str | None = None
                       ) -> tuple[int, float]:
        """该角色的在途预占：调用数与（可选币种下的）金额。"""
        n, amount = 0, 0.0
        for r in self.reservations.values():
            if r.get("role") != role:
                continue
            n += 1
            if currency is None or r.get("currency") == currency:
                amount += float(r.get("amount", 0.0))
        return n, amount

    def _role_calls_effective(self, role: str) -> int:
        """角色已用调用数：历史账本角色数不可知时，用 total_calls 作保守上界。"""
        if role in self.calls_by_role:
            return self.calls_by_role[role]
        if self.legacy_role_calls_unknown:
            return self.total_calls
        return 0

    def _task_calls_for_role(self, task_key: str, role: str) -> int:
        total = self.task_calls.get(task_key, 0)
        if not role:
            return total
        settled = [entry.get("role") for entry in self.settled.values()
                   if entry.get("counted") and (entry.get("task_id") or "_unscoped_") == task_key]
        # Historical calls without a role or receipt count against every role.
        return (sum(1 for assigned in settled if not assigned or assigned == role)
                + max(0, total - len(settled)))

    def _check_locked(self, config: ModelConfig, task_id: str,
                      est_amount: float = 0.0, est_currency: str = "",
                      *, ws: "WorkspaceBudget | None" = None
                      ) -> str | None:
        numeric = config.numeric_problems() if hasattr(config, "numeric_problems") else ""
        if numeric:
            return f"call_budget_invalid: 配置数值非法（{numeric}）"
        # 次数上限语义：>0 = 硬上限；0 = 显式不限（用户要求的“每日调用不限”）。
        # 负数在 numeric_problems 已拒绝。金额与工作区约束不受此项影响。
        if config.max_calls_total < 0 or config.max_calls_per_task < 0:
            return "call_budget_invalid: 调用次数为负"
        if self.legacy_unallocated:
            return ("legacy_unallocated_requires_human: 账本存在未归属的历史金额"
                    "（不猜币种/角色），真实派发暂停；请人工确认归属后迁移")
        role = (getattr(config, "role", "") or "").strip()
        cur = (est_currency or _currency_of(config)).strip().upper()
        # 调用数：工作区总量（独立作用域）与角色独立计数分别检查，互不复用字段。
        # 工作区总上限仅在显式配置（ws.max_calls_total > 0）时生效，否则仅角色硬上限。
        if ws is not None and ws.max_calls_total > 0:
            if self.total_calls + self.reserved_calls >= ws.max_calls_total:
                return (f"max_calls_total_exceeded(workspace): 工作区总调用已用 "
                        f"{self.total_calls}（在途 {self.reserved_calls}）"
                        f"/ 工作区上限 {ws.max_calls_total}")
        if role:
            n_role, _a = self._role_reserved(role)
            role_used = self._role_calls_effective(role) + n_role
            if config.max_calls_total > 0 and role_used >= config.max_calls_total:
                return (f"max_calls_total_exceeded(role={role}): 角色已用 "
                        f"{role_used}（在途 {n_role}）/ 上限 {config.max_calls_total}")
        else:
            # 未按角色配置（role 为空）：拿不到角色口径，退回**保守总量**约束，
            # 绝不因为「没有角色」而让调用上限失效（fail-open）。
            if config.max_calls_total > 0 \
                    and self.total_calls + self.reserved_calls >= config.max_calls_total:
                return (f"max_calls_total_exceeded(global): 未按角色配置，按总量"
                        f"已用 {self.total_calls}（在途 {self.reserved_calls}）"
                        f"/ 上限 {config.max_calls_total}")
        key = task_id or "_unscoped_"
        used_for_task = self._task_calls_for_role(key, role)
        reserved_for_task = sum(
            1 for r in self.reservations.values() if r.get("task_id") == key
            and (not role or not r.get("role") or r["role"] == role)
        )
        if config.max_calls_per_task > 0 \
                and used_for_task + reserved_for_task >= config.max_calls_per_task:
            return (f"max_calls_per_task_exceeded: 任务 {key}（{role or 'global'}）已用 "
                    f"{used_for_task}（在途 {reserved_for_task}）"
                    f"/ 上限 {config.max_calls_per_task}")
        committed = (self.spent_by_currency.get(cur, 0.0)
                     + self.estimated_spent_by_currency.get(cur, 0.0))
        reserved = self.reserved_by_currency.get(cur, 0.0)
        # 工作区按币种总预算（独立作用域）：仅当该币种显式配置才生效。
        if ws is not None:
            ws_cost = ws.cost_budget_by_currency.get(cur, 0.0)
            if ws_cost > 0 and committed + reserved >= ws_cost:
                return (f"cost_budget_exhausted(workspace): 币种 {cur} 工作区已累计 "
                        f"{committed:.8f}（在途预占 {reserved:.8f}）"
                        f"/ 工作区预算 {ws_cost}")
            if ws_cost > 0 and est_amount > 0 \
                    and committed + reserved + est_amount > ws_cost:
                return (f"cost_budget_exhausted(workspace): 本次保守估计 "
                        f"{est_amount:.8f}（{cur}）+ 工作区已累计 {committed:.8f}"
                        f"（在途 {reserved:.8f}）> 工作区预算 {ws_cost}，派发前拦截")
        if role and config.cost_budget > 0:
            # 角色独立金额约束：其他角色的消耗不计入本角色 cap（分账不相加）。
            role_spent = self.by_role.get(role, {}).get(cur, 0.0)
            _, role_reserved_amount = self._role_reserved(role, cur)
            if role_spent + role_reserved_amount >= config.cost_budget:
                return (f"cost_budget_exhausted(role={role}): 角色币种 {cur} 已累计 "
                        f"{role_spent:.8f}（在途 {role_reserved_amount:.8f}）"
                        f"/ 角色预算 {config.cost_budget}")
            if est_amount > 0 and role_spent + role_reserved_amount + est_amount \
                    > config.cost_budget:
                return (f"cost_budget_exhausted(role={role}): 本次保守估计 "
                        f"{est_amount:.8f}（{cur}）+ 角色已累计 "
                        f"{role_spent:.8f}（在途 {role_reserved_amount:.8f}）"
                        f"> 角色预算 {config.cost_budget}，派发前拦截")
        elif config.cost_budget > 0:
            # 未按角色配置：同样退回**保守总量**约束（不能因无角色而失效）。
            if committed + reserved >= config.cost_budget:
                return (f"cost_budget_exhausted(global): 未按角色配置，币种 {cur} "
                        f"已累计 {committed:.8f}（在途 {reserved:.8f}）"
                        f"/ 预算 {config.cost_budget}")
            if est_amount > 0 and committed + reserved + est_amount \
                    > config.cost_budget:
                return (f"cost_budget_exhausted(global): 未按角色配置，本次保守"
                        f"估计 {est_amount:.8f}（{cur}）+ 已累计 {committed:.8f}"
                        f"（在途 {reserved:.8f}）> 预算 {config.cost_budget}，"
                        "派发前拦截")
        return None

    def check(self, config: ModelConfig, task_id: str) -> str | None:
        """锁外预检：返回阻塞原因；None 表示当前快照下允许本次调用。"""
        self.refresh()
        return self._check_locked(config, task_id, ws=self.workspace_budget)

    # -- 事前预占 / 事后对账 ------------------------------------------------
    def reserve(self, config: ModelConfig, task_id: str,
                est_amount: float, est_currency: str,
                *, lock_timeout: float = 5.0) -> dict:
        """请求前原子预占：事务内刷新 → 判定 → 写入预占 → 原子提交。"""
        if isinstance(est_amount, bool) or not math.isfinite(est_amount) or est_amount < 0:
            raise InvalidInput("预算预占金额非法")
        if self.path is None:
            # 无持久账本（仅测试显式注入）：退化为内存预占，不宣称跨进程安全。
            blocker = self._check_locked(config, task_id, est_amount, est_currency,
                                         ws=self.workspace_budget)
            if blocker:
                return {"reserved": False, "blocker": blocker,
                        "reservation_id": ""}
            rid = "RES-" + uuid.uuid4().hex
            self._add_reservation_locked(rid, config, task_id, est_amount,
                                         est_currency)
            return {"reserved": True, "blocker": None, "reservation_id": rid}

        def mutate() -> dict:
            blocker = self._check_locked(config, task_id, est_amount, est_currency,
                                         ws=self.workspace_budget)
            if blocker:
                return {"reserved": False, "blocker": blocker,
                        "reservation_id": ""}
            rid = "RES-" + uuid.uuid4().hex
            self._add_reservation_locked(rid, config, task_id, est_amount,
                                         est_currency)
            return {"reserved": True, "blocker": None, "reservation_id": rid}

        return self._read_write(timeout=lock_timeout, mutate=mutate)

    def _add_reservation_locked(self, rid: str, config: ModelConfig,
                                task_id: str, est_amount: float,
                                est_currency: str) -> None:
        cur = est_currency.upper()
        role = (getattr(config, "role", "") or "").strip()
        self.reservations[rid] = {"currency": cur, "amount": est_amount,
                                  "task_id": task_id or "_unscoped_", "role": role,
                                  "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        self.reserved_calls += 1
        self.reserved_by_currency[cur] = \
            self.reserved_by_currency.get(cur, 0.0) + est_amount

    def _release_locked(self, rid: str) -> dict | None:
        res = self.reservations.pop(rid, None)
        if res is None:
            return None
        self.reserved_calls = max(0, self.reserved_calls - 1)
        cur = res["currency"]
        self.reserved_by_currency[cur] = max(
            0.0, self.reserved_by_currency.get(cur, 0.0) - res["amount"])
        return res

    def _add_role_locked(self, role: str, currency: str, amount: float) -> None:
        if not role:
            return
        bucket = self.by_role.setdefault(role, {})
        bucket[currency] = round(bucket.get(currency, 0.0) + amount, 8)

    def settle(self, reservation_id: str, config: ModelConfig, task_id: str,
               result: ModelResult, *, usage=None) -> dict:
        """返回后对账：真实计数入账、未发出全额释放、未知结局保留预占。

        幂等：同一 reservation_id 重复到达（重放/重试对账）不重复计次计费。
        """
        def mutate() -> dict:
            if reservation_id and reservation_id in self.settled:
                receipt = self.settled[reservation_id]
                if (receipt["request_id"] != result.request_id
                        or receipt.get("task_id", task_id) != task_id
                        or receipt.get("role", config.role) != config.role):
                    raise InvalidInput("结算重放身份不匹配")
                return self.snapshot()      # 事务内二次确认（并发重放）
            res = self.reservations.get(reservation_id)
            if res is None:
                raise InvalidInput("结算预占不存在，拒绝伪造消费历史")
            if (res["task_id"] or "_unscoped_") != (task_id or "_unscoped_") or res["role"] != config.role:
                raise InvalidInput("结算任务或角色与预占不匹配")
            self._commit_locked(reservation_id, config, task_id, result, usage)
            return self.snapshot()

        if self.path is None:
            return mutate()
        return self._read_write(timeout=5.0, mutate=mutate)

    def _commit_locked(self, reservation_id: str, config: ModelConfig,
                       task_id: str, result: ModelResult, usage) -> None:
        counted = (result.status not in (STATUS_UNAVAILABLE, STATUS_DISABLED)
                   and not result.test_double)
        cur = _currency_of(config)
        role = (getattr(config, "role", "") or "").strip()
        actual = _usage_cost(usage)
        usage_currency = ""
        if isinstance(usage, dict) and isinstance(usage.get("currency"), str):
            usage_currency = usage["currency"].strip().upper()
        res = self._release_locked(reservation_id)
        res_amount = res["amount"] if res else 0.0
        res_cur = (res["currency"] if res else cur)
        currency_conflict = bool(
            actual is not None and usage_currency
            and usage_currency != res_cur)
        entry = {
            "request_id": result.request_id,
            "reservation_id": reservation_id,
            "task_id": task_id,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "mode": config.mode, "role": role, "status": result.status,
            "test_double": bool(result.test_double), "counted": counted,
            "currency": res_cur,
            "reserved_amount": res_amount,
            "cost_provider": actual, "cost_estimate": None,
            "cost_basis": "none",
            "cost_unobserved": False,
            "currency_conflict": currency_conflict,
        }
        if counted:
            self.total_calls += 1
            if role:
                self.calls_by_role[role] = self.calls_by_role.get(role, 0) + 1
            key = task_id or "_unscoped_"
            self.task_calls[key] = self.task_calls.get(key, 0) + 1
            if currency_conflict:
                # 费用币种与预占币种冲突且无明确换算政策：不按预占币种入账，
                # 保守保留预占金额作为估计支出；provider 声明值只留原始记录。
                keep = res_amount if res_amount > 0 else 0.0
                self.estimated_spent_by_currency[res_cur] = round(
                    self.estimated_spent_by_currency.get(res_cur, 0.0) + keep, 8)
                entry["cost_estimate"] = keep
                entry["cost_basis"] = "currency_conflict_kept_reservation"
                entry["cost_provider_declared_currency"] = usage_currency
                entry["cost_unobserved"] = True
                if keep > 0:
                    self._add_role_locked(role, res_cur, keep)
            elif actual is not None:
                # 账单金额：provider 实际返回，如实入账
                self.spent_by_currency[res_cur] = round(
                    self.spent_by_currency.get(res_cur, 0.0) + actual, 8)
                entry["cost_basis"] = "provider_bill"
                self._add_role_locked(role, res_cur, actual)
            else:
                est = None
                try:
                    from .providers import estimate_usage_cost
                    est_pair = estimate_usage_cost(config, usage)
                    est = est_pair[0] if est_pair else None
                except Exception:                      # noqa: BLE001
                    est = None
                if est is not None:
                    # 价目估计：如实用量 × 已核实价目，标 estimate，不是账单
                    self.estimated_spent_by_currency[res_cur] = round(
                        self.estimated_spent_by_currency.get(res_cur, 0.0) + est, 8)
                    entry["cost_estimate"] = est
                    entry["cost_basis"] = "price_estimate"
                    self._add_role_locked(role, res_cur, est)
                else:
                    # 连用量都没有：把预占金额转为保守支出，费用仍标未知
                    keep = res_amount if res_amount > 0 else 0.0
                    if keep > 0:
                        self.estimated_spent_by_currency[res_cur] = round(
                            self.estimated_spent_by_currency.get(res_cur, 0.0) + keep, 8)
                    self.cost_unobserved_calls += 1
                    entry["cost_estimate"] = keep if keep > 0 else None
                    entry["cost_basis"] = ("reservation_kept" if keep > 0
                                           else "unobserved")
                    entry["cost_unobserved"] = True
                    if keep > 0:
                        self._add_role_locked(role, res_cur, keep)
        self.entries.append(entry)
        if reservation_id:
            self.settled[reservation_id] = {
                "request_id": result.request_id, "status": result.status,
                "counted": counted, "at": entry["at"],
                "task_id": task_id, "role": role}

    def snapshot(self) -> dict:
        return {"total_calls": self.total_calls,
                "task_calls": dict(self.task_calls),
                "calls_by_role": dict(self.calls_by_role),
                "spent_by_currency": {k: round(v, 8) for k, v in
                                      self.spent_by_currency.items()},
                "estimated_spent_by_currency": {k: round(v, 8) for k, v in
                                                self.estimated_spent_by_currency.items()},
                "reserved_by_currency": {k: round(v, 8) for k, v in
                                         self.reserved_by_currency.items()},
                "reserved_calls": self.reserved_calls,
                "by_role": {r: {k: round(v, 8) for k, v in cur.items()}
                            for r, cur in self.by_role.items()},
                "settled_count": len(self.settled),
                "legacy_unallocated": self.legacy_unallocated,
                "legacy_role_calls_unknown": self.legacy_role_calls_unknown,
                "cost_unobserved_calls": self.cost_unobserved_calls,
                "ledger_persistent": self.path is not None}

    def save(self) -> None:
        """整状态原子提交（迁移与显式保存用；reserve/settle 走 _read_write）。"""
        if self.path is None:
            return

        def mutate() -> None:
            return None

        self._read_write(timeout=5.0, mutate=mutate)


def _reserve_legacy_name(path: Path, ver) -> Path:
    """为迁移保留的旧账本选一个不覆盖任何既有文件的名字。"""
    base = path.with_suffix(path.suffix + f".legacy-v{ver}.json")
    if not base.exists():
        return base
    stamp = uuid.uuid4().hex
    return path.with_suffix(path.suffix + f".legacy-v{ver}-{stamp}.json")


class ModelRuntime:
    """持久预算约束 + 调用记录（JSONL，不含密钥与消息正文）。

    Phase 4D：invoke = **锁内原子预占 → 派发 → 锁内对账**。
    - 预占包含调用数与保守成本估计（价目未知时用 `unknown_cost_reserve`）；
    - `unavailable` / `disabled` 未发出请求，对账全额释放；
    - 超时 / 上游错误等未知结局保留预占，不退回额度再无限重发；
    - `self.calls` 只是本实例诊断计数，上限判定一律走持久账本。
    """

    def __init__(self, config: ModelConfig, adapter: ProviderAdapter,
                 *, log_path: str | Path | None = None,
                 budget: BudgetLedger | None = None,
                 workspace_budget: "WorkspaceBudget | None" = None):
        # Phase 4E：身份一致性——仅改 Runtime.config 而真实 adapter 仍握另一份
        # 配置不算身份核对完成；不一致直接拒绝构造。
        adapter_cfg = getattr(adapter, "config", None)
        if adapter_cfg is not None and adapter_cfg != config:
            raise InvalidInput(
                "adapter 与 runtime 配置不一致："
                f"adapter 持有 provider={adapter_cfg.provider!r}/"
                f"model={adapter_cfg.model_id!r}，runtime 为 "
                f"provider={config.provider!r}/model={config.model_id!r}；"
                "拒绝以错配身份派发")
        self.config = config
        self.adapter = adapter
        self.log_path = Path(log_path) if log_path else None
        self.budget = budget if budget is not None else BudgetLedger()
        # 工作区总预算来自 RoutePolicy，属配置而非累计状态，不持久化；覆盖式写入。
        if workspace_budget is not None:
            self.budget.workspace_budget = workspace_budget
        self.calls = 0
        self.records: list[ModelCallRecord] = []

    def _conservative_estimate(self, req: ModelRequest) -> tuple[float, str]:
        """请求前的保守成本估计：(金额, 币种)。价目未知时回退 unknown_cost_reserve。"""
        try:
            from .providers import estimate_request_cost
            pair = estimate_request_cost(self.config, req)
            if pair is not None:
                return pair
        except Exception:                              # noqa: BLE001 - 估计失败走保守回退
            pass
        reserve = getattr(self.config, "unknown_cost_reserve", 0.0) or 0.0
        return reserve, _currency_of(self.config)

    def invoke(self, req: ModelRequest) -> tuple[ModelResult, ModelCallRecord]:
        identity = f"{self.config.provider}/{self.config.model_id or 'unset'}"

        def _mark(result: ModelResult) -> ModelResult:
            # I1：适配器被声明为替身时，逐条结果/回执留痕；真实适配器不受影响。
            if getattr(self.adapter, "is_test_double", False) and not result.test_double:
                return replace(result, test_double=True)
            return result

        # 执行点预检（锁外快照，仅用于提前返回友好错误；权威判定在预占锁内）。
        self.budget.refresh()
        blocker = self.budget.check(self.config, req.task_id)
        if blocker:
            result = ModelResult(
                request_id=req.request_id, status=STATUS_BUDGET_EXCEEDED,
                model_identity=identity, error=f"调用预算入口拦截：{blocker}")
            return _mark(result), self._record(req, _mark(result), None)
        est_amount, est_cur = self._conservative_estimate(req)
        # Phase 4E：价目未知且未配置保守预占时，已确认的金额预算无法约束本次
        # 消耗——拒绝真实派发，不按「零费用」放行。
        if (self.config.is_real and self.config.cost_budget > 0
                and est_amount <= 0):
            result = ModelResult(
                request_id=req.request_id, status=STATUS_BUDGET_EXCEEDED,
                model_identity=identity,
                error="unknown_price_without_reserve: 价目未知且未配置"
                      " unknown_cost_reserve 保守预占，无法把本次消耗纳入"
                      "预算约束，拒绝真实派发")
            return _mark(result), self._record(req, _mark(result), None)
        res = self.budget.reserve(self.config, req.task_id, est_amount, est_cur)
        if not res["reserved"]:
            result = ModelResult(
                request_id=req.request_id, status=STATUS_BUDGET_EXCEEDED,
                model_identity=identity,
                error=f"调用预算预占失败：{res['blocker']}")
            return _mark(result), self._record(req, _mark(result), None)
        t0 = time.monotonic()
        try:
            result = self.adapter.invoke(req)
        except Exception as exc:                       # noqa: BLE001
            from .providers import redact_secrets
            result = ModelResult(request_id=req.request_id,
                                 status=_classify_exception(exc),
                                 error=redact_secrets(f"适配器异常：{exc}", self.config.credential_env))
        # I1：适配器已被声明为传输/协议替身时，逐条结果与回执必须留痕；
        # 产品真实适配器默认不设该标志，绝不把真实调用标成替身。
        result = _mark(result)
        # 本实例派发计数：unavailable/disabled 未发出请求，不计入。
        if result.status not in (STATUS_UNAVAILABLE, STATUS_DISABLED):
            self.calls += 1
        elapsed = int((time.monotonic() - t0) * 1000)
        if result.error:
            from .providers import redact_secrets
            result = ModelResult(**{**asdict(result), "error": redact_secrets(result.error, self.config.credential_env)})
        if result.latency_ms is None and result.status == STATUS_OK:
            result = ModelResult(**{**asdict(result), "latency_ms": elapsed})
        acct = self.budget.settle(res["reservation_id"], self.config,
                                  req.task_id, result, usage=result.usage)
        record = self._record(req, result, elapsed, budget=acct)
        return result, record

    def _record(self, req: ModelRequest, result: ModelResult,
                elapsed: int | None, *, budget: dict | None = None) -> ModelCallRecord:
        rec = ModelCallRecord(
            request_id=req.request_id,
            called_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            model_identity=result.model_identity or
            f"{self.config.provider}/{self.config.model_id or 'unset'}",
            status=result.status,
            latency_ms=result.latency_ms if result.latency_ms is not None else elapsed,
            usage=result.usage,
            prompt_version=req.prompt_version,
            schema_version=req.schema_version,
            payload_hash=req.payload_hash,
            mode=self.config.mode,
            test_double=result.test_double,
            error=result.error,
            missing=result.missing,
            budget=budget,
            http_status=result.http_status,
            finish_reason=result.finish_reason,
            task_id=req.task_id or None,
            role=self.config.role or None,
        )
        self.records.append(rec)
        if self.log_path:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec.as_dict(), ensure_ascii=False) + "\n")
        return rec
