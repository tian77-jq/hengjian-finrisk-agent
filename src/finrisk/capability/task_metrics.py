"""任务完成率：从**真实本地工作区库**聚合，不推算、不补零。

口径必须先说清，否则数字就是假的
--------------------------------
- `完成` 只算 `state in {reviewed, exported}`：`awaiting_review` 是"做完了但没人
  拍板"，不算完成；`failed` / `canceled` 单独计数，不并入失败率的分母混淆。
- `run 成功` 按 `run.status == "committed"` 计；`running` 的进行中运行不计入
  成功率分母，单独报 `in_flight`。
- 分母是**本机这台机器建过的任务数**，不是生产流量，也不是比赛评委跑的数量。
  样本量必须和比率一起报，禁止单独引用百分比。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterable

CONTRACT = "task-metrics-v1"

DONE_STATES = ("reviewed", "exported")
FAILED_STATES = ("failed", "canceled")


def _connect_ro(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _pct(part: int, total: int) -> float | None:
    return None if total == 0 else round(part / total, 4)


def collect(db_path: str | Path) -> dict:
    path = Path(db_path)
    base = {"contract": CONTRACT, "db": path.name, "exists": path.is_file()}
    if not path.is_file():
        base.update({"samples": 0, "note": "库不存在：无样本，不报任何比率"})
        return base

    conn = _connect_ro(path)
    try:
        rows = conn.execute("SELECT state, COUNT(*) AS n FROM task GROUP BY state").fetchall()
        by_state = {r["state"]: r["n"] for r in rows}
        total = sum(by_state.values())

        runs = conn.execute("SELECT status, COUNT(*) AS n FROM run GROUP BY status").fetchall()
        run_by_status = {r["status"]: r["n"] for r in runs}

        durations: list[float] = []
        for r in conn.execute(
                "SELECT started_at, ended_at FROM run"
                " WHERE ended_at IS NOT NULL AND status='committed'").fetchall():
            try:
                from datetime import datetime
                a = datetime.fromisoformat(str(r["started_at"]))
                b = datetime.fromisoformat(str(r["ended_at"]))
                durations.append(max(0.0, (b - a).total_seconds()))
            except ValueError:
                continue

        facts = conn.execute("SELECT COUNT(*) FROM fact").fetchone()[0]
        claims = conn.execute("SELECT COUNT(*) FROM claim").fetchone()[0] \
            if _has_table(conn, "claim") else None
        decisions = conn.execute(
            "SELECT COUNT(*) FROM review WHERE source='human'").fetchone()[0] \
            if _has_table(conn, "review") else None
        human_reviews_all = conn.execute(
            "SELECT COUNT(*) FROM review").fetchone()[0] \
            if _has_table(conn, "review") else None
        mode_row = conn.execute(
            "SELECT value FROM workspace_meta WHERE key='mode'").fetchone() \
            if _has_table(conn, "workspace_meta") else None
    finally:
        conn.close()

    done = sum(by_state.get(s, 0) for s in DONE_STATES)
    failed = sum(by_state.get(s, 0) for s in FAILED_STATES)
    committed = run_by_status.get("committed", 0)
    settled_runs = committed + run_by_status.get("failed", 0) + run_by_status.get("canceled", 0)
    durations.sort()

    base.update({
        "samples": total,
        "workspace_mode": mode_row[0] if mode_row else "unknown",
        "by_state": by_state,
        "done": done,
        "failed_or_canceled": failed,
        "completion_rate": _pct(done, total),
        "failure_rate": _pct(failed, total),
        "in_flight_runs": run_by_status.get("running", 0),
        "runs_settled": settled_runs,
        "run_success_rate": _pct(committed, settled_runs),
        "committed_run_duration_s": {
            "n": len(durations),
            "p50": round(durations[len(durations) // 2], 2) if durations else None,
            "max": round(durations[-1], 2) if durations else None,
        },
        "facts": facts, "claims": claims,
        "human_review_events": decisions,
        "review_events_total": human_reviews_all,
        "boundary": ("样本为本机建过的任务；不做跨环境推断；"
                     "完成 ≠ 通过真人语义复核，awaiting_review 不计入完成；"
                     "human_review_events 只算 source='human'"),
    })
    return base


def collect_many(paths: Iterable[str | Path]) -> dict:
    """多库汇总。用于"本机历史"口径——**必须同时报库数与含 drill 的比例**。

    测试夹具库（`workspace_meta.mode != 'live'`）会拉低或拉高比率，所以单独
    统计，不允许不加区分地报一个总完成率。
    """
    per: list[dict] = []
    for p in paths:
        try:
            per.append(collect(p))
        except Exception as exc:                      # noqa: BLE001
            per.append({"db": Path(p).name, "exists": Path(p).is_file(),
                        "error": type(exc).__name__})

    valid = [d for d in per if d.get("samples")]
    total = sum(d["samples"] for d in valid)
    done = sum(d["done"] for d in valid)
    failed = sum(d["failed_or_canceled"] for d in valid)
    state_total: dict[str, int] = {}
    for d in valid:
        for k, v in d["by_state"].items():
            state_total[k] = state_total.get(k, 0) + v
    modes: dict[str, int] = {}
    for d in valid:
        m = str(d.get("workspace_mode", "unknown"))
        modes[m] = modes.get(m, 0) + 1

    return {
        "contract": CONTRACT, "scope": "multi_workspace",
        "db_count": len(per), "db_with_tasks": len(valid),
        "samples": total,
        "by_state": dict(sorted(state_total.items())),
        "done": done, "failed_or_canceled": failed,
        "completion_rate": _pct(done, total),
        "failure_rate": _pct(failed, total),
        "workspace_modes": modes,
        "per_db": [{k: d.get(k) for k in ("db", "samples", "done", "workspace_mode")}
                   for d in per],
        "boundary": ("本机历史库汇总，含测试夹具库；不是生产流量；"
                     "样本量小，比率不得单独引用"),
    }


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None
