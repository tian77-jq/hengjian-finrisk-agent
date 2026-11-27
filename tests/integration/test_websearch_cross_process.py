"""Cross-process first-create regression for the web search request ledger.

Background: EVAL-039 added ``_SCHEMA_LOCK`` (process-local) to fix a race
between threads of one process. CAP-48 explicitly left cross-process
concurrency untested. An independent probe then reproduced a stable failure:
with 4 processes racing the first creation of one SQLite file, 3 of them got
read-only handles and ``CREATE TABLE`` failed with
"attempt to write a readonly database". Wrapping DDL in BEGIN IMMEDIATE does
not help, because the failure happens while the file itself is being created.

The responsibility-layer fix uses O_CREAT|O_EXCL so exactly one process is
the creator and every other process opens an already-existing file. These
tests lock that behaviour in through the REAL business entry
``WebSearchService.execute``, not by testing the helper in isolation.
All workers use explicit transport doubles: zero provider egress.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3

import pytest

from finrisk.websearch import WebSearchService, _ensure_store_file

# Pure ASCII on purpose: the code below is executed as ``python -c`` in child
# processes, where Windows console encoding is not guaranteed to be UTF-8.
_WORKER = r'''
import io, json, os, sys, time
db, req, ledger, flag, ready = sys.argv[1:6]
from finrisk.websearch import WebSearchService, DeepSeekSearchClient, SearchConfig
class R(io.BytesIO):
    status = 200
class W:
    def __call__(self, request, timeout=None):
        fd = os.open(ledger, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o666)
        os.write(fd, b"1\n")
        os.close(fd)
        row = {"title": "t", "url": "https://www.bankcomm.com/report.pdf",
               "snippet": "s", "summary": "s", "content": "", "date": None,
               "site_name": "n", "site_icon": None, "authority": 3,
               "rerank_score": 2.2}
        return R(json.dumps({"results": [row]}).encode())
cli = DeepSeekSearchClient(SearchConfig(enabled=True), opener=W(),
                           key_loader=lambda c: "synthetic-websearch-credential-not-real")
s = WebSearchService(db, client=cli)
fd = os.open(os.path.join(ready, str(os.getpid())), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666)
os.close(fd)
for _ in range(6000):
    if os.path.exists(flag):
        break
    time.sleep(0.002)
try:
    r = s.execute("search", {"request_id": req, "query": "bank quarterly report", "count": 3})
    print(json.dumps({"ok": True, "replayed": bool(r.get("replayed"))}))
except BaseException as exc:
    print(json.dumps({"ok": False, "error": type(exc).__name__ + ": " + str(exc)}))
'''


def _run_one(args, env):
    p = subprocess.run([sys.executable, "-c", _WORKER, *args], env=env,
                       capture_output=True, text=True, encoding="utf-8", timeout=90)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


@pytest.mark.parametrize("workers", [4])
def test_cross_process_first_create_dispatches_once(tmp_path, workers):
    # The Windows first-create race is timing-dependent: a filesystem release
    # flag with polling can stagger the workers by a few milliseconds and mask
    # it. A single round therefore has a non-trivial false-negative rate when
    # the fix is disabled (measured 2/3). Repeat over independent fresh
    # directories so disabling the fix is caught with high probability, while
    # the fixed code passes every round (verified 5/5 by the standalone probe).
    # R17/R24: a regression that only sometimes detects the defect is not a
    # locked regression.
    rounds = 5
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2] / "src")
    env.pop("FINRISK_ROLE_JEV_PROXY", None)

    for round_no in range(1, rounds + 1):
        base = tmp_path / f"round{round_no}"
        base.mkdir()
        db = base / "w.db"
        ledger = str(base / "dispatch.txt")
        flag = base / "go.flag"
        ready = base / "ready"
        ready.mkdir()
        req_id = str(uuid.uuid4())
        args = [str(db), req_id, ledger, str(flag), str(ready)]

        with ThreadPoolExecutor(workers) as pool:
            futures = [pool.submit(_run_one, args, env) for _ in range(workers)]
            # All workers must have finished interpreter startup and constructed
            # their service before ANY of them opens the ledger. Otherwise the
            # race is masked by staggered startup and the test becomes a no-op.
            deadline = time.monotonic() + 60
            while len(list(ready.iterdir())) < workers and time.monotonic() < deadline:
                time.sleep(0.01)
            assert len(list(ready.iterdir())) == workers, "workers failed to become ready"
            flag.write_text("go", encoding="utf-8")   # release all workers together
            results = [f.result() for f in futures]

        assert all(code == 0 for code, _, _ in results), (round_no, results)
        receipts = [json.loads(out) for _, out, _ in results]
        assert all(r["ok"] for r in receipts), (round_no, receipts)
        assert sum(1 for r in receipts if not r["replayed"]) == 1, (round_no, receipts)
        assert sum(1 for r in receipts if r["replayed"]) == workers - 1, (round_no, receipts)
        assert len(Path(ledger).read_text(encoding="utf-8").splitlines()) == 1, round_no

        req_db = db.with_name(db.name + ".websearch") / "requests.db"
        with sqlite3.connect(req_db) as c:
            assert c.execute("SELECT count(*) FROM request").fetchone()[0] == 1, round_no


def test_ensure_store_file_propagates_real_io_errors(tmp_path):
    """Fail-closed boundary: only FileExistsError may be swallowed."""
    with pytest.raises(OSError):
        _ensure_store_file(tmp_path / "missing-parent" / "requests.db")


def test_ensure_store_file_never_overwrites_an_existing_ledger(tmp_path):
    """Boundary supplement: pre-creation must not rewrite a populated store."""
    db = tmp_path / "w.db"
    service = WebSearchService(db)
    from finrisk.websearch import DeepSeekSearchClient, SearchConfig, _ensure_store_file as _f
    import io

    class R(io.BytesIO):
        status = 200

    class W:
        def __call__(self, request, timeout=None):
            row = {"title": "t", "url": "https://www.bankcomm.com/report.pdf",
                   "snippet": "s", "summary": "s", "content": "", "date": None,
                   "site_name": "n", "site_icon": None, "authority": 3,
                   "rerank_score": 2.2}
            return R(json.dumps({"results": [row]}).encode())

    cli = DeepSeekSearchClient(SearchConfig(enabled=True), opener=W(),
                               key_loader=lambda c: "synthetic-websearch-credential-not-real")
    WebSearchService(db, client=cli).execute(
        "search", {"request_id": str(uuid.uuid4()),
                   "query": "bank quarterly report", "count": 3})
    before = service.path.read_bytes()
    _f(service.path)
    assert service.path.read_bytes() == before
