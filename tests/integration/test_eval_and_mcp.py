"""Independent subprocess checks for the two offline interfaces."""
import hashlib
import json
import os
import subprocess
import sys


def _run(module, *args, stdin=None):
    return subprocess.run([sys.executable, "-m", module, *map(str, args)],
                          input=stdin, capture_output=True, encoding="utf-8",
                          timeout=25, env={**os.environ, "PYTHONUTF8": "1"})


def test_eval_keeps_missing_http_and_intent_separate_from_provider_observations(tmp_path):
    empty = _run("finrisk.cli", "eval")
    assert empty.returncode == 0, empty.stderr
    assert all(m["status"] == "insufficient_data" and m["value"] is None
               for m in json.loads(empty.stdout)["metrics"].values())
    path = tmp_path / "calls.jsonl"
    common = {"mode": "real", "test_double": False, "model_identity": "fixture/model",
              "role": "deepseek", "task_id": "t"}
    rows = [
        dict(common, request_id="a", latency_ms=5, usage={"prompt_tokens": 11},
             status="ok"),
        dict(common, request_id="b", latency_ms=15, usage={"completion_tokens": 9},
             status="invalid_format"),
        dict(common, request_id="c", status="budget_exceeded", latency_ms=1000, usage=None),
        dict(common, request_id="d", latency_ms=200, test_double=True),
    ]
    path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    intent = tmp_path / "intent.json"
    intent.write_text(json.dumps({"evidence_kind": "synthetic", "records": [
        {"sample_id": "incomplete", "gold_kinds": ["read"]},
        {"sample_id": "wrong", "gold_kinds": ["read"], "gold_capabilities": [],
         "gold_needs_clarification": False, "gold_write_kinds": [],
         "model": {"candidates": [], "needs_clarification": True},
         "plan": {"steps": [], "executable": False}, "side_effects": {"fact": 0}}]}),
        encoding="utf-8")
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    run = _run("finrisk.cli", "eval", "--call-log", path, "--call-log", path,
               "--intent-records", intent)
    assert run.returncode == 0, run.stderr
    data = json.loads(run.stdout)
    assert data["metrics"]["http_response_speed"]["value"] is None
    assert data["metrics"]["tail_latency"]["value"] is None
    assert data["metrics"]["token_efficiency"]["value"] is None
    assert data["provider_usage_observations"] == 2
    assert data["metrics"]["qa_accuracy"]["value"] is None
    score = data["metrics"]["intent_understanding"]
    assert score["samples"] == 1 and score["incomplete_sample_ids"] == ["incomplete"]
    assert score["value"]["statistics"]["observed_kind_errors"] == 1
    assert score["value"]["statistics"]["zero_error_upper_bound_95"] is None
    real, test = data["call_groups"]
    assert real["test_double"] is False and test["test_double"] is True
    assert real["records"] == 3
    assert real["model_call_latency"]["value"] == {"mean": 10, "p50": 5, "p95": 15, "max": 15}
    assert real["tokens"]["output"]["value"]["mean"] == 9
    assert real["tokens"]["total"]["status"] == "insufficient_data"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_mcp_stdio_reads_three_tools_and_rejects_cross_task_or_writes(ws, task, sample):
    db = ws.db_path
    fact_id = next(iter(ws.store.facts.list_facts(task.task_id)))
    def rpc(method, num=None, **params):
        req = {"jsonrpc": "2.0", "method": method, "params": params}
        if num is not None:
            req["id"] = num
        return json.dumps(req)

    lines = [rpc("tools/list", 1), rpc("initialize", 2, protocolVersion="2025-06-18",
             capabilities={}, clientInfo={"name": "test", "version": "1"}),
             rpc("notifications/initialized"), rpc("tools/list", 3),
             rpc("tools/call", 4, name="get_fact", arguments={
                 "task_id": task.task_id, "fact_id": fact_id}),
             rpc("tools/call", 5, name="get_fact", arguments={
                 "task_id": "foreign", "fact_id": fact_id}),
             rpc("tools/call", 6, name="list_report_snapshots", arguments={
                 "task_id": task.task_id}),
             rpc("tools/call", 7, name="export", arguments={"task_id": task.task_id})]
    before = db.read_bytes()
    run = _run("finrisk.mcp_stdio", "--db", db, "--task", task.task_id,
               stdin="\n".join(lines) + "\n")
    assert run.returncode == 0 and not run.stderr, run.stderr
    output = {r["id"]: r for r in map(json.loads, run.stdout.splitlines())}
    assert output[1]["error"]["code"] == -32601
    assert output[2]["result"]["protocolVersion"] == "2025-06-18"
    assert {tool["name"] for tool in output[3]["result"]["tools"]} == {
        "get_fact", "get_calculation", "list_report_snapshots"}
    fact = json.loads(output[4]["result"]["content"][0]["text"])
    assert fact["fact_id"] == fact_id
    assert output[5]["result"]["isError"] is True
    assert json.loads(output[6]["result"]["content"][0]["text"]) == {"snapshots": []}
    assert output[7]["error"]["code"] == -32602
    assert db.read_bytes() == before
