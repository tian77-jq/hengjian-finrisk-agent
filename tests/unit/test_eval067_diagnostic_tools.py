"""Diagnostic tools must not silently enable or send real model requests."""
import importlib.util
import json
import os
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('name', ['eval067_jev_live_decision', 'eval067_jev_webpath'])
def test_import_and_default_invocation_do_not_enable_or_invoke(name, monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location(name, ROOT/'tools'/f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    before = dict(os.environ)
    spec.loader.exec_module(module)
    assert dict(os.environ) == before
    if name.endswith('live_decision'):
        monkeypatch.setattr(module, 'build_adapter', lambda *a: pytest.fail('default invocation must not construct a provider'))
        assert 'domain' not in module.STATE  # no answer-label leakage
    else:
        monkeypatch.setattr(module, 'ChatService', lambda *a: pytest.fail('default invocation must not construct a live service'))
    monkeypatch.setattr(sys, 'argv', [name])
    assert module.main() == 0
    out = json.loads(capsys.readouterr().out)
    assert out['verdict'] == 'readonly' and out['dispatch_attempts'] == 0


def test_webpath_returns_nonzero_for_failed_live_checks(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location('webpath_failure', ROOT/'tools/eval067_jev_webpath.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    class FailedService:
        def __init__(self, app): pass
        def _business_hint(self, *a):
            return {'status':'disabled','line':'unknown','receipt':{'test_double':True}}
    monkeypatch.setattr(module, 'ChatService', FailedService)
    monkeypatch.setattr(sys, 'argv', ['webpath', '--live', '--db', str(tmp_path/'check.db'), '--out', str(tmp_path/'receipt.json')])
    assert module.main() == 1
