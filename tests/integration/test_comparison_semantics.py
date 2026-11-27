from datetime import date
from decimal import Decimal
from pathlib import Path
import pytest
from finrisk.extract import extract_report
from finrisk.extract.persist import persist_report
from finrisk import api, explain, gates

PDF=Path('var/sources/files/44/442abf9f2b92f22a66b645ee40661b6f356dfe5ec82ff227f7f4177ae29c0d1f.pdf')
@pytest.fixture(scope='module')
def disclosure():
    return extract_report(PDF.read_bytes(),file_name='arbitrary.pdf',start=date(2026,1,1),end=date(2026,9,30))

def test_real_pdf_comparison_period_and_locator(disclosure,ws,task):
    f=disclosure.by_code('assets_yoy_disclosed')
    assert f.period.end==date(2026,9,30)
    assert '增减' in f.column_label
    assert f.comparison.base_at==date(2025,12,31)
    assert f.value==Decimal('5.97')
    p=persist_report(ws,task,disclosure).ref('assets_yoy_disclosed')
    v=api.fact_view(ws,task,p.fact_id)
    assert v['comparison']['comparison_base']=='2025-12-31'
    assert v['period']['end']=='2026-09-30'
    assert '增减' in v['evidence']['section']
    assert 'base=' in v['evidence']['locator']
    inp=explain.build_explanation_input(ws,task.task_id)
    assert next(x for x in inp.payload['facts'] if x['fact_id']==p.fact_id)['comparison']==v['comparison']

def test_legacy_percentage_is_excluded_even_when_confirmed(ws,task,doc):
    from finrisk.enums import UnitCode,PeriodType,Confirmation
    key=ws.fact_key(task,field_code='total_assets_yoy',period_start=date(2025,12,31),period_end=date(2025,12,31),period_type=PeriodType.INSTANT,unit_code=UnitCode.PCT)
    ev=ws.add_evidence(task,doc,page=2,quote='资产总额|16,476,080|15,548,388|5.97')
    rev=ws.put_fact(task,key,value=Decimal('5.97'),doc=doc,evidence=ev,confirmation=Confirmation.CONFIRMED_HUMAN)
    inp=explain.build_explanation_input(ws,task.task_id)
    assert rev.fact_id not in [x['fact_id'] for x in inp.payload['facts']]
    assert api.fact_view(ws,task,rev.fact_id)['publish_reasons']

def test_reimport_does_not_bypass_old_manual_identity(ws,task,doc,disclosure):
    from finrisk.enums import UnitCode,PeriodType,Confirmation
    key=ws.fact_key(task,field_code='total_assets_yoy',period_start=date(2025,12,31),period_end=date(2025,12,31),period_type=PeriodType.INSTANT,unit_code=UnitCode.PCT)
    ev=ws.add_evidence(task,doc,page=2,quote='legacy comparison')
    old=ws.put_fact(task,key,value=Decimal('5.97'),doc=doc,evidence=ev,confirmation=Confirmation.CONFIRMED_HUMAN)
    first=persist_report(ws,task,disclosure)
    second=persist_report(ws,task,disclosure)
    ids=[fid for fid in ws.store.facts.list_facts(task.task_id) if ws.store.facts.key_of(task.task_id,fid).field_code=='total_assets_yoy']
    assert ids==[old.fact_id]
    assert ws.store.facts.effective(task.task_id,old.fact_id).revision_hash==old.revision_hash
    assert first.ref('assets_yoy_disclosed') is None
    assert second.ref('assets_yoy_disclosed') is None
    assert len([x for x in first.conflicts if x.field_code=='total_assets_yoy'])==1
    assert len(ws.store.candidates.list(task.task_id))==1

def test_comparison_roundtrip_hash_and_reextract(tmp_path,disclosure):
    from finrisk.service import Workspace
    with Workspace(tmp_path/'w.db') as w:
        t=w.new_task(seed='roundtrip')
        a=persist_report(w,t,disclosure).ref('assets_yoy_disclosed').revision
        b=persist_report(w,t,disclosure).ref('assets_yoy_disclosed').revision
        assert a.revision_id==b.revision_id and a.comparison==b.comparison
        h=a.revision_hash;fid=a.fact_id;tid=t.task_id
    with Workspace(tmp_path/'w.db') as w:
        a=w.store.facts.effective(tid,fid)
        assert a.revision_hash==h
        assert a.comparison.base_at==date(2025,12,31)
        assert not gates.fact_semantic_reasons(w.store,a)

@pytest.mark.parametrize('year,swap',[(2024,False),(2031,True)])
def test_other_dates_and_swapped_columns_are_source_bound(year,swap):
    from finrisk.pdf.tables import Column,Table,Period,Row,_bind_instant_comparisons,parse_period
    from finrisk.enums import PeriodType
    from finrisk.extract.pipeline import _resolve
    from finrisk.extract.spec import period_context,WANTS
    current=f'{year}年9月30日';base=f'{year-1}年12月31日'
    headers=[base,current] if swap else [current,base]
    cols=[Column(i,i*100,i*100+80,i*100+80,header=(h,),period=parse_period(h)) for i,h in enumerate(headers)]
    cols.append(Column(2,200,280,280,header=('增减(%)',),kind='yoy'))
    table=Table(1,600,800,700,600,columns=cols,rows=[Row(650,'资产总额',{0:'10',1:'20',2:'3.21'})],basis_text='本集团')
    _bind_instant_comparisons(table)
    f=_resolve(next(w for w in WANTS if w.code=='assets_yoy_disclosed'),[table],period_context(date(year,1,1),date(year,9,30)))
    assert f.ok and f.value==Decimal('3.21')
    assert f.period.end==date(year,9,30)
    assert f.comparison.base_at==date(year-1,12,31)
    assert f.comparison.current_column==(1 if swap else 0)
    assert f.column_label=='增减(%)'
    table.columns.append(Column(3,300,380,380,header=(f'{year-2}年12月31日',),period=parse_period(f'{year-2}年12月31日')))
    cols[2].comparison=None
    _bind_instant_comparisons(table)
    assert cols[2].period is None
    assert _resolve(next(w for w in WANTS if w.code=='assets_yoy_disclosed'),[table],period_context(date(year,1,1),date(year,9,30))).status=='missing'

def test_legacy_cannot_enter_calc_or_formal_report(ws,task,doc):
    from finrisk.enums import UnitCode,PeriodType,Confirmation,ClaimType,SupportStatus,RefKind
    from finrisk.domain import ClaimRef
    from finrisk.service import FactRef
    from finrisk.errors import FactNotUsable
    key=ws.fact_key(task,field_code='total_assets_yoy',period_start=date(2025,12,31),period_end=date(2025,12,31),period_type=PeriodType.INSTANT,unit_code=UnitCode.PCT)
    ev=ws.add_evidence(task,doc,page=2,quote='legacy')
    old=ws.put_fact(task,key,value=Decimal('5.97'),doc=doc,evidence=ev,confirmation=Confirmation.CONFIRMED_HUMAN)
    with pytest.raises(FactNotUsable):
        ws.run_calc(task,'SPEC-001',{'ocf':FactRef.of(old),'profit':FactRef.of(old)})
    with pytest.raises(FactNotUsable):
        ws.run_calc_historical(task,'SPEC-001',{'ocf':FactRef.of(old),'profit':FactRef.of(old)},reason='legacy guard test')
    cl=ws.add_claim(task,text='historical trusted comparison',claim_type=ClaimType.NUMERIC,support=SupportStatus.SUPPORTED,refs=(ClaimRef(kind=RefKind.FACT,ref_id=old.fact_id,revision_no=old.revision_no),))
    assert any('comparison_basis_unverified' in x for x in gates.publish_reasons(ws.store,cl))
    inp=explain.build_explanation_input(ws,task.task_id)
    assert cl.claim_id not in [x['claim_id'] for x in inp.payload['deterministic_template_conclusions']]

def test_transitive_legacy_calculation_cannot_reenter_model_or_export(ws,task,doc,sample):
    from dataclasses import replace
    from finrisk.enums import UnitCode,PeriodType,Confirmation,ClaimType,SupportStatus,RefKind
    from finrisk.domain import ClaimRef
    from finrisk.service import FactRef,CalcRef
    from finrisk.errors import CalcNotUsable
    from finrisk import report
    # Seed a synthetic old calculation snapshot to exercise the post-upgrade consumer.
    key=ws.fact_key(task,field_code='total_assets_yoy',period_start=date(2025,12,31),period_end=date(2025,12,31),period_type=PeriodType.INSTANT,unit_code=UnitCode.PCT)
    ev=ws.add_evidence(task,doc,page=2,quote='legacy fixture, not a real calculation')
    old=ws.put_fact(task,key,value=Decimal('5.97'),doc=doc,evidence=ev,confirmation=Confirmation.CONFIRMED_HUMAN)
    base=ws.run_calc(task,'SPEC-001',{'ocf':FactRef.of(sample['ocf_ytd_2026']),'profit':FactRef.of(sample['profit_ytd_2026'])})
    historical_fixture=replace(base,calc_id='CAL-legacy-test',inputs=(replace(base.inputs[0],ref_id=old.fact_id,revision_no=old.revision_no),base.inputs[1]))
    ws.store.calcs.save(historical_fixture)
    nested=replace(base,calc_id='CAL-nested-test',inputs=(replace(base.inputs[0],kind=RefKind.CALC,ref_id=historical_fixture.calc_id,revision_no=None),base.inputs[1]))
    ws.store.calcs.save(nested)
    cl=ws.add_claim(task,text='synthetic legacy result',claim_type=ClaimType.NUMERIC,support=SupportStatus.SUPPORTED,refs=(ClaimRef(kind=RefKind.CALC,ref_id=nested.calc_id),))
    assert gates.calculation_semantic_reasons(ws.store,nested)
    with pytest.raises(CalcNotUsable):
        ws.run_calc(task,'SPEC-001',{'ocf':CalcRef(nested.calc_id),'profit':FactRef.of(sample['profit_ytd_2026'])})
    inp=explain.build_explanation_input(ws,task.task_id)
    assert not {nested.calc_id,historical_fixture.calc_id}&{x['calc_id'] for x in inp.payload['calculations']}
    planned=report.plan(ws,task,'formal')
    assert cl.claim_id in [x['claim_id'] for x in planned.excluded]
    assert any('comparison_basis_unverified' in reason for x in planned.excluded if x['claim_id']==cl.claim_id for reason in x['reasons'])

def test_v4_upgrade_preserves_old_revision_and_does_not_infer_metadata(tmp_path):
    from finrisk.service import Workspace
    from finrisk.enums import UnitCode,PeriodType,Confirmation
    path=tmp_path/'legacy.db'
    with Workspace(path) as w:
        t=w.new_task(seed='old')
        d=w.add_document(t,file_sha256='a'*64,page_count=1)
        e=w.add_evidence(t,d,page=1,quote='legacy')
        k=w.fact_key(t,field_code='total_assets_yoy',period_start=date(2025,12,31),period_end=date(2025,12,31),period_type=PeriodType.INSTANT,unit_code=UnitCode.PCT)
        r=w.put_fact(t,k,value=Decimal('5.97'),doc=d,evidence=e,confirmation=Confirmation.CONFIRMED_HUMAN)
        h=r.revision_hash
        w.store.conn.execute('ALTER TABLE fact_revision DROP COLUMN comparison_json')
        w.store.conn.execute("UPDATE schema_meta SET value='4' WHERE key='version'")
    with Workspace(path) as w:
        r2=w.store.facts.effective(t.task_id,r.fact_id)
        assert w.store.schema_version=='6'
        assert r2.revision_id==r.revision_id and r2.revision_hash==h
        assert r2.confirmation==r.confirmation and r2.comparison is None
        assert gates.fact_semantic_reasons(w.store,r2)
