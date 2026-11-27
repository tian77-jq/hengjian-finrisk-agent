"""构建清单与运行时探针。

用途：验收"实际入口对应哪一版源码"，但不把"入口哈希 == 源码哈希"当作字面要求。
"""
from __future__ import annotations

import json
import sys
from hashlib import sha256
from pathlib import Path

from . import CODE_VERSION

ROOT = Path(__file__).resolve().parents[2]   # dev/finrisk
SRC = ROOT / "src"
DOCS = ROOT / "docs"
TESTS = ROOT / "tests"
TOOLS = ROOT / "tools"     # 环境引导脚本，也纳入源码哈希（改了要能看出来）
BADCASES = ROOT / "badcases"   # 缺陷台账：也是产品的一部分，改了必须能看出来

SKIP_DIRS = {"__pycache__", ".pytest_cache", ".hypothesis", ".venv"}


def _iter_files(*roots: Path):
    """按**相对路径的 posix 字符串**排序遍历。

    为什么不能用 `sorted(root.rglob("*"))`：`Path` 的排序比较的是字符串形式，
    Windows 用 `\\`(0x5C)、POSIX 用 `/`(0x2F)，两者在字典序里的位置完全不同
    （`/` 排在 `0` 之前，`\\` 排在大写字母之后）。同一棵树在 Windows 与
    Linux 上会排出不同顺序，`tree_hash` 于是给不出一致结果——镜像里算出的
    `docs_hash` 与宿主不一致，就是这么来的。统一成 posix 相对路径后，
    "同一份源码 -> 同一个哈希"才真正成立。
    """
    items: list[Path] = []
    for root in roots:
        if not root.exists():
            continue
        for p in root.rglob("*"):
            if p.is_file() and not any(part in SKIP_DIRS for part in p.parts):
                items.append(p)
    for p in sorted(items, key=lambda x: x.relative_to(ROOT).as_posix()):
        yield p


def tree_hash(*roots: Path) -> str:
    h = sha256()
    for p in _iter_files(*roots):
        rel = p.relative_to(ROOT).as_posix()
        h.update(rel.encode("utf-8"))
        h.update(p.read_bytes())
    return h.hexdigest()


def source_hash() -> str:
    # badcases 是回归契约的输入：它决定"哪些坑被锁住了"。不纳入哈希的话，
    # 删掉一条 bad case 不会让清单漂移——那等于允许悄悄减少承诺。
    return tree_hash(SRC, TOOLS, TESTS, BADCASES)


def docs_hash() -> str:
    return tree_hash(DOCS)


# Phase 1 没有配置文件，影响结果的全部"配置"就是这几个常量：
# 精度、舍入、schema 版本、文件区布局。把它们哈希出来，改动才看得见。
NUMERIC_CONFIG = {"decimal_prec": 28, "rounding": "ROUND_HALF_UP",
                  "files_layout": "content-addressed/v1"}


def config_hash() -> str:
    from .store.db import SCHEMA_VERSION
    cfg = {**NUMERIC_CONFIG, "schema": SCHEMA_VERSION, "code_version": CODE_VERSION}
    return sha256(json.dumps(cfg, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _runtime_mode() -> str:
    from .modelconfig import load_config
    return load_config().mode


def probe() -> dict:
    from .modelconfig import PROMPT_VERSION, SCHEMA_VERSION
    return {
        "entry": "python -m finrisk.cli",
        "code_version": CODE_VERSION,
        "source_hash": source_hash(),
        "docs_hash": docs_hash(),
        "config_hash": config_hash(),
        "build_hash": source_hash(),   # Phase 1 无编译产物，故与源码一致，并在此注明原因
        "build_hash_reason": "纯 Python 源码执行，无独立构建产物（build_hash 与 source_hash 相同）",
        # Legacy compatibility fields describe a static manifest, not runtime health.
        # Real API receipts bind their own source/model/time; never make this
        # constant True merely because a past call succeeded on one machine.
        "model_mode": "none",
        "model_runtime_mode": _runtime_mode(),
        "real_call_verified": False,
        "prompt_version": PROMPT_VERSION,
        "schema_version": SCHEMA_VERSION,
        "python": sys.version.split()[0],
        "executable": sys.executable,
        "libs": _lib_versions(),
    }


def _lib_versions() -> dict:
    out = {}
    for name in ("pytest", "hypothesis"):
        try:
            mod = __import__(name)
            out[name] = getattr(mod, "__version__", "unknown")
        except ImportError:  # pragma: no cover
            out[name] = None
    return out


def write_manifest(path: str | Path) -> dict:
    data = probe()
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


# 清单里必须与当前树一致的身份字段。运行时/机器相关字段（model_runtime_mode、
# python、executable、libs）随环境变化，不作为漂移判据；但静态安全字段
# model_mode / real_call_verified 必须一致，防止有人手工改成「已验证真实调用」。
MANIFEST_IDENTITY_FIELDS = (
    "entry", "code_version", "source_hash", "docs_hash", "config_hash",
    "build_hash", "build_hash_reason", "model_mode", "real_call_verified",
    "prompt_version", "schema_version",
)


def verify_manifest(path: str | Path = "build_manifest.json") -> dict:
    """读产品清单并与当前源码树逐字段比对，返回结构化结果（不抛异常、不写文件）。

    这是给发布流程调用的责任层入口：清单漂移由代码判定，而不是靠人记得重跑
    `manifest` 命令，也不靠「上次跑过全量测试」这种不覆盖该场景的间接证据。
    """
    target = Path(path)
    result: dict = {
        "ok": False,
        "path": str(target),
        "checked_fields": list(MANIFEST_IDENTITY_FIELDS),
        "mismatches": [],
    }
    if not target.is_file():
        result["reason"] = "manifest_missing"
        return result
    try:
        recorded = json.loads(target.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, OSError) as exc:
        result["reason"] = "manifest_unreadable"
        result["error"] = type(exc).__name__
        return result
    if not isinstance(recorded, dict):
        result["reason"] = "manifest_not_object"
        return result

    current = probe()
    result["recorded_source_hash"] = recorded.get("source_hash")
    result["current_source_hash"] = current["source_hash"]
    for key in MANIFEST_IDENTITY_FIELDS:
        if key not in recorded:
            result["mismatches"].append({
                "field": key, "recorded": None, "current": current[key],
                "reason": "missing",
            })
        elif recorded[key] != current[key]:
            result["mismatches"].append({
                "field": key, "recorded": recorded[key], "current": current[key],
                "reason": "stale",
            })
    result["ok"] = not result["mismatches"]
    result["reason"] = "ok" if result["ok"] else "manifest_drift"
    return result
