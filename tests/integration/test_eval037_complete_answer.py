"""EVAL-037 offline contracts. Scripted review is never human acceptance."""
from copy import deepcopy
from dataclasses import replace
from datetime import date
import json

import pytest

from finrisk import answer_artifact, explain, explainprompt as ep
from finrisk.modeladapter import ModelResult
from finrisk.periods import TrustedPeriod, scan
from test_explain_flow import ready, _generate, _output


def comparison(inp, *, bindings=True):
    facts = [f for f in inp.payload['facts'] if f['field_code'] == 'revenue']
    current = next(f for f in facts if f['period_start'] == '2026-01-01')
    prior = next(f for f in facts if f['period_start'] == '2025-01-01')
    a = f"2026年1月1日至9月30日累计营业收入{current['normalized_value']}百万元"
    b = f"2025年1月1日至9月30日累计营业收入{prior['normalized_value']}百万元"
    body = json.loads(_output(inp))
    item = body['explanation_items'][0]
    item.update(phenomenon=a+'；'+b+'。', fact_refs=[current['fact_id'], prior['fact_id']],
                calc_refs=[], value_ref=None, support_extent='列示两期披露数，不据此判断成因。',
                entity_id=current['entity_id'], period='2026-01-01~2026-09-30',
                unit_code=current['unit_code'], evidence_refs=list({current['evidence_id'], prior['evidence_id']}))
    if bindings:
        item['narrative_bindings'] = {'contract':'numeric-mentions-v2','mentions':[
            {'field':'phenomenon','start':0,'end':len(a),'ref_id':current['fact_id']},
            {'field':'phenomenon','start':len(a)+1,'end':len(a)+1+len(b),'ref_id':prior['fact_id']}]}
    return body


@pytest.mark.parametrize('token', ['9', '九'])
def test_attached_duration_is_calendar_typed_and_keeps_money_separate(token):
    p = TrustedPeriod(date(2026,1,1),date(2026,9,30),'ytd',frozenset({'F'}))
    from finrisk.numrefs import classify_numbers
    s = classify_numbers(f'2026年1月1日至9月30日止{token}个月期间，金额9元。',
                         periods=(p,), allowed_ref_ids={'F'}, strict_sources=True)
    assert s.unsourced == ('9',)
    assert not s.period_issues
    assert any('个月期间' in x for x in s.metadata)


@pytest.mark.parametrize('text', [
    '2026年1月1日至9月30日止8个月期间',
    '2026年1月1日至9月30日止八个月期间',
    '2024年1月1日至9月30日止9个月期间',
    '2026年1月2日至9月30日止9个月期间'])
def test_wrong_duration_or_period_never_sourced(text):
    p = TrustedPeriod(date(2026,1,1),date(2026,9,30),'ytd',frozenset({'F'}))
    assert not scan(text, periods=(p,), allowed_ref_ids={'F'}).ok


def test_duration_cannot_borrow_another_reference():
    p = TrustedPeriod(date(2026,1,1),date(2026,9,30),'ytd',frozenset({'OTHER'}))
    assert not scan('2026年1月1日至9月30日止9个月期间', periods=(p,), allowed_ref_ids={'F'}).ok


def test_correct_two_period_prose_has_individual_bindings(ready):
    ws, task, _ = ready
    inp = explain.build_explanation_input(ws,task.task_id)
    body = comparison(inp)
    checked = ep.validate_output(json.dumps(body,ensure_ascii=False),inp.ctx)
    assert checked.ok, checked.errors
    assert checked.checks['numeric_mention_bindings_valid']
    assert checked.parsed['explanation_items'][0]['phenomenon'] == body['explanation_items'][0]['phenomenon']


@pytest.mark.parametrize('corruption', ['swap','unit','entity','period','unknown_ref','overlap','offset','unbound','unknown_calc'])
def test_each_measure_binding_rejects_wrong_scope_or_identity(ready,corruption):
    ws,task,_=ready;inp=explain.build_explanation_input(ws,task.task_id)
    body=comparison(inp);it=body['explanation_items'][0];mentions=it['narrative_bindings']['mentions']
    if corruption=='swap':
        it['phenomenon']=it['phenomenon'].replace('215653','TEMP').replace('199645','215653').replace('TEMP','199645')
    elif corruption=='unit':it['phenomenon']=it['phenomenon'].replace('百万元','万元 ')
    elif corruption=='entity':it['entity_id']='OTHER'
    elif corruption=='period':it['phenomenon']=it['phenomenon'].replace('2025年','2024年')
    elif corruption=='unknown_ref':mentions[1]['ref_id']='F-UNKNOWN'
    elif corruption=='overlap':mentions[1]['start']=0
    elif corruption=='offset':mentions[0]['start']=-1
    elif corruption=='unbound':it['phenomenon']+='另有3.27元。'
    else:it['value_ref']={'calc_id':'CAL-UNKNOWN','value':'8'}
    c=ep.validate_output(json.dumps(body,ensure_ascii=False),inp.ctx)
    assert not c.ok and not c.partial, c.as_dict()


def test_complete_answer_and_eligible_projection_are_independent(ready):
    ws,task,_=ready;inp=explain.build_explanation_input(ws,task.task_id)
    body=comparison(inp,bindings=False);raw=json.dumps(body,ensure_ascii=False)
    d=_generate(ws,task.task_id,raw);v=explain.draft_view(d)
    assert d['status']=='failed' and not v['items']
    assert v['answer']['raw_response']==raw
    assert v['answer']['sections'][0]['text']==body['explanation_items'][0]['phenomenon']
    assert not v['answer']['publish_eligible']
    assert v['answer']['generation_status']=='complete'
    assert v['answer']['task_completeness']=='not_assessed'
    assert v['checks']['semantic_support']['status']=='unreviewed'
    assert v['checks']['human_decision']['status']=='pending'
    assert ws.store.conn.execute('select count(*) from review').fetchone()[0]==0


def test_full_answer_is_not_limited_to_legacy_quarantine_excerpt(ready):
    ws,task,_=ready;inp=explain.build_explanation_input(ws,task.task_id)
    body=comparison(inp,bindings=False)
    body['explanation_items'][0]['support_extent']='原文'+('界限'*33000)+'末尾'
    raw=json.dumps(body,ensure_ascii=False)
    d=_generate(ws,task.task_id,raw)
    assert d['rejected_output']['truncated']
    assert explain.draft_view(d)['answer']['raw_response']==raw


def test_provider_incomplete_is_not_projection_rejection(ready):
    ws,task,_=ready
    result=ModelResult(request_id='incomplete',status='invalid_format',
                       received_text='尚未生成完的正文',finish_reason='length',test_double=True)
    d=_generate(ws,task.task_id,result);v=explain.draft_view(d)
    assert d['status']=='failed' and not v['items']
    assert v['answer']['generation_status']=='incomplete'
    assert v['answer']['raw_response']=='尚未生成完的正文'
    assert v['answer']['verification']['status']=='not_checked'


@pytest.mark.parametrize('field', ['phenomenon', 'item_id', 'fact_refs', 'global_gaps'])
def test_invalid_decoded_unicode_keeps_raw_answer_without_stranding_draft(ready, field):
    ws, task, _ = ready
    inp = explain.build_explanation_input(ws, task.task_id)
    body = json.loads(_output(inp))
    if field == 'global_gaps':
        body[field] = ['\ud800']
    elif field == 'fact_refs':
        body['explanation_items'][0][field] = ['\ud800']
    else:
        body['explanation_items'][0][field] = '\ud800'
    raw = json.dumps(body, ensure_ascii=True)
    d = _generate(ws, task.task_id, raw)
    view = explain.draft_view(d)
    assert d['status'] == 'failed' and not view['items']
    assert view['answer']['raw_response'] == raw
    assert view['answer']['sections'] == []
    assert view['answer']['verification']['status'] == 'failed'
    assert view['answer']['publish_eligible'] is False
    json.dumps(view, ensure_ascii=False).encode('utf-8')
    assert explain.load_draft(ws, d['draft_id'])['status'] == 'failed'


def test_legacy_and_tampered_material_is_not_backfilled_or_upgraded(ready):
    ws,task,_=ready;d=_generate(ws,task.task_id,lambda inp:_output(inp))
    assert explain.draft_view(d)['answer']
    d['answer_artifact']['raw_response']='forged'
    assert explain.draft_view(d)['answer'] is None
    d.pop('answer_artifact')
    assert explain.draft_view(d)['answer'] is None


def test_missing_primary_evidence_stays_blocked_and_full_answer_visible(ready):
    ws,task,_=ready;inp=explain.build_explanation_input(ws,task.task_id)
    body=comparison(inp);body['explanation_items'][0]['evidence_refs']=[]
    d=_generate(ws,task.task_id,json.dumps(body,ensure_ascii=False))
    assert not d['items']
    assert not d['checks']['structure']['detail']['disclosure_fact_has_evidence']
    assert explain.draft_view(d)['answer']['verification']['status']=='failed'


def test_mixed_answer_keeps_every_section_without_upgrading_bad_one(ready):
    ws,task,_=ready;inp=explain.build_explanation_input(ws,task.task_id)
    body=comparison(inp)
    bad=deepcopy(body['explanation_items'][0]);bad['item_id']='bad';bad['phenomenon']='金额3.27百万元。'
    bad.pop('narrative_bindings');body['explanation_items'].append(bad)
    d=_generate(ws,task.task_id,json.dumps(body,ensure_ascii=False));v=explain.draft_view(d)
    assert len(v['items'])==1 and v['validation_outcome']=='partial'
    assert any(s['text']=='金额3.27百万元。' and s['verification_status']=='failed' for s in v['answer']['sections'])
    assert v['answer']['publish_eligible'] is False


def test_api_cli_projection_uses_same_answer(ready, monkeypatch, capsys):
    from finrisk.cli import main
    ws,task,_=ready;d=_generate(ws,task.task_id,lambda inp:json.dumps(comparison(inp),ensure_ascii=False))
    expected=explain.draft_view(d)['answer']
    code=main(['explain-view','--db',str(ws.db_path),'--draft',d['draft_id'],'--json'])
    assert code==0
    got=json.loads(capsys.readouterr().out)
    assert got['answer']==expected


@pytest.mark.parametrize('invalid_unicode', [False, True])
def test_http_actual_generation_and_get_share_answer_without_writes(ready, monkeypatch, tmp_path, invalid_unicode):
    from io import BytesIO
    import threading
    from finrisk import providers
    from finrisk.web.server import Workbench, make_server
    from test_web_workbench import Client
    from test_task_assignment import configure
    ws,task,_=ready
    inp=explain.build_explanation_input(ws,task.task_id)
    body=comparison(inp)
    if invalid_unicode:
        body['explanation_items'][0]['phenomenon'] = '\ud800'
    raw=json.dumps(body,ensure_ascii=True)
    configure(monkeypatch)
    calls=[]
    class Response:
        status=200
        def __init__(self):
            self.body = BytesIO(json.dumps({'model':'deepseek-flash',
                'choices':[{'message':{'content':raw},'finish_reason':'stop'}],
                'usage':{'prompt_tokens':1,'completion_tokens':1,'total_tokens':2}}).encode())
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def read(self, size=-1):return self.body.read(size)
    def wire(request,**kwargs):
        calls.append(request.full_url)
        return Response()
    monkeypatch.setattr(providers.DeepSeekJsonProvider,'is_test_double',True)
    monkeypatch.setattr(providers,'_default_urlopen',wire)
    app=Workbench(db=ws.db_path,out_dir=tmp_path/'reports',samples=(),allow_files=(),
                  requested_mode=None,port=0,sources_dir=None,corpus_manifest=None)
    server=make_server(app);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        client=Client(f'http://127.0.0.1:{app.port}',app.token)
        status,out=client.post('/api/assistant/run',{'task_id':task.task_id,'mode':'daily','scope':{
            'kind':'refs','refs':body['explanation_items'][0]['fact_refs']}})
        expected_status = 'failed' if invalid_unicode else 'generated'
        assert status==200 and out['status']==expected_status,out
        did=out['draft']['draft_id']
        status,view=client.get('/api/explanation?task_id='+task.task_id+'&draft_id='+did)
        assert status==200 and view['answer']['raw_response']==raw
        assert view['answer']['test_double'] is True and not view['answer']['publish_eligible']
        if invalid_unicode:
            assert not view['items'] and view['answer']['sections'] == []
            assert view['answer']['verification']['status'] == 'failed'
        assert len(calls) == (2 if invalid_unicode else 1)
        assert set(calls) == {'https://api.deepseek.com/chat/completions'}
        if invalid_unicode:
            assert out['correction_attempted'] is True
        assert ws.store.conn.execute('select count(*) from review').fetchone()[0]==0
        assert ws.store.conn.execute('select count(*) from report_snapshot').fetchone()[0]==0
    finally:
        server.shutdown();server.server_close();thread.join(timeout=5)
