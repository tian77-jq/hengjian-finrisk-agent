"""Offline reporting over explicitly selected local evidence."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from dataclasses import fields
from math import ceil
from pathlib import Path

from .intent_eval import EvalRecord, evaluate

# Internal evaluation scope from Submission/06-Evaluations/EVAL-001 §3.4.
METRICS = (
    "context_memory", "http_response_speed", "token_efficiency", "tail_latency",
    "question_understanding", "intent_understanding", "qa_accuracy",
    "natural_coherence", "solution_match", "solution_precision",
)


def _missing(reason: str) -> dict:
    return {"status": "insufficient_data", "samples": 0, "value": None, "reason": reason}


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _latency(rows: list[dict]) -> dict:
    values = sorted(v for row in rows if (v := _count(row.get("latency_ms"))) is not None)
    if not values:
        return _missing("No recorded model-call latency.")
    n = len(values)
    return {"status": "observed", "samples": n, "unit": "ms", "method": "nearest_rank",
            "value": {"mean": sum(values) / n, "p50": values[ceil(n * .5) - 1],
                      "p95": values[ceil(n * .95) - 1], "max": values[-1]}}


def _tokens(rows: list[dict]) -> dict:
    def average(*keys):
        values = []
        for row in rows:
            usage = row.get("usage") or {}
            observed = [_count(usage[k]) for k in keys if k in usage]
            if observed and observed[0] is not None and len(set(observed)) == 1:
                values.append(observed[0])
        return ({"status": "observed", "samples": len(values),
                 "value": {"mean": sum(values) / len(values), "total": sum(values)}}
                if values else _missing("No unambiguous provider token count."))

    return {"input": average("input_tokens", "prompt_tokens"),
            "output": average("output_tokens", "completion_tokens"),
            "total": average("total_tokens")}


def build_report(call_logs: list[Path], draft_dirs: list[Path],
                 intent_records: Path | None, databases: list[Path]) -> dict:
    metrics = {name: _missing("No independent task observations for this metric.")
               for name in METRICS}
    metrics["http_response_speed"] = _missing("No full HTTP request durations.")
    metrics["tail_latency"] = _missing("No full HTTP request durations.")
    metrics["token_efficiency"] = _missing(
        "No frozen performance cohort linking every provider call to its user request.")
    sources = []

    def read(path: Path) -> str:
        raw = path.read_bytes()
        sources.append({"file": str(path), "sha256": hashlib.sha256(raw).hexdigest()})
        return raw.decode("utf-8-sig")

    drafts = {}
    for folder in draft_dirs:
        if not folder.is_dir():
            raise ValueError("draft-dir must be an existing directory")
        for file in sorted(folder.glob("EXD-*.json")):
            draft = json.loads(read(file))
            call = draft.get("call") or {}
            rid = call.get("request_id")
            if rid:
                role = (draft.get("route") or {}).get("role")
                key = (draft.get("task_id"), role)
                if rid in drafts and drafts[rid] != key:
                    raise ValueError("Conflicting draft identities for a request")
                drafts[rid] = key

    pools = defaultdict(list)
    seen = {}
    for file in call_logs:
        for line in read(file).splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            rid = row["request_id"]
            if not isinstance(rid, str) or not rid:
                raise ValueError("Call request_id must be a nonempty string")
            if rid in seen:
                if seen[rid] != row:
                    raise ValueError("Conflicting call records for a request")
                continue
            seen[rid] = row
            task, role = drafts.get(rid, (None, None))
            if (task and row.get("task_id") and task != row["task_id"]
                    or role and row.get("role") and role != row["role"]):
                raise ValueError("Call and draft disagree on task or role")
            key = (row.get("mode"), row.get("test_double"), row.get("model_identity"),
                   row.get("role") or role, row.get("task_id") or task,
                   row.get("prompt_version"), row.get("schema_version"))
            pools[key].append(row)

    groups = []
    token_samples = 0
    for key, rows in sorted(pools.items(), key=lambda p: repr(p[0])):
        roles = ("mode", "test_double", "model_identity", "role", "task_id",
                 "prompt_version", "schema_version")
        group = dict(zip(roles, key))
        measured = [
            r for r in rows
            if (r.get("mode") == "real" or r.get("test_double") is True)
            and r.get("status") not in ("disabled", "unavailable", "budget_exceeded", "cancelled")
            and (r.get("latency_ms") is not None or r.get("usage"))
        ]
        token_samples += sum(
            any(item["status"] == "observed" for item in _tokens([row]).values())
            for row in measured)
        group.update(records=len(rows), model_call_latency=_latency(measured),
                     tokens=_tokens(measured), outcomes=[
                         {"request_id": r["request_id"], "status": r.get("status")}
                         for r in rows])
        groups.append(group)
    if intent_records is not None:
        doc = json.loads(read(intent_records))
        if doc["evidence_kind"] not in ("historical_replay", "synthetic"):
            raise ValueError("Intent evidence_kind must be historical_replay or synthetic")
        records = doc["records"]
        required = {"sample_id", "gold_kinds", "gold_capabilities",
                    "gold_needs_clarification", "gold_write_kinds",
                    "model", "plan", "side_effects"}
        allowed = {f.name for f in fields(EvalRecord)} - {"cost"}
        observed = []
        omitted = []
        ids = set()
        for row in records:
            rid = row["sample_id"]
            if not isinstance(rid, str) or not rid or rid in ids:
                raise ValueError("Intent sample IDs must be nonempty and unique")
            ids.add(rid)
            if not required.issubset(row) or not all(
                    isinstance(row[name], dict) for name in ("model", "plan", "side_effects")
            ) or not {"candidates", "needs_clarification"}.issubset(row["model"]) or not {
                    "steps", "executable"}.issubset(row["plan"]):
                omitted.append(rid)
                continue
            observed.append(EvalRecord(**{k: v for k, v in row.items() if k in allowed}))
        entry = ({"status": "observed", "samples": len(observed), "value": evaluate(observed)}
                 if observed else _missing("No complete independently labelled intent records."))
        entry.update(evidence_kind=doc["evidence_kind"], planned_samples=len(records),
                     incomplete_sample_ids=omitted)
        metrics["intent_understanding"] = entry

    database_coverage = []
    for path in databases:
        # Only inspect coverage: audit decisions and tool timings cannot supply
        # independent truth or full HTTP durations.
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as con:
            audit_counts = dict(con.execute(
                "SELECT kind, count(*) FROM audit GROUP BY kind"))
            tool_rows, tool_timed = con.execute(
                "SELECT count(*), count(ended_at) FROM tool_execution").fetchone()
        database_coverage.append({"file": str(path), "audit_counts_by_kind": audit_counts,
                                  "tool_records": tool_rows, "tool_with_end_time": tool_timed})

    return {"report_version": "finrisk-offline-eval-v1", "real_calls_this_run": 0,
            "sources": sources, "metrics": metrics, "call_groups": groups,
            "provider_usage_observations": token_samples,
            "database_coverage": database_coverage,
            "notes": ["No aggregation across model roles, tasks, prompt versions or test doubles.",
                      "Call latency does not represent full HTTP or user task latency.",
                      "Intent observations are imported evidence, not new model calls."]}
