"""Phase 2B/3A：全部通过**真实 CLI 子进程**驱动的回归基座。

约定：
- 断言只调用 `python -m finrisk.cli …`，不绕过入口直接调服务；
- 预期数值只出现在测试侧；正式命令不读 tests/fixtures；
- 自动化驱动的人审动作一律 `--source test`，且只在**演练工作区**里做：

  正常工作区（`--mode normal`）不接受 `source=test` 的复核事件，这是 Phase 3A
  的边界——脚本不能替人发布正式核验报告。因此本目录的基线库用 `--mode drill`
  建，产物会显式标为演练样例；正常库的边界由 `test_phase3a_workspace.py` 单独验。
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PDF = Path(r"D:\Financial Agent\ECV2026-财报核验风险线索Agent\data\601328_2026Q3.pdf")
ENV = {**os.environ, "PYTHONPATH": str(ROOT / "src"),
       "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}


@dataclass
class Result:
    rc: int
    out: str
    err: str

    @property
    def data(self):
        return json.loads(self.out)

    def __str__(self) -> str:  # pragma: no cover - 失败时方便读
        return f"rc={self.rc}\nSTDOUT:\n{self.out}\nSTDERR:\n{self.err}"


def cli(*args, expect: int | None = 0) -> Result:
    proc = subprocess.run([sys.executable, "-m", "finrisk.cli", *[str(a) for a in args]],
                          cwd=str(ROOT), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=ENV, timeout=600)
    res = Result(proc.returncode, proc.stdout, proc.stderr)
    if expect is not None and res.rc != expect:
        raise AssertionError(f"命令 {' '.join(map(str, args))} 期望退出码 {expect}\n{res}")
    return res


def checkout(db: Path) -> None:
    """关库后把 WAL 合回主文件，保证复制出来的库是完整的。"""
    con = sqlite3.connect(db)
    try:
        con.execute("PRAGMA wal_checkpoint(FULL)")
    finally:
        con.close()


@pytest.fixture(scope="session")
def base(tmp_path_factory):
    """一次真实抽取，产出可复用的**演练**基线库（每个用例各自复制，互不影响）。"""
    assert PDF.exists(), f"样本 PDF 不存在：{PDF}"
    root = tmp_path_factory.mktemp("p2b-base")
    db = root / "base.db"
    res = cli("extract", PDF, "--db", db, "--out", root / "out",
              "--mode", "drill", "--json")
    checkout(db)
    return {"db": db, "summary": res.data}


@pytest.fixture(scope="session")
def normal_base(tmp_path_factory):
    """正常工作区基线：只抽取，不做任何复核（用于验证 test 事件进不来）。"""
    assert PDF.exists(), f"样本 PDF 不存在：{PDF}"
    root = tmp_path_factory.mktemp("p3a-normal")
    db = root / "normal.db"
    res = cli("extract", PDF, "--db", db, "--out", root / "out",
              "--mode", "normal", "--json")
    checkout(db)
    return {"db": db, "summary": res.data}


@pytest.fixture()
def db(base, tmp_path) -> Path:
    target = tmp_path / "finrisk.db"
    shutil.copyfile(base["db"], target)
    return target


@pytest.fixture()
def normal_db(normal_base, tmp_path) -> Path:
    target = tmp_path / "normal.db"
    shutil.copyfile(normal_base["db"], target)
    return target



@pytest.fixture()
def summary(base):
    return base["summary"]


@pytest.fixture()
def task_id(summary):
    return summary["task_id"]


def fact_views(db: Path) -> list[dict]:
    return cli("facts", "--db", db, "--json").data


def facts_of(db: Path, field_code: str, period_type: str | None = None) -> list[dict]:
    return [v for v in fact_views(db)
            if v["field_code"] == field_code
            and (period_type is None or v["period"]["type"] == period_type)]


def fact_of(db: Path, field_code: str, period_type: str,
            period_start: str | None = None) -> dict:
    hits = facts_of(db, field_code, period_type)
    if period_start is not None:
        hits = [v for v in hits if v["period"]["start"] == period_start]
    if len(hits) != 1:
        raise AssertionError(
            f"期望 1 条 {field_code}/{period_type}/{period_start or '任意期间'}，"
            f"实际 {[(h['fact_id'], h['period']['start']) for h in hits]}")
    return hits[0]


def snapshots(db: Path, kind: str | None = None) -> list[dict]:
    rows = cli("reports", "--db", db, "--json").data
    return [r for r in rows if kind is None or r["kind"] == kind]


def claim_views(db: Path) -> dict:
    return cli("claims", "--db", db, "--json").data


def claim_of(db: Path, metric_code: str, *, live_only: bool = True) -> dict:
    claims = claim_views(db)["claims"]
    hits = [c for c in claims if c["metric_code"] == metric_code]
    if live_only:
        hits = [c for c in hits if "已被" not in " ".join(c["publish_reasons"])]
    if not hits:
        raise AssertionError(f"没有 {metric_code} 的结论；现有 "
                             f"{[c['metric_code'] for c in claims]}")
    return hits[-1]


def task_row(db: Path, task: str | None = None) -> dict:
    rows = cli("tasks", "--db", db, "--json").data
    if task is None:
        assert len(rows) == 1, f"期望单任务，实际 {[r['task_id'] for r in rows]}"
        return rows[0]
    return next(r for r in rows if r["task_id"] == task)


def accept(db: Path, claim: dict, *, decision: str = "accept",
           source: str = "test", idem_key: str | None = None,
           basis: str | None = None, version: int | None = None,
           reviewer: str = "cli-test", expect: int | None = 0) -> Result:
    args = ["review", "--db", db, "--claim", claim["claim_id"],
            "--decision", decision,
            "--expect-version", version if version is not None
            else task_row(db)["version"],
            "--expect-basis", basis or claim["basis"],
            "--reviewer", reviewer, "--source", source, "--json"]
    if idem_key:
        args += ["--idem-key", idem_key]
    return cli(*args, expect=expect)


def preview(db: Path, kind: str = "formal", *, task: str | None = None) -> dict:
    """只读预览：拿到本次导出的摘要与版本。"""
    args = ["preview", "--db", db, "--kind", kind, "--json-only"]
    if task:
        args += ["--task", task]
    return cli(*args).data


def export(db: Path, kind: str = "formal", *, name: str = "x",
           out: Path | None = None, task: str | None = None,
           digest: str | None = None, version: int | None = None,
           extra=(), expect: int | None = 0) -> Result:
    """先预览再导出：这两步是同一个入口约束，测试也照这个顺序走。

    需要构造"旧预览被拒"的场景时，显式传 `digest=`/`version=`。
    """
    target = out if out is not None else db.parent / name
    args = ["export", "--db", db, "--kind", kind, "--out", target, "--json"]
    # 提交已冻结的快照是两阶段导出的第二步，预览绑定在准备时已经写过。
    if "--commit-snapshot" not in extra:
        if digest is None or version is None:
            snap = preview(db, kind, task=task)
            digest = digest if digest is not None else snap["digest"]
            version = version if version is not None else snap["task_version"]
        args += ["--expect-digest", digest, "--expect-version", version]
    if task:
        args += ["--task", task]
    return cli(*args, *extra, expect=expect)
