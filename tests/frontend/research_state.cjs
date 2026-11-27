// Execute the actual research UI handlers with controlled DOM/fetch substitutes.
// These are offline state/transport tests, not a real browser or model acceptance.
const fs = require('fs'), vm = require('vm'), assert = require('assert/strict');
const source = fs.readFileSync(process.argv[2], 'utf8');
const tick = async () => { for (let i = 0; i < 30; i++) await Promise.resolve(); };
function deferred() { let resolve, reject; const promise = new Promise((a,b)=>{resolve=a;reject=b}); return {promise,resolve,reject}; }
async function setup() {
  class Element {
    constructor(tag='div') { this.tagName=tag;this.children=[];this.textContent='';this.value='';this.disabled=false;this.checked=false;this.dataset={}; }
    append(...children) { this.children.push(...children); }
    prepend(...children) { this.children.unshift(...children); }
    replaceChildren(...children) { this.children=children;this.textContent=''; }
    get firstChild() { return this.children[0]; }
    querySelectorAll(query) { const all=this.children.flatMap(c=>[c,...(c.querySelectorAll?.('*')||[])]);return query==='button'?all.filter(c=>c.tagName==='button'):all; }
  }
  const elements={}, calls=[];
  const el=id=>elements[id] ||= new Element();
  const research=id=>({task_id:id,task_version:0,context:{question:'question '+id},documents:[],comparisons:[]});
  const view=id=>({task:{task_id:id,version:0},claims:[],reports:[],registry_hash:'r',basis_hash:'b',view_digest:'v'});
  let responder=(url,body)=>{
    const id=new URL('http://localhost'+url).searchParams.get('task_id');
    if(url==='/api/bootstrap')return {workspace:{mode:'drill'},tasks:['A','B'].map(task_id=>({task_id,task_type:'invest_research'}))};
    if(url.startsWith('/api/research/view'))return research(id);
    if(url.startsWith('/api/task-view'))return view(id);
    if(url.startsWith('/api/explanations'))return [];
    throw Error('Unexpected request '+url);
  };
  const ctx={console,URLSearchParams,crypto:{randomUUID:()=> 'synthetic-id'},location:{search:''},
    document:{getElementById:el,querySelector:()=>({content:'synthetic-token'}),createElement:tag=>new Element(tag)},
    fetch:async(url,options)=>{const body=options.body?JSON.parse(options.body):null;calls.push({url,body});const data=await responder(url,body);return {ok:true,json:async()=>data};}};
  vm.createContext(ctx);vm.runInContext(source,ctx);await tick();
  const a={ctx,el,calls,research,view,setResponder(fn){const previous=responder;responder=(u,b)=>fn(u,b,previous);},async load(id){await vm.runInContext(`load(${JSON.stringify(id)})`,ctx);},
    async choose(id){el('tasks').value=id;const action=el('tasks').onchange();await tick();await action;}};
  await a.load('A');return a;
}
const cases={
  'deselect-clears-all-task-content':async()=>{
    const a=await setup();a.el('documents').append({textContent:'A private document'});a.el('answer').textContent='A answer';a.el('raw').textContent='A raw';a.el('partial').checked=true;
    await a.choose('');
    assert.equal(a.el('identity').textContent,'');assert.equal(a.el('answer').textContent,'');assert.equal(a.el('raw').textContent,'');
    assert.equal(a.el('documents').children.length,0);assert.equal(a.el('partial').checked,false);
    assert.equal(a.el('generate').disabled,true);
  },
  'failed-task-load-does-not-display-old-data':async()=>{
    const a=await setup();a.el('documents').append({textContent:'A private document'});
    a.setResponder(u=>{throw Error('connection failed')});await a.choose('B');
    assert.equal(a.el('documents').children.length,0);assert(!a.el('identity').textContent.includes('A'));
    assert.equal(a.el('generate').disabled,true);assert.match(a.el('status').textContent,/connection failed/);
  },
  'old-model-response-preserves-current-status':async()=>{
    const a=await setup(),pending=deferred();a.setResponder((u,b,next)=>{if(u==='/api/assistant/run')return pending.promise;if(u==='/api/research/view?task_id=B')throw Error('B failed to load');return next(u,b)});
    const old=a.el('generate').onclick();await tick();await a.choose('B');const status=a.el('status').textContent;
    pending.resolve({draft:{draft_id:'A-old',display_kind:'OLD',items:[]}});await old;
    assert.equal(a.el('status').textContent,status);assert.equal(a.el('answer').textContent,'');
  },
  'partial-consent-does-not-cross-drafts':async()=>{
    const a=await setup();a.el('partial').checked=true;
    vm.runInContext("renderDraft({draft_id:'NEW',display_kind:'partial',items:[]})",a.ctx);
    assert.equal(a.el('partial').checked,false);
  },
  'old-bootstrap-cannot-reset-current-selection':async()=>{
    const a=await setup(),pending=deferred();let blocked=false;
    a.setResponder((u,b,next)=>u==='/api/bootstrap'&&!blocked?(blocked=true,pending.promise):next(u,b));
    const old=vm.runInContext('taskList()',a.ctx);await a.choose('B');
    pending.resolve({workspace:{mode:'drill'},tasks:[{task_id:'A',task_type:'invest_research'}]});await old;
    assert.equal(a.el('tasks').value,'B');assert(a.el('tasks').children.some(o=>o.value==='B'));
  },
  'repeat-generation-does-not-duplicate-paid-dispatch':async()=>{
    const a=await setup(),pending=deferred();a.setResponder((u,b,next)=>u==='/api/assistant/run'?pending.promise:next(u,b));
    const first=a.el('generate').onclick();await tick();assert.equal(a.el('generate').disabled,true);
    const second=a.el('generate').onclick();await tick();pending.resolve({status:'disabled',message:'off'});await Promise.all([first,second]);
    assert.equal(a.calls.filter(c=>c.url==='/api/assistant/run').length,1);
  },
  'late-create-does-not-switch-back-from-user-selection':async()=>{
    const a=await setup(),pending=deferred();a.setResponder((u,b,next)=>u==='/api/research/create'?pending.promise:next(u,b));
    const old=a.el('create').onclick();await tick();await a.choose('B');pending.resolve({task_id:'CREATED'});await old;
    assert(a.el('identity').textContent.startsWith('B'));assert.equal(a.el('tasks').value,'B');
  },
  'success-path-still-renders-and-submits-bound-task':async()=>{
    const a=await setup();a.setResponder((u,b,next)=>u==='/api/assistant/run'?{draft:{draft_id:'D',display_kind:'partial',items:[{phenomenon:'<img onerror=attack()>',hypotheses:['待核实']}]}}:next(u,b));
    await a.el('generate').onclick();assert.match(a.el('answer').textContent,/<img onerror=attack\(\)>/);
    const sent=a.calls.find(c=>c.url==='/api/assistant/run');assert.equal(sent.body.task_id,'A');assert.equal(sent.body.view_binding.view_digest,'v');
    assert.equal(a.el('generate').disabled,false);assert.match(a.el('status').textContent,/完成/);
  },
};
(async()=>{const selected=process.argv[3];const results=[];for(const [name,fn]of Object.entries(cases)){if(selected&&selected!==name)continue;try{await fn();results.push({name,passed:true});}catch(e){results.push({name,passed:false,error:String(e)})}}
console.log(JSON.stringify({test_double:true,real_network_calls:0,results},null,2));if(!results.length||results.some(r=>!r.passed))process.exitCode=1;})().catch(e=>{console.error(e);process.exitCode=1});
