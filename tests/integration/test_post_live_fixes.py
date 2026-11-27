import json,importlib.util
from pathlib import Path
from datetime import date
import pytest
from finrisk import actions,api,assistance,explain,explainprompt,scope,providers
from finrisk.extract import extract_report
from finrisk.extract.persist import persist_report
from finrisk.extract.verify import run_plan,build_claims
ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location('postlive_wire',ROOT/'tests/integration/test_task_assignment.py')
fx=importlib.util.module_from_spec(spec);spec.loader.exec_module(fx)
def configure_wire(monkeypatch):
 fx.configure(monkeypatch)
 for cls in (providers.DeepSeekJsonProvider,providers.TokenHubJsonSchemaProvider,providers.JevStateProvider):
  monkeypatch.setattr(cls,'is_test_double',True)

@pytest.fixture()
def material(ws,task):
 p=ROOT/'var/sources/files/44/442abf9f2b92f22a66b645ee40661b6f356dfe5ec82ff227f7f4177ae29c0d1f.pdf'
 report=extract_report(p.read_bytes(),file_name='sample.pdf',start=date(2026,1,1),end=date(2026,9,30))
 persist_report(ws,task,report);build_claims(ws,task,run_plan(ws,task))
 return {x['field_code']:x for x in api.fact_rows(ws,task) if x['field_code']!='total_assets'}
def local(ws,task,fids,focus=()):
 refs=actions.referable_registry(ws,task.task_id)
 rs=scope.explicit_scope(task_id=task.task_id,task_version=ws.store.tasks.version(task.task_id),refs=refs,requested=tuple(fids),live_refs={r.ref_id:{'kind':r.kind,'revision_no':r.revision_no,'short':r.short} for r in refs},kind='refs')
 return explain.build_explanation_input(ws,task.task_id,scope=rs,focus=focus)

def test_single_fact_has_no_unrelated_templates_or_task_focus(ws,task,material):
 inp=local(ws,task,[material['total_assets_yoy']['fact_id']],focus=('只解释选中比较口径',))
 assert len(inp.payload['facts'])==1 and not inp.payload['calculations']
 assert not inp.payload['deterministic_template_conclusions']
 assert inp.payload['task']['focus']==['total_assets_yoy']
 assert inp.payload['focus']==['total_assets_yoy']
 assert inp.payload['user_request']==['只解释选中比较口径']

def test_referenced_formula_constant_is_not_a_business_number(ws,task,material):
 inp=local(ws,task,[material['ocf']['fact_id']])
 # Select full asset comparison for the financial percentage formula.
 assets=[f['fact_id'] for f in api.fact_rows(ws,task) if f['field_code']=='total_assets']
 inp=local(ws,task,assets)
 calc=next(c for c in inp.payload['calculations'] if c['spec_code']=='SPEC-003')
 f=inp.payload['facts'][0];sc=inp.ctx.scope_of(calc['calc_id'])
 item=dict(item_id='E-1',phenomenon='重算依据见所引公式。',kind='disclosure_fact',fact_refs=[f['fact_id']],calc_refs=[calc['calc_id']],evidence_refs=[f['evidence_id']],candidate_refs=[],support_extent='采用公式 '+calc['formula']+'，结果仅为观察指标。',possible_causes=[],hypotheses=[],insufficient=[],cannot_conclude=[],entity_id=sc['entity_id'],period=sc['period'],unit_code=sc['unit_code'],value_ref={'calc_id':calc['calc_id'],'value':calc['result']})
 doc=dict(schema_version=explainprompt.SCHEMA_VERSION,task_id=task.task_id,explanation_items=[item],global_gaps=[],global_cannot_conclude=[])
 check=explainprompt.validate_output(json.dumps(doc,ensure_ascii=False),inp.ctx)
 assert check.ok,(check.errors,check.unsourced_numbers)

@pytest.mark.parametrize("mode,status",[("daily",201),("deep",202),("daily",None),("deep",None)])
def test_success_status_from_actual_wire_response(ws,task,sample,monkeypatch,mode,status):
 configure_wire(monkeypatch);wire=fx.Wire()
 class WithStatus:
  is_test_double=True
  def __call__(self,*a,**kw):
   resp=wire(*a,**kw);resp.status=status;return resp
 monkeypatch.setattr(providers,'_default_urlopen',WithStatus())
 out=assistance.run(ws,task_id=task.task_id,mode=mode,utterance='解释当前披露')
 assert out['status']=='generated'
 assert out['draft']['call']['http_status']==status
 assert out['generation_diagnostic']['http_status']==status

def test_fact_value_contract_explicit():
 desc=explainprompt.OUTPUT_SCHEMA['properties']['explanation_items']['items']['properties']['value_ref'].get('description','')
 assert 'fact_refs' in desc and 'null' in desc and 'calc_refs' in desc
 assert 'fact_refs' in explainprompt.SYSTEM_PROMPT and 'value_ref=null' in explainprompt.SYSTEM_PROMPT

@pytest.fixture()
def asset_case(ws,task,material):
 ids=[f['fact_id'] for f in api.fact_rows(ws,task) if f['field_code']=='total_assets']
 inp=local(ws,task,ids)
 c=next(c for c in inp.payload['calculations'] if c['spec_code']=='SPEC-003');f=inp.payload['facts'][0];sc=inp.ctx.scope_of(c['calc_id'])
 item=dict(item_id='E-1',phenomenon='重算口径见所引公式。',kind='disclosure_fact',fact_refs=[f['fact_id']],calc_refs=[c['calc_id']],evidence_refs=[f['evidence_id']],candidate_refs=[],support_extent='采用公式 '+c['formula']+'。',possible_causes=[],hypotheses=[],insufficient=[],cannot_conclude=[],entity_id=sc['entity_id'],period=sc['period'],unit_code=sc['unit_code'],value_ref={'calc_id':c['calc_id'],'value':c['result']})
 doc=dict(schema_version=explainprompt.SCHEMA_VERSION,task_id=task.task_id,explanation_items=[item],global_gaps=[],global_cannot_conclude=[])
 return inp,c,doc

@pytest.mark.parametrize('scenario',['altered','extended','unreferenced','unknown','extra_money','fact_as_calc'])
def test_formula_permission_does_not_allow_business_numbers_or_wrong_refs(asset_case,scenario):
 inp,c,doc=asset_case;it=doc['explanation_items'][0]
 if scenario=='altered':it['support_extent']='公式 '+c['formula'].replace('end - begin','end + begin')+'。'
 elif scenario=='extended':it['support_extent']='公式 '+c['formula']+' + 999。'
 elif scenario=='unreferenced':it['calc_refs']=[];it['value_ref']=None
 elif scenario=='unknown':it['calc_refs']=['CAL-UNKNOWN'];it['value_ref']=None
 elif scenario=='extra_money':it['support_extent']+='净利润为100百万元。'
 else:it['value_ref']={'calc_id':it['fact_refs'][0],'value':c['result']}
 result=explainprompt.validate_output(json.dumps(doc,ensure_ascii=False),inp.ctx)
 assert not result.ok,scenario
 if scenario in ('altered','extended','unreferenced','unknown'):
  assert not result.checks['formula_references_exact']
 if scenario=='extra_money':assert '100' in result.unsourced_numbers


def test_disclosed_fact_needs_no_calculation_value_ref(ws,task,material):
 f=material['total_assets_yoy'];inp=local(ws,task,[f['fact_id']]);f=inp.payload['facts'][0]
 it=dict(item_id='E-1',phenomenon='披露增减为5.97%。',kind='disclosure_fact',fact_refs=[f['fact_id']],calc_refs=[],evidence_refs=[f['evidence_id']],candidate_refs=[],support_extent='仅支持原文披露。',possible_causes=[],hypotheses=[],insufficient=[],cannot_conclude=[],entity_id=f['entity_id'],period=f['period_start']+'~'+f['period_end'],unit_code=f['unit_code'],value_ref=None)
 doc=dict(schema_version=explainprompt.SCHEMA_VERSION,task_id=task.task_id,explanation_items=[it],global_gaps=[],global_cannot_conclude=[])
 result=explainprompt.validate_output(json.dumps(doc,ensure_ascii=False),inp.ctx)
 assert result.ok,result.errors


def test_dependencies_and_related_template_survive(ws,task,material):
 inp=local(ws,task,[material['ocf']['fact_id']]);visible={f['field_code'] for f in inp.payload['facts']}
 assert {'ocf','net_profit_parent'} <= visible
 assert any(c['spec_code']=='SPEC-001' for c in inp.payload['calculations'])
 assert [c['metric_code'] for c in inp.payload['deterministic_template_conclusions']]==['M-OCF-PROFIT']
 all_inp=explain.build_explanation_input(ws,task.task_id)
 assert len(all_inp.payload['deterministic_template_conclusions'])==3


def test_material_closure_keeps_transitive_inputs_without_expanding_unrelated():
 c=[{'calc_id':'A','inputs':[{'ref_id':'f1'},{'ref_id':'f2'}]},
    {'calc_id':'B','inputs':[{'ref_id':'A'},{'ref_id':'f3'}]},
    {'calc_id':'C','inputs':[{'ref_id':'f2'},{'ref_id':'f4'}]},
    {'calc_id':'X','inputs':[{'ref_id':'MISSING'},{'ref_id':'f1'}]}]
 facts,calcs=scope.material_closure({'f1'},{'f1','f2','f3','f4'},c)
 assert facts=={'f1','f2','f3'} and calcs=={'A','B'}
 c.append({'calc_id':'cycle','inputs':[{'ref_id':'cycle'},{'ref_id':'f1'}]})
 assert scope.material_closure({'f1'},{'f1','f2','f3','f4'},c)==(facts,calcs)


def test_local_candidates_need_explicit_scope_binding(ws,task,material):
 refs=actions.referable_registry(ws,task.task_id);fid=material['total_assets_yoy']['fact_id']
 rs=scope.explicit_scope(task_id=task.task_id,task_version=ws.store.tasks.version(task.task_id),refs=refs,requested=(fid,),live_refs={r.ref_id:{'kind':r.kind,'revision_no':r.revision_no,'short':r.short} for r in refs},kind='refs')
 inp=explain.build_explanation_input(ws,task.task_id,scope=rs,retrieval_candidates=[{'candidate_id':'C1','fact_refs':[fid],'text':'candidate, not support'}, {'candidate_id':'C2','text':'unbound'}, {'candidate_id':'C3','fact_refs':[material['ocf']['fact_id']],'text':'wrong scope'}])
 assert [c['candidate_id'] for c in inp.payload['candidates']]==['C1']
 assert inp.ctx.candidate_ids=={'C1'}

@pytest.mark.parametrize('mode',['daily','deep'])
def test_rejected_protocol_still_has_observed_http_status(ws,task,sample,monkeypatch,mode):
 configure_wire(monkeypatch)
 class BrokenJson:
  is_test_double=True
  def __call__(self,*a,**kw):
   class Response:
    status=203
    def read(self,n):return b'not-json'
    def __enter__(self):return self
    def __exit__(self,*a):return False
   return Response()
 monkeypatch.setattr(providers,'_default_urlopen',BrokenJson())
 prepared,envelope=assistance.prepare_response(ws,task_id=task.task_id,mode=mode)
 result,call=explain.invoke_prepared(prepared)
 out=assistance.complete_response(ws,prepared,result,call,envelope)
 assert out['status']=='failed' and call.http_status==203
 assert result.http_status==203
 assert out['generation_diagnostic']['http_status']==203


def test_jev_451_is_provider_failure_not_semantic_failure(ws,task,sample,monkeypatch):
 import urllib.error
 configure_wire(monkeypatch)
 class Refusal:
  is_test_double=True
  def __call__(self,request,**kw):
   raise urllib.error.HTTPError(request.full_url,451,'synthetic refusal; no real request',{},None)
 monkeypatch.setattr(providers,'_default_urlopen',Refusal())
 before=fx.business(ws)
 out=assistance.run(ws,task_id=task.task_id,utterance='只看第一项')
 assert out['triage_diagnostic']['source']=='provider'
 assert out['triage_diagnostic']['http_status']==451
 assert out['draft'] is None and fx.business(ws)==before


def test_http_request_uses_same_material_closure(ws,task,material,monkeypatch):
 import threading,urllib.request
 from finrisk.web.server import Workbench,make_server
 configure_wire(monkeypatch);wire=fx.Wire()
 monkeypatch.setattr(providers,'_default_urlopen',wire)
 app=Workbench(db=ws.db_path,port=0);server=make_server(app)
 thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
 try:
  view=api.task_view(ws,task);binding={k:view[k] for k in ('basis_hash','registry_hash','view_digest')};binding['task_version']=view['task']['version']
  url='http://127.0.0.1:'+str(app.port)
  req=urllib.request.Request(url+'/api/assistant/run',data=json.dumps({'task_id':task.task_id,'mode':'daily','scope':'refs:'+material['total_assets_yoy']['fact_id'],'utterance':'只解释所选比较口径','view_binding':binding}).encode(),headers={'Content-Type':'application/json','Origin':url,'X-Finrisk-Token':app.token})
  opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
  before=fx.business(ws)
  with opener.open(req,timeout=15) as response:out=json.load(response)
  assert out['status']=='generated' and out['draft']['call']['test_double'] is True
  content=wire.bodies[-1]['messages'][1]['content'];payload,_=json.JSONDecoder().raw_decode(content[content.index('{'):])
  assert payload['task']['focus']==['total_assets_yoy']
  assert not payload['deterministic_template_conclusions']
  assert len(payload['facts'])==1 and not payload['calculations']
  assert fx.business(ws)==before
 finally:server.shutdown();server.server_close();thread.join(5)


def test_unknown_formula_cannot_borrow_an_otherwise_sourced_constant(asset_case):
 from dataclasses import replace
 inp,c,doc=asset_case
 doc['explanation_items'][0]['support_extent']='公式 (foo - bar) / bar * 100。'
 ctx=replace(inp.ctx,allowed_values=inp.ctx.allowed_values|{'100'},allowed_tokens=inp.ctx.allowed_tokens|{'100'})
 check=explainprompt.validate_output(json.dumps(doc,ensure_ascii=False),ctx)
 assert not check.ok and not check.checks['formula_references_exact']


def revenue_ytd_refs(ws, task):
    rows = {(f["field_code"], f["period"]["start"]): f["fact_id"]
            for f in api.fact_rows(ws, task)}
    return [rows[k] for k in (("revenue", "2026-01-01"), ("revenue", "2025-01-01"),
                              ("revenue_yoy", "2026-01-01"))]


def test_scoped_evidence_excludes_sibling_quarter_cells(ws, task, material):
    selected = revenue_ytd_refs(ws, task)
    inp = local(ws, task, selected)
    wire_data = json.dumps(inp.payload, ensure_ascii=False)
    for sibling in ("73,310", "66,277", "73310", "66277"):
        assert sibling not in wire_data
    source = {e.evidence_id: e for e in ws.store.evidence.list(task.task_id)}
    assert any("73,310" in (e.quote or "") for e in source.values())
    for projection in inp.payload["evidence"]:
        assert "quote" not in projection and "quote_sha256" not in projection
        assert projection["source_quote_sha256"] == source[projection["evidence_id"]].quote_sha256
        assert projection["selected_cells"]
        assert {c["fact_id"] for c in projection["selected_cells"]} <= set(selected)


def test_comparison_gap_and_amount_binding_through_generation(ws, task, material, monkeypatch):
    selected = revenue_ytd_refs(ws, task)
    inp = local(ws, task, selected)
    current, prior, rate = selected
    facts = {f["fact_id"]: f for f in inp.payload["facts"]}

    def item(item_id, refs, text, kind="disclosure_fact"):
        anchor = refs[0] if refs else current
        return dict(item_id=item_id, kind=kind, phenomenon=text,
                    fact_refs=refs, calc_refs=[], value_ref=None,
                    evidence_refs=[facts[r]["evidence_id"] for r in refs],
                    candidate_refs=[], support_extent="待复核原文。",
                    possible_causes=[], hypotheses=[], insufficient=[],
                    cannot_conclude=[], **inp.ctx.scope_of(anchor))

    reversed_text = "本期 199,645 百万元，上年同期 215,653 百万元。"
    accepted_items = [
        item("prior", [prior], "可查看上年同期披露。"),
        item("rate", [rate], "与上年同期比较。"),
        item("swapped", [current, prior], reversed_text),
        item("gap", [], "缺少解释上年同期变化的附注。", "evidence_gap"),
    ]
    accepted_items[0]["hypotheses"] = ["额外利润为3.27百万元。", "变化原因有待核对。"]
    doc = dict(schema_version=explainprompt.SCHEMA_VERSION, task_id=task.task_id,
               explanation_items=accepted_items, global_gaps=[], global_cannot_conclude=[])

    def result():
        return explainprompt.validate_output(json.dumps(doc, ensure_ascii=False), inp.ctx)

    check = result()
    assert not check.ok and check.partial, check.errors
    rejected = check.rejected_items
    assert len(rejected) == 1
    assert rejected[0]["index"] == 2 and rejected[0]["item_id"] == "swapped"
    assert rejected[0]["reasons"] == ["core_numeric_prose_bound"]
    assert {w["reason"] for w in check.withheld_narrative} == {
        "unsupported_supplement"}
    assert reversed_text not in json.dumps(check.parsed, ensure_ascii=False)
    assert check.parsed["explanation_items"][0]["hypotheses"] == ["变化原因有待核对。"]

    configure_wire(monkeypatch)
    wire = fx.Wire()
    monkeypatch.setattr(providers, "_default_urlopen", wire)
    prepared, envelope = assistance.prepare_response(
        ws, task_id=task.task_id, mode="daily", scope={"kind": "refs", "refs": selected})
    assert prepared is not None, envelope
    from finrisk.modeladapter import ModelResult
    _, call = explain.invoke_prepared(prepared)
    draft = explain.complete_generate(ws, prepared,
        ModelResult(request_id=prepared.request_id, status="ok",
                    raw_text=json.dumps(doc, ensure_ascii=False), test_double=True), call)
    view = explain.draft_view(draft)
    assert draft["status"] == "generated", draft["failure"]
    assert [it["item_id"] for it in view["items"]] == ["prior", "rate"]
    assert view["rejected_items"] == list(check.rejected_items)
    assert "缺少解释上年同期变化的附注。" in view["gaps"]
    # The user now requires the received answer to remain inspectable, but never
    # upgrades an unbound/swapped assertion into the eligible projection.
    assert reversed_text not in json.dumps(view['items'], ensure_ascii=False)
    assert reversed_text in view['answer']['raw_response']
    assert view['answer']['publish_eligible'] is False
    assert any(s['text'] == reversed_text and s['verification_status'] == 'failed'
               for s in view['answer']['sections'])
    rows = view["items"][0]["reference_measures"]
    assert {(r["period_end"], r["value"]) for r in rows} == {("2025-09-30", "199645")}
    assert view["checks"]["semantic_support"]["status"] == "unreviewed"

    accepted_items[2]["phenomenon"] = "本期 3.27 百万元。"
    assert result().unsourced_numbers == ("3.27",)
    accepted_items[2]["phenomenon"] = "披露待核对。"
    accepted_items[3]["kind"] = "hypothesis"
    assert not result().checks["reference_scope_binding_valid"]
    accepted_items[3]["kind"] = "evidence_gap"
    accepted_items[3]["phenomenon"] = "缺少3.27百万元的证据。"
    assert result().unsourced_numbers == ("3.27",)

    swapped_only = {**doc, "explanation_items": [
        item("swapped", [current, prior], reversed_text)]}
    failed = explainprompt.validate_output(json.dumps(swapped_only, ensure_ascii=False), inp.ctx)
    assert not failed.ok and not failed.partial
    assert not failed.checks["core_numeric_prose_bound"]

    unrelated = item("wrong-source", [prior], "查看上期原文披露。")
    unrelated["evidence_refs"] = [facts[rate]["evidence_id"]]
    wrong_source = {**doc, "explanation_items": [unrelated, accepted_items[1]]}
    check = explainprompt.validate_output(json.dumps(wrong_source, ensure_ascii=False), inp.ctx)
    assert not check.ok and check.partial
    rejected = check.rejected_items
    assert len(rejected) == 1
    assert rejected[0]["index"] == 0 and rejected[0]["item_id"] == "wrong-source"
    assert rejected[0]["reasons"] == ["evidence_matches_references"]

    unsafe = {**wrong_source, "publish_eligible": True}
    check = explainprompt.validate_output(json.dumps(unsafe, ensure_ascii=False), inp.ctx)
    assert not check.ok and not check.partial


def test_historical_draft_and_cancel_paths_fail_closed(ws, task):
    with pytest.raises(ValueError):
        explain.cancel_request(ws, "../drafts/escape")
    with pytest.raises(ValueError):
        explain.load_draft(ws, r"..\cancelled\escape")
    historical = dict(
        draft_id="EXD-historical", task_id=task.task_id, status="generated",
        items=[{"phenomenon": "本期 199,645 百万元。"}],
        basis_hash=explain.compute_basis_hash(ws, task.task_id),
    )
    explain.save_draft(ws, historical)
    assert explain.draft_view(explain.load_draft(ws, historical["draft_id"]))["items"] == []
    with pytest.raises(ValueError, match="历史草稿"):
        explain.record_review(ws, draft_id=historical["draft_id"], decision="accept",
                              reviewer="reviewer", expect_basis=historical["basis_hash"])
    assert explain.load_draft(ws, historical["draft_id"])["items"] == historical["items"]


def test_calculation_value_cannot_borrow_the_scope_of_a_cited_fact(asset_case):
    inp, _, doc = asset_case
    item = doc["explanation_items"][0]
    item.update(inp.ctx.scope_of(item["fact_refs"][0]))
    check = explainprompt.validate_output(json.dumps(doc, ensure_ascii=False), inp.ctx)
    assert check.checks["reference_scope_binding_valid"]
    assert not check.checks["numeric_refs_match_tool_results"]
