"""Explicit DeepSeek Search/Fetch tools; results are untrusted candidates.

Independent of explanation generation, financial facts and publication gates.
No automatic search, model substitution, retries, or implicit proxy inheritance.
"""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import socket
import sqlite3
import threading
from types import SimpleNamespace
import urllib.error
import urllib.request
from urllib.parse import urlsplit
import uuid

from .credentials import credential_available, read_credential
from .errors import InvalidInput
from .providers import _RefuseRedirect, redact_secrets

# 建表 DDL 位于请求事务之外。首建库有两层互不替代的竞态：
#   1) 同进程多线程：第二个连接可能以只读句柄打开新库，DDL 报
#      "attempt to write a readonly database" —— 由下面的进程内锁串行化。
#   2) 跨进程：多个进程同时创建同一个尚不存在的 SQLite 文件，Windows 上
#      后到者同样可能拿到只读句柄。进程内锁管不到别的进程，BEGIN IMMEDIATE
#      也发生在连接之后、覆盖不到首建文件。由 _ensure_store_file 的
#      O_CREAT|O_EXCL 原子创建保证：只有一个进程是创建者，其余打开的一定
#      是已存在文件。
# 两层都只串行化「连接 + 建表」，不锁住请求事务：execute 仍由
# SQLite BEGIN IMMEDIATE 提供跨线程/跨进程互斥，幂等、限额与候选门禁不变。
_SCHEMA_LOCK = threading.Lock()


def _ensure_store_file(path: Path) -> None:
    """原子地预建 SQLite 文件，消除跨进程首建库的只读句柄竞态。

    只吞 FileExistsError（另一个进程/线程已是创建者，属预期路径）；真实
    的权限或 I/O 错误一律上抛，不静默降级、不重试、不改写事务边界。
    """
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666)
    except FileExistsError:
        return
    os.close(fd)

CONTRACT = "deepseek-search-fetch-v1"
BASE = "https://api.deepseek.com/v1/tools/"
MAX_RESPONSE = 4 * 1024 * 1024
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}), _RefuseRedirect())


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True)


def _hash(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def public_url(url):
    """Only public HTTP(S) addresses, without credentials or nonstandard ports."""
    if not isinstance(url, str) or not 1 <= len(url) <= 8192 or any(ord(c) < 32 for c in url):
        return False
    try:
        p = urlsplit(url)
        host = p.hostname or ""
        if (p.scheme not in ("http", "https") or not host or p.username is not None
                or p.password is not None or p.port not in (None, 80, 443)
                or host.lower().rstrip(".") == "localhost" or "." not in host):
            return False
        try:
            return ipaddress.ip_address(host).is_global
        except ValueError:
            return (not all(c in "0123456789." for c in host)
                    and not host.lower().endswith((".local", ".localhost", ".internal")))
    except ValueError:
        return False


@dataclass(frozen=True)
class SearchConfig:
    enabled: bool = False
    credential_source: str = "windows"
    credential_env: str = "DEEPSEEK_API_KEY"
    timeout: float = 35
    max_requests: int = 100
    provider: str = "deepseek/direct"

    @classmethod
    def from_env(cls):
        enabled = os.environ.get("FINRISK_WEBSEARCH_ENABLED", "0")
        if enabled not in ("0", "1"):
            raise InvalidInput("FINRISK_WEBSEARCH_ENABLED 必须为 0 或 1")
        return cls(enabled == "1", os.environ.get("FINRISK_WEBSEARCH_CREDENTIAL_SOURCE", "windows"),
                   os.environ.get("FINRISK_WEBSEARCH_CREDENTIAL_ENV", "DEEPSEEK_API_KEY"))

    def __post_init__(self):
        if (self.provider != "deepseek/direct" or self.credential_source not in ("windows", "env")
                or not math.isfinite(self.timeout) or not 1 <= self.timeout <= 60
                or type(self.max_requests) is not int or not 1 <= self.max_requests <= 10000):
            raise InvalidInput("联网检索配置无效；仅允许 DeepSeek 官方通道")


class SearchConflict(InvalidInput):
    pass


class DeepSeekSearchClient:
    def __init__(self, config=None, *, opener=None, key_loader=None):
        self.config = config or SearchConfig.from_env()
        self.opener = opener or _DIRECT.open
        self.key_loader = key_loader or read_credential
        self.test_double = opener is not None or key_loader is not None

    def status(self):
        return {"contract": CONTRACT, "enabled": self.config.enabled,
                "credential_available": credential_available(self.config),
                "credential_source": self.config.credential_source,
                "provider": "deepseek/direct", "test_double": self.test_double,
                "automatic_search": False, "max_requests_per_workspace": self.config.max_requests,
                "capabilities": ["search", "fetch"], "default_evidence_status": "candidate"}

    def validate_sensitive_input(self, payload):
        if self.config.enabled:
            try:
                key = self.key_loader(self.config)
            except InvalidInput:
                return
            if key and key in _json(payload):
                raise InvalidInput("查询包含凭据内容；未保存、未发起请求")

    def invoke(self, operation, payload):
        if operation not in ("search", "fetch"):
            raise InvalidInput("未知联网工具")
        if not self.config.enabled:
            return {"status": "disabled", "http_status": None, "dispatched": False,
                    "message": "联网检索尚未启用；未发起请求"}
        try:
            key = self.key_loader(self.config)
        except InvalidInput:
            key = ""
        if not key:
            return {"status": "unavailable", "http_status": None, "dispatched": False,
                    "message": "DeepSeek 官方凭据不可用；未发起请求"}
        if key in _json(payload):
            return {"status": "invalid_input", "http_status": None, "dispatched": False,
                    "message": "查询包含凭据内容，已拒绝发送"}
        request = urllib.request.Request(BASE + operation, data=_json(payload).encode("utf-8"),
                                        headers={"Authorization": "Bearer " + key,
                                                 "Content-Type": "application/json"}, method="POST")
        code = None
        try:
            with self.opener(request, timeout=self.config.timeout) as response:
                code = response.status
                raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise ValueError("response_size")
            if code != 200:
                return {"status": "provider_error", "http_status": code, "dispatched": True,
                        "message": "搜索服务未返回成功状态；未自动重试"}
            decoded = json.loads(raw.decode("utf-8"))
            clean = json.loads(redact_secrets(_json(decoded), self.config.credential_env,
                                              secret_values=(key,), limit=None))
            _json(clean).encode("utf-8")
            data = self._parse(operation, clean)
            return {"status": "ok" if data else "empty", "http_status": code,
                    "dispatched": True, "data": data}
        except urllib.error.HTTPError as exc:
            return {"status": "provider_error", "http_status": exc.code, "dispatched": True,
                    "message": "搜索服务拒绝请求；未自动重试"}
        except (TimeoutError, socket.timeout):
            return {"status": "timeout", "http_status": None, "dispatched": True,
                    "message": "请求超时，外部执行结果未知；未自动重试"}
        except urllib.error.URLError:
            return {"status": "network_error", "http_status": None, "dispatched": True,
                    "message": "搜索服务连接失败；未自动重试"}
        except OSError:
            return {"status": "network_error", "http_status": None, "dispatched": True,
                    "message": "搜索连接中断，外部结果未知；未自动重试"}
        except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
            return {"status": "invalid_response", "http_status": code, "dispatched": True,
                    "message": "搜索响应格式不合格；未采纳、未自动重试"}

    @staticmethod
    def _parse(operation, data):
        if not isinstance(data, dict):
            raise ValueError("object required")
        if operation == "fetch":
            if not all(isinstance(data.get(k), str) for k in ("title", "content")):
                raise ValueError("invalid fetch")
            return {k: data[k] for k in ("title", "content")} if data["content"].strip() else None
        if not isinstance(data.get("results"), list) or len(data["results"]) > 50:
            raise ValueError("invalid results")
        result = []
        for row in data["results"]:
            if not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in (
                    "title", "url", "snippet", "summary", "content")):
                raise ValueError("invalid result fields")
            score, authority = row.get("rerank_score"), row.get("authority")
            if (type(score) not in (float, int) or not math.isfinite(score) or not 0 <= score <= 3
                    or type(authority) is not int or not -1 <= authority <= 4):
                raise ValueError("invalid ranking metadata")
            if any(row.get(k) is not None and not isinstance(row[k], str)
                   for k in ("date", "site_name", "site_icon")):
                raise ValueError("invalid nullable metadata")
            item = {k: row.get(k) for k in ("title", "url", "snippet", "summary", "content",
                                           "date", "site_name", "rerank_score", "authority")}
            item.update(evidence_status="candidate", semantic_support="unreviewed",
                        url_allowed=public_url(row["url"]), verified_pdf=False)
            result.append(item)
        return result


class WebSearchService:
    """Per-workspace durable attempts. Same request ID never dispatches twice.

    Search/Fetch never write facts, reviews, calculations, or publication state.
    Responses are stored in a separate SQLite file; no business schema migration.
    """
    def __init__(self, workspace_db, *, client=None):
        self.workspace_db = Path(workspace_db).resolve()
        self.path = self.workspace_db.with_name(self.workspace_db.name + ".websearch") / "requests.db"
        self.client = client or DeepSeekSearchClient()

    @contextmanager
    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _ensure_store_file(self.path)
        with _SCHEMA_LOCK:
            c = sqlite3.connect(self.path, timeout=10)
            c.row_factory = sqlite3.Row
            c.execute("CREATE TABLE IF NOT EXISTS request (id TEXT PRIMARY KEY, task_id TEXT, "
                      "operation TEXT NOT NULL, payload_hash TEXT NOT NULL, payload TEXT NOT NULL, "
                      "created_at TEXT NOT NULL, response TEXT)")
        try:
            with c:
                yield c
        finally:
            c.close()

    def history(self, task_id=None):
        if not self.path.exists():
            return []
        with self._connect() as c:
            rows = c.execute("SELECT * FROM request WHERE task_id IS ? ORDER BY rowid DESC LIMIT 20",
                             (task_id,)).fetchall()
        return [self._view(r) for r in rows]

    @staticmethod
    def _view(row):
        response = json.loads(row["response"]) if row["response"] else {
            "status": "in_progress_or_unknown", "dispatched": None,
            "message": "请求已登记，执行结果尚未确认；不会自动重发"}
        return {"request_id": row["id"], "task_id": row["task_id"], "operation": row["operation"],
                "payload": json.loads(row["payload"]), "created_at": row["created_at"], **response}

    def execute(self, operation, body):
        if not isinstance(body, dict):
            raise InvalidInput("请求必须是对象")
        task_id = body.get("task_id")
        if task_id == "":
            task_id = None
        if task_id is not None:
            if not isinstance(task_id, str):
                raise InvalidInput("task_id 无效")
            try:
                with closing(sqlite3.connect(self.workspace_db.as_uri() + "?mode=ro", uri=True)) as c:
                    if c.execute("SELECT 1 FROM task WHERE task_id=?", (task_id,)).fetchone() is None:
                        raise InvalidInput("任务不存在；不能将候选挂到未知任务")
            except sqlite3.Error:
                raise InvalidInput("任务库不可读；未发起联网请求") from None
        request_id = body.get("request_id")
        try:
            if str(uuid.UUID(request_id)) != request_id:
                raise ValueError()
        except (ValueError, TypeError, AttributeError):
            raise InvalidInput("必须提供 UUID request_id；重发同一请求复用此 ID") from None
        if operation == "search":
            query, count = body.get("query"), body.get("count", 5)
            if (not isinstance(query, str) or not query.strip() or len(query) > 128
                    or type(count) is not int or not 1 <= count <= 10):
                raise InvalidInput("搜索词须为 1–128 字符，返回数量为 1–10")
            payload = {"query": query, "count": count, "need_content": False}
        elif operation == "fetch":
            with self._connect() as c:
                row = c.execute("SELECT * FROM request WHERE id=? AND task_id IS ? AND operation='search'",
                                (body.get("search_id"), task_id)).fetchone()
            if row is None:
                raise InvalidInput("搜索记录不存在或不属于本任务")
            found = next((r for r in self._view(row).get("data", [])
                          if r.get("candidate_id") == body.get("candidate_id")), None)
            if not found or not public_url(found["url"]):
                raise InvalidInput("候选不存在或 URL 不允许；不能任意指定抓取地址")
            payload = {"url": found["url"]}
        else:
            raise InvalidInput("未知联网工具")
        recorded_payload = dict(payload)
        if operation == "fetch":
            recorded_payload.update(source_search_id=body['search_id'],
                                    source_candidate_id=body['candidate_id'])
        signature = _hash(recorded_payload)
        self.client.validate_sensitive_input(payload)
        with self._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            old = c.execute("SELECT * FROM request WHERE id=?", (request_id,)).fetchone()
            if old:
                if (old["task_id"], old["operation"], old["payload_hash"]) != (task_id, operation, signature):
                    raise SearchConflict("请求 ID 已绑定不同任务或内容")
                return {**self._view(old), "replayed": True}
            used = c.execute("SELECT count(*) FROM request WHERE response IS NULL "
                             "OR json_extract(response, '$.dispatched') = 1").fetchone()[0]
            if used >= self.client.config.max_requests:
                raise InvalidInput("本工作区联网请求上限已到；未外发")
            c.execute("INSERT INTO request VALUES (?,?,?,?,?,?,NULL)",
                      (request_id, task_id, operation, signature, _json(recorded_payload), _now()))
        response = self.client.invoke(operation, payload)
        response.update(contract=CONTRACT, test_double=self.client.test_double,
                        evidence_status="candidate", semantic_support="unreviewed",
                        verified_pdf=False, publish_eligible=False, fee_observed=False)
        if operation == "search" and response.get("data"):
            for i, item in enumerate(response["data"]):
                item["candidate_id"] = "WEB-" + _hash([request_id, i, item["url"]])[:24]
        if operation == "fetch" and response.get("data"):
            response["content_sha256"] = _hash(response["data"])
            response["source_search_id"] = body["search_id"]
            response["source_candidate_id"] = body["candidate_id"]
        with self._connect() as c:
            c.execute("UPDATE request SET response=? WHERE id=?", (_json(response), request_id))
            row = c.execute("SELECT * FROM request WHERE id=?", (request_id,)).fetchone()
        return {**self._view(row), "replayed": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--task")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status"); sub.add_parser("history")
    search = sub.add_parser("search"); search.add_argument("query"); search.add_argument("--count", type=int, default=5)
    fetch = sub.add_parser("fetch"); fetch.add_argument("search_id"); fetch.add_argument("candidate_id")
    for p in (search, fetch):p.add_argument("--request-id", default=None)
    args = parser.parse_args(argv); service = WebSearchService(args.db)
    try:
        if args.command == "status":result = service.client.status()
        elif args.command == "history":result = service.history(args.task)
        else:
            body = vars(args).copy();body['task_id'] = args.task
            body['request_id'] = args.request_id or str(uuid.uuid4())
            result = service.execute(args.command, body)
        print(json.dumps(result, ensure_ascii=False, indent=2));return 0
    except (InvalidInput, KeyError) as exc:
        print(json.dumps({"status":"rejected","message":str(exc)},ensure_ascii=False));return 2


if __name__ == "__main__":
    raise SystemExit(main())
