"""T6 本地工作台：一个回环地址上的单页应用 + 只读接口 + 受控写接口。

设计约束（对着旧错定的）：

1. **一套业务规则**：读走 `api.py`（与 CLI 同源），写走 `actions.py`（与 CLI 同源）。
   本文件不计算任何指标、不判断门禁、不拼报告。
2. **不是"隐藏按钮"**：所有写接口在服务端重新校验版本 / 依据 / 预览摘要；
   前端按钮只是一个入口。
3. **复核来源由工作区模式决定**（`ws.ui_review_source`），不从请求参数取，
   前端无法把 test 事件写成 human。
4. **本地不等于无防护**：写操作要求一次性令牌 + JSON + 同源校验，
   避免任意网页在 localhost 上触发状态修改。这只是最低限度的请求保护，
   不构成身份认证（reviewer 仍是审计标签）。
5. **不做假聊天**：没有模型时不提供自然语言理解入口，只提供明确表单。
"""
from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import secrets
import threading
import traceback
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .. import actions, api
from ..errors import (AssertionReviewUnavailable, BasisConflict, ExportConflict, IdempotencyConflict,
                      InvalidInput, TaskIsolationViolation, VersionConflict, WorkspaceModeMismatch)
from ..service import Workspace

STATIC = Path(__file__).parent / "static"
STATIC_FILES = {"research.js": "text/javascript; charset=utf-8",
                "chat.js": "text/javascript; charset=utf-8",
                "chat.css": "text/css; charset=utf-8",
                "websearch.js": "text/javascript; charset=utf-8",
                "app.js": "text/javascript; charset=utf-8",
                "wealth.js": "text/javascript; charset=utf-8",
                "evidence.js": "text/javascript; charset=utf-8",
                "workflow.js": "text/javascript; charset=utf-8",
                "app.css": "text/css; charset=utf-8",
                "index.html": "text/html; charset=utf-8",
                "wealth.html": "text/html; charset=utf-8",
                "evidence.html": "text/html; charset=utf-8",
                "workflow.html": "text/html; charset=utf-8"}

#: 进程内会话表：多轮上下文只在内存，进程退出即失效（见 capability/session.py）。
_SESSIONS = None
_SESSIONS_LOCK = threading.Lock()


#: 长记忆通道的开关：只有显式设置该环境变量才启用会话记忆。
MEMORY_ENV = "FINRISK_SESSION_MEMORY_DIR"


def session_memory():
    """会话长记忆库：**默认关闭**，`FINRISK_SESSION_MEMORY_DIR` 显式设置才建。

    为什么默认关闭：记忆库要落一个 SQLite 文件。默认开启意味着"本地工作台
    跑一次"就多出一份没人审批的对话派生数据；要求显式指定目录，等于运营者
    明确同意落盘。不给目录时 `None`，`DialogueSessions` 的行为与旧版一致。
    """
    raw = (os.environ.get(MEMORY_ENV) or "").strip()
    if not raw:
        return None
    from ..capability.memory import MemoryStore
    return MemoryStore(Path(raw) / "memory.db")


def dialogue_sessions():
    """懒加载单例。测试可以调 `reset_dialogue_sessions()` 拿到干净状态。"""
    global _SESSIONS
    with _SESSIONS_LOCK:
        if _SESSIONS is None:
            from ..capability.session import DialogueSessions
            _SESSIONS = DialogueSessions(memory=session_memory())
        return _SESSIONS


def reset_dialogue_sessions():
    global _SESSIONS
    with _SESSIONS_LOCK:
        old, _SESSIONS = _SESSIONS, None
    if old is not None and getattr(old, "memory", None) is not None:
        try:
            old.memory.close()          # type: ignore[attr-defined]
        except Exception:               # noqa: BLE001 - 关库失败不该影响重置
            pass


def skill_catalog() -> dict:
    """技能与工作流的只读视图。**每次都重新算计划**，因为"能不能跑"是状态。"""
    from ..capability.tool_registry import build_default_registry
    from ..skills import build_skills, build_workflows, n_coverage, plan

    tools = build_default_registry()
    skills = build_skills(tool_names=tools.names())
    workflows = build_workflows()
    plans = {wf.wf_id: plan(wf, skills) for wf in workflows}
    return {
        "contract": "skill-view-v1",
        "skills": skills.stats(),
        "catalog": skills.describe(),
        "workflows": [{**plans[wf.wf_id].as_dict(), "name": wf.name,
                       "notes": list(wf.notes)} for wf in workflows],
        "n_coverage": n_coverage(workflows, skills, plans),
        "tools": [{"name": t["name"], "side_effect": t["side_effect"],
                   "requires_confirmation": t["requires_confirmation"]}
                  for t in tools.describe()],
        "note": ("implemented=false 表示契约已登记、执行体未绑定；"
                 "工作流 blocked 表示这一步现在跑不了，不是执行失败"),
    }


def workflow_catalog(task_id: str | None = None, workspace=None) -> dict:
    """工作流页面用的视图：计划 + N 覆盖 + 当前任务能不能喂进这条链。

    `runnable` 是**编排层**的结论（每一步都有执行体）；`inputs_ready` 是
    **数据层**的结论（这个任务有没有文件/事实）。两者必须分开报：一条链可能
    编排上完全能跑，但当前库里没有数据，跑出来只会是 needs_info。
    """
    from ..skills import (build_execution, build_skills, build_workflows,
                          n_coverage, plan)

    skills = build_skills()
    workflows = build_workflows()
    plans = {wf.wf_id: plan(wf, skills) for wf in workflows}
    executions = build_execution()
    task_info = None
    if workspace is not None and task_id:
        try:
            task = workspace.store.tasks.get(task_id)
            task_info = {
                "task_id": task.task_id, "task_type": task.task_type,
                "listing_id": task.listing_id,
                "period": [task.period_start.isoformat(), task.period_end.isoformat()],
                "period_type": task.period_type.value,
                "report_type": task.report_type, "focus": list(task.focus),
                "state": task.state, "version": task.version,
                "documents": len(workspace.store.documents.list(task.task_id)),
                "claims": len(workspace.store.claims.list(task.task_id)),
            }
        except KeyError:
            task_info = {"error": "task_not_found", "task_id": task_id}

    return {
        "contract": "workflow-view-v1",
        "task": task_info,
        "workflows": [{
            **plans[wf.wf_id].as_dict(),
            "name": wf.name, "line": wf.line, "notes": list(wf.notes),
            "nodes": [{"skill_id": n.skill_id, "needs": list(n.needs),
                       "optional": n.optional} for n in wf.nodes],
            "execution": [r.as_dict() for r in executions
                          if r.workflow_id == wf.wf_id],
        } for wf in workflows],
        "n_coverage": n_coverage(workflows, skills, plans),
        "skills": skills.stats(),
        "note": ("runnable 只表示每一步都有执行体；能不能产出结果取决于当前任务"
                 "有没有文件与事实。页面不会替你补数据。"),
    }


#: 检索取证：注册表只建一次（索引哈希每次调用重算，避免缓存成"看起来还在"）。
_EVIDENCE = None
_EVIDENCE_LOCK = threading.Lock()


def evidence_bundle_registry():
    """返回 (注册表, 绑定情况, 本地索引, 外网客户端)；外网客户端按需构造。"""
    global _EVIDENCE
    with _EVIDENCE_LOCK:
        if _EVIDENCE is None:
            from .. import build
            from ..evidence import build_registry, default_index

            index = default_index(build.ROOT)
            reg, binding = build_registry(index=index)
            _EVIDENCE = (reg, binding, index)
        return _EVIDENCE


def reset_evidence_registry():
    global _EVIDENCE
    with _EVIDENCE_LOCK:
        _EVIDENCE = None


def evidence_config() -> dict:
    """通道可用性：只读探测，**不发任何请求**。"""
    from ..websearch import DeepSeekSearchClient, SearchConfig
    from ..credentials import credential_available

    _reg, binding, index = evidence_bundle_registry()
    cfg = SearchConfig.from_env()
    client = DeepSeekSearchClient(cfg)
    return {
        "contract": "evidence-view-v1",
        "local": index.status(),
        "web": {**client.status(),
                "credential_available_any": credential_available(cfg)
                or credential_available(SearchConfig(enabled=True, credential_source="env")),
                "note": "外网检索会真实出网；费用本系统观测不到"},
        "binding": binding,
        # 开关默认关闭：页面上的勾选才是"这次真的要出网"的意思表示。
        "web_enabled_by_default": False,
    }

#: 这些异常是"用户看到的东西已经变了"，返回 409 让页面提示刷新，而不是 500。
CONFLICT_ERRORS = (VersionConflict, BasisConflict, IdempotencyConflict, ExportConflict)


@dataclass
class Sample:
    """可导入的本地样例：路径必须在启动时登记，前端只能按编号引用。"""

    path: Path
    start: str
    end: str
    label: str = ""


@dataclass
class Workbench:
    db: Path
    out_dir: Path = Path("var/reports")
    samples: tuple[Sample, ...] = ()
    allow_files: tuple[Path, ...] = ()
    requested_mode: str | None = None
    reviewer: str = "local-user"
    host: str = "127.0.0.1"
    port: int = 8765
    sources_dir: Path | None = None        # N2 来源缓存目录（只读展示）
    corpus_manifest: Path | None = None    # 语料清单（只读展示）
    token: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    # Phase 4E：受控测试注入点（默认 None = 产品路径）。仅测试构造时注入
    # 用于演示锁拆分/取消可达的延迟替身 Runtime；结果永久标 test_double，
    # 前端或普通配置不能借此绕过真实费用门禁。
    runtime_hook: Any = None
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _active_requests: dict[str, str | None] = field(default_factory=dict)
    _httpd: ThreadingHTTPServer | None = None
    _chat_service: Any = None

    def chat(self):
        with self._lock:
            if self._chat_service is None:
                from .chat_service import ChatService
                self._chat_service = ChatService(self)
            return self._chat_service

    # -- 会话 --------------------------------------------------------------
    def workspace(self) -> Workspace:
        return Workspace(self.db, requested_mode=self.requested_mode)

    def ensure_ready(self) -> str | None:
        """幂等预热：让"进程已监听"与"依赖已就绪"同时成立。

        部署探针会在第一个业务请求之前访问 `/healthz`；库若等到首次
        `workspace()` 才创建，探针就会报 `db_present=False`，编排器据此重启一个
        其实正常的实例——健康检查自己制造故障。返回 None 表示就绪，否则是原因。
        """
        try:
            ws = self.workspace()
            ws.store.close()
            return None
        except Exception as exc:                  # noqa: BLE001 - 启动期不抛，交给探针报
            return f"{type(exc).__name__}: {exc}"

    @property
    def allowed_origins(self) -> tuple[str, ...]:
        """允许的来源**始终只有回环**，与监听地址解耦。

        为什么解耦：容器里必须监听 `0.0.0.0` 才能被 docker 端口映射转发到，
        但监听 `0.0.0.0` 不等于"同意任何来源"——那是两件事。若把白名单绑在
        bind 地址上，容器内就会变成"要么外部访问不到、要么来源校验失效"。
        这里固定只放 127.0.0.1 / localhost / 配置的 host：
        外部地址直连虽然能建连，Host 头不在白名单里，请求仍会被 403 拒掉。
        """
        hosts = {"127.0.0.1", "localhost"}
        if self.host not in ("0.0.0.0", "::", ""):
            hosts.add(self.host)
        return tuple(f"http://{h}:{self.port}" for h in sorted(hosts))

    def bootstrap(self) -> dict:
        ws = self.workspace()
        try:
            ids = api.task_rows(ws)
            tasks = [api.task_summary(ws, ws.store.tasks.get(t)) for t in ids]
            return {
                "workspace": {"mode": ws.store.mode, "label": ws.mode_label,
                              "origin": ws.store.mode_origin,
                              "note": ws.store.meta("mode_note"),
                              "db": str(self.db)},
                "capability": api.CAPABILITY_MATRIX,
                "tasks": tasks,
                "samples": [{"index": i, "label": (s.label or Path(s.path).name),
                             "period": f"{s.start}~{s.end}",
                             "available": Path(s.path).is_file()}
                            for i, s in enumerate(self.samples)],
                "reviewer": self.reviewer,
                "notes": [
                    "复核来源由工作区模式决定，页面无法把测试事件写成人工复核。",
                    "reviewer 只是审计标签，本工作台没有身份认证。",
                    "所有数字来自内核计算/存储，页面不做任何业务计算。",
                ],
            }
        finally:
            ws.close()

    # -- 来源缓存与语料（只读；Phase 3B） ------------------------------------
    def source_rows(self) -> dict:
        """N2 来源缓存 + 语料清单的只读视图。检索未接入时如实说明。"""
        from ..corpus import load_manifest
        from ..sources import SourceCache

        records: list[dict] = []
        if self.sources_dir and Path(self.sources_dir).exists():
            cache = SourceCache(self.sources_dir)
            for p in sorted(cache.records_dir.glob("*.json")):
                data = json.loads(p.read_text(encoding="utf-8"))
                for v in data["versions"]:
                    records.append({
                        "url": v["url_key"], "version": v["version"],
                        "verify_status": v["verify_status"],
                        "sha256": v["sha256"], "file_size": v["file_size"],
                        "page_count": v.get("page_count"),
                        "title": v.get("title"), "subject": v.get("subject"),
                        "period": v.get("period"),
                        "announcement_id": v.get("announcement_id"),
                        "disclosure_date": v.get("disclosure_date"),
                        "publisher": v.get("publisher"),
                        "fetched_at": v["fetched_at"],
                        "notes": v.get("notes", [])})
        corpus = None
        corpus_error = None
        if self.corpus_manifest:
            try:
                manifest = load_manifest(
                    self.corpus_manifest,
                    cache=(SourceCache(self.sources_dir)
                           if self.sources_dir else None))
                corpus = manifest.describe()
                corpus["note"] = json.loads(
                    Path(self.corpus_manifest).read_text(encoding="utf-8")).get("note")
            except Exception as exc:            # noqa: BLE001 - 如实呈现
                corpus_error = f"{type(exc).__name__}: {exc}"
        return {
            "records": records,
            "corpus": corpus,
            "corpus_error": corpus_error,
            "retrieval": {
                "status": "not_connected",
                "reason": "已具备公开开发语料的本地候选检索；工作台产品级检索接口尚未接入，"
                          "赛事资料与极智平台尚未验证。",
            },
        }

    # -- 导入 --------------------------------------------------------------
    def _registered_sample(self, index: int) -> Sample:
        if not (0 <= index < len(self.samples)):
            raise InvalidInput("没有这个样例编号；样例必须在启动时登记")
        sample = self.samples[index]
        path = Path(sample.path)
        if not path.is_file():
            raise InvalidInput(f"样例文件不存在：{path.name}")
        return sample

    def sample_import_status(self, index: int) -> dict:
        """只读核对同一登记样例当前是否已入库，不推断某一次 POST 的结果。"""
        from datetime import date

        from ..ids import task_id as make_task_id

        sample = self._registered_sample(index)
        pdf = Path(sample.path)
        task_id = make_task_id(pdf.name)
        digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
        with self._lock:
            ws = self.workspace()
            try:
                try:
                    task = ws.store.tasks.get(task_id)
                except KeyError:
                    return {"registered": False}
                periods = (date.fromisoformat(sample.start), date.fromisoformat(sample.end))
                doc = ws.store.documents.find_by_sha(task_id, digest)
                if doc is None or (task.period_start, task.period_end) != periods:
                    return {"registered": False}
                return {"registered": True, "task_id": task_id, "doc_id": doc.doc_id,
                        "sha256": digest}
            finally:
                ws.close()

    def import_sample(self, index: int) -> dict:
        """导入一个**已登记**的样例；不接受任意路径。"""
        from ..extract import extract_report
        from ..ids import task_id as make_task_id

        sample = self._registered_sample(index)
        pdf = Path(sample.path)

        from datetime import date

        start = date.fromisoformat(sample.start)
        end = date.fromisoformat(sample.end)
        data = pdf.read_bytes()
        report = extract_report(data, file_name=pdf.name, start=start, end=end)

        seed = pdf.name
        with self._lock:
            ws = self.workspace()
            try:
                tid = make_task_id(seed)
                try:
                    task = ws.store.tasks.get(tid)
                except KeyError:
                    task = ws.new_task(seed=seed, period_start=start, period_end=end)
                    reused_task = False
                else:
                    if (task.period_start, task.period_end) != (start, end):
                        raise InvalidInput("登记样例的期间与已有任务不一致；未改写已有任务")
                    reused_task = True
                result = api.ingest_report(ws, task, report)
                return {
                    "task_id": task.task_id,
                    "task_reused": reused_task,
                    "version": ws.store.tasks.version(task.task_id),
                    "document": {"doc_id": result.persisted.document.doc_id,
                                 "sha256": result.persisted.document.file_sha256,
                                 "reused": result.persisted.document_reused},
                    "persisted": {
                        "created": len([f for f in result.persisted.facts
                                        if f.decision == "created"]),
                        "reused": len([f for f in result.persisted.facts
                                       if f.decision == "reused"]),
                        "kept": len([f for f in result.persisted.facts
                                     if f.decision == "kept"]),
                        "conflicts": len(result.persisted.conflicts),
                        "skipped": list(result.persisted.skipped),
                    },
                    "claims": len(result.claims),
                    "review_events_created": 0,
                    "note": "导入只产事实与待复核草稿；不会写入任何人工复核事件",
                }
            finally:
                ws.close()


# --------------------------------------------------------------------------- #
# HTTP 层
# --------------------------------------------------------------------------- #
class Handler(BaseHTTPRequestHandler):
    server_version = "finrisk-workbench/0.3"
    app: Workbench                                    # 由 make_server 注入

    # -- 工具 --------------------------------------------------------------
    def log_message(self, fmt: str, *args: Any) -> None:      # 安静些，但不吞错误
        if not self.path.startswith("/static"):
            super().log_message(fmt, *args)

    def _send(self, status: int, body: bytes, ctype: str, *, allow_same_origin_frame: bool = False) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "frame-ancestors " + ("'self'" if allow_same_origin_frame else "'none'"))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: dict) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False, indent=2,
                                      default=str).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _query(self) -> dict[str, str]:
        return {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}

    def _body(self, limit=1_000_000) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            raise InvalidInput("请求体为空")
        if length > limit:
            raise InvalidInput("请求体过大")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InvalidInput(f"请求体不是合法的 JSON：{exc}") from exc
        if not isinstance(data, dict):
            raise InvalidInput("请求体必须是 JSON 对象")
        return data

    def _guard(self, *, require_token: bool = True, writing: bool = False) -> str | None:
        """回环工作台的请求保护。不是身份认证，防"任意网页顺手改状态"。"""
        if f"http://{self.headers.get('Host', '')}" not in self.app.allowed_origins:
            return "请求 Host 与工作台回环地址不符"
        origin = self.headers.get("Origin")
        if origin and origin not in self.app.allowed_origins:
            return "请求来源与工作台不符"
        token = self.headers.get("X-Finrisk-Token")
        if require_token and token != self.app.token:
            return "缺少或错误的请求令牌（请从页面本身操作）"
        if writing:
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                return "写操作只接受 application/json"
        return None

    # -- GET ---------------------------------------------------------------
    def do_GET(self) -> None:                       # noqa: N802 - BaseHTTPRequestHandler
        path = urlparse(self.path).path
        blocked = self._guard(require_token=path.startswith("/api/"))
        if blocked:
            return self._json(403, {"error": "GuardRejected", "message": blocked})
        try:
            if path in ("/", "/index.html"):
                return self._page()
            if path == "/api/chat/state":
                from .chat_service import customer_state
                return self._json(200, customer_state(self.app.chat().state(self._query().get("conversation_id"))))
            if path == "/api/settings":
                return self._json(200, self.app.chat().settings())
            if path == "/api/chat/original":
                query = self._query()
                body = self.app.chat().original_pdf(query.get("conversation_id"), query.get("attachment_id"))
                return self._send(200, body, "application/pdf")
            if path.startswith("/document/"):
                body = self.app.chat().artifact(path.rsplit("/", 1)[-1])
                return self._send(200, body.encode("utf-8"), "text/html; charset=utf-8", allow_same_origin_frame=True)
            if path == "/web-search":
                from .websearch_routes import page
                return page(self)
            if path == "/research":
                html = (STATIC / "research.html").read_text(encoding="utf-8")
                return self._send(200, html.replace("__FINRISK_TOKEN__", self.app.token).encode("utf-8"),
                                  "text/html; charset=utf-8")
            if path == "/trust":
                # 纯静态说明页：不读库、不调模型、不回任何任务数据
                html = (STATIC / "trust.html").read_text(encoding="utf-8")
                return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            if path == "/wealth":
                html = (STATIC / "wealth.html").read_text(encoding="utf-8")
                return self._send(200, html.replace("__FINRISK_TOKEN__", self.app.token).encode("utf-8"),
                                  "text/html; charset=utf-8")
            if path == "/evidence":
                html = (STATIC / "evidence.html").read_text(encoding="utf-8")
                return self._send(200, html.replace("__FINRISK_TOKEN__", self.app.token).encode("utf-8"),
                                  "text/html; charset=utf-8")
            if path == "/api/evidence/config":
                return self._json(200, evidence_config())
            if path == "/api/skills":
                return self._json(200, skill_catalog())
            if path == "/workflow":
                # 工作流入口：可视化四条链、点按钮真实执行；不读库也能打开
                html = (STATIC / "workflow.html").read_text(encoding="utf-8")
                return self._send(200, html.replace("__FINRISK_TOKEN__", self.app.token)
                                  .encode("utf-8"), "text/html; charset=utf-8")
            if path == "/api/workflow":
                ws = self.app.workspace()
                try:
                    return self._json(200, workflow_catalog(
                        self._query().get("task_id") or None, ws))
                finally:
                    ws.close()
            if path == "/api/execution/policy":
                from ..skills import describe_execution, validate_execution
                view = describe_execution()
                view["validation"] = validate_execution()
                return self._json(200, view)
            if path == "/api/dialogue/state":
                return self._json(200, dialogue_sessions().state(
                    self._query().get("session_id") or ""))
            if path == "/api/wealth/sample":
                from ..wealth.elements import FEE_FIELDS, OPEN_FREQUENCIES
                from ..wealth.identity import PRODUCT_TYPES, RISK_RATINGS
                from ..wealth.samples import BROKEN_PRODUCT, NOTE, SAMPLE_INVESTOR, SAMPLE_PRODUCT
                from ..wealth.suitability import LIQUIDITY_NEEDS, TOLERANCES
                return self._json(200, {
                    "note": NOTE, "product": SAMPLE_PRODUCT,
                    "investor": SAMPLE_INVESTOR, "broken_product": BROKEN_PRODUCT,
                    # 选项从服务端取，避免前端再抄一份枚举后两边漂移
                    "options": {"product_types": PRODUCT_TYPES,
                                "risk_ratings": list(RISK_RATINGS),
                                "open_frequencies": OPEN_FREQUENCIES,
                                "tolerances": list(TOLERANCES),
                                "liquidity_needs": list(LIQUIDITY_NEEDS),
                                "fee_fields": FEE_FIELDS},
                })
            if path == "/healthz":
                return self._healthz()
            if path in ("/api/websearch/status", "/api/websearch/history"):
                from .websearch_routes import get
                return get(self, path)
            if path.startswith("/static/"):
                return self._static(path.rsplit("/", 1)[-1])
            if path == "/api/bootstrap":
                return self._json(200, self.app.bootstrap())
            if path == "/api/import-status":
                try:
                    index = int(self._query().get("sample", ""))
                except ValueError as exc:
                    raise InvalidInput("必须提供登记样例编号") from exc
                return self._json(200, self.app.sample_import_status(index))
            if path == "/api/task":
                return self._with_task(lambda ws, t: api.task_summary(ws, t))
            if path == "/api/research/view":
                blocked = self._guard()
                if blocked:
                    return self._json(403, {"error": "GuardRejected", "message": blocked})
                return self._with_task(lambda ws, t: api.research_view(ws, t))
            if path == "/api/task-view":
                return self._task_view()
            if path == "/api/facts":
                return self._with_task(lambda ws, t: api.fact_rows(ws, t))
            if path == "/api/fact":
                fid = self._query().get("fact_id") or ""
                return self._with_task(lambda ws, t: api.fact_view(ws, t, fid))
            if path == "/api/claims":
                return self._with_task(lambda ws, t: api.claim_rows(ws, t))
            if path == "/api/claim":
                cid = self._query().get("claim_id") or ""
                def one(ws, t):
                    return api.claim_view(ws, t, ws.store.claims.get(t.task_id, cid))
                return self._with_task(one)
            if path == "/api/reports":
                return self._with_task(lambda ws, t: api.report_rows(ws, t))
            if path == "/api/report-file":
                return self._report_file()
            if path == "/api/explanations":
                return self._with_task(
                    lambda ws, t: actions.explanation_rows(ws, t.task_id))
            if path == "/api/explanation":
                did = self._query().get("draft_id") or ""
                return self._with_task(
                    lambda ws, t: actions.explanation_view(ws, draft_id=did, task_id=t.task_id))
            if path == "/api/sources":
                return self._json(200, self.app.source_rows())
            if path == "/api/export/preview":
                kind = self._query().get("kind") or "formal"
                return self._with_task(lambda ws, t: api.export_preview(ws, t, kind))
            if path.startswith("/api/document/"):
                return self._document(path)
            return self._json(404, {"error": "NotFound", "message": f"没有这个路径：{path}"})
        except CONFLICT_ERRORS as exc:
            self._json(409, {"error": type(exc).__name__, "message": str(exc),
                             "conflict": True})
        except (InvalidInput, KeyError, ValueError) as exc:
            self._json(400, {"error": type(exc).__name__, "message": str(exc)})
        except Exception as exc:                        # noqa: BLE001 - 入口统一报错
            self.log_message("%s", traceback.format_exc())
            self._json(500, {"error": type(exc).__name__, "message": str(exc)})

    def _healthz(self) -> None:
        """部署探针：免令牌、只读、失败给非 200，且**逐条**说明哪一项不健康。

        刻意不要求 `X-Finrisk-Token`：容器/进程管理器不会带业务令牌。代价是
        健康信息可被回环内任意进程读到，因此回执里只放检查名与原因，不放
        路径、不放凭据、不放业务数据。
        """
        from .. import build
        from ..capability import health

        manifest = build.ROOT / "build_manifest.json"
        report = health.check(
            db_path=self.app.db,
            manifest_path=manifest if manifest.is_file() else None,
            files_root=self.app.out_dir)
        self._json(200 if report["status"] != health.STATUS_FAIL else 503, report)

    def _page(self) -> None:
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        html = html.replace("__FINRISK_TOKEN__", self.app.token)
        self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")

    def _static(self, name: str) -> None:
        if name not in STATIC_FILES:                    # 白名单，不做路径拼接
            return self._json(404, {"error": "NotFound", "message": "没有这个静态文件"})
        body = (STATIC / name).read_bytes()
        self._send(200, body, STATIC_FILES[name])

    def _with_task(self, fn) -> None:
        task_id = self._query().get("task_id")
        ws = self.app.workspace()
        try:
            if not task_id:
                ids = api.task_rows(ws)
                if len(ids) != 1:
                    raise InvalidInput("必须指定 task_id（库里有多个任务时不会自动合并）")
                task_id = ids[0]
            task = ws.store.tasks.get(task_id)
            self._json(200, fn(ws, task))
        finally:
            ws.close()

    def _task_view(self) -> None:
        """一致 SQL 读取；草稿文件不属于此事务，也不包含在本视图。"""
        from .. import explain, scope
        task_id = self._query().get("task_id")
        if not task_id:
            raise InvalidInput("必须指定 task_id")
        with self.app._lock:
            ws = self.app.workspace()
            try:
                ws.store.conn.execute("BEGIN")
                try:
                    task = ws.store.tasks.get(task_id)
                    result = api.task_view(ws, task)
                finally:
                    ws.store.conn.execute("ROLLBACK")
            finally:
                ws.close()
        self._json(200, result)

    def _document(self, path: str) -> None:
        doc_id = path.rstrip("/").rsplit("/", 2)[-2]
        task_id = self._query().get("task_id")
        ws = self.app.workspace()
        try:
            if not task_id:
                ids = api.task_rows(ws)
                if len(ids) != 1:
                    raise InvalidInput("必须指定 task_id")
                task_id = ids[0]
            task = ws.store.tasks.get(task_id)
            found = api.resolve_document_file(ws, task, doc_id,
                                             allowed=self.app.allow_files)
            if found is None:
                return self._json(403, {
                    "error": "FileNotAllowed",
                    "message": "该文档的本地文件未在启动时登记，或哈希与登记不一致；"
                               "本工作台不按请求路径读盘"})
            ctype = mimetypes.guess_type(found.name)[0] or "application/octet-stream"
            self._send(200, found.read_bytes(), ctype)
        finally:
            ws.close()

    def _report_file(self) -> None:
        from ..report import read_published_report

        query = self._query()
        task_id, snapshot_id, fmt = (query.get(k) for k in ("task_id", "snapshot_id", "format"))
        if not task_id or not snapshot_id or fmt not in ("md", "json"):
            raise InvalidInput("必须指定任务、快照及报告格式（md 或 json）")
        ws = self.app.workspace()
        try:
            try:
                snap = ws.store.snapshots.get(task_id, snapshot_id)
            except (KeyError, TaskIsolationViolation):
                snap = None
            body = read_published_report(snap, self.app.out_dir, fmt) if snap else None
        finally:
            ws.close()
        if body is None:
            return self._json(404, {"error": "ReportFileUnavailable",
                                    "message": "未找到该任务快照的已生成报告文件"})
        ctype = "application/json" if fmt == "json" else "text/plain"
        self._send(200, body, ctype + "; charset=utf-8")

    # -- POST --------------------------------------------------------------
    def do_POST(self) -> None:                      # noqa: N802 - BaseHTTPRequestHandler
        path = urlparse(self.path).path
        blocked = self._guard(writing=True)
        if blocked:
            return self._json(403, {"error": "GuardRejected", "message": blocked})
        try:
            body = self._body(6_800_000 if path == "/api/chat/upload" else 1_000_000)
            if path == "/api/chat/new":
                return self._json(200, self.app.chat().new(body.get("line", "auto")))
            if path == "/api/chat/send":
                from .chat_service import customer_state
                return self._json(200, customer_state(self.app.chat().send(
                    body.get("conversation_id"), body.get("text"), body.get("request_id"), body.get("expert", "auto"))))
            if path == "/api/chat/upload":
                from .chat_service import customer_state
                return self._json(200, customer_state(self.app.chat().attach(
                    body.get("conversation_id"), body.get("name"), body.get("data"))))
            if path == "/api/chat/sample":
                import base64
                from .chat_service import customer_state
                sample = self.app._registered_sample(int(body.get("sample", 0)))
                data = Path(sample.path).read_bytes()
                return self._json(200, customer_state(self.app.chat().attach(body.get("conversation_id"),
                    (sample.label or "公开季报") + ".pdf", base64.b64encode(data).decode())))
            if path == "/api/chat/conversation":
                return self._json(200, self.app.chat().rename(body.get("conversation_id"),
                                                             body.get("title")))
            if path == "/api/chat/conversation/delete":
                return self._json(200, self.app.chat().delete(body.get("conversation_id")))
            if path == "/api/chat/attachment/delete":
                return self._json(200, self.app.chat().detach(body.get("conversation_id"),
                                                             body.get("attachment_id")))
            if path == "/api/settings":
                return self._json(200, self.app.chat().save_settings(body.get("style")))
            if path.startswith("/api/research/") and path.rsplit("/", 1)[-1] in ("create", "import", "calculate", "review-explanation"):
                from ..research_actions import execute
                return self._write(lambda ws: execute(ws, path.rsplit("/", 1)[-1], body))
            if path in ("/api/websearch/search", "/api/websearch/fetch"):
                from .websearch_routes import post
                return post(self, path, body)
            if path == "/api/import":
                payload = self.app.import_sample(int(body.get("sample", 0)))
                return self._json(200, payload)
            handler = {
                "/api/fact/confirm": self._confirm,
                "/api/fact/revise": self._revise,
                "/api/fact/reject": self._reject,
                "/api/recalc": self._recalc,
                "/api/claim/review": self._review,
                "/api/export": self._export,
                "/api/export/commit": self._commit,
                "/api/explain/generate": self._explain_generate,
                "/api/assistant/run": self._assistant_run,
                "/api/explain/cancel": self._explain_cancel,
                "/api/explain/review": self._explain_review,
                "/api/explain/assertion-advice": self._explain_assertion_advice,
                "/api/intent/decide": self._intent_decide,
                "/api/dialogue/open": self._dialogue_open,
                "/api/dialogue/turn": self._dialogue_turn,
                "/api/dialogue/close": self._dialogue_close,
                "/api/wealth/review": self._wealth_review,
                "/api/evidence": self._evidence,
                "/api/answer": self._answer,
                "/api/deliver": self._deliver,
                "/api/dialogue/quality": self._dialogue_quality,
                "/api/execution/ontology-guard": self._execution_guard,
                "/api/workflow/run": self._workflow_run,
            }.get(path)
            if handler is None:
                return self._json(404, {"error": "NotFound",
                                        "message": f"没有这个写接口：{path}"})
            return handler(body)
        except CONFLICT_ERRORS as exc:
            self._json(409, {"error": type(exc).__name__, "message": str(exc),
                             "conflict": True,
                             "hint": "你看到的版本已经过期；页面会重新载入最新状态，"
                                     "请重新核对后再提交"})
        except AssertionReviewUnavailable as exc:
            self._json(400, {"error": exc.code, "message": str(exc)})
        except (InvalidInput, KeyError, WorkspaceModeMismatch) as exc:
            self._json(400, {"error": type(exc).__name__, "message": str(exc)})
        except ValueError as exc:
            self._json(400, {"error": type(exc).__name__, "message": str(exc)})
        except Exception as exc:                        # noqa: BLE001
            self.log_message("%s", traceback.format_exc())
            self._json(500, {"error": type(exc).__name__, "message": str(exc)})

    # 每个写操作：开库 → 加锁 → 调同一份 actions → 返回结构化结果
    def _write(self, fn) -> None:
        with self.app._lock:                            # 串行化，避免同进程版本竞态
            ws = self.app.workspace()
            try:
                self._json(200, fn(ws))
            finally:
                ws.close()

    def _reviewer(self, body: dict) -> str:
        """页面不给 reviewer 时用启动时的标签；它只是审计字符串。"""
        return str(body.get("reviewer") or self.app.reviewer)

    def _confirm(self, body: dict) -> None:
        def run(ws):
            # 演练库里按钮是脚本点的，确认落 `confirmed_rule` 而不是"人工确认"。
            confirmation = "rule" if ws.store.is_drill else "human"
            return actions.confirm_fact(
                ws, task_id=body["task_id"], fact_id=body["fact_id"],
                revision_no=int(body["revision_no"]),
                expect_version=int(body["expect_version"]),
                reviewer=self._reviewer(body), confirmation=confirmation)
        self._write(run)

    def _revise(self, body: dict) -> None:
        def run(ws):
            return actions.revise_fact(
                ws, task_id=body["task_id"], fact_id=body["fact_id"],
                revision_no=int(body["revision_no"]), value=str(body["value"]),
                kind=str(body.get("kind") or "correction"),
                reason=str(body.get("reason") or ""), note=body.get("note"),
                expect_version=int(body["expect_version"]),
                reviewer=self._reviewer(body), idem_key=body.get("idem_key"))
        self._write(run)

    def _reject(self, body: dict) -> None:
        def run(ws):
            return actions.reject_fact(
                ws, task_id=body["task_id"], fact_id=body["fact_id"],
                revision_no=int(body["revision_no"]),
                reason=str(body.get("reason") or ""),
                expect_version=int(body["expect_version"]),
                reviewer=self._reviewer(body))
        self._write(run)

    def _recalc(self, body: dict) -> None:
        def run(ws):
            return actions.recalc(ws, task_id=body["task_id"])
        self._write(run)

    def _review(self, body: dict) -> None:
        def run(ws):
            return actions.review_claim(
                ws, task_id=body["task_id"], claim_id=body["claim_id"],
                decision=str(body["decision"]),
                expect_version=int(body["expect_version"]),
                expect_basis=str(body.get("expect_basis") or ""),
                reviewer=self._reviewer(body), note=body.get("note"),
                idem_key=body.get("idem_key"))
        self._write(run)

    def _export(self, body: dict) -> None:
        from ..report import PreviewBinding

        def run(ws):
            # "按此预览导出"：摘要与版本必须是页面实际渲染过的那一份。
            # 缺失/空白/格式不合法 → PreviewRequired（400），不补最新状态。
            preview = PreviewBinding.parse(body.get("expect_digest"),
                                           body.get("expect_version"), source="ui")
            return actions.export_report(
                ws, task_id=body["task_id"], kind=str(body.get("kind") or "formal"),
                out_dir=self.app.out_dir, preview=preview,
                prepare_only=bool(body.get("prepare_only")))
        self._write(run)

    def _commit(self, body: dict) -> None:
        def run(ws):
            return actions.commit_snapshot(
                ws, task_id=body["task_id"], snapshot_id=body["snapshot_id"],
                out_dir=self.app.out_dir)
        self._write(run)

    # -- Phase 4A / F5-N5：解释草稿（与 CLI 共用 actions，不改正式状态） ----
    # Phase 4E：网络等待不在全局锁内——阶段①（临界区）构造与建 pending 草稿，
    # 阶段②（无锁）等模型返回，阶段③（临界区）取消检查/依据重核/持久化。
    # 返回时重核依据的语义不变（complete_generate 内实现）。
    @contextmanager
    def _track_request(self, task_id: str, request_id: str):
        with self.app._lock:
            if request_id in self.app._active_requests:
                raise InvalidInput("请求 ID 已在使用")
            self.app._active_requests[request_id] = task_id
        try:
            yield
        finally:
            with self.app._lock:
                del self.app._active_requests[request_id]

    def _explain_generate(self, body: dict) -> None:
        request_id = "REQ-" + uuid.uuid4().hex
        with self._track_request(str(body["task_id"]), request_id):
            self._explain_dispatch(body, request_id)

    def _explain_dispatch(self, body: dict, request_id: str) -> None:
        from .. import explain

        focus = tuple(str(x) for x in (body.get("focus") or ()))
        # 阶段①：短临界区
        with self.app._lock:
            ws = self.app.workspace()
            try:
                task = ws.store.tasks.get(str(body["task_id"]))
                prepared, terminal = explain.prepare_generate(
                    ws, task_id=task.task_id, focus=focus, request_id=request_id)
                if terminal is not None:
                    self.app._active_requests[request_id] = None
                    self._json(200, explain.draft_view(terminal))
                    return
            finally:
                ws.close()
        # 阶段②：网络等待（不持锁；并发请求与状态读取可达）
        if self.app.runtime_hook is not None:
            prepared = self.app.runtime_hook(prepared)   # 受控测试注入（延迟替身）
        result, call = explain.invoke_prepared(prepared)
        # 阶段③：短临界区（返回时重核依据）
        with self.app._lock:
            ws = self.app.workspace()
            try:
                view = explain.draft_view(explain.complete_generate(ws, prepared, result, call))
                self.app._active_requests[request_id] = None
                self._json(200, view)
            finally:
                ws.close()

    def _assistant_run(self, body: dict) -> None:
        request_id = body.get("request_id")
        if request_id is None:
            request_id = "REQ-" + uuid.uuid4().hex
        elif (not isinstance(request_id, str) or not request_id.startswith("REQ-WEB-")
              or len(request_id) != 40
              or any(ch not in "0123456789abcdef" for ch in request_id[8:])):
            raise InvalidInput("页面请求 ID 格式不合法")
        with self._track_request(str(body["task_id"]), request_id):
            self._assistant_dispatch(body, request_id)

    def _assistant_dispatch(self, body: dict, request_id: str) -> None:
        from .. import assistance, explain
        if "view_binding" in body and body["view_binding"] is None:
            raise InvalidInput("页面清单绑定不完整")
        # Both Jev and generation waits remain outside the global lock. Existing
        # prepare/complete basis checks govern intervening edits and late results.
        ws = self.app.workspace()
        try:
            prepared, envelope = assistance.prepare_response(ws,
                task_id=str(body["task_id"]), mode=str(body.get("mode") or "auto"),
                utterance=body.get("utterance") or "", scope=body.get("scope"),
                view_binding=body.get("view_binding"),
                critical_section=self.app._lock, request_id=request_id)
        finally:
            ws.close()
        if prepared is None:
            with self.app._lock:
                self.app._active_requests[request_id] = None
            self._json(200, envelope)
            return
        if self.app.runtime_hook is not None:
            prepared = self.app.runtime_hook(prepared)
        result, call = explain.invoke_prepared(prepared)
        with self.app._lock:
            ws = self.app.workspace()
            try:
                payload = assistance.complete_response(ws, prepared, result, call, envelope)
                correction, next_envelope = assistance.prepare_correction(ws, prepared, result, payload)
                if correction is None:
                    self.app._active_requests[request_id] = None
            finally:
                ws.close()
        if correction is not None:
            result, call = explain.invoke_prepared(correction)
            with self.app._lock:
                ws = self.app.workspace()
                try:
                    payload = assistance.complete_response(ws, correction, result, call, next_envelope)
                    self.app._active_requests[request_id] = None
                finally:
                    ws.close()
        else:
            payload = next_envelope
        self._json(200, payload)

    def _explain_cancel(self, body: dict) -> None:
        """取消：只登记标记（短临界区），不删除在途结果；迟到结果不采纳。"""
        from .. import explain

        with self.app._lock:
            request_id = str(body["request_id"])
            task_id = self.app._active_requests.get(request_id)
            if task_id is None or (body.get("task_id") is not None and body["task_id"] != task_id):
                raise InvalidInput("当前任务中没有这个在途请求")
            ws = self.app.workspace()
            try:
                obj = explain.cancel_request(ws, request_id,
                                             reason=str(body.get("reason") or ""))
            finally:
                ws.close()
        self._json(200, {**obj,
                         "note": "已登记取消；生成中的请求返回迟到结果时不采纳"})

    def _explain_assertion_advice(self, body: dict) -> None:
        """任务 C：只有显式按钮动作才到达这里；查看/刷新/model-check 不调用。

        服务端决定 purpose、角色、provider、model ID、endpoint 与预算账本；
        前端只能提交草稿身份和本版逐断言指纹。网络等待不持全局锁。
        """
        allowed = {"task_id", "draft_id", "expect_assertions"}
        extra = set(body) - allowed
        if extra:
            raise InvalidInput(
                "AI 建议接口不接受模型身份或传输参数："
                + ", ".join(sorted(str(k) for k in extra)))
        ws = self.app.workspace()
        try:
            payload = actions.request_assertion_advice(
                ws, draft_id=str(body["draft_id"]),
                task_id=(str(body["task_id"]) if body.get("task_id") else None),
                expect_assertions=str(body.get("expect_assertions") or ""))
        finally:
            ws.close()
        self._json(200, payload)

    def _intent_decide(self, body: dict) -> None:
        """Phase 4E：只读意图判断。不经 _write（不持全局锁）：判断与可能的
        模型网络等待在锁外完成；仅追加审计事件，不改任何业务表。禁止前端
        自定义预算/模型身份/执行资格——角色配置由服务端 load_role_config 决定。
        """
        ws = self.app.workspace()
        try:
            turns = [({"role": str(t.get("role") or "user"),
                       "text": str(t.get("text") or "")}
                      if isinstance(t, dict) else None)
                     for t in (body.get("recent_turns") or ())]
            from ..intent import Turn
            recent = tuple(Turn(role=t["role"], text=t["text"])
                           for t in turns if t is not None)
            allowed = body.get("allowed")
            payload = actions.decide_intent(
                ws, task_id=str(body["task_id"]),
                utterance=str(body.get("utterance") or ""),
                recent_turns=recent,
                allowed=tuple(str(a) for a in allowed) if allowed else None)
        finally:
            ws.close()
        self._json(200, payload)

    def _dialogue_open(self, body: dict) -> None:
        """开会话。不经 `_write`：会话不写任何业务表，只占一块内存。"""
        payload = dialogue_sessions().open(line=str(body.get("line") or "risk_review"),
                                           task_id=body.get("task_id") or None)
        self._json(200, payload)

    def _dialogue_turn(self, body: dict) -> None:
        slots = body.get("slots")
        if slots is not None and not isinstance(slots, dict):
            raise InvalidInput("slots 必须是对象")
        payload = dialogue_sessions().turn(
            str(body.get("session_id") or ""),
            str(body.get("utterance") or ""),
            slots, line=(body.get("line") or None))
        self._json(200, payload)

    def _dialogue_close(self, body: dict) -> None:
        """关会话。不写业务表；挂了记忆库时把**语境完整**的锚点写进长记忆。

        为什么要这个入口：锚点只有"关会话"这个时机落库。没有入口就等于
        "写了落库代码但生产永远走不到"——那是死路径，不是能力。
        """
        sid = str(body.get("session_id") or "")
        closed = dialogue_sessions().close(sid)
        self._json(200, {"contract": "dialogue-session-v1", "session_id": sid,
                         "closed": closed,
                         "note": ("会话已移除；语境完整时锚点已写入长记忆，"
                                  "残缺语境一律不写（避免下次被当成已知事实）")})

    def _wealth_review(self, body: dict) -> None:
        """第三类业务：确定性核对，不读库、不调模型、不发外网。"""
        from ..wealth import review
        from ..wealth.samples import SAMPLE_PRODUCT

        product = body.get("product")
        if product is None:
            product = SAMPLE_PRODUCT
        if not isinstance(product, dict):
            raise InvalidInput("product 必须是要素表对象")
        investor = body.get("investor")
        if investor is not None and not isinstance(investor, dict):
            raise InvalidInput("investor 必须是画像对象")
        result = review(product, investor)
        payload = result.as_dict()
        payload["headline"] = result.headline()
        payload["suitability"]["one_line"] = result.suitability.one_line()
        self._json(200, payload)

    def _execution_guard(self, body: dict) -> None:
        """节点本体检查：只读，不改业务状态。

        按 skill_id（可带 workflow_id）找到声明的节点执行策略，对输入的文本/证据
        引用/期间做本体检查。找不到节点就 400，不静默返回一个"通过"。
        """
        from ..skills import guard_ontology, node_for

        skill_id = str(body.get("skill_id") or "").strip()
        wf_id = body.get("workflow_id")
        node = node_for(skill_id, str(wf_id) if wf_id else None)
        if node is None:
            raise InvalidInput(f"没有这个节点的执行策略：{skill_id}")
        texts = body.get("texts") or ()
        if not isinstance(texts, (list, tuple)):
            raise InvalidInput("texts 必须是数组")
        payload = {
            "texts": texts,
            "evidence_refs": body.get("evidence_refs") or (),
            "period": body.get("period"),
        }
        self._json(200, guard_ontology(node, payload))

    def _workflow_run(self, body: dict) -> None:
        """在页面上真实执行一条工作流。

        三条硬约束：
        1. **不自动建任务**：没有 task_id 就只跑不需要工作区的链（如 wealth），
           需要数据的链会以 needs_info 结束——页面不能替用户造一个任务。
        2. **写节点必须显式确认**：`confirm=true` 才会过 `needs_confirmation`；
           这一条由 `plan()` 判定，本方法不绕过。
        3. **重算必须显式打开**：`allow_recalc=true` 才会调 `actions.recalc`
           落库；默认只读。
        """
        from ..skills import WorkflowError, build_skills, build_workflows, run as run_workflow

        wf_id = str(body.get("workflow_id") or "").strip()
        workflow = next((w for w in build_workflows() if w.wf_id == wf_id), None)
        if workflow is None:
            raise InvalidInput(f"没有这条工作流：{wf_id}；"
                               f"可选：{[w.wf_id for w in build_workflows()]}")
        confirm = body.get("confirm") is True
        task_id = body.get("task_id") or self._query().get("task_id")

        query = body.get('query', '')
        if body.get('allow_recalc') is True and not any(
                n.skill_id == 'calc.run' for n in workflow.nodes):
            raise InvalidInput('当前工作流没有重算节点，未执行重算')
        if not isinstance(query, str) or len(query) > 128:
            raise InvalidInput('检索问题必须为不超过128字符的字符串')
        if body.get('include_web') is True and not query.strip():
            raise InvalidInput('外部取证需要明确检索问题；未发起请求')

        def go(ws):
            ctx: dict[str, object] = {
                "workspace": ws,
                "allow_recalc": body.get("allow_recalc") is True,
                "include_web": body.get("include_web") is True,
                "include_retrieval": bool(query.strip()),
                "query": query.strip(),
            }
            if task_id:
                task = ws.store.tasks.get(str(task_id))
                ctx["task"] = task
                # 关注维度就是 N3 要取的字段：不给的话取证节点会取全表。
                ctx["field_code"] = list(task.focus)
            if body.get("use_sample") is True and workflow.line == "wealth_edu":
                # **演示数据必须由调用方显式勾选**，并且原样标在回执里。
                # 默认不注入：否则页面看起来"跑通了"，实际用的是内置样例。
                from ..wealth.samples import SAMPLE_INVESTOR, SAMPLE_PRODUCT

                ctx["product"] = dict(SAMPLE_PRODUCT)
                ctx["investor"] = dict(SAMPLE_INVESTOR)
            elif isinstance(body.get("product"), dict):
                ctx["product"] = body["product"]
                if isinstance(body.get("investor"), dict):
                    ctx["investor"] = body["investor"]
            if ctx["include_retrieval"]:
                reg, _binding, _index = evidence_bundle_registry()
                if ctx['include_web']:
                    from dataclasses import replace
                    from ..skills.retrieval import bind_retrieval
                    from ..websearch import DeepSeekSearchClient, SearchConfig
                    bind_retrieval(reg, client=DeepSeekSearchClient(
                        replace(SearchConfig.from_env(), enabled=True)))
                ctx["registry"] = reg
            try:
                report = run_workflow(workflow, build_skills(), ctx, confirm=confirm)
            except WorkflowError as exc:
                # 计划不可运行是**业务拒绝**（400），不是服务端故障（500）。
                # 把每一步的状态原样带回，页面才知道该去点哪个确认。
                raise InvalidInput("这条链当前不可运行：" + "；".join(exc.reasons)) from exc
            payload = report.as_dict()
            payload["workflow"] = {"wf_id": workflow.wf_id, "name": workflow.name,
                                   "line": workflow.line, "entry": workflow.entry}
            payload["inputs"] = {"task_id": task_id,
                                 "allow_recalc": ctx["allow_recalc"],
                                 "include_web": ctx["include_web"],
                                 "confirm": confirm,
                                 "product_source": ("builtin_sample"
                                                    if body.get("use_sample") is True
                                                    and workflow.line == "wealth_edu"
                                                    else ("request" if "product" in ctx
                                                          else None))}
            return payload

        self._write(go)

    def _evidence(self, body: dict) -> None:
        """检索取证：本地必跑，外网只在显式勾选时才发请求。

        这不像其它写接口走 `_write`：它不写业务库，只读检索与过程证据。
        """
        from ..evidence import gather
        from ..websearch import DeepSeekSearchClient, SearchConfig

        query = str(body.get("query") or "").strip()
        if not query:
            raise InvalidInput("检索词不能为空")
        limit = body.get("limit", 5)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise InvalidInput("limit 必须是 1–20 的整数")
        want_web = body.get("web") is True
        reg, _binding, _index = evidence_bundle_registry()
        if want_web:
            from dataclasses import replace

            from ..skills.retrieval import bind_retrieval
            # 勾选即表示"这次真的要出网"：显式开启，只影响本次调用。
            bind_retrieval(reg, client=DeepSeekSearchClient(
                replace(SearchConfig.from_env(), enabled=True)))
        bundle = gather(reg, query, limit=limit, include_web=want_web)
        self._json(200, bundle.as_dict())

    def _answer(self, body: dict) -> None:
        """有据回答：与 `/api/evidence` 共用同一套检索注册表，不另开一条通路。"""
        from dataclasses import replace

        from ..evidence import gather
        from ..grounded import compose
        from ..skills.retrieval import bind_retrieval
        from ..websearch import DeepSeekSearchClient, SearchConfig

        question = str(body.get("question") or "").strip()
        if not question:
            raise InvalidInput("问题不能为空")
        if len(question) > 500:
            raise InvalidInput("问题超长（>500）")
        limit = body.get("limit", 4)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise InvalidInput("limit 必须是 1–20 的整数")
        want_web = body.get("web") is True
        entity = str(body.get("entity") or "").strip()
        reg, _binding, _index = evidence_bundle_registry()
        if want_web:
            bind_retrieval(reg, client=DeepSeekSearchClient(
                replace(SearchConfig.from_env(), enabled=True)))
        bundle = gather(reg, question, limit=limit, include_web=want_web)
        answer = compose(question, bundle, limit=limit, expect_entity=entity)
        payload = answer.as_dict()
        payload["text"] = answer.as_text()
        self._json(200, payload)

    def _deliver(self, body: dict) -> None:
        """交付：`confirm` 不为 true 时只预览，**不写任何文件**。"""
        from ..delivery import to_bundle, write

        review = body.get("review")
        if not isinstance(review, dict):
            raise InvalidInput("review 必须是对象（核对结果）")
        kind = str(body.get("kind") or "draft")
        signoff = body.get("signoff")
        if signoff is not None and not isinstance(signoff, dict):
            raise InvalidInput("signoff 必须是对象")
        if body.get("confirm") is not True:
            payload = to_bundle(review, signoff, kind=kind)
            payload["written"] = False
            return self._json(200, payload)
        out_dir = self.app.out_dir / "deliverables"
        payload = {**write(review, signoff, out_dir, kind=kind), "written": True}
        # 只回文件名，不回绝对路径：页面不需要知道本机目录结构。
        payload["names"] = [p.rsplit(os.sep, 1)[-1].rsplit("/", 1)[-1]
                            for p in payload["paths"]]
        self._json(200, payload)

    def _dialogue_quality(self, body: dict) -> None:
        """多轮回答质量：真跑场景并逐条判；跑检索但不调模型、不写业务库。"""
        from ..capability.dialogue_quality import SCENARIO_IDS
        from ..capability.dialogue_run import run_all, run_one

        scenario = str(body.get("scenario") or "all")
        reg, _binding, _index = evidence_bundle_registry()
        if scenario == "all":
            payload = run_all(reg)
        elif scenario in SCENARIO_IDS:
            payload = run_one(scenario, reg)
        else:
            raise InvalidInput(f"未登记的场景 {scenario}；可选 {list(SCENARIO_IDS)} 或 all")
        self._json(200, payload)

    def _explain_review(self, body: dict) -> None:
        raw = body.get("allow_withheld", False)
        # 只认真正的 JSON 布尔值：字符串 "false"/"0" 不得变成「已确认」。
        if not isinstance(raw, bool):
            raise InvalidInput("allow_withheld 必须是布尔值，拒绝非布尔真值绕过")
        partial = body.get("allow_partial", False)
        if not isinstance(partial, bool):
            raise InvalidInput("allow_partial 必须是布尔值")
        self._write(lambda ws: actions.review_explanation(
            ws, task_id=str(body["task_id"]), draft_id=body["draft_id"], decision=str(body["decision"]),
            reviewer=self._reviewer(body),
            expect_basis=str(body.get("expect_basis") or ""),
            allow_withheld=raw, allow_partial=partial, assertion_reviews=body.get("assertion_reviews"),
            expect_assertions=body.get("expect_assertions", "")))


def make_server(app: Workbench) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"app": app})
    httpd = ThreadingHTTPServer((app.host, app.port), handler)
    app.port = int(httpd.server_address[1])     # port=0 时回填真实端口
    httpd.daemon_threads = True
    return httpd


def serve(app: Workbench, *, open_browser: bool = False) -> int:
    # 部署探针会在**第一个业务请求之前**访问 /healthz。库若等到首次
    # workspace() 才创建，探针就会报 `db_present=False`，编排器据此重启一个
    # 其实正常的实例——这是"健康检查自己制造故障"。因此在监听起来之前做一次
    # 幂等初始化：进程存活即代表依赖已就绪。
    problem = app.ensure_ready()
    if problem:
        print(f"启动自检失败：{problem}")
        print("  服务仍会监听，但 /healthz 会持续报失败，请先修依赖")
    httpd = make_server(app)
    app._httpd = httpd
    url = f"http://{app.host}:{app.port}/"
    print(f"finrisk 本地工作台：{url}")
    print(f"  数据库 {app.db}（工作区模式 {app.requested_mode or '库内登记'}）")
    print("  仅监听回环地址；按 Ctrl+C 停止")
    if open_browser:
        import webbrowser

        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        httpd.server_close()
    return 0
