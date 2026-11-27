// Permanent regression for the EVAL-043 responsibility-layer fix:
// HTTP 451 upstream region unavailability must be explicitly readable in the
// workbench status bar, and must never be inferred from prose or a stale/forged
// reason_code on a non-451 response.
//
// Offline VM execution of the ACTUAL app.js handlers (test_double only, zero
// network). Kept as a separate suite so existing frontend suites and their
// assertion counts stay untouched.
"use strict";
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
  vm.createContext(ctx); vm.runInContext(source, ctx);
  vm.runInContext(`reloadAll=async()=>{};syncScopeControls=()=>{};renderExplanations=async()=>{};
    renderTaskHead=()=>{};renderFacts=()=>{};renderClaims=()=>{};renderScopePicker=()=>{};
    renderReports=()=>{};renderPreview=()=>{};renderTasks=()=>{};
    skeletonRows=()=>{};skeletonDetail=()=>{};
    getJSON=async()=>({task:{version:0},basis_hash:'basis',registry_hash:'registry',view_digest:'view',
      facts:[],claims:[],reports:[]});`, ctx);
  await init();
  vm.runInContext(`state.taskId='A';state.loadedTaskId='A';state.loadEpoch=1;state.taskVisit=1;
    state.view={task:{version:0},basis_hash:'basis',registry_hash:'registry',view_digest:'view'};`, ctx);
  element('assistant-mode').value = 'auto';
  return {ctx, element};
}

async function statusFor(payload) {
  const app = await setup();
  let resolve;
  app.ctx.pending = new Promise(a => { resolve = a; });
  vm.runInContext('postJSON=()=>pending;', app.ctx);
  const done = app.element('btn-assistant-run').onclick();
  resolve(payload);
  await done;
  return app.element('assistant-status').textContent;
}

const REGION = '上游地域限制（非模型判断错误／非本地网络故障）';
const diag = (httpStatus, extra = {}) => Object.assign({
  source: 'provider', status: 'upstream_error', http_status: httpStatus,
  model_identity: 'typesafe/jev/jev-1.14.0', request_id: 'REQ-TEST',
  test_double: true, safe_message: '自动理解服务本次不可用'
}, extra);
const receipt = d => ({ status: 'needs_clarification',
  message: '自动理解服务本次不可用', triage_diagnostic: d });

const cases = {
  '451-with-reason-code-renders-region-wording': async () => {
    const text = await statusFor(receipt(diag(451, {
      reason_code: 'upstream_region_unavailable',
      safe_message: '自动理解服务本次不可用；上游明确返回地域不可用（HTTP 451）'
    })));
    assert.ok(text.includes('HTTP 451'), text);
    assert.ok(text.includes(REGION), text);
  },
  '429-without-reason-code-does-not-claim-region': async () => {
    const text = await statusFor(receipt(diag(429, { status: 'rate_limited' })));
    assert.ok(text.includes('HTTP 429'), text);
    assert.ok(!text.includes('上游地域限制'), text);
  },
  'prose-only-451-does-not-claim-region': async () => {
    const text = await statusFor(receipt(diag(451, {
      safe_message: '上游明确返回地域不可用（HTTP 451），与凭据、额度无关'
    })));
    assert.ok(!text.includes('上游地域限制'), text);
  },
  'forged-reason-code-on-non-451-does-not-claim-region': async () => {
    const text = await statusFor(receipt(diag(429, {
      status: 'rate_limited', reason_code: 'upstream_region_unavailable'
    })));
    assert.ok(!text.includes('上游地域限制'), text);
  }
};

(async () => {
  const results = [];
  for (const [name, fn] of Object.entries(cases)) {
    try { await fn(); results.push({ name, passed: true }); }
    catch (e) { results.push({ name, passed: false, error: String(e) }); }
  }
  console.log(JSON.stringify({ test_double: true, real_network_calls: 0, results }, null, 2));
  if (!results.length || results.some(r => !r.passed)) process.exitCode = 1;
})().catch(e => { console.error(e); process.exitCode = 1; });
