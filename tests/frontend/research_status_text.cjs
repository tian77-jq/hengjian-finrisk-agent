// Permanent regression for the real-browser finding: an operation result object
// (e.g. /api/research/calculate) must not be printed as "[object Object]".
// Offline VM execution of the actual research.js handlers (test_double only).
"use strict";
const fs = require('fs'), vm = require('vm'), assert = require('assert/strict');
const source = fs.readFileSync(process.argv[2], 'utf8');
const tick = async () => { for (let i = 0; i < 30; i++) await Promise.resolve(); };
const DEFAULT = "操作完成；请核对结果与资格";

class Element {
  constructor(tag = 'div') { this.tagName = tag; this.children = []; this.textContent = ''; this.value = ''; this.disabled = false; this.checked = false; this.dataset = {}; }
  append(...children) { this.children.push(...children); }
  prepend(...children) { this.children.unshift(...children); }
  replaceChildren(...children) { this.children = children; this.textContent = ''; }
  get firstChild() { return this.children[0]; }
  querySelectorAll(query) { const all = this.children.flatMap(c => [c, ...(c.querySelectorAll?.('*') || [])]); return query === 'button' ? all.filter(c => c.tagName === 'button') : all; }
}

async function setup() {
  const elements = {}, calls = [];
  const el = id => elements[id] ||= new Element();
  const research = id => ({ task_id: id, task_version: 0, context: { question: 'question ' + id }, documents: [], comparisons: [] });
  const view = id => ({ task: { task_id: id, version: 0 }, claims: [], reports: [], registry_hash: 'r', basis_hash: 'b', view_digest: 'v' });
  let responder = (url, body) => {
    const id = new URL('http://localhost' + url).searchParams.get('task_id');
    if (url === '/api/bootstrap') return { workspace: { mode: 'drill' }, tasks: [{ task_id: 'A', task_type: 'invest_research' }] };
    if (url.startsWith('/api/research/view')) return research(id);
    if (url.startsWith('/api/task-view')) return view(id);
    if (url.startsWith('/api/explanations')) return [];
    if (url === '/api/research/calculate') return { task_id: 'A', calc_id: 'CALC-1', result: '8.0182%' };
    throw Error('Unexpected request ' + url);
  };
  const ctx = {
    console, URLSearchParams, crypto: { randomUUID: () => 'synthetic-id' }, location: { search: '' },
    document: { getElementById: el, querySelector: () => ({ content: 'synthetic-token' }), createElement: tag => new Element(tag) },
    fetch: async (url, options) => {
      const body = options.body ? JSON.parse(options.body) : null;
      calls.push({ url, body });
      const data = await responder(url, body);
      return { ok: true, json: async () => data };
    }
  };
  vm.createContext(ctx);
  vm.runInContext(source, ctx);
  await tick();
  const a = { ctx, el, calls, async load(id) { await vm.runInContext(`load(${JSON.stringify(id)})`, ctx); } };
  await a.load('A');
  return a;
}

const cases = {
  'calculate-object-result-does-not-leak-raw-object': async () => {
    const a = await setup();
    await a.el('calculate').onclick();
    const status = a.el('status').textContent;
    assert.ok(!status.includes('[object Object]'), 'status bar leaked raw object: ' + status);
    assert.equal(status, DEFAULT);
    assert.ok(a.calls.some(c => c.url === '/api/research/calculate'), 'real calculate handler not exercised');
  },
  'string-and-empty-messages-remain-readable': async () => {
    const a = await setup();
    await vm.runInContext('run(async()=>"自定义完成",false)', a.ctx);
    assert.equal(a.el('status').textContent, '自定义完成');
    await vm.runInContext('run(async()=>({message:"服务端说明"}),false)', a.ctx);
    assert.equal(a.el('status').textContent, '服务端说明');
    await vm.runInContext('run(async()=>undefined,false)', a.ctx);
    assert.equal(a.el('status').textContent, DEFAULT);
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
