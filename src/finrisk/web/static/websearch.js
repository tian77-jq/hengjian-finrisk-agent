/* Search is explicit; no financial calculations or semantic qualification here. */
const token = document.querySelector('meta[name="finrisk-token"]').content;
const el = id => document.getElementById(id);
let viewEpoch = 0;
let busy = false;
async function api(path, body) {
  const response = await fetch(path, {method:body ? 'POST':'GET',
    headers:{'Content-Type':'application/json','X-Finrisk-Token':token},
    ...(body ? {body:JSON.stringify(body)} : {})});
  const value = await response.json();
  if (!response.ok) throw new Error(value.message || '请求被拒绝');
  return value;
}
function text(tag, value, className) {
  const node = document.createElement(tag); node.textContent = value ?? '';
  if (className) node.className = className; return node;
}
function receipt(value) {el('receipt').textContent=JSON.stringify(value,null,2);}
async function run(action) {
  if (busy) return; busy=true;el('search').disabled=true;el('history').disabled=true;
  const context={epoch:viewEpoch};
  try {await action(context);} catch(error) {if(context.epoch===viewEpoch) el('request-status').textContent=error.message;}
  finally {busy=false;el('search').disabled=false;el('history').disabled=false;}
}
function renderFetched(value) {
  el('page').replaceChildren(text('h2','抓取正文（未核验候选）'));
  el('page').append(text('p',`${value.status} · HTTP ${value.http_status ?? '未取得'} · ${value.message || ''}`));
  if(value.data) el('page').append(text('h3',value.data.title),text('pre',value.data.content));
  el('page').append(text('p','网页抓取不是 PDF 原件验证；公告 PDF 继续走来源缓存的字节、哈希与页数核对。','muted'));
}
function render(record, epoch) {
  receipt(record); el('results').replaceChildren();el('page').replaceChildren();
  el('request-status').textContent=`${record.operation} · ${record.status} · HTTP ${record.http_status ?? '未取得'} · ${record.test_double ? '测试替身':'产品通道'} · ${record.replayed ? '回读已有请求，未重发':'新请求'}\n${record.message || ''}`;
  if (record.operation === 'fetch') {renderFetched(record);return;}
  if (record.operation !== 'search') return;
  if (record.status==='empty') {el('results').append(text('p','未找到结果，不会回退到其他公司或其他期间。'));return;}
  for (const row of record.data || []) {
    const box=text('article','', 'card');box.append(text('span','候选 · 语义未核验','tag'),text('h3',row.title));
    box.append(text('p',`披露/网页日期：${row.date ?? '未知'} · 来源：${row.site_name ?? '未知'} · 检索时间：${record.created_at}`,'muted'));
    if (row.url_allowed) {const link=text('a',row.url);link.href=row.url;link.target='_blank';link.rel='noopener noreferrer';box.append(link);}
    else box.append(text('p','候选 URL 不允许访问；已禁用链接与抓取','error'));
    box.append(text('p',row.snippet),text('p',row.summary));
    box.append(text('p',`服务商排序分数 ${row.rerank_score} / 权威等级 ${row.authority}；这些不是本产品核验通过标志。`,'muted'));
    const button=text('button','抓取此网页正文（一次请求）');button.type='button';button.disabled=!row.url_allowed;
    button.onclick=()=>run(async()=>{
      if (epoch!==viewEpoch) return;
      button.disabled=true;
      try {
        const value=await api('/api/websearch/fetch',{request_id:crypto.randomUUID(),task_id:record.task_id,
          search_id:record.request_id,candidate_id:row.candidate_id});
        if(epoch!==viewEpoch) return;
        receipt(value);renderFetched(value);
      } finally {if(epoch===viewEpoch) button.disabled=!row.url_allowed;}
    });
    box.append(button);el('results').append(box);
  }
}
el('search-form').onsubmit=event=>{event.preventDefault();return run(async(context)=>{
  const epoch=++viewEpoch;context.epoch=epoch;el('request-status').textContent='正在检索；不会自动重试。';
  const value=await api('/api/websearch/search',{query:el('query').value,count:Number(el('count').value),
    task_id:el('task').value||null,request_id:crypto.randomUUID()});
  if(epoch===viewEpoch) render(value,epoch);
});};
el('task').onchange=()=>{viewEpoch++;el('results').replaceChildren();el('page').replaceChildren();el('receipt').textContent='';el('request-status').textContent='范围已切换；旧请求不会覆盖当前结果。';};
el('history').onclick=()=>run(async(context)=>{
  const epoch=++viewEpoch;context.epoch=epoch;
  const value=await api('/api/websearch/history?'+new URLSearchParams({task_id:el('task').value}));
  if(epoch!==viewEpoch) return;
  el('results').replaceChildren();el('page').replaceChildren();receipt(value);
  el('request-status').textContent=`本范围最近 ${value.records.length} 条记录；此动作未联网。`;
  for(const record of value.records){const button=text('button',`${record.created_at} · ${record.operation} · ${record.status}`);
    button.onclick=()=>{const current=++viewEpoch;render({...record,replayed:true},current);};el('results').append(button);}
});
Promise.all([api('/api/websearch/status'),api('/api/bootstrap')]).then(([status,boot])=>{
  el('connection').textContent=`官方搜索：${status.enabled?'已启用':'关闭'} · 凭据${status.credential_available?'可用':'未就绪'} · 不自动发起搜索`;
  // 开关可见性：关闭时把「为何关闭、如何开启」讲清楚；开启后收起说明，不误导。
  const gate=el('web-gate');
  if(status.enabled){gate.hidden=true;}
  else{
    gate.hidden=false;
    el('gate-title').textContent=status.credential_available
      ? '联网检索当前关闭（凭据已就绪，未启用出网）'
      : '联网检索当前关闭（凭据未就绪）';
    el('gate-reason').textContent=status.credential_available
      ? '凭据已就绪，但联网检索默认关闭：点「明确发起一次搜索」当前不会发出外网请求，本地知识库检索不受影响。'
      : '凭据未就绪且联网检索默认关闭：点「明确发起一次搜索」当前不会发出外网请求，本地知识库检索不受影响。';
  }
  for(const task of boot.tasks){const option=text('option',`${task.task_id} · ${task.period_start || ''}~${task.period_end || ''}`);option.value=task.task_id;el('task').append(option);}
}).catch(error=>{el('connection').textContent=error.message;});
