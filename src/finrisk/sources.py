"""N2：已知公告来源 → 可核验缓存。

范围（Phase 3B 任务书 §二）：输入**已经核实**的公告页面 / PDF URL 与必要元数据，
做受控下载、真实内容验证、内容寻址缓存与版本化记录。**不做**任意公司简称的
自动公告搜索——那是 T1 的事，本模块不碰。

三条硬规则：

1. **不把 HTTP 200 或扩展名当文件有效**：下载后必须通过 PDF 魔数、EOF 标记
   与本地解析器实际打开三道验证；验证不过如实标 `failed:<原因>`，不留半文件。
2. **字节不可变**：缓存文件按 sha256 内容寻址；同一 URL 内容变化时新增版本
   记录并保留旧字节——历史依据不许被静默覆盖。
3. **缺失字段如实标记**：元数据（发布主体、公告 ID、披露日期……）调用方没给
   就写 `null` 并在 `notes` 里说明"未提供/未核实"，不从文件名猜、不编。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from .atomicfiles import replace_with_retry
from .errors import InvalidInput

#: 允许的下载协议与响应类型。file:// 也要能用于本地演练，但默认关闭。
ALLOWED_SCHEMES = ("https", "http")
MAX_DEFAULT_BYTES = 64 * 1024 * 1024       # 64MB，够季报 PDF，防失控下载
DEFAULT_TIMEOUT = 30.0
DEFAULT_REDIRECTS = 3

VERIFY_OK = "verified_pdf"


class SourceFetchError(InvalidInput):
    """受控下载失败（超时/超限/协议不允许/内容验证不过）。"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _url_key(url: str) -> str:
    """逻辑 URL：完整原始 URL 去尾部空白。query 参与（不同 query 是不同来源）。"""
    return url.strip()


def _record_name(url_key: str) -> str:
    return hashlib.sha256(url_key.encode("utf-8")).hexdigest()[:32] + ".json"


@dataclass(frozen=True)
class SourceRecord:
    """一次取得结果的完整可追溯记录。缺失字段为 None 并在 notes 里说明。"""

    url_key: str
    original_url: str
    download_url: str
    sha256: str
    file_size: int
    fetched_at: str
    verify_status: str                  # verified_pdf | failed:<原因>
    version: int                        # 同一 URL 第几次取得
    publisher: str | None = None        # 发布主体（交易所/公司）
    title: str | None = None
    announcement_id: str | None = None
    disclosure_date: str | None = None  # 披露日期 YYYY-MM-DD
    subject: str | None = None          # 报告主体（公司）
    period: str | None = None           # 报告期间，如 2026Q3
    page_count: int | None = None
    previous_sha256: str | None = None  # 同 URL 上一版本的摘要（内容变化时）
    notes: tuple[str, ...] = field(default=())

    def as_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items()}
        d["notes"] = list(self.notes)
        return d

    @property
    def verified(self) -> bool:
        return self.verify_status == VERIFY_OK


@dataclass(frozen=True)
class FetchResult:
    record: SourceRecord
    cached: bool                        # True=重试回读已有结果，未重新下载
    file_path: Path


# 文件完整性分层：verified_pdf 只说明"下载当时的字节通过了 PDF 检查"，
# 不说明"现在磁盘上的这份文件还是那串字节"。
FILE_INTACT = "intact"
FILE_MISSING = "missing"
FILE_SIZE_MISMATCH = "size_mismatch"
FILE_HASH_MISMATCH = "hash_mismatch"


@dataclass(frozen=True)
class FileVerification:
    """一次缓存文件的实际字节核对结果。

    `verify_status`（来源核验）与这里的 `status`（字节完整性）是两回事：
    前者证明"当时下载的内容是有效 PDF"，后者证明"现在磁盘上的文件就是
    记录里的那份内容"。两者都过，才能把这份文件当已验证文档使用。
    """

    status: str                          # intact | missing | size_mismatch | hash_mismatch
    expected_sha256: str
    expected_size: int
    actual_size: int | None = None
    actual_sha256: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == FILE_INTACT

    def describe(self) -> dict:
        return {"byte_integrity": self.status,
                "expected_sha256": self.expected_sha256,
                "actual_sha256": self.actual_sha256,
                "expected_size": self.expected_size,
                "actual_size": self.actual_size}


class _LimitedRedirects(urllib.request.HTTPRedirectHandler):
    def __init__(self, limit: int) -> None:
        self.limit = limit

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: N802
        # urllib 自己数 redirect；这里用请求级计数器兜底防环。
        seen = getattr(req, "_fr_redirects", 0) + 1
        if seen > self.limit:
            raise SourceFetchError(f"重定向超过 {self.limit} 次，拒绝继续跟随")
        req._fr_redirects = seen
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class SourceCache:
    """内容寻址文件缓存 + 按 URL 的版本化记录，全部原子写入。"""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.files_dir = self.root / "files"
        self.records_dir = self.root / "records"
        self.files_dir.mkdir(parents=True, exist_ok=True)
        self.records_dir.mkdir(parents=True, exist_ok=True)

    # -- 记录存取 -----------------------------------------------------------
    def _record_path(self, url_key: str) -> Path:
        return self.records_dir / _record_name(url_key)

    def history(self, url: str) -> list[SourceRecord]:
        path = self._record_path(_url_key(url))
        if not path.exists():
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
        return [SourceRecord(**{**r, "notes": tuple(r["notes"])}) for r in data["versions"]]

    def record(self, url: str) -> SourceRecord | None:
        h = self.history(url)
        return h[-1] if h else None

    def file_path(self, sha256: str) -> Path:
        return self.files_dir / sha256[:2] / f"{sha256}.pdf"

    # -- 实际字节完整性（缓存复用 / 清单校验 / 来源登记 共用这一条路径） -----
    def verify_file(self, record: SourceRecord) -> FileVerification:
        """核对记录对应的**实际文件字节**：存在、实际大小、实际 SHA-256。"""
        path = self.file_path(record.sha256)
        if not path.is_file():
            return FileVerification(FILE_MISSING, record.sha256, record.file_size)
        data = path.read_bytes()
        actual_sha = hashlib.sha256(data).hexdigest()
        if len(data) != record.file_size:
            return FileVerification(FILE_SIZE_MISMATCH, record.sha256,
                                    record.file_size, len(data), actual_sha)
        if actual_sha != record.sha256:
            return FileVerification(FILE_HASH_MISMATCH, record.sha256,
                                    record.file_size, len(data), actual_sha)
        return FileVerification(FILE_INTACT, record.sha256, record.file_size,
                                len(data), actual_sha)

    def resolved_record(self, url: str, sha256: str | None = None
                        ) -> tuple[SourceRecord | None, FileVerification | None]:
        """按 URL（可选：按内容版本 sha）解析记录并核对实际字节。

        - `sha256=None`：取最新版本；
        - 给了 sha：在历史版本里找**内容版本**匹配的那条——URL 后来出现新版本时，
          旧清单仍能定位到保留且完整的旧字节，不能用"只看 URL 最新记录"代替。
        找不到匹配版本返回 (None, None)；找到了但字节不符，照样返回记录，
        由调用方依据 FileVerification 拒绝使用。
        """
        history = self.history(url)
        if not history:
            return None, None
        if sha256 is None:
            record = history[-1]
        else:
            record = next((r for r in history if r.sha256 == sha256), None)
            if record is None:
                return None, None
        return record, self.verify_file(record)

    def _save_record(self, rec: SourceRecord) -> None:
        path = self._record_path(rec.url_key)
        versions = ([v.as_dict() for v in self.history(rec.url_key)]
                    if path.exists() else [])
        versions.append(rec.as_dict())
        self._atomic_write_json(path, {"url_key": rec.url_key, "versions": versions})

    @staticmethod
    def _atomic_write_json(path: Path, data: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            replace_with_retry(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    # -- 下载与验证 ---------------------------------------------------------
    def fetch(self, url: str, *, metadata: dict | None = None,
              timeout: float = DEFAULT_TIMEOUT,
              max_bytes: int = MAX_DEFAULT_BYTES,
              max_redirects: int = DEFAULT_REDIRECTS,
              force: bool = False) -> FetchResult:
        """受控下载并验证。同 URL 已有验证通过的记录且未 force → 直接回读。

        元数据字典的键：publisher / title / announcement_id / disclosure_date /
        subject / period。没给的键保持 None，并在 notes 里如实标注。
        """
        if not isinstance(url, str) or not url.strip():
            raise InvalidInput("来源 URL 不能为空")
        url_key = _url_key(url)
        scheme = urlparse(url_key).scheme.lower()
        if scheme not in ALLOWED_SCHEMES:
            raise SourceFetchError(f"协议 {scheme!r} 不在允许列表 {ALLOWED_SCHEMES}")

        anomaly: str | None = None
        if not force:
            last = self.record(url_key)
            if last is not None and last.verified:
                fv = self.verify_file(last)
                if fv.ok:
                    return FetchResult(record=last, cached=True,
                                       file_path=self.file_path(last.sha256))
                # 缓存文件缺失或被改动：不把坏缓存当有效，也不无痕修复——
                # 重新下载，并在新记录的 notes 里留下这次异常。
                anomaly = (f"回读完整性校验失败（{fv.status}，"
                           f"实际 sha256={fv.actual_sha256 or '文件不存在'}），"
                           "已重新下载；重取不是无痕修复，旧记录保留在历史里")

        data, final_url = self._download(url_key, timeout=timeout, max_bytes=max_bytes,
                                         max_redirects=max_redirects)
        sha = hashlib.sha256(data).hexdigest()
        page_count, pdf_err = self._verify_pdf(data)
        notes = list(self._metadata_notes(metadata))
        if anomaly is not None:
            notes.append(anomaly)
        if pdf_err is not None:
            notes.append(f"PDF 解析器报错：{pdf_err}（字节已缓存，但内容未验证通过）")

        previous = self.record(url_key)
        if previous and previous.sha256 == sha:
            notes.append("force 重取：内容与上一版本字节一致，版本号不变")
        record = SourceRecord(
            url_key=url_key, original_url=url, download_url=final_url,
            sha256=sha, file_size=len(data), fetched_at=_now(),
            verify_status=(VERIFY_OK if pdf_err is None else f"failed:{pdf_err}"),
            # 版本跟着**内容**走：同一 URL 内容变化才 +1；同字节重取不算新版本。
            version=(previous.version + 1)
            if previous and previous.sha256 != sha
            else (previous.version if previous else 1),
            page_count=page_count,
            previous_sha256=(previous.sha256 if previous and previous.sha256 != sha
                             else None),
            notes=tuple(notes), **(self._metadata_fields(metadata)))
        # 字节落盘（内容寻址，天然幂等）：路径已存在也要核对——被篡改/损坏的
        # 旧文件必须被本次受控下载的完整字节恢复，再原子提交记录。
        path = self.file_path(sha)
        existing_ok = False
        if path.is_file():
            existing = path.read_bytes()
            existing_ok = (len(existing) == len(data)
                           and hashlib.sha256(existing).hexdigest() == sha)
        if not existing_ok:
            self._atomic_write_bytes(path, data)
        self._save_record(record)
        return FetchResult(record=record, cached=False, file_path=path)

    @staticmethod
    def _metadata_fields(metadata: dict | None) -> dict:
        md = metadata or {}
        return {k: md.get(k) for k in
                ("publisher", "title", "announcement_id", "disclosure_date",
                 "subject", "period")}

    @staticmethod
    def _metadata_notes(metadata: dict | None) -> list[str]:
        md = metadata or {}
        labels = {"publisher": "发布主体", "title": "标题",
                  "announcement_id": "公告 ID", "disclosure_date": "披露日期",
                  "subject": "报告主体", "period": "报告期间"}
        out = []
        provided = False
        for key, label in labels.items():
            v = md.get(key)
            if v is None or (isinstance(v, str) and not v.strip()):
                out.append(f"{label}未提供，记录为未核实")
            else:
                provided = True
        if provided:
            # 元数据核验状态分层：verify_status 只覆盖 PDF 内容检查；
            # 发布主体/公告ID/期间等是调用方声明，本模块没有独立核实渠道。
            out.append("已提供的元数据由调用方声明，未经本模块独立核实"
                       "（不因字段齐全就标为已验证）")
        return out

    @staticmethod
    def _download(url: str, *, timeout: float, max_bytes: int,
                  max_redirects: int) -> tuple[bytes, str]:
        """返回 (内容, 最终下载 URL)。失败一律抛 SourceFetchError。"""
        opener = urllib.request.build_opener(_LimitedRedirects(max_redirects))
        req = urllib.request.Request(url, headers={
            "User-Agent": "finrisk-source-cache/0.1 (local verification cache)",
            "Accept": "application/pdf,*/*"})
        try:
            with opener.open(req, timeout=timeout) as resp:
                final_url = resp.geturl()
                data = resp.read(max_bytes + 1)
        except socket.timeout as exc:
            raise SourceFetchError(f"下载超时（>{timeout}s）：{url}") from exc
        except urllib.error.HTTPError as exc:
            raise SourceFetchError(f"HTTP {exc.code}：{url}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise SourceFetchError(f"下载失败：{type(exc).__name__}: {exc}") from exc
        if len(data) > max_bytes:
            raise SourceFetchError(f"内容超过大小上限 {max_bytes} 字节，拒绝保存")
        if len(data) == 0:
            raise SourceFetchError("响应为空")
        return data, final_url

    @staticmethod
    def _verify_pdf(data: bytes) -> tuple[int | None, str | None]:
        """三道验证：魔数、EOF 标记、本地解析器实际打开。返回 (页数, 错误)。"""
        if not data.startswith(b"%PDF"):
            return None, "content-magic"
        if b"%%EOF" not in data[-2048:]:
            return None, "content-eof"
        try:
            from .pdf.objects import PdfDocument
            pages = len(PdfDocument(data).pages)
            if pages <= 0:
                return None, "content-empty-pages"
            return pages, None
        except Exception as exc:            # noqa: BLE001 - 解析失败如实记录
            return None, f"content-parse:{type(exc).__name__}"

    @staticmethod
    def _atomic_write_bytes(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            replace_with_retry(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
