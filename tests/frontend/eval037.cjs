// Offline execution of the actual application handlers; no DOM/network drivers.
const fs = require('fs'), vm = require('vm'), assert = require('assert/strict');
const source = fs.readFileSync(process.argv[2], 'utf8');
async function setup() {
  const elements = {};
  const element = id => elements[id] ||= {value:'',textContent:'',hidden:true,disabled:false,checked:false,
    classList:{add(){},remove(){}},querySelector(){return {textContent:''}},querySelectorAll(){return []}};
  let init;
  const ctx = {console,crypto:{randomUUID:()=> 'test-id'},localStorage:{getItem:()=>null},
    window:{addEventListener:(_,fn)=>{init=fn},matchMedia:()=>({matches:false})},
    document:{addEventListener(){},documentElement:{dataset:{}},querySelector:()=>({content:'test-token'}),
      querySelectorAll:()=>[],getElementById:element}};
  vm.createContext(ctx);vm.runInContext(source,ctx);
  vm.runInContext(`reloadAll=async()=>{};syncScopeControls=()=>{};renderExplanations=async()=>{};
    renderTaskHead=()=>{};renderFacts=()=>{};renderClaims=()=>{};renderScopePicker=()=>{};
    renderReports=()=>{};renderPreview=()=>{};renderTasks=()=>{};
    skeletonRows=()=>{};skeletonDetail=()=>{};
    getJSON=async()=>({task:{version:0},basis_hash:'basis',registry_hash:'registry',view_digest:'view',
      facts:[],claims:[],reports:[]});`,ctx);
  await init();
  vm.runInContext(`state.taskId='A';state.loadedTaskId='A';state.loadEpoch=1;state.taskVisit=1;
    state.view={task:{version:0},basis_hash:'basis',registry_hash:'registry',view_digest:'view'};`,ctx);
  element('assistant-mode').value='daily';
  return {ctx,element};
}
function request(app) {
  let resolve,reject;
  app.ctx.pending = new Promise((a,b)=>{resolve=a;reject=b});
  vm.runInContext('postJSON=()=>pending;',app.ctx);
  const done=app.element('btn-assistant-run').onclick();
  return {resolve,reject,done};
}
async function run() {
  const cases=[];
  {
    const a=await setup(),r=request(a);
    await vm.runInContext("loadTask('A')",a.ctx);
    r.resolve({status:'generated',message:'COMPLETED',selected_role:'deepseek'});await r.done;
    assert.match(a.element('assistant-status').textContent,/COMPLETED/);
    assert.equal(a.element('btn-assistant-run').disabled,false);cases.push('same-task-refresh');
  }
  {
    const a=await setup(),r=request(a);
    a.ctx.cancelCalls=[];
    vm.runInContext("postJSON=async(path,body)=>{cancelCalls.push({path,body});return {status:'cancelled'};};",a.ctx);
    await vm.runInContext("loadTask('A')",a.ctx);
    assert.equal(a.element('btn-assistant-cancel').hidden,false);
    await a.element('btn-assistant-cancel').onclick();
    assert.equal(a.ctx.cancelCalls.length,1);
    assert.equal(a.ctx.cancelCalls[0].path,'/api/explain/cancel');
    assert.equal(a.ctx.cancelCalls[0].body.task_id,'A');
    assert.match(a.ctx.cancelCalls[0].body.request_id,/^REQ-WEB-/);
    r.resolve({status:'cancelled',message:'CANCELLED',selected_role:'deepseek'});await r.done;
    assert.match(a.element('assistant-status').textContent,/CANCELLED/);
    assert.equal(a.element('btn-assistant-run').disabled,false);
    cases.push('same-task-refresh-cancel');
  }
  {
    const a=await setup(),r=request(a);
    await vm.runInContext("loadTask('B')",a.ctx);
    const b=request(a);
    r.resolve({message:'OLD A'});await r.done;
    assert.equal(a.element('btn-assistant-run').disabled,true);
    assert(!a.element('assistant-status').textContent.includes('OLD A'));
    b.resolve({message:'NEW B'});await b.done;
    assert.match(a.element('assistant-status').textContent,/NEW B/);cases.push('cross-task-new-request');
  }
  {
    const a=await setup(),r=request(a);
    await vm.runInContext("loadTask('B')",a.ctx);await vm.runInContext("loadTask('A')",a.ctx);
    r.resolve({message:'OLD A'});await r.done;
    assert(!a.element('assistant-status').textContent.includes('OLD A'));cases.push('A-B-A-late');
  }
  {
    const a=await setup(),r=request(a);
    await vm.runInContext("loadTask('A')",a.ctx);vm.runInContext("state.view.basis_hash='new-basis'",a.ctx);
    r.resolve({message:'OLD BASIS'});await r.done;
    assert(!a.element('assistant-status').textContent.includes('OLD BASIS'));
    assert(!a.element('assistant-status').textContent.includes('正在等待'));cases.push('basis-changed');
  }
  {
    const a=await setup(),r=request(a);
    await vm.runInContext("loadTask('A')",a.ctx);r.reject(new Error('connection failed'));await r.done;
    assert(!a.element('assistant-status').textContent.includes('正在等待'));cases.push('failure-after-refresh');
  }
  {
    const a=await setup();a.ctx.packet={generation_status:'complete',raw_response:'<script>attack()</script>',
      verification:{status:'failed',findings:[]},sections:[{section_id:'S',field:'phenomenon',
      text:'<img src=x onerror=attack()>',verification_status:'failed'}]};
    const html=vm.runInContext('renderCompleteAnswer(packet)',a.ctx);
    assert(!html.includes('<script>'));assert(!html.includes('<img '));
    assert(html.includes('&lt;script&gt;'));assert(html.includes('未核验草稿'));cases.push('safe-complete-answer');
  }
  {
    const a=await setup();
    a.ctx.review={sources_by_item:{I:{evidence:[{evidence_id:'EV-1',page:12,
      quote:'原文',document_version:{variant_no:2,file_sha256:'abcdef0123456789'}}]}}};
    a.ctx.row={assertion_id:'ASR-1',primary_refs:['EV-1'],candidate_refs:[]};
    const html=vm.runInContext('assertionLayers(review,null,"I",row)',a.ctx);
    assert(!html.includes('[object Object]'));
    assert(html.includes('v2 / sha abcdef012345'));
    assert.equal(vm.runInContext('documentVersionText({})',a.ctx),'未记录');
    assert.equal(vm.runInContext('documentVersionText("legacy-v1")',a.ctx),'legacy-v1');
    cases.push('structured-source-version');
  }
  console.log(JSON.stringify({cases,passed:cases.length,test_double:true,network_calls:0}));
}
run().catch(e=>{console.error(e);process.exitCode=1});
