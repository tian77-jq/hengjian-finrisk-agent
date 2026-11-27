"""Real product service/HTTP paths, explicit transport doubles, zero provider egress."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import threading
import urllib.error
import urllib.request
import uuid

import pytest

from finrisk.errors import InvalidInput
from finrisk.service import Workspace
from finrisk.websearch import (BASE, DeepSeekSearchClient, SearchConfig, SearchConflict,
                              WebSearchService, public_url)
from finrisk.web.server import Workbench, make_server

KEY = 'synthetic-websearch-credential-not-real'


def result(url='https://www.bankcomm.com/report.pdf'):
    return {'title':'公告候选','url':url,'snippet':'待核对摘要','summary':'尚未证明财务断言',
            'content':'','date':None,'site_name':'公司披露网站','site_icon':None,
            'authority':3,'rerank_score':2.2}


class Response(io.BytesIO):
    status = 200


class Wire:
    def __init__(self, payload=None, error=None):
        self.payload = {'results':[result()]} if payload is None else payload
        self.error = error
        self.requests=[]

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        if self.error:raise self.error
        data=self.payload(request) if callable(self.payload) else self.payload
        return Response(data if isinstance(data,bytes) else json.dumps(data).encode())


def client(wire=None, **kw):
    return DeepSeekSearchClient(SearchConfig(enabled=True,**kw),opener=wire or Wire(),
                               key_loader=lambda config:KEY)


def body(**kw):
    return {'request_id':str(uuid.uuid4()),'query':'交通银行 第三季度报告','count':3,**kw}


@pytest.mark.parametrize('url',['file:///etc/passwd','javascript:alert(1)','http://localhost/a',
    'http://127.0.0.1/a','http://169.254.169.254/a','https://user:pass@example.com/a',
    'http://127.1/a','https://example.internal/a','https://example.com:8080/a'])
def test_unsafe_candidate_url_is_not_openable(url):
    assert not public_url(url)


def test_official_wire_separate_search_and_fetch_and_bearer():
    wire=Wire();c=client(wire)
    outcome=c.invoke('search',{'query':'公告','count':3,'need_content':False})
    request=wire.requests[0]
    assert request.full_url==BASE+'search'
    assert request.get_header('Authorization')=='Bearer '+KEY
    assert json.loads(request.data)=={'query':'公告','count':3,'need_content':False}
    assert outcome['http_status']==200 and outcome['data'][0]['evidence_status']=='candidate'
    assert outcome['data'][0]['semantic_support']=='unreviewed'
    assert 'model' not in json.loads(request.data)
    wire.payload={'title':'原网页','content':'# 原文'}
    assert c.invoke('fetch',{'url':'https://example.com'})['data']['content']=='# 原文'
    assert wire.requests[-1].full_url==BASE+'fetch'


@pytest.mark.parametrize('error,status,http',[
    (urllib.error.HTTPError(BASE+'search',401,'secret '+KEY,{},None),'provider_error',401),
    (urllib.error.HTTPError(BASE+'search',302,'redirect',{'Location':'https://evil.test'},None),'provider_error',302),
    (TimeoutError('secret '+KEY),'timeout',None),
    (urllib.error.URLError('secret '+KEY),'network_error',None),
    (ValueError('local transport rejected request'),'invalid_response',None)])
def test_failure_never_echoes_key_or_retries(error,status,http):
    wire=Wire(error=error);r=client(wire).invoke('search',{'query':'公告'})
    assert r['status']==status and r['http_status']==http
    assert KEY not in json.dumps(r) and len(wire.requests)==1


@pytest.mark.parametrize('payload',[b'not json',{'results':[{'title':'missing'}]},
    {'results':[result()|{'rerank_score':float('nan')}]},
    {'results':[result()|{'authority':True}]},
    b'{"results":["\\ud800"]}'])
def test_malformed_responses_fail_without_adoption(payload):
    assert client(Wire(payload)).invoke('search',{'query':'公告'})['status']=='invalid_response'


def test_disabled_never_loads_credentials_or_dispatches():
    def forbidden(*a):pytest.fail('disabled path touched credential or network')
    c=DeepSeekSearchClient(SearchConfig(),opener=forbidden,key_loader=forbidden)
    assert c.invoke('search',{})=={'status':'disabled','http_status':None,'dispatched':False,
                                 'message':'联网检索尚未启用；未发起请求'}


def test_replay_conflict_and_durable_history(tmp_path):
    wire=Wire();s=WebSearchService(tmp_path/'business.db',client=client(wire));b=body()
    first=s.execute('search',b);second=s.execute('search',b)
    assert first['status']=='ok' and first['publish_eligible'] is False
    assert first['verified_pdf'] is False and first['test_double'] is True
    assert second['replayed'] and len(wire.requests)==1
    with pytest.raises(SearchConflict):s.execute('search',b|{'query':'不同请求'})
    assert WebSearchService(tmp_path/'business.db',client=client()).history()[0]['request_id']==b['request_id']
    assert not (tmp_path/'business.db').exists()


def test_concurrent_same_id_issues_one_request(tmp_path):
    wire=Wire();s=WebSearchService(tmp_path/'w.db',client=client(wire));b=body()
    with ThreadPoolExecutor(2) as pool:
        rows=list(pool.map(lambda _:s.execute('search',b),range(2)))
    assert len(wire.requests)==1 and sum(r['replayed'] for r in rows)==1


def test_fetch_only_registered_candidate_same_scope_and_separate_content_hash(tmp_path):
    wire=Wire();s=WebSearchService(tmp_path/'w.db',client=client(wire));r=s.execute('search',body())
    candidate=r['data'][0]
    wire.payload={'title':'原始网页','content':'<script>do_not_execute()</script>'}
    fetch={'request_id':str(uuid.uuid4()),'search_id':r['request_id'],'candidate_id':candidate['candidate_id']}
    f=s.execute('fetch',fetch)
    assert f['source_candidate_id']==candidate['candidate_id'] and len(f['content_sha256'])==64
    assert f['verified_pdf'] is False and f['semantic_support']=='unreviewed'
    with pytest.raises(InvalidInput):s.execute('fetch',fetch|{'request_id':str(uuid.uuid4()),'candidate_id':'forged'})
    assert len(wire.requests)==2


def test_fetch_request_id_binds_search_lineage_even_for_same_url(tmp_path):
    wire=Wire();s=WebSearchService(tmp_path/'w.db',client=client(wire))
    a=s.execute('search',body());b=s.execute('search',body())
    wire.payload={'title':'原文','content':'内容'}
    request={'request_id':str(uuid.uuid4()),'search_id':a['request_id'],'candidate_id':a['data'][0]['candidate_id']}
    s.execute('fetch',request)
    with pytest.raises(SearchConflict):
        s.execute('fetch',request|{'search_id':b['request_id'],'candidate_id':b['data'][0]['candidate_id']})
    assert len(wire.requests)==3


def test_task_lookup_is_readonly_and_no_business_state_change(tmp_path):
    db=tmp_path/'w.db'
    with Workspace(db):
        pass
    with sqlite3.connect(db) as c:before=list(c.iterdump())
    s=WebSearchService(db,client=client())
    with pytest.raises(InvalidInput):s.execute('search',body(task_id='other-task'))
    with sqlite3.connect(db) as c:assert list(c.iterdump())==before
    assert not s.path.exists()


def test_unknown_pending_attempt_never_automatically_retries(tmp_path):
    wire=Wire();s=WebSearchService(tmp_path/'w.db',client=client(wire));b=body();s.execute('search',b)
    with sqlite3.connect(s.path) as c:c.execute('update request set response=NULL')
    r=s.execute('search',b)
    assert r['status']=='in_progress_or_unknown' and r['replayed'] and len(wire.requests)==1


def test_existing_tasks_history_and_fetch_do_not_cross_scopes(tmp_path):
    db=tmp_path/'w.db'
    with sqlite3.connect(db) as c:
        c.execute('CREATE TABLE task (task_id TEXT PRIMARY KEY)')
        c.executemany('INSERT INTO task VALUES (?)',[('A',),('B',)])
        before=list(c.iterdump())
    wire=Wire();s=WebSearchService(db,client=client(wire))
    a=s.execute('search',body(task_id='A'));b=s.execute('search',body(task_id='B'))
    assert s.history('A')[0]['request_id']==a['request_id']
    assert s.history('B')[0]['request_id']==b['request_id'] and s.history()==[]
    with pytest.raises(InvalidInput):
        s.execute('fetch',{'request_id':str(uuid.uuid4()),'task_id':'B',
                          'search_id':a['request_id'],'candidate_id':a['data'][0]['candidate_id']})
    with sqlite3.connect(db) as c:assert list(c.iterdump())==before
    assert len(wire.requests)==2


def test_disabled_attempts_do_not_consume_dispatch_cap(tmp_path):
    c=DeepSeekSearchClient(SearchConfig(enabled=False,max_requests=1),opener=Wire(),key_loader=lambda _:KEY)
    s=WebSearchService(tmp_path/'w.db',client=c)
    assert s.execute('search',body())['dispatched'] is False
    assert s.execute('search',body())['dispatched'] is False


def test_workspace_cap_reserved_before_second_dispatch(tmp_path):
    wire=Wire();s=WebSearchService(tmp_path/'w.db',client=client(wire,max_requests=1))
    s.execute('search',body())
    with pytest.raises(InvalidInput):s.execute('search',body())
    assert len(wire.requests)==1


def test_credential_in_query_not_saved_and_response_echo_redacted(tmp_path):
    wire=Wire({'results':[result()|{'summary':'echo '+KEY}]})
    s=WebSearchService(tmp_path/'w.db',client=client(wire))
    with pytest.raises(InvalidInput):s.execute('search',body(query=KEY))
    assert not s.path.exists() and len(wire.requests)==0
    r=s.execute('search',body());assert KEY not in json.dumps(r)
    with sqlite3.connect(s.path) as c:
        assert KEY not in '\n'.join(c.iterdump())


def test_empty_results_preserved_and_no_fallback(tmp_path):
    wire=Wire({'results':[]});s=WebSearchService(tmp_path/'w.db',client=client(wire))
    r=s.execute('search',body())
    assert r['status']=='empty' and r['data']==[] and len(wire.requests)==1


@pytest.mark.parametrize('bad',[{'query':' '},{'query':'a'*129},{'count':True},{'count':11},
    {'request_id':'../../not-a-path'}])
def test_invalid_input_zero_dispatch(tmp_path,bad):
    wire=Wire();s=WebSearchService(tmp_path/'w.db',client=client(wire))
    with pytest.raises(InvalidInput):s.execute('search',body(**bad))
    assert len(wire.requests)==0 and not s.path.exists()


def test_workbench_http_guard_page_and_shared_service(tmp_path,monkeypatch):
    import finrisk.web.websearch_routes as routes
    wire=Wire();s=WebSearchService(tmp_path/'w.db',client=client(wire))
    monkeypatch.setattr(routes,'WebSearchService',lambda db:s)
    app=Workbench(db=tmp_path/'w.db',requested_mode='drill',port=0)
    server=make_server(app);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    base=f'http://127.0.0.1:{app.port}'
    def get(path,token=True):
        return urllib.request.urlopen(urllib.request.Request(base+path,headers={'X-Finrisk-Token':app.token} if token else {}),timeout=5)
    try:
        with get('/web-search',False) as r:
            html=r.read().decode();assert app.token in html and '待核对候选' in html
        with get('/static/websearch.js',False) as r:
            script=r.read().decode();assert 'innerHTML' not in script
        with pytest.raises(urllib.error.HTTPError) as exc:get('/api/websearch/status',False)
        assert exc.value.code==403
        req=urllib.request.Request(base+'/api/websearch/search',data=json.dumps(body()).encode(),
            headers={'X-Finrisk-Token':app.token,'Content-Type':'application/json','Origin':base},method='POST')
        with urllib.request.urlopen(req,timeout=5) as r:
            record=json.load(r);assert record['status']=='ok' and record['test_double']
        with get('/api/websearch/history') as r:assert json.load(r)['records'][0]['request_id']==record['request_id']
        assert len(wire.requests)==1
    finally:server.shutdown();server.server_close();thread.join(5)


def test_actual_frontend_safe_history_and_late_results():
    root=Path(__file__).resolve().parents[2]
    result=subprocess.run(['node',str(root/'tests/frontend/websearch.cjs'),
        str(root/'src/finrisk/web/static/websearch.js')],capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert result.returncode==0,result.stdout+result.stderr
    assert json.loads(result.stdout)['passed']==5
