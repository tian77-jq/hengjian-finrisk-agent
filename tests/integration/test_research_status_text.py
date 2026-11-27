"""Permanent regression for a real-browser finding: operation result objects
must never be written into the status bar as raw object text.

Runs the actual research.js handlers in an offline VM (test_double only).
This is a separate test so the existing 8-case state-transition suite and its
assertion count stay untouched (append-only, no weakening of existing checks).
"""
import json
from pathlib import Path
import subprocess


def test_status_bar_renders_readable_text_for_object_results():
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        ['node', str(root / 'tests/frontend/research_status_text.cjs'),
         str(root / 'src/finrisk/web/static/research.js')],
        capture_output=True, text=True, encoding='utf-8', timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    receipt = json.loads(result.stdout)
    assert receipt['test_double'] is True
    assert receipt['real_network_calls'] == 0
    assert len(receipt['results']) == 2
    assert all(case['passed'] for case in receipt['results'])
