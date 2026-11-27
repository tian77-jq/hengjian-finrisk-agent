/* Customer conversations: requests and documents come from the backend. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const token = document.querySelector('meta[name="finrisk-token"]').content;
  const names = {auto:'自动',risk_review:'风险分析',invest_research:'投研',wealth_edu:'理财'};
  const routeSources = {explicit_user:'你指定的专家',model_plan:'模型选择的工具',
    model_hint:'意图模型判断',conversation_line:'沿用本会话业务线',tool_execution:'实际执行的工具',
    hint_below_threshold:'意图模型置信度不足',fallback:'本轮没有业务信号'};
  const styleNames = {professional:'专业',plain:'通俗',concise:'精简'};
  let current = null, selectedExpert = 'auto', view = {}, busy = false, visit = 0, boot = {};
  let requestedConversation = null;
  let previewUrl = null, lastRequest = null;
  async function api(path, body) {
    const response = await fetch(path, {method:body?'POST':'GET',
      headers:{'X-Finrisk-Token':token,...(body?{'Content-Type':'application/json'}:{})},
      body:body?JSON.stringify(body):undefined});
    const value = await response.json();
    if(!response.ok) throw Error(value.message || '暂时无法完成，请稍后重试');
    return value;
  }
  function node(tag, cls, text) {const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n;}
  function status(text) {$('composer-status').textContent=text;}
  function storeCurrent() {try{if(current)localStorage.setItem('hengjian-chat',current);else localStorage.removeItem('hengjian-chat');}catch{} }
  function syncBusy() { $('send-button').disabled=busy; $('attach-button').disabled=busy; $('file-input').disabled=busy;
    $('activity').hidden=!busy; $('send-button').textContent=busy?'处理中…':'发送 ↑'; }
  function conversationRow(conv) {
    const row=node('div','conversation-row');
    const button=node('button','conversation-item'+(conv.id===current?' active':''),conv.title||'新对话');
    button.onclick=()=>load(conv.id);
    button.ondblclick=event=>{event.preventDefault();startRename(conv,row,button);};
    button.title='双击重命名';
    const remove=node('button','row-action','×');
    remove.title='删除这段对话';
    remove.setAttribute('aria-label','删除对话 '+conv.title);
    remove.onclick=async()=>{
      // 二次确认在页面内完成，不使用系统弹窗：可被自动化与键盘操作复现。
      if(remove.dataset.state!=='armed') {
        remove.dataset.state='armed';remove.textContent='确认删除';remove.classList.add('armed');
        setTimeout(()=>{if(remove.dataset.state==='armed'){remove.dataset.state='idle';
          remove.textContent='×';remove.classList.remove('armed');}},5000);
        return;
      }
      remove.disabled=true;
      try {
        const data=await api('/api/chat/conversation/delete',{conversation_id:conv.id});
        if(current===conv.id){current=null;view={...data,messages:[],attachments:[],artifacts:data.artifacts||[]};storeCurrent();}
        else view={...view,conversations:data.conversations};
        render();await refreshAllDocs();
      }catch(error){status(error.message);remove.disabled=false;}
    };
    row.append(button,remove);
    return row;
  }
  function startRename(conv,row,button) {
    const input=node('input','rename-input');input.value=conv.title||'';input.maxLength=60;
    row.replaceChild(input,button);input.focus();input.select();
    let done=false;
    const commit=async()=>{
      if(done)return;done=true;
      const title=input.value.trim();
      if(!title||title===(conv.title||'')){render();return;}
      try {
        const data=await api('/api/chat/conversation',{conversation_id:conv.id,title});
        if(current===conv.id)view=data;else view={...view,conversations:data.conversations};
        render();
      }catch(error){status(error.message);render();}
    };
    input.onblur=commit;
    input.onkeydown=event=>{
      if(event.key==='Enter'){event.preventDefault();commit();}
      else if(event.key==='Escape'){event.preventDefault();done=true;render();}
    };
  }
  function renderList() {
    $('conversation-list').replaceChildren();
    for(const conv of view.conversations||[])$('conversation-list').append(conversationRow(conv));
  }
  function docButton(doc, cls='material-card') {
    const button=node('button',cls);button.append(node('b','',doc.title),node('small','','HTML · 工作资料，待核实'));
    button.onclick=()=>openDocument(doc); return button;
  }
  function renderBlocks(container, blocks) {
    function addText(element, parts) {
      for(const part of parts)element.append(part.strong?node('strong','',part.text):document.createTextNode(part.text));
      return element;
    }
    function row(cells, tag) {
      const element=node('tr');
      for(const cell of cells)element.append(addText(node(tag),cell));
      return element;
    }
    for(const block of blocks) {
      if(block.kind==='paragraph'||block.kind==='heading') {
        container.append(addText(node(block.kind==='heading'?'h2':'p'),block.text));
      } else if(block.kind==='list') {
        const list=node(block.ordered?'ol':'ul');
        for(const item of block.items) {
          const entry=addText(node('li'),item.text);
          if(block.ordered)entry.setAttribute('value',item.number);
          list.append(entry);
        }
        container.append(list);
      } else if(block.kind==='table') {
        const wrapper=node('div','table-scroll'), table=node('table'), head=node('thead'), body=node('tbody');
        head.append(row(block.header,'th'));
        for(const cells of block.rows)body.append(row(cells,'td'));
        table.append(head,body);wrapper.append(table);container.append(wrapper);
      }
    }
  }
  function renderActivity(box, presentation) {
    const acts = presentation.activity || [], route = presentation.route;
    if(!route && !acts.length) return;
    // 检索到的资料直接放在对话里（不折叠），因为用户下一步通常就是点开它。
    const found = [];
    for(const step of acts) for(const item of step.items||[]) if(item.url) found.push(item);
    if(found.length) {
      const panel = node('div','search-results');
      panel.append(node('b','','检索到的资料'));
      for(const item of found) {
        const link = node('a','search-item',item.title||item.url);
        link.href = item.url; link.target = '_blank'; link.rel = 'noopener noreferrer';
        panel.append(link);
      }
      panel.append(node('small','','公开网页是待核对资料，尚未确认报告身份、期间与内容支持。'));
      box.append(panel);
    }
    const details = node('details','activity-panel');
    details.append(node('summary','',acts.length ? '本次调用过程（'+acts.length+' 步）' : '本轮处理方式'));
    if(route) {
      details.append(node('p','activity-route','业务节点：'+(route.label||route.node)
        +' · 依据：'+(routeSources[route.source]||route.source||'未记录')
        +(route.clarification?.status === 'needed' ? ' · 待确认' : '')));
      if(route.conflict) {
        details.append(node('p','activity-warn','模型选择与意图模型不一致：'
          +route.conflict.plan_node+' / '+route.conflict.hint_node+'（按 '+route.conflict.resolved_by+' 处理）'));
      }
    }
    for(const step of acts) {
      details.append(node('p','activity-step','#'+step.seq+' '+step.skill+' · '+(step.status||'')
        +' · '+(step.ms||0)+' ms · '+(step.summary||'')
        +(step.replayed?' · 复用已有结果':'')));
    }
    box.append(details);
  }
  function render() {
    renderList();
    $('conversation-title').textContent=view.conversation?.title||'新对话';
    $('welcome').hidden=Boolean(view.messages?.length);
    $('messages').replaceChildren();
    for(const message of view.messages||[]) {
      const box=node('article','message '+message.role+(message.status==='failed'?' failed':''));
      if(message.role==='assistant')box.append(node('div','by','衡鉴'));
      if(message.presentation) {
        const content=node('div','answer-content');
        renderBlocks(content,message.presentation.blocks);
        box.append(content);
        if(message.presentation.sources.length) {
          const details=node('details','answer-sources');
          details.append(node('summary','','查看本次核对依据'));
          renderBlocks(details,message.presentation.sources);
          box.append(details);
        }
      } else {
        box.append(node('div','message-text',message.text));
      }
      for(const doc of view.artifacts||[])if(doc.message_id===message.id)box.append(docButton(doc,'doc-card'));
      if(message.presentation) renderActivity(box,message.presentation);
      for(const review of message.presentation?.risk_reviews||[]) {
        if(review.claims.length)box.append(riskReview(review,view.conversation.id));
      }
      $('messages').append(box);
    }
    $('attachment-chips').replaceChildren();
    for(const a of view.attachments||[]) $('attachment-chips').append(node('span','',a.name));
    renderMaterials();
    $('conversation-scroll').scrollTop=$('conversation-scroll').scrollHeight;
  }
  function renderMaterials() {
    const container=$('materials-content');container.replaceChildren();
    $('file-count').textContent=(view.attachments?.length||0)+(view.artifacts?.length||0);
    container.append(node('h3','','已添加的资料'));
    for(const a of view.attachments||[]) {
      const card=node('div','material-card',a.name), evidence=a.document_evidence;
      card.append(node('small','',a.coverage));
      if(evidence?.identity) {
        card.append(node('small','',evidence.identity.company+' · '+evidence.identity.period_end));
        const details=node('details','answer-sources');
        details.append(node('summary','','查看已读披露与缺口'));
        for(const field of evidence.fields) {
          const where=[field.table_title || (field.table_no ? '识别表 '+field.table_no : ''),
                       field.row_label,field.column_label,field.unit].filter(Boolean).join(' · ');
          details.append(node('p','',field.label+'：'+(field.status==='ok'
            ? field.raw_value_str+' · 第 '+field.page+' 页 · '+where : field.gaps.join('；'))));
        }
        for(const gap of evidence.gaps)details.append(node('p','',gap));
        card.append(details);
      } else if(evidence?.product_terms) {
        const terms=evidence.product_terms;
        card.append(node('small','','产品说明书 · 已读 '+terms.pages_scanned+'/'+terms.pages_total+' 页'));
      } else if(evidence?.gaps?.length) {
        card.append(node('small','',evidence.gaps.join('；')));
      }
      if(a.has_pdf) {
        const original=node('button','sample-button','打开原件'), cid=view.conversation.id;
        original.onclick=()=>openOriginal(cid,a.id);
        card.append(original);
      }
      const remove=node('button','text-button material-remove','移除这份资料');
      remove.onclick=async()=>{
        if(remove.dataset.state!=='armed') {
          remove.dataset.state='armed';remove.textContent='再点一次确认移除';
          setTimeout(()=>{if(remove.dataset.state==='armed'){remove.dataset.state='idle';
            remove.textContent='移除这份资料';}},5000);
          return;
        }
        remove.disabled=true;
        try {
          const data=await api('/api/chat/attachment/delete',
            {conversation_id:view.conversation.id,attachment_id:a.id});
          view=data;render();
        }catch(error){status(error.message);remove.disabled=false;}
      };
      card.append(remove);
      container.append(card);
    }
    if(!view.attachments?.length)container.append(node('p','empty-note','添加报告或产品材料后，可以围绕同一份资料继续提问。'));
    if(boot.samples?.length) {const button=node('button','sample-button','试用公开季报示例');button.disabled=busy;button.onclick=sample;container.append(button);}
    container.append(node('h3','','生成的资料'));
    for(const d of view.artifacts||[])container.append(docButton(d));
    if(!view.artifacts?.length)container.append(node('p','empty-note','告诉我“整理成一份文档”，完成后会出现在这里。'));
  }
  async function refreshAllDocs() {
    try{const all=await api('/api/chat/state');$('all-documents').replaceChildren();
      for(const d of all.artifacts||[])$('all-documents').append(docButton(d,'side-doc'));
      if(!all.artifacts?.length)$('all-documents').append(node('p','empty-note','还没有生成资料。'));}catch(e){status(e.message);}
  }
  async function load(cid) {const epoch=++visit;requestedConversation=cid;status('');try{const data=await api('/api/chat/state?conversation_id='+encodeURIComponent(cid));
    if(epoch!==visit)return;current=cid;view=data;storeCurrent();render();document.body.classList.remove('sidebar-open');}catch(e){if(epoch===visit)status(e.message);} }
  async function ensureConversation() {
    if(current)return current;
    const epoch=visit;const data=await api('/api/chat/new',{line:selectedExpert});
    if(epoch===visit){current=data.conversation.id;requestedConversation=current;view=data;storeCurrent();render();}return data.conversation.id;
  }
  function reset() {++visit;current=null;requestedConversation=null;selectedExpert='auto';view={...view,conversation:null,messages:[],attachments:[],artifacts:[]};
    $('message-input').value='';$('expert-chip').hidden=true;storeCurrent();status('');render();$('message-input').focus();document.body.classList.remove('sidebar-open');}
  function selectExpert(line) {selectedExpert=line;$('expert-chip').hidden=line==='auto';$('expert-chip').textContent='@'+names[line];$('mention-menu').hidden=true;$('message-input').focus();}
  async function send(event) {
    event.preventDefault();if(busy)return;
    let text=$('message-input').value.trim();if(!text)return;
    // Exact @ syntax is an explicit user selection, not a semantic keyword router.
    for(const [line,name] of Object.entries(names)) {const marker='@'+name;
      if(line!=='auto' && (text===marker || text.startsWith(marker+' ') || text.startsWith(marker+'\n'))) {selectExpert(line);text=text.slice(marker.length).trim();break;}}
    if(!text){status('写下你想让这位专家处理的问题。');return;}
    busy=true;syncBusy();status('');let cid;const epoch=visit,expert=selectedExpert;
    try {
      cid=await ensureConversation();
      if(epoch!==visit)return;
      $('message-input').value='';
      view.messages=[...(view.messages||[]),{role:'user',text,status:'ok'}];render();
      const rid=crypto.randomUUID();lastRequest={cid,text,rid};
      const data=await api('/api/chat/send',{conversation_id:cid,text,request_id:rid,expert});
      if(current===cid && epoch===visit){view=data;render();}
      else if(requestedConversation===cid){await load(cid);}
      lastRequest=null; await refreshAllDocs();
    } catch(e) {
      if(epoch===visit){status(e.message+'；输入已保留。');$('message-input').value=text;}
    } finally {busy=false;syncBusy();renderMaterials();}
  }
  async function sample() {
    if(busy)return;busy=true;syncBusy();status('正在读取公开季报…');
    try{const cid=await ensureConversation(),epoch=visit;const data=await api('/api/chat/sample',{conversation_id:cid,sample:0});
      if(current===cid&&visit===epoch){view=data;render();status('公开季报已添加，可以直接提问。');}}
    catch(e){status(e.message);}finally{busy=false;syncBusy();renderMaterials();}
  }
  async function fetchFile(path) {
    const response=await fetch(path,{headers:{'X-Finrisk-Token':token}});
    if(!response.ok)throw Error('文件不可读取，请核对原件或报告是否仍可用。');
    return URL.createObjectURL(await response.blob());
  }
  async function openOriginal(cid,aid,page) {
    const viewer=window.open('about:blank','_blank');
    if(!viewer){status('浏览器阻止了原件窗口。');return;}
    viewer.opener=null;
    try {
      const query=new URLSearchParams({conversation_id:cid,attachment_id:aid});
      const url=await fetchFile('/api/chat/original?'+query);
      viewer.location.href=url+(page?'#page='+encodeURIComponent(page):'');
      setTimeout(()=>URL.revokeObjectURL(url),300000);
    }catch(error){viewer.close();status(error.message);}
  }
  function riskReview(review,cid) {
    const panel=node('details','answer-sources'), progress=node('p',''), preview=node('div','');
    const task=encodeURIComponent(review.task_id);
    const controls=[];
    const ratings={pending:'待复核',accepted:'已确认',rejected:'已驳回',questioned:'待核实',stale:'待重新复核'};
    panel.append(node('summary','','逐条复核与导出'),node('p','','核对原文后可逐条确认或驳回。'));
    progress.setAttribute('role','status');
    for(const claim of review.claims) {
      const item=node('details','answer-sources');
      const state=node('small','','正在读取复核状态…');
      item.append(node('summary','',claim.text),state);
      for(const fact of claim.facts) {
        const evidence=fact.evidence;
        if(!evidence)continue;
        const position=Object.fromEntries((evidence.locator||'').split(';').filter(part=>part.includes('='))
                                          .map(part=>[part.split('=')[0],part.slice(part.indexOf('=')+1)]));
        const cell=position.table?'表 '+position.table+' / 第 '+position.row_no+' 行 / 第 '+position.col_no+' 列':'';
        const entry=node('p','',['第 '+evidence.page+' 页',evidence.section,cell,position.row,
                                 position.col,'原值 '+fact.raw_value_str].filter(Boolean).join(' · '));
        if(review.attachment_id) {
          const source=node('button','text-button','打开第 '+evidence.page+' 页');
          source.onclick=()=>openOriginal(cid,review.attachment_id,evidence.page);
          entry.append(source);
        }
        item.append(entry);
      }
      let decisionInFlight=false;
      const buttons=node('div','risk-actions');
      const choices=[];
      for(const [decision,label] of [['accept','确认此条'],['reject','驳回此条']]) {
        const button=node('button','text-button',label);
        button.disabled=true;
        button.onclick=async()=>{
          if(decisionInFlight)return;
          decisionInFlight=true;progress.textContent='';
          try {
            const saved=await api('/api/claim/review',{task_id:review.task_id,claim_id:claim.claim_id,
              decision,expect_version:review.task_version,expect_basis:claim.basis,idem_key:crypto.randomUUID()});
            state.textContent=ratings[saved.review_state]||'待复核';
            preview.replaceChildren();
          }catch(error){progress.textContent=error.message;}
          finally{decisionInFlight=false;}
        };
        choices.push(button);buttons.append(button);
      }
      item.append(buttons);
      controls.push({claim,state,choices});
      panel.append(item);
    }
    let reviewEpoch=0;
    panel.ontoggle=async()=>{
      const epoch=++reviewEpoch;
      if(!panel.open)return;
      for(const {choices} of controls)for(const choice of choices)choice.disabled=true;
      try {
        const current=await api('/api/task-view?task_id='+task);
        if(epoch!==reviewEpoch)return;
        const latest=new Map(current.claims.map(row=>[row.claim_id,row]));
        for(const {claim,state,choices} of controls) {
          const row=latest.get(claim.claim_id);
          const bound=row?.basis===claim.basis && current.task.version===review.task_version;
          state.textContent=bound?(ratings[row.review_state]||'待复核'):'依据已更新，请重新核对';
          for(const choice of choices)choice.disabled=!bound;
        }
      }catch(error){if(epoch===reviewEpoch)progress.textContent=error.message;}
    };
    const button=node('button','sample-button','预览可导出的报告');
    button.onclick=async()=>{
      preview.replaceChildren();progress.textContent='';
      try{
        const plan=await api('/api/export/preview?kind=formal&task_id='+task);
        preview.append(node('p','',plan.qualification==='drill'?'演练样例':'核验报告'));
        preview.append(node('p','','纳入 '+plan.included.length+' 条 · 排除 '+plan.excluded.length+' 条'));
        for(const item of plan.included)preview.append(node('p','',item.text));
        if(!plan.included.length)return;
        const publish=node('button','sample-button','导出这份预览');
        preview.append(publish);
        publish.onclick=async()=>{
          publish.disabled=true;
          try {
            const result=await api('/api/export',{task_id:review.task_id,kind:'formal',
              expect_digest:plan.digest,expect_version:plan.task_version});
            const query=new URLSearchParams({task_id:review.task_id,snapshot_id:result.snapshot_id,format:'md'});
            const url=await fetchFile('/api/report-file?'+query);
            const link=node('a','','下载已导出报告');
            link.href=url;link.download='财报核验报告.md';preview.append(link);
          }catch(error){progress.textContent=error.message;}
        };
      }catch(error){progress.textContent=error.message;}
    };
    panel.append(button,preview,progress);
    return panel;
  }
  $('file-input').onchange=async()=>{const file=$('file-input').files[0];if(!file||busy)return;
    const pdf=file.name.toLowerCase().endsWith('.pdf');
    if(file.size>(pdf?5000000:650000)){status('单个 PDF 最大 5 MB，其他附件最大 650 KB。');$('file-input').value='';return;}
    busy=true;syncBusy();status('正在读取资料…');
    try{const cid=await ensureConversation(),epoch=visit;
      const data=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onerror=()=>reject(Error('文件读取失败'));reader.onload=()=>resolve(reader.result.split(',')[1]);reader.readAsDataURL(file);});
      const result=await api('/api/chat/upload',{conversation_id:cid,name:file.name,data});
      if(current===cid&&visit===epoch){view=result;render();status('资料已添加，直接告诉我你想了解什么。');}}
    catch(e){status(e.message);}finally{busy=false;syncBusy();$('file-input').value='';renderMaterials();}};
  async function openDocument(doc) {
    $('preview-title').textContent=doc.title;$('preview-status').textContent='';
    const url='/document/'+encodeURIComponent(doc.id);$('preview-frame').src=url;
    $('preview-download').href=url;previewUrl=new URL(url,location.origin).href;
    if(!$('document-preview').open)$('document-preview').showModal();
  }
  $('close-preview').onclick=()=>{$('document-preview').close();$('preview-frame').src='about:blank';};
  $('copy-link').onclick=async()=>{try{await navigator.clipboard.writeText(previewUrl);$('preview-status').textContent='链接已复制；该地址在当前电脑的本地服务中打开。';}catch{$('preview-status').textContent=previewUrl;}};
  async function openSettings() {
    try {
      const cfg=await api('/api/settings'), box=$('style-options');
      box.replaceChildren();
      for(const option of cfg.options) {
        const label=node('label','style-option');
        const input=node('input');input.type='radio';input.name='answer-style';input.value=option.id;
        input.checked=option.id===cfg.answer_style;
        input.onchange=async()=>{
          try{const saved=await api('/api/settings',{style:option.id});
            $('settings-status').textContent='已保存：'+(styleNames[saved.answer_style]||saved.answer_style);}
          catch(error){$('settings-status').textContent=error.message;}
        };
        label.append(input,node('b','',styleNames[option.id]||option.id),node('small','',option.hint));
        box.append(label);
      }
      $('settings-status').textContent='';
      $('settings-dialog').showModal();
    }catch(error){status(error.message);}
  }
  $('open-settings').onclick=openSettings;
  $('close-settings').onclick=()=>$('settings-dialog').close();
  $('new-chat').onclick=reset;
  $('menu-toggle').onclick=()=>{if(innerWidth<=720)document.body.classList.toggle('sidebar-open');else $('sidebar').hidden=!$('sidebar').hidden;};
  $('files-toggle').onclick=()=>{$('materials').hidden=!$('materials').hidden;};$('close-files').onclick=()=>{$('materials').hidden=true;};
  $('show-chats').onclick=()=>{$('conversation-list').hidden=false;$('all-documents').hidden=true;$('show-chats').classList.add('active');$('show-docs').classList.remove('active');};
  $('show-docs').onclick=()=>{$('conversation-list').hidden=true;$('all-documents').hidden=false;$('show-docs').classList.add('active');$('show-chats').classList.remove('active');refreshAllDocs();};
  $('attach-button').onclick=()=>$('file-input').click();
  $('expert-button').onclick=()=>{$('mention-menu').hidden=!$('mention-menu').hidden;};
  document.querySelectorAll('[data-expert]').forEach(button=>{button.onclick=()=>{if($('message-input').value.endsWith('@'))$('message-input').value=$('message-input').value.slice(0,-1);selectExpert(button.dataset.expert);};});
  document.querySelectorAll('[data-example]').forEach(button=>{button.onclick=()=>{selectExpert(button.dataset.line);$('message-input').value=button.dataset.example;$('message-input').focus();};});
  $('message-input').oninput=()=>{$('mention-menu').hidden=!$('message-input').value.endsWith('@');};
  $('message-input').onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();$('composer').requestSubmit();}};
  $('composer').onsubmit=send;
  Promise.all([api('/api/bootstrap'),api('/api/chat/state')]).then(async([b,data])=>{boot=b;view=data;render();let saved=null;try{saved=localStorage.getItem('hengjian-chat');}catch{}
    if(saved && data.conversations.some(c=>c.id===saved))await load(saved);
    await refreshAllDocs();}).catch(e=>status('连接未就绪：'+e.message));
})();
