"""运行记录：把「命令 + 退出码 + 耗时 + 输出 + 逐用例」收敛成一种信封。

为什么要有这个模块
------------------
当前证据分散：模型回执在 `ModelCallRecord`（JSONL），检索回执在
`CandidateRetrievalRun`，测试结果靠 junitxml + exit 文件 + log 三件套手工拼。
本模块提供统一的 `run-record-v1` 信封，让「测试结果详实记录」成为可复用
能力，而不是每轮临时手写脚本。

纪律
----
- 只记录 argv，**不记录 env**：凭据/token 永不进文件。
- 费用一律 `cost_unobserved`，除非调用方显式传入 provider 实测数字。
- stdout/stderr 只留尾部并标记是否截断，防止大日志撑爆证据文件。
- 只追加不覆盖（`append_jsonl` 用 `"a"`）。
- 从 junitxml 推导的 returncode 必须注明来源，不能冒充真实进程退出码。
"""
from __future__ import annotations

import json
import subprocess
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping

CONTRACT = "run-record-v1"
DEFAULT_TAIL_CHARS = 4000
_SENSITIVE = ("key", "token", "secret", "password", "credential")


def _redact_argv(argv: Iterable[str]) -> tuple[str, ...]:
    """对形如 `--api-key=xxx` 的旗标脱敏；普通路径/参数原样保留。"""
    out: list[str] = []
    for arg in argv:
        text = str(arg)
        low = text.lower()
        if any(word in low for word in _SENSITIVE) and text.startswith("-"):
            out.append(text.split("=", 1)[0] + "=***" if "=" in text else "***")
        else:
            out.append(text)
    return tuple(out)


def _tail(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[-limit:], True


@dataclass(frozen=True, slots=True)
class RunRecord:
    run_id: str
    kind: str
    command: tuple[str, ...]
    returncode: int | None
    elapsed_ms: int
    stdout_tail: str = ""
    stderr_tail: str = ""
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    status: str = "unknown"
    artifacts: tuple[str, ...] = ()
    cost_basis: str = "cost_unobserved"
    note: str = ""
    counts: Mapping[str, int] = field(default_factory=dict)
    cases: tuple[Mapping[str, object], ...] = ()

    def as_dict(self) -> dict:
        return {
            "contract": CONTRACT,
            "run_id": self.run_id,
            "kind": self.kind,
            "command": list(self.command),
            "returncode": self.returncode,
            "elapsed_ms": self.elapsed_ms,
            "stdout_tail": self.stdout_tail,
            "stderr_tail": self.stderr_tail,
            "stdout_truncated": self.stdout_truncated,
            "stderr_truncated": self.stderr_truncated,
            "status": self.status,
            "artifacts": list(self.artifacts),
            "cost_basis": self.cost_basis,
            "note": self.note,
            "counts": dict(self.counts),
            "cases": [dict(item) for item in self.cases],
        }


def run_command(argv: Iterable[str], *, cwd: str | Path | None = None,
                timeout: float = 300.0, kind: str = "command",
                artifacts: Iterable[str] = (), note: str = "",
                env: Mapping[str, str] | None = None) -> RunRecord:
    """真实执行一条命令并留下结构化回执；超时/启动失败都不隐藏。"""
    command = tuple(str(a) for a in argv)
    started = time.monotonic()
    try:
        cp = subprocess.run(
            command,
            cwd=str(cwd) if cwd is not None else None,
            capture_output=True, text=True, timeout=timeout,
            env=dict(env) if env is not None else None, check=False,
        )
        rc: int | None = cp.returncode
        out, err = cp.stdout or "", cp.stderr or ""
    except subprocess.TimeoutExpired as exc:
        rc = None
        out = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else str(exc.stdout or "")
        err = (exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes)
               else str(exc.stderr or "")) + "\n[timeout]"
    except OSError as exc:
        rc = None
        out, err = "", f"{type(exc).__name__}: {exc}"

    elapsed_ms = int((time.monotonic() - started) * 1000)
    out, out_tr = _tail(out, DEFAULT_TAIL_CHARS)
    err, err_tr = _tail(err, DEFAULT_TAIL_CHARS)
    status = "ok" if rc == 0 else ("failed" if rc is not None else "error")
    return RunRecord(
        run_id=uuid.uuid4().hex[:12], kind=kind, command=_redact_argv(command),
        returncode=rc, elapsed_ms=elapsed_ms,
        stdout_tail=out, stderr_tail=err,
        stdout_truncated=out_tr, stderr_truncated=err_tr,
        status=status, artifacts=tuple(str(a) for a in artifacts), note=note,
    )


def from_junit(xml_path: str | Path, *, command: Iterable[str] = (),
               artifacts: Iterable[str] = (), note: str = "") -> RunRecord:
    """从 pytest 的 junitxml 生成回执，包含逐 testcase 结果。

    注意：`returncode` 是根据 counts 推导的（有 tests 且 0 failure/error 为 0），
    **不是** pytest 真实进程退出码；真实退出码请用配套的 exit 文件单独记录。
    """
    root = ET.parse(str(xml_path)).getroot()
    suites = root.findall("testsuite") if root.tag == "testsuites" else [root]
    counts: dict[str, int] = {}
    cases: list[Mapping[str, object]] = []
    elapsed_ms = 0

    for suite in suites:
        for key in ("tests", "failures", "errors", "skipped"):
            value = suite.get(key)
            if value is not None:
                counts[key] = counts.get(key, 0) + int(value)
        if suite.get("time") is not None:
            elapsed_ms += int(float(suite.get("time") or 0) * 1000)
        for tc in suite.findall("testcase"):
            item: dict[str, object] = {
                "classname": tc.get("classname", ""),
                "name": tc.get("name", ""),
                "time_ms": int(float(tc.get("time", "0")) * 1000),
                "status": "passed",
            }
            for bad in ("failure", "error", "skipped"):
                node = tc.find(bad)
                if node is not None:
                    item["status"] = "skipped" if bad == "skipped" else "failed"
                    item["message"] = (node.get("message") or "")[:300]
                    break
            cases.append(item)

    total = counts.get("tests", 0)
    broken = counts.get("failures", 0) + counts.get("errors", 0)
    rc = 0 if (total > 0 and broken == 0) else 1
    return RunRecord(
        run_id=f"junit-{uuid.uuid4().hex[:8]}", kind="pytest",
        command=_redact_argv(command), returncode=rc, elapsed_ms=elapsed_ms,
        status="ok" if rc == 0 else "failed",
        artifacts=tuple(str(a) for a in artifacts),
        note=(note + "；" if note else "") +
             "returncode 由 junitxml 统计推导，非 pytest 真实进程退出码；"
             "真实退出码见配套 exit 文件",
        counts=counts, cases=tuple(cases),
    )


def append_jsonl(path: str | Path, records: Iterable[RunRecord]) -> Path:
    """只追加写入 JSONL，不覆盖既有证据。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record.as_dict(), ensure_ascii=False,
                                    sort_keys=True) + "\n")
    return target


def summarize(records: Iterable[RunRecord]) -> dict:
    items = list(records)
    return {
        "contract": CONTRACT,
        "runs": len(items),
        "ok": sum(1 for item in items if item.status == "ok"),
        "failed": sum(1 for item in items if item.status in ("failed", "error")),
        "total_elapsed_ms": sum(item.elapsed_ms for item in items),
        "cost_unobserved": sum(1 for item in items
                               if item.cost_basis == "cost_unobserved"),
    }
