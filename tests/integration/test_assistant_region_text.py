"""Permanent regression for the EVAL-043 real-browser finding.

HTTP 451 upstream region unavailability must be explicitly readable in the
workbench status bar, and must never be inferred from prose or from a stale /
forged reason_code on a non-451 response.

Runs the actual app.js handlers in an offline VM (test_double only, zero network).
Kept as a separate suite so existing frontend suites and their assertion counts
stay untouched (append-only, no weakening of existing checks).
"""
import json
from pathlib import Path
import subprocess


def test_region_block_wording_is_status_bound_and_fail_closed():
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        ['node', str(root / 'tests/frontend/assistant_region_text.cjs'),
         str(root / 'src/finrisk/web/static/app.js')],
        capture_output=True, text=True, encoding='utf-8', timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    receipt = json.loads(result.stdout)
    assert receipt['test_double'] is True
    assert receipt['real_network_calls'] == 0
    assert len(receipt['results']) == 4
    assert all(case['passed'] for case in receipt['results']), receipt['results']
