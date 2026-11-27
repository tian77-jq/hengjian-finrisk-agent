const fs=require('fs'),vm=require('vm'),assert=require('node:assert/strict');
class Node {
  constructor(tag='div'){this.tagName=tag;this.children=[];this.textContent='';this.value='';}
  append(...xs){this.children.push(...xs);}
  replaceChildren(...xs){this.children=xs;this.textContent='';}
  set innerHTML(x){throw new Error('untrusted HTML sink used');}
}
const source=fs.readFileSync(process.argv[2],'utf8');
async function setup(){
  const nodes=new Map(); const el=id=>{if(!nodes.has(id))nodes.set(id,new Node());return nodes.get(id);};
  const control={};
  const fetch=async (url, options)=>{
    if(url==='/api/websearch/status')return {ok:true,json:async()=>({enabled:false,credential_available:false})};
    if(url==='/api/bootstrap')return {ok:true,json:async()=>({tasks:[{task_id:'A',period_start:'2026-01-01',period_end:'2026-09-30'}]})};
    return new Promise((resolve,reject)=>Object.assign(control,{resolve,reject,url,options}));
  };
  const ctx=vm.createContext({document:{querySelector:()=>({content:'test-token'}),getElementById:el,createElement:tag=>new Node(tag)},fetch,crypto:require('crypto').webcrypto,URLSearchParams,console});
  vm.runInContext(source,ctx);await new Promise(r=>setImmediate(r));
  return {ctx,el,control};
}
async function main(){
  const cases=[];
  {
    const a=await setup();assert(a.el('task').children[0].textContent.includes('2026-01-01~2026-09-30'));
    cases.push('actual-task-period-shape');
  }
  {
    // EVAL-060：关闭态要讲清「为何关闭、如何开启」，且不得出现密钥字样
    const a=await setup();
    assert.equal(a.el('web-gate').hidden,false,'关闭时应显示开关说明');
    const title=a.el('gate-title').textContent;
    const reason=a.el('gate-reason').textContent;
    assert(title.includes('关闭'),'标题应说明当前关闭');
    assert(reason.includes('不会发出外网请求'),'应说明不发外网请求');
    assert(reason.includes('本地知识库'),'应说明本地检索不受影响');
    cases.push('gate-visible-when-disabled');
  }
  {
    const a=await setup();a.ctx.record={operation:'fetch',status:'ok',http_status:200,replayed:true,
      data:{title:'<script>attack()</script>',content:'<img onerror=attack()>原文'}};
    vm.runInContext('render(record,0)',a.ctx);
    assert(a.el('page').children.some(n=>n.tagName==='pre'&&n.textContent.includes('原文')));
    assert(a.el('request-status').textContent.includes('回读已有请求'));
    cases.push('history-fetch-content-and-safe-text');
  }
  {
    const a=await setup();a.el('query').value='公开公告';a.el('count').value='3';
    const running=a.el('search-form').onsubmit({preventDefault(){}});
    a.el('task').value='B';a.el('task').onchange();
    a.control.resolve({ok:true,json:async()=>({operation:'search',status:'ok',data:[{title:'OLD A'}]})});
    await running;assert.equal(a.el('results').children.length,0);
    assert(a.el('request-status').textContent.includes('范围已切换'));
    cases.push('late-success-after-scope-change');
  }
  {
    const a=await setup();a.el('query').value='公开公告';a.el('count').value='3';
    const running=a.el('search-form').onsubmit({preventDefault(){}});
    a.el('task').value='B';a.el('task').onchange();a.control.reject(new Error('OLD A FAILURE'));
    await running;assert(!a.el('request-status').textContent.includes('OLD A FAILURE'));
    cases.push('late-error-after-scope-change');
  }
  console.log(JSON.stringify({cases,passed:cases.length,test_double:true,network_calls:0}));
}
main().catch(e=>{console.error(e);process.exitCode=1});
