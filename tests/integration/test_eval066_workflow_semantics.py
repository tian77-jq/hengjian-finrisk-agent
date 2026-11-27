"""Real PDF + real HTTP regression for EVAL-065, models/network disabled."""
from datetime import date
from pathlib import Path

import pytest

from finrisk import api
from finrisk.extract.pipeline import extract_report
from finrisk.skills import fin_handlers as fh
from test_eval064_workflow_entry import server, _call
from test_research_workflow import prepared

ROOT = Path(__file__).resolve().parents[2]
SHA = '442abf9f2b92f22a66b645ee40661b6f356dfe5ec82ff227f7f4177ae29c0d1f'


def risk_task(ws, focus=('revenue',)):
    task = ws.new_task(seed='eval066', focus=focus)
    data = (ROOT / 'var/sources/files/44' / (SHA + '.pdf')).read_bytes()
    parsed = extract_report(data, file_name='public.pdf', start=date(2026, 1, 1),
                            end=date(2026, 9, 30))
    api.ingest_report(ws, task, parsed)
    return task


def test_empty_task_blocks_dependent_nodes(server):
    status, result = _call(server, '/api/workflow/run', {'workflow_id': 'wf.fin.verify'})
    assert status == 200
    assert result.get('business_status') == 'needs_info'
    assert 'fin.explain.draft' not in result['outputs']
    assert result['steps'][1]['status'] == 'skipped'


def test_real_income_focus_has_one_selection_and_valid_yoy(server):
    with server.workspace() as ws:
        task = risk_task(ws)
    status, result = _call(server, '/api/workflow/run', {
        'workflow_id': 'wf.fin.verify', 'task_id': task.task_id})
    assert status == 200
    outputs = result['outputs']
    assert 'fin.claim.verify' in outputs, result
    checks = outputs['fin.claim.verify']
    assert checks['gate_status'] == 'pass', checks
    assert {c['metric_code'] for c in checks['bound_findings']} == {'M-REVENUE-YOY'}
    assert {c['spec'] for c in outputs['calc.run']['calculations']} == {'SPEC-004'}
    assert 'revenue_yoy' in {f['field_code'] for f in outputs['fin.fact.extract']['facts']}
    assert outputs['selection']['excluded_claim_ids']
    assert 'workspace' not in outputs and 'task' not in outputs
    assert result['delivery_status'] == 'pending_confirmation'


def test_real_two_period_workflow_uses_research_resolver(server):
    with server.workspace() as ws:
        tid, _ = prepared(ws)
    status, result = _call(server, '/api/workflow/run', {
        'workflow_id': 'wf.research.crosscheck', 'task_id': tid})
    assert status == 200
    compared = result['outputs']['research.pair.compare']
    assert compared['status'] == 'ok', compared
    assert compared['pairs'][0]['current']['value'] == '215653'
    assert compared['pairs'][0]['base']['value'] == '199645'
    assert compared['pairs'][0]['comparable'] is True
    assert 'change' not in compared['pairs'][0]
    assert not result['optional_failures']
    assert next(s for s in result['steps'] if s['skill_id'] == 'market.brief')['status'] == 'skipped'


def test_wrong_task_line_is_refused_by_http(server):
    with server.workspace() as ws:
        task = risk_task(ws)
    status, body = _call(server, '/api/workflow/run', {
        'workflow_id': 'wf.research.crosscheck', 'task_id': task.task_id})
    assert status == 400, body


def test_ratio_and_instant_growth_validated_by_registered_spec(ws):
    task = risk_task(ws, focus=('revenue', 'ocf', 'net_profit_parent', 'total_assets'))
    before = ws.store.conn.total_changes
    result = fh.verify_claims({'workspace': ws, 'task': task})
    assert result['gate_status'] == 'pass', result
    assert result['counts']['bound'] == 3
    assert ws.store.conn.total_changes == before
    assert ws.store.table_count('review') == 0


def test_tampered_result_unit_is_still_blocked(ws):
    task = risk_task(ws)
    with ws.store.tx() as conn:
        conn.execute("UPDATE calculation SET unit_code='CNY_MM' WHERE task_id=? AND spec_code='SPEC-004'", (task.task_id,))
    result = fh.verify_claims({'workspace': ws, 'task': task})
    assert result['gate_status'] == 'blocked'
    assert any('计算' in p for c in result['bound_findings'] for p in c['problems'])


def test_recalc_requires_confirmation_before_any_write(server):
    with server.workspace() as ws:
        task = risk_task(ws)
        before = list(ws.store.conn.iterdump())
    status, body = _call(server, '/api/workflow/run', {
        'workflow_id': 'wf.fin.verify', 'task_id': task.task_id, 'allow_recalc': True})
    assert status == 400, body
    with server.workspace() as ws:
        assert list(ws.store.conn.iterdump()) == before


def test_invalidated_calculation_is_not_current_binding(ws):
    task = risk_task(ws)
    with ws.store.tx() as conn:
        conn.execute('UPDATE calculation SET invalidated=1 WHERE task_id=?', (task.task_id,))
    result = fh.verify_claims({'workspace': ws, 'task': task})
    assert result['gate_status'] == 'blocked'


def test_invalidated_calculation_stops_before_explanation(ws):
    from finrisk.skills import build_skills, build_workflows, run
    task = risk_task(ws)
    with ws.store.tx() as conn:
        conn.execute('UPDATE calculation SET invalidated=1 WHERE task_id=?', (task.task_id,))
    before = ws.store.conn.total_changes
    report = run(next(w for w in build_workflows() if w.wf_id == 'wf.fin.verify'),
                 build_skills(), {'workspace': ws, 'task': task})
    assert report.outputs['calc.run']['status'] == 'blocked'
    assert report.outputs['calc.run']['counts']['applied'] == 0
    assert 'fin.explain.draft' not in report.outputs
    assert report.business_status == 'blocked'
    assert ws.store.conn.total_changes == before


def test_real_optional_failure_is_recorded_without_breaking_main_execution():
    from finrisk.skills.registry import SkillRegistry
    from finrisk.skills.spec import SkillSpec
    from finrisk.skills.workflow import Workflow, Node, run
    calls = []
    def boom(ctx):
        calls.append('optional')
        raise RuntimeError('controlled failure')
    reg = SkillRegistry()
    reg.register(SkillSpec('test.main', 'main', 'shared', '主节点返回已声明的业务结果',
        ('input',), ('output',), handler=lambda ctx: {'status': 'ok'}, result_policy='status'))
    reg.register(SkillSpec('test.optional', 'optional', 'shared', '可选节点受控失败且必须留痕',
        ('input',), ('output',), handler=boom))
    report = run(Workflow('test.workflow', 'test', 'shared', 'test.main',
        (Node('test.main'), Node('test.optional', needs=('test.main',), optional=True))), reg)
    assert report.status == 'completed'
    assert report.business_status == 'satisfied'
    assert report.optional_failures == ('test.optional',)
    assert calls == ['optional']


def test_blocked_wealth_identity_cannot_reach_aggregate_or_delivery():
    from finrisk.skills import build_skills, build_workflows, run
    from finrisk.wealth.samples import BROKEN_PRODUCT
    wf = next(w for w in build_workflows() if w.line == 'wealth_edu')
    report = run(wf, build_skills(), {'product': BROKEN_PRODUCT})
    assert report.business_status in ('blocked', 'failed')
    assert 'wealth.product.review' not in report.outputs


def test_unknown_result_contract_is_rejected():
    from finrisk.skills.spec import SkillSpec
    with pytest.raises(ValueError):
        SkillSpec('test.node', 'node', 'shared', '拒绝未登记的结果策略',
                  ('input',), ('output',), result_policy='guess')


def test_one_report_does_not_satisfy_two_report_workflow(server):
    from test_research_workflow import request, import_body
    from finrisk.research_actions import create, import_pdf
    with server.workspace() as ws:
        tid = create(ws, request())['task_id']
        import_pdf(ws, import_body(ws, tid, 2026))
    status, result = _call(server, '/api/workflow/run', {
        'workflow_id': 'wf.research.crosscheck', 'task_id': tid})
    assert status == 200
    assert result['business_status'] == 'needs_info'
    assert result['outputs']['research.pair.compare']['pairs'] == []
    assert 'risk.signal.scan' not in result['outputs']


def test_unknown_calc_spec_remains_blocked(ws):
    task = risk_task(ws)
    with ws.store.tx() as conn:
        conn.execute("UPDATE calculation SET spec_code='SPEC-UNKNOWN' WHERE task_id=? AND spec_code='SPEC-004'", (task.task_id,))
    assert fh.verify_claims({'workspace': ws, 'task': task})['gate_status'] == 'blocked'


def test_tampered_calculation_input_period_is_blocked(ws):
    task = risk_task(ws)
    with ws.store.tx() as conn:
        conn.execute("UPDATE calc_input SET period_end='2024-09-30' WHERE calc_id IN "
                     "(SELECT calc_id FROM calculation WHERE task_id=? AND spec_code='SPEC-004') "
                     "AND role='prior_direct'", (task.task_id,))
    assert fh.verify_claims({'workspace': ws, 'task': task})['gate_status'] == 'blocked'


def test_business_blocked_stops_a_real_dependent_handler():
    from finrisk.skills.registry import SkillRegistry
    from finrisk.skills.spec import SkillSpec
    from finrisk.skills.workflow import Workflow, Node, run
    calls = []
    reg = SkillRegistry()
    reg.register(SkillSpec('test.block', 'block', 'shared', '业务拒绝但执行正常返回',
        ('input',), ('output',), handler=lambda ctx: {'status': 'blocked'}, result_policy='status'))
    reg.register(SkillSpec('test.dependent', 'dependent', 'shared', '不得消费被阻断的上游输出',
        ('input',), ('output',), handler=lambda ctx: calls.append('executed')))
    report = run(Workflow('test.workflow', 'test', 'shared', 'test.block',
        (Node('test.block'), Node('test.dependent', needs=('test.block',)))), reg)
    assert report.status == 'completed'
    assert report.business_status == 'blocked'
    assert report.steps[0].execution_status == 'succeeded'
    assert report.steps[1].execution_status == 'not_run'
    assert not calls
