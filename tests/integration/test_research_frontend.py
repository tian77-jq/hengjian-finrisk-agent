"""Offline execution of actual JS handlers, separate from browser acceptance."""
import json
from pathlib import Path
import subprocess


def test_research_state_transitions_and_dispatch_binding():
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        ['node', str(root / 'tests/frontend/research_state.cjs'),
         str(root / 'src/finrisk/web/static/research.js')],
        capture_output=True, text=True, encoding='utf-8', timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    receipt = json.loads(result.stdout)
    assert len(receipt['results']) == 8
    assert receipt['test_double'] and receipt['real_network_calls'] == 0
