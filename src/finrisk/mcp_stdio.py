"""Local, task-bound MCP read tools. Start with python -m finrisk.mcp_stdio.

内部 / 测试用途（任务绑定只读快照，契约由 tests/integration/test_eval_and_mcp.py 锁定）。
门户与外部 Agent 的入口是 ``finrisk.mcp_server``，见 capability.json 的 ``entry`` 字段；勿接本文件。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from . import CODE_VERSION, api
from .errors import FinRiskError
from .service import Workspace

PROTOCOL_VERSION = "2025-06-18"
TOOLS = {
    "get_fact": ("Read one current financial fact and its evidence.", "fact_id"),
    "get_calculation": ("Read one stored calculation and its inputs.", "calc_id"),
    "list_report_snapshots": ("List report snapshot metadata and current eligibility.", None),
}


def _tool_list():
    tools = []
    for name, (description, key) in TOOLS.items():
        required = ["task_id"] + ([key] if key else [])
        tools.append({"name": name, "description": description,
                      "inputSchema": {"type": "object", "additionalProperties": False,
                                      "required": required, "properties": {
                                          k: {"type": "string", "minLength": 1} for k in required}},
                      "annotations": {"readOnlyHint": True, "openWorldHint": False}})
    return tools


def _tool_call(ws, task, params):
    name, args = params.get("name"), params.get("arguments")
    if not isinstance(name, str) or name not in TOOLS:
        raise ValueError("Unknown tool")
    key = TOOLS[name][1]
    required = {"task_id", key} if key else {"task_id"}
    if not isinstance(args, dict) or set(args) != required or not all(
            isinstance(v, str) and v for v in args.values()):
        raise ValueError("Invalid tool arguments")
    try:
        if args["task_id"] != task.task_id:
            raise KeyError("Task outside configured scope")
        if name == "get_fact":
            view = api.fact_view(ws, task, args[key])
            fields = ("fact_id", "field_code", "entity_id", "basis", "period", "unit",
                      "currency", "current_revision", "current_value", "current_confirmation",
                      "current_status", "origin", "source", "evidence", "comparison", "flags")
            value = {k: view[k] for k in fields}
        elif name == "get_calculation":
            value = api.calculation_view(ws.store.calcs.get(task.task_id, args[key]))
        else:
            value = {"snapshots": [{k: v for k, v in row.items() if k != "file"}
                                   for row in api.report_rows(ws, task)]}
        return {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}],
                "isError": False}
    except (KeyError, FinRiskError):
        return {"content": [{"type": "text", "text": "Object missing or outside task scope."}],
                "isError": True}


def serve(ws, task, stdin, stdout):
    initialized = False
    ready = False
    for line in stdin:
        response = {"jsonrpc": "2.0", "id": None}
        try:
            req = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError):
            response["error"] = {"code": -32700, "message": "Parse error"}
        else:
            if (not isinstance(req, dict) or req.get("jsonrpc") != "2.0"
                    or not isinstance(req.get("method"), str)
                    or ("id" in req and type(req["id"]) not in (int, str))):
                response["error"] = {"code": -32600, "message": "Invalid request"}
            elif "id" not in req:
                if initialized and req["method"] == "notifications/initialized":
                    ready = True
                continue
            else:
                response["id"] = req["id"]
                method, params = req["method"], req.get("params", {})
                try:
                    if not isinstance(params, dict):
                        raise ValueError("Invalid parameters")
                    if method == "initialize" and not initialized:
                        initialized = True
                        result = {"protocolVersion": PROTOCOL_VERSION,
                                  "capabilities": {"tools": {}},
                                  "serverInfo": {"name": "finrisk-local-readonly", "version": CODE_VERSION}}
                    elif method == "ping":
                        result = {}
                    elif ready and method == "tools/list":
                        result = {"tools": _tool_list()}
                    elif ready and method == "tools/call":
                        result = _tool_call(ws, task, params)
                    else:
                        response["error"] = {"code": -32601, "message": "Method unavailable"}
                    if "error" not in response:
                        response["result"] = result
                except ValueError:
                    response["error"] = {"code": -32602, "message": "Invalid parameters"}
        stdout.write((json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8"))
        stdout.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--task", required=True)
    args = parser.parse_args(argv)
    with TemporaryDirectory(prefix="finrisk-mcp-") as tmp:
        db = Path(tmp) / "snapshot.db"
        # Open the original in read-only mode. Existing API helpers operate on a private
        # SQLite backup, so even a Workspace migration cannot touch the source database.
        with closing(sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)) as src:
            with closing(sqlite3.connect(db)) as dst:
                src.backup(dst)
        with Workspace(db) as ws:
            task = ws.store.tasks.get(args.task)
            serve(ws, task, sys.stdin.buffer, sys.stdout.buffer)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
