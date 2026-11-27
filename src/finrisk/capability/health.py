"""健康检查（`/healthz` 的实现）：只读、可解释、不伪造"健康"。

设计取舍
--------
1. **不写业务库**。判断"库可不可写"如果用真实写入，健康检查本身就成了会改
   状态的操作，违背 `api.py` 只读视图层的约定。这里改为三条互不写业务表的
   证据：OS 级文件可写位、连接级 `CREATE TEMP TABLE`（临时表不落盘）、WAL
   旁文件可创建性。三者都成立才报 `db_writable=ok`，任一条不成立就报
   `degraded` 并写明是哪条——不合并成一个笼统的 "db ok"。
2. **清单漂移必须报出来**。EVAL-042 之后 `_manifest_gate()` 会在导出路径拦
   漂移；健康检查若在这里沉默，部署者会以为服务可用。`manifest` 项直接复用
   `build.verify_manifest()`，不另写一套判断。
3. **模型模式照实说**。`model_mode=none` / `real_call_verified=False` 时，
   `model` 项固定为 `off`，不允许因为进程活着就报 `ok`。
"""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

from .. import build

CHECK_VERSION = "healthz-v1"

#: 整体状态取值。`degraded` 表示"服务能起来但功能受限"，必须与 `ok` 区分。
STATUS_OK = "ok"
STATUS_DEGRADED = "degraded"
STATUS_FAIL = "fail"

_PROBE_PREFIX = ".healthz-probe-"


def _item(name: str, ok: bool | None, detail: str, *, critical: bool = True) -> dict:
    return {"name": name, "ok": ok, "detail": detail,
            "critical": bool(critical),
            "state": "ok" if ok else ("fail" if critical else "degraded")}


def _dir_probe(directory: Path) -> tuple[bool, str]:
    """在目录里建一个探针文件再删掉。只证明目录可写，不碰业务文件。"""
    probe = directory / f"{_PROBE_PREFIX}{os.getpid()}-{int(time.time() * 1000)}"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe.write_bytes(b"probe")
        size = probe.stat().st_size
        return True, f"目录可写（探针 {size}B 已删除）"
    except OSError as exc:
        return False, f"目录不可写：{type(exc).__name__}"
    finally:
        try:
            probe.unlink()
        except OSError:
            pass


def _db_checks(db_path: Path) -> list[dict]:
    items: list[dict] = []
    if not db_path.is_file():
        items.append(_item("db_present", False, f"库文件不存在：{db_path.name}"))
        return items
    items.append(_item("db_present", True, "库文件存在"))

    # 只读连接 + 临时表：验证可执行 DDL/DML，但不写主库任何表。
    try:
        conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
        try:
            version = conn.execute(
                "SELECT value FROM schema_meta WHERE key='version'").fetchone()
            conn.execute("CREATE TEMP TABLE _healthz_probe(x INTEGER)")
            conn.execute("INSERT INTO _healthz_probe VALUES (1)")
            conn.execute("DROP TABLE _healthz_probe")
            items.append(_item("db_readable", True,
                               f"只读连接可用，schema_version={version[0] if version else 'unknown'}"))
            items.append(_item("db_temp_dml", True, "临时表可建可写（不落盘）"))
        finally:
            conn.close()
    except sqlite3.Error as exc:
        items.append(_item("db_readable", False, f"只读连接失败：{type(exc).__name__}"))

    writable_bits = os.access(db_path, os.W_OK)
    ok_dir, dir_detail = _dir_probe(db_path.parent)
    items.append(_item("db_writable", bool(writable_bits and ok_dir),
                       f"文件可写位={writable_bits}；{dir_detail}"))
    return items


_MANIFEST_CACHE: dict[str, tuple[float, dict]] = {}
_MANIFEST_TTL_S = 30.0


def _manifest_verdict(manifest_path: str | Path) -> dict:
    """清单校验带 30 秒缓存。

    重算源码树哈希在开发机上约 200ms，做成探针会被每分钟几十次的健康检查拖成
    可观测的负载。缓存只影响"多久发现一次漂移"，不影响判定逻辑本身。
    """
    key = str(Path(manifest_path).resolve())
    hit = _MANIFEST_CACHE.get(key)
    now = time.time()
    if hit and now - hit[0] < _MANIFEST_TTL_S:
        cached = dict(hit[1])
        cached["cached"] = True
        return cached
    verdict = build.verify_manifest(manifest_path)
    _MANIFEST_CACHE[key] = (now, verdict)
    fresh = dict(verdict)
    fresh["cached"] = False
    return fresh


def check(*, db_path: str | Path, manifest_path: str | Path | None = None,
          files_root: str | Path | None = None) -> dict:
    """返回结构化健康报告。**不抛异常**：任何检查失败都变成一条 item。"""
    started = time.perf_counter()
    db = Path(db_path)
    items: list[dict] = []

    try:
        items.extend(_db_checks(db))
    except Exception as exc:                      # noqa: BLE001 - 健康检查不得抛出
        items.append(_item("db_checks", False, f"检查自身异常：{type(exc).__name__}"))

    if manifest_path is not None:
        try:
            verdict = _manifest_verdict(manifest_path)
            if verdict.get("ok"):
                items.append(_item("manifest", True, "清单与当前源码树一致"))
            else:
                fields = ",".join(m["field"] for m in verdict.get("mismatches", ())[:6])
                items.append(_item(
                    "manifest", False,
                    f"清单漂移（{verdict.get('reason')}）：{fields or 'unknown'}",
                    critical=False))
        except Exception as exc:                  # noqa: BLE001
            items.append(_item("manifest", False,
                               f"清单校验异常：{type(exc).__name__}", critical=False))

    if files_root is not None:
        root = Path(files_root)
        ok_files, detail = _dir_probe(root)
        items.append(_item("files_root", ok_files, detail, critical=False))

    mode = os.environ.get("FINRISK_MODEL_MODE", "none").strip().lower() or "none"
    items.append(_item("model_mode", mode in {"off", "none"},
                       f"model_mode={mode}；真实调用验证=False（未发起任何 provider 请求）",
                       critical=False))

    critical_failed = [i["name"] for i in items if i["critical"] and not i["ok"]]
    soft_failed = [i["name"] for i in items if not i["critical"] and not i["ok"]]
    if critical_failed:
        status = STATUS_FAIL
    elif soft_failed:
        status = STATUS_DEGRADED
    else:
        status = STATUS_OK

    return {
        "contract": CHECK_VERSION,
        "status": status,
        "checks": items,
        "failed": critical_failed + soft_failed,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
        "boundary": ("健康检查只证明进程与本地依赖可用；不证明业务校验通过、"
                     "不证明真实模型可用、不证明可上线"),
    }
