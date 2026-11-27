/* 本地工作台的唯一前端脚本。
 *
 * 三条规矩：
 * 1. 不在这里计算任何业务数字 —— 展示的数值全部来自接口（接口来自内核存储）；
 * 2. 每个写请求都带上"我看到的版本/依据/预览摘要"，服务端会再校验一次；
 * 3. 自然语言入口仅作只读任务分派；「生成解释草稿」仍是一个明确表单入口，真实模型调用
 *    只由产品后端按配置决定。前置条件不满足时后端不会发起付费调用，也不会用
 *    确定性模板冒充模型生成。
 */
const TOKEN = document.querySelector('meta[name="finrisk-token"]').content;
const $ = (id) => document.getElementById(id);
const state = {
  boot: null,
  taskId: null,
  task: null,
  facts: [],
  claims: [],
  factId: null,
  claimId: null,
  preview: null,
  explanations: [],
  explainId: null,
  // Phase 4I I2：手选范围只属于当前任务，切换任务即清空。
  scopeTaskId: null,
  scopeSelected: [],
};

const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => (
  { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

// 展示词汇不参与对象选择、计算或模型路由；未知代码保留供追溯。
const FIELD_LABELS = Object.freeze({revenue:'营业收入', revenue_yoy:'营业收入同比变动（披露）', ocf:'经营活动现金流量净额', net_profit_parent:'归属于母公司股东的净利润', net_profit_parent_deducted:'扣除非经常性损益后的归母净利润', basic_eps:'基本每股收益', total_assets:'资产总额', total_assets_yoy:'资产总额增减（披露值）'});
const METRIC_LABELS = Object.freeze({'M-OCF-PROFIT':'经营现金流与归母净利润对照','M-ASSET-GROWTH':'资产总额较上年末变动','M-REVENUE-YOY':'营业收入同比核对'});
const SPEC_LABELS = Object.freeze({'SPEC-001':'经营现金流与归母净利润之比','SPEC-002A':'非经常性损益差额','SPEC-002B':'非经常性损益占归母净利润比','SPEC-003':'增长率重算','SPEC-004':'同比一致性核对','SPEC-005':'上年同期反推估计（仅用于精度检查）'});
const UNIT_LABELS = Object.freeze({CNY_MM:'人民币百万元',CNY_PER_SHARE:'人民币元/股',PCT:'%',TIMES:'倍'});
const PERIOD_LABELS = Object.freeze({duration_ytd:'累计期间',duration_q:'单季期间',instant:'时点'});
const STATUS_LABELS = Object.freeze({applied:'计算完成',blocked:'计算受阻',not_supported:'暂不支持'});
const lookupLabel = (map, x, fallback) => Object.prototype.hasOwnProperty.call(map, x) ? map[x] : fallback;
const fieldLabel = (x) => lookupLabel(FIELD_LABELS, x, `未配置名称（${x ?? '未知'}）`);
const metricLabel = (x) => lookupLabel(METRIC_LABELS, x, `未配置名称（${x ?? '未知'}）`);
const specLabel = (x) => lookupLabel(SPEC_LABELS, x, `未配置名称（${x ?? '未知'}）`);
const unitLabel = (x) => lookupLabel(UNIT_LABELS, x, x || '单位未标注');
const periodLabel = (x) => lookupLabel(PERIOD_LABELS, x, x || '期间未标注');
const statusLabel = (x) => lookupLabel(STATUS_LABELS, x, x || '未知');
const qualificationLabel = (x) => lookupLabel({drill:'演练（非正式，drill）',formal:'正式核验报告（formal）',draft:'诊断草稿（非正式）'}, x, '资格未知 / 未获正式资格');
const reportKindLabel = (x) => lookupLabel({formal:'核验报告（formal）',draft:'诊断草稿（draft）'}, x, '未知类型');
function renderExportOptions() {
  const mode = state.boot?.workspace?.mode;
  const formal = $('export-kind').querySelector('option[value="formal"]');
  const draft = $('export-kind').querySelector('option[value="draft"]');
  formal.textContent = mode === 'drill' ? '演练核验报告（非正式）' : mode === 'normal' ? '正式核验报告（须通过当前复核）' : '核验报告（资格待确认）';
  draft.textContent = mode === 'drill' ? '演练诊断草稿（非正式）' : '诊断草稿（非正式）';
}

function toast(msg, kind = '') {
  const el = $('toast');
  el.textContent = msg;
  el.className = 'toast show ' + kind;
  clearTimeout(toast._t);
  toast._t = setTimeout(() => { el.className = 'toast ' + kind; }, 5200);
}

async function getJSON(url) {
  const res = await fetch(url, { headers: { 'Accept': 'application/json', 'X-Finrisk-Token': TOKEN } });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.message || data.error || res.statusText);
  return data;
}

async function openProtectedFile(url) {
  const target = window.open('about:blank', '_blank');
  if (!target) { toast('浏览器拦截了新标签页。请允许弹出窗口后再打开文件。', 'err'); return; }
  target.opener = null;
  try {
    const file = new URL(url, location.href);
    if (file.origin !== location.origin || !file.pathname.startsWith('/api/')) {
      throw new Error('文件地址与当前工作台不符');
    }
    const res = await fetch(file, {headers: {'X-Finrisk-Token': TOKEN}});
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const blob = URL.createObjectURL(await res.blob());
    target.location.replace(blob + file.hash);
    // Let the native viewer load the file before releasing its object URL.
    setTimeout(() => URL.revokeObjectURL(blob), 60000);
  } catch (e) {
    target.close();
    toast('无法打开文件：' + e.message, 'err');
  }
}

document.addEventListener('click', (event) => {
  const button = event.target.closest('button[data-protected-file]');
  if (button) openProtectedFile(button.dataset.protectedFile);
});

async function postJSON(url, body) {
  const res = await fetch(url, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-Finrisk-Token': TOKEN,
      'Accept': 'application/json',
    },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data.message || data.error || res.statusText);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

/* 写操作统一收口：409 表示"你看到的东西已经过期"，必须重新载入再让用户确认 */
async function write(url, body, okMsg) {
  if (state.importing || !state.view || state.loadedTaskId !== state.taskId) {
    toast('任务视图尚未就绪，请重新选择任务。', 'err');
    return null;
  }
  try {
    const data = await postJSON(url, body);
    toast(okMsg + '\n' + summarize(data), 'ok');
    state.preview = null;          // 任何写入都让旧预览作废，必须重新预览
    await reloadAll();
    return data;
  } catch (err) {
    const detail = err.data && err.data.message ? err.data.message : err.message;
    toast((err.status === 409 ? '已被拒绝（内容已变化）\n' : '操作失败\n') + detail, 'err');
    if (err.status === 409) await reloadAll();
    return null;
  }
}

function summarize(d) {
  if (!d) return '';
  if (d.replayed) return '同一请求重放，返回原事件 ' + d.review_id;
  if (d.invalidated_calcs) {
    return `失效计算 ${d.invalidated_calcs.length} 个，失效复核 ${d.stale_reviews.length} 条`;
  }
  if (d.review_id) return `事件 ${d.review_id} #${d.seq}（来源 ${d.source}）`;
  if (d.qualification) return `产物资格 ${d.qualification}，纳入 ${d.included} 条`;
  return '';
}

/* ------------------------------------------------------------------ 顶部 */
function renderBadges() {
  const w = state.boot.workspace;
  const pills = [
    `<span class="pill ${w.mode === 'drill' ? 'drill' : 'normal'}">${esc(w.label)}（${esc(w.mode)}）</span>`,
    `<span class="pill">模型状态以本次调用结果为准</span>`,
    `<span class="pill">来源与证据</span>`,
  ];
  $('badges').innerHTML = pills.join('');
  renderExportOptions();
}

/* ------------------------------------------------------------------ 任务区 */
function renderTasks() {
  const box = $('task-list');
  if (!state.boot.tasks.length) {
    box.innerHTML = '<p class="hint">还没有任务。用下方按钮导入本地样例。</p>';
    return;
  }
  box.innerHTML = state.boot.tasks.map((t) => `
    <div class="task-item ${t.task_id === state.taskId ? 'active' : ''}" data-task="${esc(t.task_id)}">
      <div>${esc(t.listing)} · ${esc(t.report_type)}</div>
      <div class="tid">${esc(t.task_id)} · v${t.version}</div>
      <div class="hint">结论 ${t.claims.total} 条，可发布 ${t.claims.publishable} 条</div>
    </div>`).join('');
  box.querySelectorAll('.task-item').forEach((el) => {
    el.onclick = () => selectTask(el.dataset.task);
  });
}

function renderImport() {
  const box = $('import-box');
  const samples = state.boot.samples || [];
  if (!samples.length) {
    box.innerHTML = '<p class="hint">启动时没有登记样例路径，无法导入。</p>';
    return;
  }
  box.innerHTML = samples.map((s) => `
    <button class="ghost" data-sample="${s.index}" ${s.available && state.importCheck?.index == null ? '' : 'disabled'}>
      导入样例：${esc(s.label)}（${esc(s.period)}）
    </button>`).join('');
  box.querySelectorAll('button[data-sample]').forEach((el) => {
    el.onclick = async () => {
      if (state.importing) return;
      state.importing = true;
      el.disabled = true;
      const index = Number(el.dataset.sample);
      try {
        const imported = await postJSON('/api/import', { sample: index });
        if (!imported.task_id) throw new Error('未收到有效的导入回执');
        state.importCheck = null;
        state.preview = null;
        await openImportedTask(imported.task_id, '导入完成（只产待复核草稿）');
      } catch (err) {
        if (err.status >= 400 && err.status < 500) {
          toast('导入被拒绝：' + err.message, 'err');
        } else {
          await checkSampleImport(index);
        }
      } finally {
        state.importing = false;
        el.disabled = false;
      }
    };
  });
  if (state.importCheck) {
    const { index, message } = state.importCheck;
    box.insertAdjacentHTML('beforeend', `<p role="status">${esc(message)}</p>`
      + (index === null ? '' : '<button id="check-import-status" type="button">查询导入状态</button>'));
    const button = $('check-import-status');
    if (button) button.onclick = async () => {
      if (state.importing) return;
      state.importing = true;
      button.disabled = true;
      try {
        await checkSampleImport(index);
      } finally {
        state.importing = false;
      }
    };
  }
}

async function checkSampleImport(index) {
  toast('导入回执未收到，正在查询登记状态。');
  let receipt;
  try {
    receipt = await getJSON('/api/import-status?sample=' + encodeURIComponent(index));
  } catch (err) {
    receipt = null;
  }
  if (receipt?.registered && receipt.task_id) {
    state.importCheck = null;
    state.preview = null;
    renderImport();
    await openImportedTask(receipt.task_id, '导入回执未收到，已查到登记样例并打开任务');
    return;
  }
  state.importCheck = receipt?.registered === false
    ? { index: null, message: '导入回执未收到，暂未查到已登记样例。你可以手动再次导入。' }
    : { index, message: '导入回执未收到，暂无法确认结果。请先查询导入状态。' };
  renderImport();
}

async function openImportedTask(taskId, successMessage) {
  try {
    await reloadAll(taskId);
    toast(successMessage, 'ok');
  } catch (err) {
    // POST 已提交。重试只读已导入任务，且废弃旧页面的范围和预览。
    state.loadEpoch = (state.loadEpoch || 0) + 1;
    state.taskId = taskId;
    state.loadedTaskId = null;
    state.view = null;
    state.preview = null;
    state.task = null;
    state.facts = [];
    state.claims = [];
    state.explanations = [];
    state.factId = null;
    state.claimId = null;
    state.explainId = null;
    state.scopeTaskId = null;
    state.scopeSelected = [];
    renderTasks();
    renderTaskHead();
    renderFacts();
    renderClaims();
    renderScopePicker();
    renderReports([]);
    renderPreview(null);
    $('explanations-table').innerHTML = '';
    for (const id of ['fact-detail', 'claim-detail', 'explain-detail']) {
      $(id).className = 'detail empty';
      $(id).textContent = '任务视图加载失败';
    }
    const message = '导入已记录，任务视图加载失败。';
    $('assistant-status').textContent = message;
    $('task-head').innerHTML = '<h1>任务视图加载失败</h1><p>' + message + '</p>'
      + '<button id="retry-import-view" type="button">重试加载任务</button>';
    $('retry-import-view').onclick = async () => {
      if (state.importing) return;
      state.importing = true;
      $('retry-import-view').disabled = true;
      try {
        await openImportedTask(taskId, '已加载导入的任务');
      } finally {
        state.importing = false;
      }
    };
    toast(message, 'err');
  }
}

function renderTaskTypes() {
  // 场景在前、产品名在后：客户先认「我要办什么事」，再认这是什么功能。
  // 任务代码（risk_review 等）不外露，界面只讲人话。
  const here = location.pathname.replace(/\/index\.html$/, '/');
  $('task-types').innerHTML = state.boot.capability.task_types.map((t) => {
    const isHere = Boolean(t.available && t.entry && t.entry === here);
    const body = `
      <div class="tt-scene">${esc(t.question)}</div>
      <div class="tt-name">${esc(t.name)}<span class="tt-aud">${esc(t.audience || '')}</span></div>
      <div class="tt-note">${esc(t.note)}</div>`;
    if (t.available && t.entry && !isHere) {
      return `<a class="task-type available" href="${esc(t.entry)}">${body}`
        + `<span class="tt-go">进入 →</span></a>`;
    }
    const flag = isHere ? '<span class="tt-flag here">你在这里</span>'
      : (t.available ? '' : '<span class="tt-flag off">未开放</span>');
    return `<div class="task-type ${t.available ? 'available' : ''}">${body}${flag}</div>`;
  }).join('');
}

function renderCapability() {
  $('capability').textContent = '原文、计算与复核分别展示；模型状态以本次结果为准。';
}

function calcResultPeriod(calc) {
  const p = calc.result_period;
  return p ? (p.start === p.end ? p.start : p.start + ' 至 ' + p.end) : '未核验';
}

function renderCalculationList() {
  const rows = state.view?.calculations || [];
  $('calculations-list').innerHTML = rows.map((c) => `<details class="box">
    <summary>${esc(specLabel(c.spec))}（${esc(c.spec)}） · ${esc(statusLabel(c.status))}${c.invalidated ? ' · 已失效' : ''}${c.historical ? ' · 历史' : ''} · <span class="num">${esc(c.result ?? '无结果')} ${esc(unitLabel(c.unit))}</span></summary>
    <p>${esc(c.formula)} · 精度 ${esc(c.precision)} · ${esc(c.calc_id)}</p>
    <p>结果所属期间：${esc(calcResultPeriod(c))}</p>
    <ul>${c.inputs.map((i) => `<li>${esc(i.role)} ← ${esc(i.ref_id)} r${esc(i.revision_no)}：${esc(i.value)} ${esc(i.unit)} · ${esc(i.period.join(' / '))}</li>`).join('')}</ul>
  </details>`).join('') || '<p class="hint">没有计算记录</p>';
  $('gate-records').innerHTML = (state.view?.gate_records || []).map((g) =>
    `<li><strong>${esc(g.id)}</strong> · 未提供独立执行记录：${esc(g.note)}</li>`).join('');
}

function renderTaskHead() {
  const t = state.task;
  const steps = [
    ['N1', '任务', t ? '已建任务' : '未选择'],
    ['N2', '来源', t ? `已登记 ${(t.documents || []).length} 份文件` : '未选择'],
    ['N3', '质检', t ? `${state.facts.length} 条事实，逐项看标记` : '未选择'], ['N4', '计算', t ? `${(state.view?.calculations || []).length} 条计算记录` : '未选择'],
    ['N5', '解释', '查看草稿状态'], ['N6', '核验', '查看证据与缺口'],
    ['N7', '复核', '查看复核与导出'],
  ];
  $('workflow-steps').innerHTML = steps.map(([id, title, note]) =>
    `<div class="workflow-step"><span>${id}</span><strong>${title}</strong><small>${esc(note)}</small></div>`).join('');
  renderCalculationList();
  if (!t) {
    $('task-head').innerHTML = '<h1>没有打开的任务</h1>'
      + '<p class="hint">先在左侧导入样例，或选择一个任务。</p>';
    return;
  }
  const doc = (t.documents || [])[0] || {};
  const rows = [
    ['公司 / 代码', `${t.issuer} / ${t.listing}`],
    ['报告期', `${t.period}（${t.report_type}）`],
    ['任务版本', `v${t.version}`],
    ['数据基准日', t.data_asof],
    ['文档状态', `${doc.parse_status || '未提供'} · 文件版本 ${doc.variant ?? '未知'}`],
    ['工作区', `${t.workspace_mode}（来源 ${t.workspace_mode_origin}）`],
    ['结论 / 复核', `${t.claims.total} 条结论，可发布 ${t.claims.publishable}，`
      + `待复核 ${t.claims.pending}，失效 ${t.claims.stale}；复核事件 ${t.reviews.total} 条`],
  ];
  $('task-head').innerHTML = `<h1>${esc(t.listing)} ${esc(t.report_type)} 核验任务</h1>
    <div class="meta-grid">${rows.map(([k, v]) => `
      <div><span class="k">${esc(k)}</span><span class="v">${esc(v)}</span></div>`).join('')}</div><details><summary>技术与追溯信息</summary><p>任务 ${esc(t.task_id)} · 文档 ${esc(doc.doc_id || '未知')}</p><p>文件 SHA-256 ${esc(doc.sha256 || '未知')}</p></details>`;
}

/* ------------------------------------------------------------------ 事实 */
function confTag(conf) {
  const map = {
    confirmed_human: ['ok', '人工确认'],
    confirmed_rule: ['warn', '规则确认'],
    unconfirmed: ['', '未确认'],
    rejected: ['bad', '已拒绝'],
  };
  const [cls, label] = map[conf] || ['', conf || '-'];
  return `<span class="tag ${cls}">${esc(label)}</span>`;
}

function renderFacts() {
  const t = $('facts-table');
  if (!state.facts.length) { t.innerHTML = '<tbody><tr><td class="hint">没有事实</td></tr></tbody>'; return; }
  t.innerHTML = `<thead><tr>
      <th>字段</th><th>期间</th><th>当前值</th><th>单位</th><th>确认</th><th>证据</th><th>标记</th>
    </tr></thead><tbody>${state.facts.map((f) => `
      <tr data-fact="${esc(f.fact_id)}" class="${f.fact_id === state.factId ? 'selected' : ''}">
        <td>${esc(fieldLabel(f.field_code))}<div class="hint">r${f.current_revision ?? '-'} · ${esc(f.origin || '-')}</div></td>
        <td>${esc(periodLabel(f.period.type))}<div class="hint">${esc(factPeriodText(f))}</div></td>
        <td class="num">${esc(f.current_value ?? '（缺）')}</td>
        <td>${esc(unitLabel(f.unit))}</td>
        <td>${confTag(f.current_confirmation || f.current_status)}</td>
        <td>${f.evidence ? 'p' + esc(f.evidence.page) : '<span class="tag warn">无</span>'}</td>
        <td>${[...(f.flags || []), ...(f.publish_reasons || []).filter(x => x.startsWith("comparison_"))].map((x) => `<span class="tag warn">${esc(x)}</span>`).join(' ') || '-'}</td>
      </tr>`).join('')}</tbody>`;
  t.querySelectorAll('tr[data-fact]').forEach((el) => {
    el.tabIndex = 0;
    const open = async () => { await showFact(el.dataset.fact); revealDetail('fact-detail'); };
    el.onclick = open;
    el.onkeydown = (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); } };
  });
}

function revealDetail(id) {
  if (!window.matchMedia('(max-width: 1250px)').matches) return;
  const box = $(id);
  box.tabIndex = -1;
  box.scrollIntoView({block: 'start', behavior: 'auto'});
  box.focus({preventScroll: true});
}

/* 动效钩子：详情内容更新时轻量浮现。尊重系统"减少动态效果"设置。 */
function popIn(el) {
  if (!el || !el.animate) return;
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  el.animate([{opacity: .3, transform: 'translateY(6px)'},
              {opacity: 1, transform: 'translateY(0)'}],
             {duration: 240, easing: 'cubic-bezier(.2,.7,.3,1)'});
}

/* 骨架屏：数据到达前给表格和详情占位，避免整块空白。 */
function skeletonRows(el, rows = 5) {
  if (!el) return;
  const tr = '<tr>' + '<td><span class="skl"></span></td>'
    + '<td><span class="skl w60"></span></td>'
    + '<td><span class="skl w40"></span></td></tr>';
  el.innerHTML = '<tbody>' + tr.repeat(rows) + '</tbody>';
}
function skeletonDetail(el, text) {
  if (!el) return;
  el.className = 'detail';
  el.innerHTML = '<div class="skl-line">' + text + '</div>'
    + '<span class="skl w80"></span><span class="skl w60"></span>'
    + '<span class="skl w70"></span>';
}

/* C2-02：renderFacts() 会整体替换 tbody 的 <tr>，键盘 Enter 打开详情时
   焦点节点被移除并落回 body。仅在「本次由事实行键盘激活」时把焦点还给
   同一 fact 的新行；鼠标从其它控件点开详情时不抢焦点。
   窄屏 revealDetail() 在此之后仍会把焦点移到详情面板。 */
function restoreRowFocus(selector, attr, id) {
  // 调用方必须在重绘之前判定焦点来源；此处 activeElement 已是 body，
  // 不能再次以它作为是否恢复的依据。
  const rows = document.querySelectorAll(selector);
  for (const row of rows) {
    if (row.dataset[attr] === id) { row.focus({preventScroll: true}); return true; }
  }
  return false;
}

async function showFact(factId) {
  const fromRow = document.activeElement;
  const keyboardRow = !!(fromRow && fromRow.matches
    && fromRow.matches('tr[data-fact]'));
  const focusedId = keyboardRow ? fromRow.dataset.fact : null;
  state.factId = factId;
  renderFacts();
  if (keyboardRow) restoreRowFocus('tr[data-fact]', 'fact', focusedId || factId);
  const f = state.facts.find((x) => x.fact_id === factId);
  const box = $('fact-detail');
  box.classList.remove('empty');
  const ev = f.evidence || {};
  const pdfUrl = ev.doc_id && ev.page
    ? `/api/document/${encodeURIComponent(ev.doc_id)}/file?task_id=${encodeURIComponent(state.taskId)}#page=${encodeURIComponent(ev.page)}`
    : '';
  const pub = (f.publish_reasons || []).map((r) => `<li>${esc(r)}</li>`).join('');
  box.innerHTML = `
    <h4>${esc(fieldLabel(f.field_code))} · ${esc(periodLabel(f.period.type))}</h4>
    <div class="kv">
      <div class="k">当前值</div><div class="v num">${esc(f.current_value ?? '（缺）')} ${esc(unitLabel(f.unit))}</div>
      <div class="k">原文值</div><div class="v num">${esc(f.raw_value_str ?? '-')}</div>
      <div class="k">期间 / 比较关系</div><div class="v">${esc(factPeriodText(f))}</div>
      <div class="k">主体 / 口径</div><div class="v">${esc(f.entity_id)} / ${esc(f.basis)} / ${esc(f.adjustment)}</div>
      <div class="k">当前修订</div><div class="v">r${f.current_revision ?? '-'} · ${esc(f.origin || '-')} · ${esc(f.current_status || '-')}</div>
      <div class="k">事实层检查（结论须另行复核）</div><div class="v">${pub ? '<span class="tag bad">否</span><ul>' + pub + '</ul>'
        : '<span class="tag ok">是</span>'}</div>
    </div>
    <h4>原文片段</h4>
    ${ev.quote ? `<div class="quote">${esc(ev.quote)}</div>
      <div class="hint">第 ${esc(ev.page)} 页 · ${esc(ev.section || '')} · ${esc(ev.locator || '')}
      · 证据 ${esc(ev.evidence_id)}</div>` : '<p class="hint">没有定位到证据</p>'}
    ${pdfUrl ? `<p><button type="button" class="secondary" data-protected-file="${esc(pdfUrl)}">打开原 PDF · 第 ${esc(ev.page)} 页</button></p>` : ''}
    <h4>修订历史</h4>
    <div class="table-wrap"><table><thead><tr><th>r</th><th>来源</th><th>值</th><th>原文</th><th>状态</th><th>说明</th></tr></thead>
      <tbody>${(f.history || []).map((h) => `<tr>
        <td>r${h.revision_no}</td><td>${esc(h.origin)}</td><td class="num">${esc(h.value ?? '-')}</td>
        <td class="num">${esc(h.raw ?? '-')}</td><td>${esc(h.status)}/${esc(h.confirmation)}</td>
        <td>${esc(h.note || '')}${(h.flags || []).map((x) =>
          ` <span class="tag warn">${esc(x)}</span>`).join('')}</td></tr>`).join('')}</tbody></table></div>
    ${f.assumptions && f.assumptions.length ? `<h4>分析假设（不参与正式导出）</h4>
      <ul>${f.assumptions.map((a) => `<li>${esc(a.base_value)} → ${esc(a.assumed_value)}：
        ${esc(a.reason)}（${esc(a.author || '')}）</li>`).join('')}</ul>` : ''}
    ${f.candidates && f.candidates.length ? `<h4>待处理候选（重复导入的差异）</h4>
      <ul>${f.candidates.map((c) => `<li>${esc(c.value)}：${esc(c.reason)}</li>`).join('')}</ul>` : ''}
    <div class="form">
      <label>① 确认（只表示"这条事实可用"，不等于结论复核）</label>
      <div class="actions">
        <button data-act="confirm">确认这条事实</button>
      </div>
      <label>② 修改（保留原文，追加新修订；改动会让下游失效）</label>
      <input id="revise-value" placeholder="新数值，例如 90000">
      <select id="revise-kind">
        <option value="correction">修正解析错误（应仍忠于原文）</option>
        <option value="assumption">分析假设（不改披露事实，不进正式导出）</option>
        <option value="override">其他人工覆盖（明确标为非原文值）</option>
      </select>
      <textarea id="revise-reason" placeholder="依据/原因（必填）"></textarea>
      <div class="actions"><button data-act="revise">提交修改</button></div>
      <label>③ 拒绝（不删除，保留理由；依赖它的结论失效）</label>
      <textarea id="reject-reason" placeholder="拒绝理由（必填）"></textarea>
      <div class="actions"><button class="danger" data-act="reject">拒绝这条事实</button></div>
      <p class="hint">提交时携带当前任务版本 v${state.task.version}；若已被他人改动，服务端会拒绝。</p>
    </div>`;

  box.querySelector('[data-act="confirm"]').onclick = () => write('/api/fact/confirm', {
    task_id: state.taskId, fact_id: f.fact_id, revision_no: f.current_revision,
    expect_version: state.task.version,
  }, '已确认事实');
  box.querySelector('[data-act="revise"]').onclick = () => {
    const value = box.querySelector('#revise-value').value.trim();
    if (!value) { toast('请填写新数值', 'err'); return; }
    write('/api/fact/revise', {
      task_id: state.taskId, fact_id: f.fact_id, revision_no: f.current_revision,
      expect_version: state.task.version, value,
      kind: box.querySelector('#revise-kind').value,
      reason: box.querySelector('#revise-reason').value.trim(),
    }, '已提交人工修改');
  };
  box.querySelector('[data-act="reject"]').onclick = () => {
    const reason = box.querySelector('#reject-reason').value.trim();
    if (!reason) { toast('拒绝必须写理由', 'err'); return; }
    write('/api/fact/reject', {
      task_id: state.taskId, fact_id: f.fact_id, revision_no: f.current_revision,
      expect_version: state.task.version, reason,
    }, '已拒绝该事实');
  };
  popIn(box);
}

/* ------------------------------------------------------------------ 结论 */
function stateTag(st) {
  const map = { accepted: ['ok', '已接受'], pending: ['warn', '待复核'],
    stale: ['bad', '复核失效'], rejected: ['bad', '已驳回'],
    questioned: ['warn', '存疑'] };
  const [cls, label] = map[st] || ['', st];
  return `<span class="tag ${cls}">${esc(label)}</span>`;
}

function renderClaims() {
  const t = $('claims-table');
  if (!state.claims.length) { t.innerHTML = '<tbody><tr><td class="hint">没有结论</td></tr></tbody>'; return; }
  t.innerHTML = `<thead><tr><th>指标</th><th>结论</th><th>状态</th><th>门禁</th></tr></thead>
    <tbody>${state.claims.map((c) => `
      <tr data-claim="${esc(c.claim_id)}" class="${c.claim_id === state.claimId ? 'selected' : ''}">
        <td>${esc(metricLabel(c.metric_code))}<div class="hint">${esc(c.claim_id)}</div></td>
        <td>${esc(c.text)}</td>
        <td>${stateTag(c.review_state)}</td>
        <td>${(c.publish_reasons || []).length
          ? `<span class="tag bad">${esc(c.publish_reasons[0])}</span>`
          : '<span class="tag ok">可发布</span>'}</td>
      </tr>`).join('')}</tbody>`;
  t.querySelectorAll('tr[data-claim]').forEach((el) => {
    el.tabIndex = 0;
    const open = () => { showClaim(el.dataset.claim); revealDetail('claim-detail'); };
    el.onclick = open;
    el.onkeydown = (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); open(); } };
  });
}

function showClaim(claimId) {
  const fromRow = document.activeElement;
  const keyboardRow = !!(fromRow && fromRow.matches
    && fromRow.matches('tr[data-claim]'));
  const focusedId = keyboardRow ? fromRow.dataset.claim : null;
  state.claimId = claimId;
  renderClaims();
  if (keyboardRow) restoreRowFocus('tr[data-claim]', 'claim', focusedId || claimId);
  const c = state.claims.find((x) => x.claim_id === claimId);
  const box = $('claim-detail');
  box.classList.remove('empty');
  const calcs = (c.calculations || []).map((k) => `
    <div class="box">
      <div><strong>${esc(specLabel(k.spec))}（${esc(k.spec)}）</strong> ${esc(k.formula || '')}
        ${k.invalidated ? '<span class="tag bad">已失效</span>' : ''}</div>
      <div class="num">结果 ${esc(k.result ?? '（无）')} ${esc(unitLabel(k.unit))}
        · 状态 ${esc(statusLabel(k.status))} · 精度 ${esc(k.precision ?? '-')}</div>
      <div>结果所属期间：${esc(calcResultPeriod(k))}</div>
      <div class="hint">${esc(k.calc_id)}${k.tolerance ? ' · 容差 ' + esc(JSON.stringify(k.tolerance)) : ''}</div>
      <ul>${(k.inputs || []).map((i) => `<li>${esc(i.role)} ← ${esc(i.kind)} ${esc(i.ref_id)}
        r${esc(i.revision_no)} = <span class="num">${esc(i.value)}</span> ${esc(i.unit)}
        （${esc(i.period[2])}）</li>`).join('')}</ul>
    </div>`).join('');
  const facts = (c.facts || []).map((f) => `
    <li>${esc(f.fact_id)} r${esc(f.revision_no)} = <span class="num">${esc(f.value)}</span>
      ${esc(f.unit)} · ${esc(f.confirmation)}
      ${f.evidence ? `· p${esc(f.evidence.page)}` : ''}</li>`).join('');
  const reviews = (c.reviews || []).map((r) => `
    <li>#${r.seq} ${esc(r.decision)} · 来源 <strong>${esc(r.source === 'test' ? '自动化演练复核（test）' : r.source)}</strong>
      · ${esc(r.reviewer)}${r.stale ? ' · <span class="tag bad">已失效</span>' : ''}
      <div class="hint">${esc(r.created_at)}${r.note ? ' · ' + esc(r.note) : ''}</div></li>`).join('');

  box.innerHTML = `
    <h4>${esc(metricLabel(c.metric_code))}</h4><p class="hint">指标代码 ${esc(c.metric_code)}</p>
    <div class="kv">
      <div class="k">结论</div><div class="v">${esc(c.text)}</div>
      <div class="k">状态</div><div class="v">${stateTag(c.review_state)}</div>
      <div class="k">复核依据</div><div class="v num">${esc(c.basis)}</div>
      <div class="k">门禁</div><div class="v">${(c.publish_reasons || []).length
        ? '<span class="tag bad">不通过</span><ul>' + c.publish_reasons.map((r) => `<li>${esc(r)}</li>`).join('') + '</ul>'
        : '<span class="tag ok">通过</span>'}</div>
    </div>
    <h4>计算（只读，来自内核）</h4>${calcs || '<p class="hint">没有关联计算</p>'}
    <h4>输入事实</h4><ul>${facts || '<li class="hint">无</li>'}</ul>
    <h4>复核历史</h4><ul>${reviews || '<li class="hint">还没有复核事件</li>'}</ul>
    <div class="form">
      <label>对当前这一版结论作出决定（携带上面的依据摘要与任务版本 v${state.task.version}）</label>
      <textarea id="review-note" placeholder="备注 / 依据说明（可选，但建议写）"></textarea>
      <div class="actions">
        <button data-act="accept">接受</button>
        <button class="ghost" data-act="question">存疑</button>
        <button class="danger" data-act="reject">驳回</button>
      </div>
      <p class="hint">复核来源由工作区模式决定（当前 ${esc(state.boot.workspace.mode)}）；
        页面不能把它写成别的来源。</p>
    </div>`;

  // 幂等键 = "这一次提交"的身份：同一次渲染内的重复点击/重试会重放同一条事件；
  // 提交成功后页面重绘，拿到新键，所以"改主意再决定"不会被当成重放。
  const idem = (crypto.randomUUID ? crypto.randomUUID()
    : String(Date.now()) + Math.random().toString(16).slice(2));
  ['accept', 'question', 'reject'].forEach((decision) => {
    box.querySelector(`[data-act="${decision}"]`).onclick = () => {
      write('/api/claim/review', {
        task_id: state.taskId, claim_id: c.claim_id, decision,
        expect_version: state.task.version, expect_basis: c.basis,
        note: box.querySelector('#review-note').value.trim() || null,
        idem_key: `${idem}:${decision}`,
      }, '已记录复核决定');
    };
  });
  popIn(box);
}

/* ------------------------------------------------------------------ 导出 */
function renderPreview(p) {
  const box = $('export-preview');
  if (!p) { box.innerHTML = ''; return; }
  box.innerHTML = `<div class="box">
    <div><strong>${esc(qualificationLabel(p.qualification))}</strong> · 任务版本 v${p.task_version}
      · 摘要 <span class="num">${esc(p.digest.slice(0, 16))}</span></div>
    <details><summary>完整预览摘要（64 字符）</summary><code>${esc(p.digest)}</code></details>
    <div class="hint">纳入 ${p.included.length} 条，排除 ${p.excluded.length} 条；
      复核来源 ${esc(p.review_sources.map(x => x === 'test' ? '自动化演练复核（test）' : x).join('、') || '（无）')}</div>
    <h4>纳入</h4>
    <ul>${p.included.map((x) => `<li>${esc(metricLabel(x.metric_code))}（${esc(x.metric_code)}）：${esc(x.text)}</li>`).join('')
      || '<li class="hint">没有可纳入的核验结论</li>'}</ul>
    <h4>排除</h4>
    <ul>${p.excluded.map((x) => `<li>${esc(metricLabel(x.metric_code))}（${esc(x.metric_code)}）：${esc(x.reasons.join('；'))}</li>`).join('')
      || '<li class="hint">无</li>'}</ul>
    <div class="actions">
      <button id="btn-do-export">按此预览导出</button>
      <span class="hint">导出时会把上面的摘要一起提交；期间任何变化都会被拒绝。</span>
    </div>
  </div>`;
  const taskId = state.taskId;
  $('btn-do-export').onclick = async () => {
    if (state.taskId !== taskId) return;
    const d = await write('/api/export', {
      task_id: taskId, kind: p.kind,
      expect_digest: p.digest, expect_version: p.task_version,
    }, '已导出');
    if (d) state.preview = null;
  };
}

function renderReports(rows) {
  const t = $('reports-table');
  if (!rows.length) { t.innerHTML = '<tbody><tr><td class="hint">还没有导出产物</td></tr></tbody>'; return; }
  const reportUrl = (row, format) => '/api/report-file?' + new URLSearchParams({
    task_id: state.taskId, snapshot_id: row.snapshot_id, format,
  });
  t.innerHTML = `<thead><tr><th>快照</th><th>类型 / 资格</th><th>状态</th><th>现在是否有效</th><th>文件</th></tr></thead>
    <tbody>${rows.map((r) => `<tr>
      <td>${esc(r.snapshot_id)}<div class="hint">v${r.task_version} · ${esc(r.digest.slice(0, 8))}</div></td>
      <td>${esc(reportKindLabel(r.kind))} / ${esc(qualificationLabel(r.qualification))}<div class="hint">工作区 ${esc(r.workspace_mode)}</div></td>
      <td>${esc(r.status === 'published' ? '已生成' : r.status)}<div class="hint">${esc(r.status)}</div></td>
      <td>${esc(r.current === 'current' ? '当前有效' : r.current)}<div class="hint">${esc(r.current)} · ${esc(r.why)}</div></td>
      <td class="hint">${r.status === 'published' && r.file
        ? `<button type="button" class="secondary" data-protected-file="${esc(reportUrl(r, 'md'))}">打开报告（Markdown）</button>
          <button type="button" class="secondary" data-protected-file="${esc(reportUrl(r, 'json'))}">打开报告（JSON）</button>`
        : esc(r.file || '（未落文件）')}</td>
    </tr>`).join('')}</tbody>`;
}

/* ------------------------------------------------- Phase 4I I2：手动范围 */
function selectedFactIdsForCurrentTask() {
  const allowed = new Set((state.facts || []).map((f) => String(f.fact_id)));
  return state.scopeSelected.filter((id) => allowed.has(id));
}

/* 期间在 /api/facts 里是 {start,end,type} 对象，不是字符串；直接拼接会变成
   [object Object]。显示层只做格式化，不改变提交的身份（fact_id）与任何业务值。 */
function factPeriodText(f) {
  if (f?.comparison) return f.comparison.current_period + " 较 " + f.comparison.comparison_base + " 增减";
  const p = f && f.period;
  if (!p) return '期间未标注';
  if (typeof p === 'string') return p;
  const span = [p.start, p.end].filter(Boolean).join('~');
  return span || '期间未标注';
}

function factUnitText(f) {
  const u = f && f.unit;
  return unitLabel(u);
}

/* 手选清单里的 fact_id 是内部标识，完整哈希对业务用户是噪音；
   data-fact-id 仍然提交完整值，只把可见文本收成短标识。 */
function factRefChip(value) {
  const s = String(value == null ? '' : value);
  return s.length > 10 ? s.slice(0, 8) + '…' : s;
}

function renderScopePicker() {
  const box = $('assistant-scope-list');
  if (!box) return;
  const facts = state.facts || [];
  const allowed = new Set(facts.map((f) => String(f.fact_id)));
  state.scopeSelected = state.scopeSelected.filter((id) => allowed.has(id));
  box.innerHTML = facts.map((f) => {
    const id = String(f.fact_id);
    const ref = (state.view?.referables || []).find((r) => r.ref_id === id);
    const label = [ref ? '第 ' + ref.ordinal + ' 项' : '序号未提供', fieldLabel(f.field_code || f.short || id), periodLabel(f.period?.type), factPeriodText(f), factUnitText(f)]
      .filter(Boolean).join(' · ');
    return '<label class="scope-item"><input type="checkbox" data-fact-id="'
      + esc(id) + '"' + (state.scopeSelected.includes(id) ? ' checked' : '')
      + ' /> ' + esc(label)
      + ' <span class="fact-id-chip" title="' + esc(id) + '">' + esc(factRefChip(id)) + '</span></label>';
  }).join('') || '<p class="hint">当前任务没有可选事实</p>';
  box.querySelectorAll('input[type="checkbox"]').forEach((el) => {
    el.onchange = () => {
      const id = el.getAttribute('data-fact-id');
      if (el.checked && !state.scopeSelected.includes(id)) state.scopeSelected.push(id);
      if (!el.checked) state.scopeSelected = state.scopeSelected.filter((x) => x !== id);
    };
  });
  syncScopeControls();
}

function syncScopeControls() {
  const auto = $('assistant-mode').value === 'auto';
  [$('assistant-scope-all'), $('assistant-scope-refs')].forEach((el) => {
    if (el) el.disabled = auto;
  });
  $('assistant-scope-list').querySelectorAll('input').forEach((el) => {
    el.disabled = auto || !$('assistant-scope-refs').checked;
  });
  $('assistant-scope-hint').textContent = auto
    ? '自然语言自动模式由 Jev 判断范围，手选控件已停用；要使用手选范围请切换到「日常解释」或「深入分析」。'
    : ($('assistant-scope-refs').checked
      ? '手选具体事实：只提交真实 fact_id；空选不会自动改为全部，输入框原话不作为自动消歧结果。'
      : '当前选择「全部当前事实」，这是明确的全任务范围，不是默认猜选。');
}

/* ------------------------------------------------------------------ 载入 */
async function loadTask(taskId) {
  if (!taskId) { state.task = null; renderTaskHead(); return; }
  if (state.taskId !== taskId || state.loadedTaskId !== taskId) {
    state.taskVisit = (state.taskVisit || 0) + 1;
    state.assistantRequest = null;
    $('btn-assistant-run').disabled = false;
    $('btn-assistant-run').classList.remove('busy');
    state.preview = null;
    state.view = null;
    state.factId = null;
    state.claimId = null;
    state.explainId = null;
    state.task = null;
    state.facts = [];
    state.claims = [];
    state.explanations = [];
    state.scopeSelected = [];
    state.scopeTaskId = taskId;
    renderTaskHead();
    renderFacts();
    renderClaims();
    renderScopePicker();
    renderReports([]);
    renderPreview(null);
    skeletonRows($('facts-table'));
    skeletonRows($('claims-table'));
    skeletonDetail($('fact-detail'), '正在载入所选任务');
    skeletonDetail($('claim-detail'), '正在载入所选任务');
    skeletonDetail($('explain-detail'), '正在载入所选任务');
    $('explanations-table').innerHTML = '';
    $('btn-assistant-cancel').hidden = true;
    $('assistant-status').textContent = '已切换任务；请求结果仅显示在所属任务中。';
  }
  state.taskId = taskId;
  const epoch = state.loadEpoch = (state.loadEpoch || 0) + 1;
  const q = '?task_id=' + encodeURIComponent(taskId);
  const view = await getJSON('/api/task-view' + q);
  const { task, facts, claims, reports } = view;
  if (state.taskId !== taskId || state.loadEpoch !== epoch) return;
  if (state.view && state.view.view_digest !== view.view_digest) state.preview = null;
  state.loadedTaskId = taskId;
  state.view = view;
  state.task = task;
  state.facts = facts;
  state.claims = claims;
  // 任务切换必须清空旧任务的对象选择，不能把旧引用带进新任务。
  if (state.scopeTaskId !== taskId) {
    state.scopeTaskId = taskId;
    state.scopeSelected = [];
  }
  renderScopePicker();
  renderTasks();
  renderTaskHead();
  renderFacts();
  renderClaims();
  renderReports(reports);
  // 写操作之后详情面板必须跟着重画，否则会显示"刚改过但还显示旧值"的假象
  if (state.factId && state.facts.some((f) => f.fact_id === state.factId)) {
    await showFact(state.factId);
    if (state.taskId !== taskId || state.loadEpoch !== epoch) return;
  } else {
    state.factId = null;
    $('fact-detail').className = 'detail empty';
    $('fact-detail').textContent = '选择左侧一条事实';
  }
  if (state.claimId && state.claims.some((c) => c.claim_id === state.claimId)) {
    showClaim(state.claimId);
  } else {
    state.claimId = null;
    $('claim-detail').className = 'detail empty';
    $('claim-detail').textContent = '选择左侧一条结论';
  }
  renderPreview(state.preview || null);
  await renderExplanations();
}

async function reloadAll(preferredTaskId = null) {
  state.boot = await getJSON('/api/bootstrap');
  renderBadges();
  renderTaskTypes();
  renderCapability();
  renderImport();
  const ids = state.boot.tasks.map((t) => t.task_id);
  if (preferredTaskId && !ids.includes(preferredTaskId)) throw new Error('导入任务未出现在任务列表');
  if (!ids.length) {
    state.taskId = null;
    state.scopeTaskId = null;
    state.scopeSelected = [];
    renderTasks();
    renderTaskHead();
    return;
  }
  const target = preferredTaskId || (ids.includes(state.taskId) ? state.taskId : ids[0]);
  await loadTask(target);
}

function selectTask(taskId) { if (!state.importing) loadTask(taskId); }

/* ------------------------------------------------------- 来源与语料（3B） */
async function renderSources() {
  const body = $('sources-body');
  try {
    const s = await getJSON('/api/sources');
    const rec = (s.records || []).map((r) => `
      <tr>
        <td>${esc(r.title || '（标题未核实）')}<div class="hint">${esc(r.subject || '')}
          ${r.period ? ' · ' + esc(r.period) : ''}${r.disclosure_date ? ' · 披露 ' + esc(r.disclosure_date) : ''}</div></td>
        <td>v${r.version} · ${esc(r.verify_status)}<div class="hint">公告 ID ${esc(r.announcement_id || '未核实')}</div></td>
        <td class="hint">${esc(r.sha256.slice(0, 16))}…<div>${(r.file_size / 1024).toFixed(0)} KB
          ${r.page_count ? '· ' + r.page_count + ' 页' : ''}</div></td>
        <td class="hint">${esc(r.url)}</td>
      </tr>`).join('');
    const corpus = s.corpus
      ? `<p>语料范围：<strong>${esc(s.corpus.corpus_id)}</strong> v${esc(s.corpus.version)}
           （${esc(s.corpus.purpose)}，${s.corpus.documents} 份）
           ${s.corpus.note ? `<div class="hint">${esc(s.corpus.note)}</div>` : ''}</p>`
      : (s.corpus_error
          ? `<p class="hint">语料清单不可用：${esc(s.corpus_error)}</p>`
          : '<p class="hint">未配置语料清单。</p>');
    body.innerHTML = `
      <h4>语料范围</h4>${corpus}
      <h4>检索状态</h4>
      <p class="hint">${esc((s.retrieval || {}).reason || '未接入')}</p>
      <h4>来源缓存（每个 URL 一条记录，按字节哈希核验）</h4>
      <div class="table-wrap"><table>
        <thead><tr><th>公告</th><th>核验</th><th>字节</th><th>一手来源 URL</th></tr></thead>
        <tbody>${rec || '<tr><td class="hint">来源缓存为空</td></tr>'}</tbody>
      </table></div>`;
  } catch (e) {
    body.innerHTML = `<p class="hint">来源信息载入失败：${esc(e.message)}</p>`;
  }
}

/* ------------------------------------------- Phase 4A / F5-N5 解释草稿 */
async function renderExplanations() {
  const table = $('explanations-table');
  if (!state.taskId) { table.innerHTML = ''; return; }
  const taskId = state.taskId;
  const epoch = state.loadEpoch;
  try {
    const rows = await getJSON('/api/explanations?task_id=' + encodeURIComponent(taskId));
    if (state.taskId !== taskId || state.loadEpoch !== epoch) return;
    state.explanations = rows;
    const body = rows.length ? rows.map((v) => `
      <tr data-draft="${esc(v.draft_id)}">
        <td>${esc(v.draft_id)}<div class="hint">依据 ${esc(String(v.basis_hash || '').slice(0, 16))}…</div></td>
        <td>${esc(v.display_kind)}<div class="hint">${esc(v.status)}</div></td>
        <td class="hint">${esc(v.model_mode)}${v.reused ? ' · 幂等复用' : (v.reuse_count ? ' · 历史复用 ' + esc(String(v.reuse_count)) + ' 次' : '')}</td>
      </tr>`).join('') : '<tr><td colspan="3" class="hint">还没有解释草稿</td></tr>';
    table.innerHTML = '<thead><tr><th>草稿</th><th>显示状态</th><th>模式</th></tr></thead>'
      + '<tbody>' + body + '</tbody>';
    table.querySelectorAll('tr[data-draft]').forEach((tr) => {
      tr.onclick = () => showExplanation(tr.dataset.draft);
    });
    if (state.explainId && rows.some((v) => v.draft_id === state.explainId)) {
      showExplanation(state.explainId);
    } else {
      state.explainId = null;
      $('explain-detail').className = 'detail empty';
      $('explain-detail').textContent = '选择左侧一份草稿查看依据、缺口与调用记录';
    }
  } catch (e) {
    if (state.taskId !== taskId || state.loadEpoch !== epoch) return;
    table.innerHTML = `<tr><td colspan="3" class="hint">载入失败：${esc(e.message)}</td></tr>`;
  }
}

const AI_ADVICE_LABELS = {
  supported_candidate: '资料支持（AI 建议）',
  unsupported_candidate: '资料不支持（AI 建议）',
  uncertain: '资料不足 / 判断未解决（AI 建议）'
};

// 任务 C：同一断言旁并列「原文与定位 / AI 建议 / 人工选择」三层材料，
// 页面不把 AI 建议写进人工选择，也不因 AI 建议缺失而隐藏原文。
function documentVersionText(version) {
  if (typeof version === 'string' || typeof version === 'number') return String(version);
  if (!version || typeof version !== 'object' || Array.isArray(version)) return '\u672a\u8bb0\u5f55';
  const parts = [];
  if (Number.isInteger(version.variant_no) && version.variant_no > 0) parts.push('v' + version.variant_no);
  if (typeof version.file_sha256 === 'string' && version.file_sha256) {
    parts.push('sha ' + version.file_sha256.slice(0, 12));
  }
  return parts.join(' / ') || '\u672a\u8bb0\u5f55';
}

function assertionLayers(review, advice, itemId, row) {
  const srcs = (review && review.sources_by_item && review.sources_by_item[itemId]) || {};
  const byId = {};
  (srcs.evidence || []).forEach((s) => { byId[s.evidence_id] = {s: s, kind: '披露原文'}; });
  (srcs.candidates || []).forEach((s) => { byId[s.candidate_id] = {s: s, kind: '检索候选'}; });
  const original = [...row.primary_refs, ...row.candidate_refs].map((ref) => {
    const hit = byId[ref];
    if (!hit) return '';
    const s = hit.s;
    const loc = [s.page !== undefined && s.page !== null ? '第 ' + s.page + ' 页' : '',
      s.section_title || s.section || '', s.locator_hint || ''].filter(Boolean).join(' · ');
    const text = s.quote || s.snippet || s.text || s.raw ||
      (s.selected_cells || []).map((c) => c.raw_value_str || c.normalized_value || '').join(' · ');
    return `<div class="hint">① 原文 · ${esc(hit.kind)} · ${esc(ref)}</div>`
      + `<blockquote>${esc(text || '（无可回读文本）')}</blockquote>`
      + `<div class="hint">② 定位 · ${esc(loc || '无定位信息')}`
      + `${s.document_version ? ' · 版本 ' + esc(documentVersionText(s.document_version)) : ''}`
      + `${s.quote_sha256 ? ' · sha ' + esc(String(s.quote_sha256).slice(0, 12)) : ''}</div>`;
  }).join('');
  const a = (advice && advice.items && advice.items[row.assertion_id]) || null;
  const label = a ? (AI_ADVICE_LABELS[a.status] || a.status) : '尚无 AI 建议';
  const third = `<div class="hint">③ AI 建议 · ${esc(label)}`
    + `${a && a.reason ? ' · ' + esc(a.reason) : ''}`
    + `${a && a.source_refs ? ' · 绑定 ' + esc(String(a.source_refs.length)) + ' 份资料' : ''}</div>`;
  return original + third;
}

function renderCompleteAnswer(answer) {
  if (!answer) return '<p class="hint">本历史产物没有独立的完整回答快照；不会补造历史材料。</p>';
  const labels = {phenomenon:'回答', support_extent:'证据支持范围', possible_causes:'可能原因',
    hypotheses:'待核实假设', insufficient:'信息不足', cannot_conclude:'不能下的结论',
    global_gaps:'整体缺口', global_cannot_conclude:'整体限制'};
  const statuses = {checks_passed:'结构/关联核对通过，语义待审', failed:'核验未通过',
    uncertain:'引用绑定待核对', not_verified:'未核验'};
  const generation = {complete:'模型正常结束', incomplete:'上游响应不完整', failed:'未完成生成'};
  return `<section aria-label="完整模型回答"><h4>完整模型回答（未核验草稿）</h4>
    <p role="status">${esc(generation[answer.generation_status] || '生成状态未知')} ·
      核验 ${esc(answer.verification.status)} · 任务完成度尚未独立验收 · 不具备发布资格</p>
    ${(answer.sections || []).map((s) => `<div class="card" data-answer-section="${esc(s.section_id)}">
      <strong>${esc(labels[s.field] || s.field)}</strong>
      <p style="white-space:pre-wrap">${esc(s.text)}</p>
      <div class="hint">${esc(statuses[s.verification_status] || '未核验')}；人工尚待复核</div>
      ${(answer.verification.findings || []).filter((f) => f.section_id === s.section_id).map((f) =>
        `<details><summary>核验问题与影响</summary><p>${esc(f.codes.join('、'))}</p>
          <p>${esc(f.impact)}</p><p>${esc((f.refs || []).join('、'))}</p></details>`).join('')}
    </div>`).join('')}
    <details><summary>完整原始响应（未核验，不构成正式报告）</summary>
      <pre>${esc(answer.raw_response)}</pre></details>
    <details><summary>完整核验记录</summary><pre>${esc(JSON.stringify(answer.verification, null, 2))}</pre></details>
  </section>`;
}

function ownsAssistantRequest(request) {
  return state.assistantRequest === request && state.taskId === request.taskId
    && state.taskVisit === request.visit;
}

function canReattachAssistantRequest(request) {
  // Retain epoch guards: reattach only within the same visit and exact basis.
  const v = state.view;
  return ownsAssistantRequest(request) && state.loadedTaskId === request.taskId
    && v && v.task.version === request.binding.task_version
    && v.registry_hash === request.binding.registry_hash
    && v.basis_hash === request.binding.basis_hash;
}

async function showExplanation(draftId) {
  state.explainId = draftId;
  const box = $('explain-detail');
  const taskId = state.taskId;
  const epoch = state.loadEpoch;
  try {
    const v = await getJSON('/api/explanation?draft_id=' + encodeURIComponent(draftId)
      + '&task_id=' + encodeURIComponent(taskId));
    if (state.taskId !== taskId || state.loadEpoch !== epoch || state.explainId !== draftId) return;
    const call = v.call || {};
    const usage = call.usage ? esc(JSON.stringify(call.usage)) : '未返回（不编造）';
    const latency = (call.latency_ms === null || call.latency_ms === undefined)
      ? '—' : call.latency_ms + ' ms';
    const review = v.assertion_review;
    const advice = v.ai_assertion_advice;
    const verdictLabels = {supported: '有支持', unsupported: '不支持', uncertain: '待核实'};
    const reviewedAnswer = review?.supported_assertions || [];
    const items = (v.items || []).map((it) => `
      <div class="card">
        <strong>${esc(it.phenomenon)}</strong> <span class="hint">${esc(it.kind)}</span>
        <div>模型对证据的说明（待复核）：${esc(it.support_extent || '—')}</div>
        ${(it.reference_measures || []).map((m) => `<div class="hint">
          ${esc(fieldLabel(m.label))} · ${esc(m.value)} ${esc(unitLabel(m.unit_code))} ·
          ${esc(factPeriodText({comparison: m.comparison, period: {start: m.period_start, end: m.period_end}}))} ·
          ${esc(m.ref_id)} ${esc(m.revision_id || '')} ${esc(m.evidence_id || '')}</div>`).join('')}
        <div class="hint">事实 ${esc((it.fact_refs || []).join(', ') || '—')} ·
          计算 ${esc((it.calc_refs || []).join(', ') || '—')} ·
          证据 ${esc((it.evidence_refs || []).join(', ') || '—')}</div>
        <div>可能原因：${esc((it.possible_causes || []).join('；') || '—')}</div>
        <div>待核实假设：${esc((it.hypotheses || []).join('；') || '—')}</div>
        <div>信息不足：${esc((it.insufficient || []).join('；') || '—')}</div>
        <div>不能下的结论：${esc((it.cannot_conclude || []).join('；') || '—')}</div>
        ${review ? `<details>
          <summary>逐条核对断言与原文</summary>
          ${(review.sources_by_item[it.item_id]?.evidence || []).map((source) => `
            <p class="hint">${esc(source.evidence_id)} · 第 ${esc(source.page)} 页 · ${esc(source.locator_hint || '')}</p>
            <blockquote>${esc(source.quote || (source.selected_cells || [])
              .map((cell) => cell.raw_value_str || cell.normalized_value || '').join(' · '))}</blockquote>`).join('')}
          ${(review.sources_by_item[it.item_id]?.candidates || []).map((source) => `
            <p class="hint">检索候选 · ${esc(source.candidate_id)} · ${esc(source.source_file || source.doc_key || source.doc_id || '')}</p>
            <blockquote>${esc(source.snippet || source.text || source.quote || source.raw || '')}</blockquote>`).join('')}
          ${review.assertions.filter((row) => row.item_id === it.item_id).map((row) => `
            <fieldset>
              <legend>${esc(row.text)}</legend>
              ${assertionLayers(review, advice, it.item_id, row)}
              <div class="hint">④ 人工选择（真人逐条判定，与 AI 建议分别保存）</div>
              <select data-assertion-id="${esc(row.assertion_id)}">
                <option value="">请选择判定</option>
                ${Object.entries(verdictLabels).map(([value, label]) => `
                  <option value="${value}"${review.verdicts[row.assertion_id]?.verdict === value ? ' selected' : ''}>${label}</option>`).join('')}
              </select>
              ${[...row.primary_refs, ...row.candidate_refs].map((ref) => `
                <label><input type="checkbox" data-assertion-source value="${esc(ref)}"${review.verdicts[row.assertion_id]?.source_refs.includes(ref) ? ' checked' : ''}>
                  ${esc(ref)}</label>`).join('')}
            </fieldset>`).join('')}
        </details>` : ''}
      </div>`).join('');
    const gaps = (v.gaps || []).length
      ? (v.gaps || []).map((g) => `<li>${esc(g)}</li>`).join('')
      : '<li class="hint">无</li>';
    const withheldCount = Number(v.withheld_count || 0);
    const withheldInvalid = v.withheld_metadata_valid === false;
    const rejectedCount = (v.rejected_items || []).length;
    const reviewInvalid = v.assertion_review_status !== 'available' || v.partial_metadata_valid === false;
    const withheldNotice = withheldInvalid
      ? '<p class="hint" role="alert">草稿扣留记录异常，无法核实展示是否完整；请重新生成。仍可标记存疑或驳回。</p>'
      : withheldCount
      ? `<p class="hint" role="alert">已扣留 ${esc(String(withheldCount))} 段不可绑定叙述，展示内容不完整（原因：${esc((v.withheld_reasons || []).join('、') || '未分类')}）；原文保留在草稿审计记录中，请核对后再复核。</p>`
      : '';
    box.className = 'detail';
    box.innerHTML = `
      <h4>${esc(v.display_kind)}</h4>
      <p class="hint">草稿 ${esc(v.draft_id)} · 状态 ${esc(v.status)} · 模式 ${esc(v.model_mode)}
        · 提示词 ${esc(v.prompt_version)} / ${esc(v.schema_version)}
        ${v.reuse_count ? ' · 历史复用 ' + esc(String(v.reuse_count)) + ' 次（最近 ' + esc(v.last_reused_at || '—') + '）' : ''}</p>
      <p class="hint">${esc(v.deterministic_template_note)}</p>
      ${renderCompleteAnswer(v.answer)}
      <h4>实际调用记录</h4>
      <div class="hint">时间 ${esc(call.called_at || '未发起')} · 模型 ${esc(call.model_identity || '—')}
        · 结果 ${esc(call.status || '—')} · 耗时 ${latency} · usage ${usage}
        · 测试替身 ${call.test_double ? '是' : '否'}</div>
      ${v.failure ? `<h4>失败 / 未生成原因</h4><pre>${esc(JSON.stringify(v.failure, null, 2))}</pre>` : ''}
      <h4>缺口与不能下的结论</h4><ul>${gaps}</ul>
      ${withheldNotice}
      ${reviewInvalid && v.status === 'generated' ? '<p role="alert">逐断言审阅材料缺失或损坏，不能接受草稿；请重新生成。</p>' : ''}
      ${rejectedCount ? `<p class="hint" role="alert">另有 ${rejectedCount} 个条目未通过校验，已隔离。可继续复核下方保留的条目。</p>` : ''}
      ${reviewedAnswer.length ? `<h4>已审阅有支持的断言</h4><ul>${reviewedAnswer.map((row) => `<li>${esc(row.text)}</li>`).join('')}</ul>` : ''}
      <details><summary>检查分层（结构 / 数值 / 语义支持 / 人工决定分别记录）</summary>
      <pre>${esc(JSON.stringify(v.checks, null, 2))}</pre></details>
      ${review ? `<div class="card"><h4>AI 受限语义建议（Jev，仅显式请求）</h4>
        <p class="hint" role="status" id="explain-advice-status">${advice
          ? esc(advice.status + ' · ' + (advice.code || '') + (advice.status !== 'available' ? ' · ' + (advice.reason || '') : ''))
          : '尚未请求 AI 建议'}</p>
        <p class="hint">${advice && advice.status !== 'available'
          ? 'Jev 不可用或建议未成功：可继续手动核对原文并逐条作出人工判定；系统不会静默改用其他模型。'
          : 'AI 建议不是语义复核结论；真人仍需逐条核对原文。普通查看与刷新不会发起模型调用。'}</p>
        <button id="explain-advice-request">请求 AI 语义建议（显式动作）</button></div>` : ''}
      <h4>核验投影（非完整回答，模型文字仍待复核）</h4>${items || '<p class="hint">当前无可用解释项</p>'}
      ${v.status === 'generated' && ((v.items || []).length || reviewInvalid) ? `<div class="actions" aria-label="解释草稿复核">
        <button data-explain-review="accept"${withheldInvalid || reviewInvalid ? ' disabled' : ''}>接受草稿</button>
        <button data-explain-review="question">草稿存疑</button>
        <button data-explain-review="reject">驳回草稿</button>
        ${withheldCount ? '<label class="hint"><input type="checkbox" id="explain-allow-withheld"> 我已了解有不可绑定叙述被扣留</label>' : ''}
        ${rejectedCount ? '<label class="hint"><input type="checkbox" id="explain-allow-partial"> 我仅接受校验通过的保留条目</label>' : ''}</div>
        <p class="hint" role="status" id="explain-review-status">草稿复核单独记录，报告纳入仍以原子结论复核为准。</p>` : ''}
      ${v.drill_only ? '<p class="hint">演练工作区：复核仅产生演练资格。</p>' : ''}`;
    const buttons = [...box.querySelectorAll('[data-explain-review]')];
    buttons.forEach((button) => {
      button.onclick = async () => {
        const decision = button.dataset.explainReview;
        const check = box.querySelector('#explain-allow-withheld');
        const allowWithheld = !!check && check.checked;
        const allowPartial = !!box.querySelector('#explain-allow-partial')?.checked;
        if (decision === 'accept' && ((withheldCount && !allowWithheld) || (rejectedCount && !allowPartial))) {
          $('explain-review-status').textContent = '草稿含扣留段落：请先勾选知情确认，或重新生成后再复核。';
          return;
        }
        const assertionReviews = Object.fromEntries([...box.querySelectorAll('[data-assertion-id]')]
          .map((control) => [control.dataset.assertionId, {
            verdict: control.value,
            source_refs: [...control.closest('fieldset').querySelectorAll('[data-assertion-source]:checked')]
              .map((source) => source.value)
          }]));
        const answers = Object.values(assertionReviews).map((entry) => entry.verdict);
        const submitsReview = review && (decision === 'accept' || answers.some(Boolean));
        if (submitsReview && (!answers.length || answers.some((value) => !value))) {
          $('explain-review-status').textContent = '请为每条保留断言选择判定。';
          return;
        }
        buttons.forEach((b) => { b.disabled = true; });
        try {
          await postJSON('/api/explain/review', { task_id: taskId, draft_id: draftId,
            decision: decision, expect_basis: v.basis_hash,
            allow_withheld: allowWithheld, allow_partial: allowPartial, ...(submitsReview ? {
              expect_assertions: review.binding, assertion_reviews: assertionReviews
            } : {}) });
          if (state.taskId === taskId && state.loadEpoch === epoch && state.explainId === draftId) {
            await showExplanation(draftId);
          }
        } catch (e) {
          if (box.contains(button)) $('explain-review-status').textContent = e.message;
        } finally { buttons.forEach((b) => {
          b.disabled = (withheldInvalid || reviewInvalid) && b.dataset.explainReview === 'accept';
        }); }
      };
    });
    const adviceButton = box.querySelector('#explain-advice-request');
    if (adviceButton) adviceButton.onclick = async () => {
      adviceButton.disabled = true;
      const status = $('explain-advice-status');
      try {
        await postJSON('/api/explain/assertion-advice', {
          task_id: taskId, draft_id: draftId, expect_assertions: review.binding});
        if (state.taskId === taskId && state.loadEpoch === epoch && state.explainId === draftId) {
          await showExplanation(draftId);
        }
      } catch (e) {
        if (box.contains(adviceButton)) {
          status.textContent = e.message + '；可继续手动核对原文。';
          adviceButton.disabled = false;
        }
      }
    };
    popIn(box);
  } catch (e) {
    if (state.taskId !== taskId || state.loadEpoch !== epoch || state.explainId !== draftId) return;
    box.className = 'detail';
    box.textContent = '载入失败：' + e.message;
  }
}

function renderNotes() {
  const b = state.boot;
  const rows = '<li>请以各任务实际记录与本次请求结果为准。</li>';
  $('notes-body').innerHTML = `
    <h4>主张与方法论</h4>
    <p class="note-method"><strong>数字有来路，结论有边界。</strong>这是对用户的一句话——你点开的每个数字都能查到出处，它拿不准的地方会写明拿不准。</p>
    <p class="note-method">落到工程上是三件事：<b>数字有源</b>（每条事实带页码、表格、列与原文）、<b>结论有界</b>（证据不够就标"无法下结论"）、<b>复核有痕</b>（谁改了什么、何时改的都可回放）。</p>
    <h4>已做</h4>
    <ul>
      <li>导入本地样例 → 抽取 → 事实落库 → 确定性计算 → 原子结论 → 待复核草稿。</li>
      <li>事实确认 / 修改 / 假设 / 拒绝；结论接受 / 存疑 / 驳回；重算；草稿与正式报告导出。</li>
      <li>每次写操作都带"你看到的版本 / 依据摘要 / 预览摘要"，服务端重新校验。</li>
      <li>导出走发布快照：纳入范围、依据、复核事件都被冻结，产物可回查。</li>
      <li>Phase 4A：模型适配器（off / real / stub 三模式）、N5 产品提示词与输出契约、解释草稿状态机（依据变化失效 / 迟到结果 / 幂等复用）已在 CLI 与页面共用入口落盘。</li>
      <li>解释草稿按四种状态分开显示：确定性模板结论 / 真实模型生成的解释 / 调用失败或未生成 / 依据变化后失效。</li>
    </ul>
    <h4>没做（不要当成已完成）</h4>
    <ul>
      <li>模型状态以本次调用结果为准；历史成功不代表当前在线。对象范围应核对本次展示的清单。</li>
      <li>自然语言入口限查看与解释草稿；Jev判断意图/深度，DeepSeek日常解释，HY4深入分析。修改、复核和发布仍走人工入口，完整N1任务建单尚未实现。</li>
      <li>工作台使用已登记的本地样例；CLI 支持已知公告地址缓存，自动公告搜索未实现。</li>
      <li>已有公开开发语料与本地候选检索；产品检索接口、赛事语料和极智平台尚未接入。</li>
      <li>reviewer 只是审计标签，没有身份认证；本机单用户。</li>
    </ul>
    <h4>节点状态</h4><ul>${rows}</ul>`;
}

window.addEventListener('DOMContentLoaded', async () => {
  /* 深浅色主题：优先用户显式选择（localStorage），否则跟随系统偏好。 */
  const THEME_KEY = 'finrisk-theme';
  const applyTheme = (t) => {
    if (t === 'dark') document.documentElement.dataset.theme = 'dark';
    else if (t === 'light') document.documentElement.dataset.theme = 'light';
    else delete document.documentElement.dataset.theme;
    const btn = $('theme-toggle');
    if (btn) btn.textContent =
      document.documentElement.dataset.theme === 'dark' ? '☀️ 浅色' : '🌙 深色';
  };
  let savedTheme;
  try { savedTheme = localStorage.getItem(THEME_KEY); } catch (e) { savedTheme = null; }
  /* `?theme=light|dark` 显式覆盖：截图验收与排障时不必依赖系统偏好，
     也让"这套配色到底长什么样"可以被一条 URL 复现。
     这里手写解析而不用 URLSearchParams：前端契约脚本在 Node 沙箱里跑
     本文件，沙箱没有该构造器，用它会让整份契约测试直接 ReferenceError。 */
  const query = (typeof location !== 'undefined' && location.search) ? location.search : '';
  const forcedMatch = /[?&]theme=(light|dark)/.exec(query);
  const forcedTheme = forcedMatch ? forcedMatch[1] : null;
  const systemTheme = window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  const initialTheme = (forcedTheme === 'light' || forcedTheme === 'dark')
    ? forcedTheme
    : (savedTheme === 'dark' || savedTheme === 'light' ? savedTheme : systemTheme);
  applyTheme(initialTheme);
  const themeBtn = $('theme-toggle');
  if (themeBtn) themeBtn.onclick = () => {
    const next = document.documentElement.dataset.theme === 'dark'
      ? 'light' : 'dark';
    applyTheme(next);
    try { localStorage.setItem(THEME_KEY, next); } catch (e) { /* 本机单用户 */ }
  };

  document.querySelectorAll('#tabs button').forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll('#tabs button').forEach((b) => b.classList.remove('active'));
      document.querySelectorAll('.panel').forEach((p) => p.classList.remove('active'));
      btn.classList.add('active');
      $('panel-' + btn.dataset.tab).classList.add('active');
      if (btn.dataset.tab === 'notes') renderNotes();
      if (btn.dataset.tab === 'sources') renderSources();
      if (btn.dataset.tab === 'explain') renderExplanations();
    };
  });
  /* 主张带的两个入口不能是死按钮：分别落到"计算与结论"和"说明"两个面板，
     手机窄屏下点完顺手滚到面板标题，避免"点了没反应"的错觉。 */
  document.querySelectorAll('[data-claim-goto]').forEach((btn) => {
    btn.onclick = () => {
      const target = document.querySelector(
        '#tabs button[data-tab="' + btn.dataset.claimGoto + '"]');
      if (!target) return;
      target.click();
      const panel = $('panel-' + btn.dataset.claimGoto);
      if (panel && panel.scrollIntoView) panel.scrollIntoView({ block: 'start', behavior: 'smooth' });
    };
  });
  $('btn-explain-generate').onclick = () => {
    $('assistant-request').value = $('explain-focus').value || '';
    $('assistant-mode').value = 'daily';
    syncScopeControls();
    $('assistant-request').focus();
    $('explain-status').textContent = '请在核验助手中确认对象范围后提交。';
  };
  const cancelButton = $('btn-assistant-cancel');
  $('btn-assistant-run').onclick = async () => {
    if (!state.taskId) { toast('请先选择任务', 'err'); return; }
    const mode = $('assistant-mode').value;
    if (state.importing || !state.view || state.loadedTaskId !== state.taskId) {
      $('assistant-status').textContent = '任务清单尚未加载，请重新选择任务后再试。';
      return;
    }
    const body = {
      task_id: state.taskId, mode,
      utterance: $('assistant-request').value || '',
      view_binding: { task_version: state.view.task.version,
        registry_hash: state.view.registry_hash, basis_hash: state.view.basis_hash,
        view_digest: state.view.view_digest }
    };
    if (mode !== 'auto') {
      const scopeMode = $('assistant-scope-refs').checked ? 'refs' : 'all';
      const refs = selectedFactIdsForCurrentTask();
      if (scopeMode === 'refs' && refs.length === 0) {
        $('assistant-status').textContent = '请至少选择一项具体事实；空选不会自动改为全部。';
        return;
      }
      body.scope = scopeMode === 'all' ? { kind: 'all' } : { kind: 'refs', refs };
    }
    const submittedEpoch = state.loadEpoch;
    const activeRequest = {taskId: body.task_id, visit: state.taskVisit,
      binding: {...body.view_binding}, requestId: crypto.randomUUID()};
    state.assistantRequest = activeRequest;
    const button = $('btn-assistant-run');
    if (mode !== 'auto') {
      body.request_id = 'REQ-WEB-' + crypto.randomUUID().replaceAll('-', '');
      cancelButton.hidden = false;
      cancelButton.disabled = false;
      const cancel = async () => {
        if ((state.taskId !== body.task_id || state.loadEpoch !== submittedEpoch)
            && !canReattachAssistantRequest(activeRequest)) return;
        cancelButton.disabled = true;
        try {
          await postJSON('/api/explain/cancel', { task_id: body.task_id, request_id: body.request_id });
          if (cancelButton.onclick === cancel && ownsAssistantRequest(activeRequest)
              && (state.loadEpoch === submittedEpoch || canReattachAssistantRequest(activeRequest))) {
            $('assistant-status').textContent = '已登记取消，等待服务端确认。已发出的调用可能仍会计费。';
          }
        } catch (e) {
          if (cancelButton.onclick === cancel && ownsAssistantRequest(activeRequest)
              && (state.loadEpoch === submittedEpoch || canReattachAssistantRequest(activeRequest))) {
            $('assistant-status').textContent = '取消未确认：' + e.message;
            cancelButton.disabled = false;
          }
        }
      };
      cancelButton.onclick = cancel;
    }
    button.disabled = true;
    button.classList.add('busy');
    $('assistant-status').textContent = '正在等待服务响应…';
    try {
      const v = await postJSON('/api/assistant/run', body);
      if (state.taskId !== body.task_id || state.loadEpoch !== submittedEpoch) {
        if (!canReattachAssistantRequest(activeRequest)) {
          if (ownsAssistantRequest(activeRequest)) $('assistant-status').textContent =
            '本次请求已结束；任务依据或清单已变化，请核对草稿后再决定是否重新生成。';
          return;
        }
      }
      if (!ownsAssistantRequest(activeRequest)) return;
      $('assistant-status').textContent = (v.selected_role ? '计划角色：' + v.selected_role + ' · ' : '')
        + (v.message || v.status)
        + (v.draft && v.draft.status === 'generated' ? ' · 仍需语义审阅与人工复核' : '');
      // Phase 4I I1：页面明确区分服务故障、配置不可用、策略拦截与语义澄清。
      const gd = v.generation_diagnostic;
      if (gd && gd.safe_message) $('assistant-status').textContent += ' · 生成阶段：' + gd.safe_message;
      const d = v.triage_diagnostic;
      if (d && d.source && d.source !== 'ok') {
        const labels = {
          config: '本地配置不可用', provider: '自动理解服务故障',
          policy: '本地策略拦截', semantic: '语义需澄清',
          context: '上下文或依据变化'
        };
        $('assistant-status').textContent += ' · 本次状态来源：'
          + (labels[d.source] || d.source)
          + (d.http_status ? '（HTTP ' + d.http_status + '）' : '')
          + (d.test_double ? ' · 离线替身' : '')
          + (d.safe_message ? ' · ' + d.safe_message : '');
        // HTTP 451：地域封锁必须显式可读，不能被笼统「服务故障/网络不通」吞掉。
        // reason_code 必须与本次真实 HTTP 状态一致；非 451 回执上的陈旧或伪造原因码
        // 不得让页面声称地域封锁。
        if (d.reason_code === 'upstream_region_unavailable' && d.http_status === 451) {
          $('assistant-status').textContent +=
            ' · 上游地域限制（非模型判断错误／非本地网络故障）';
        }
      }
      if (v.draft) {
        state.explainId = v.draft.draft_id;
        await renderExplanations();
        if (state.taskId !== body.task_id || state.loadEpoch !== submittedEpoch) {
        if (!canReattachAssistantRequest(activeRequest)) {
          if (ownsAssistantRequest(activeRequest)) $('assistant-status').textContent =
            '本次请求已结束；任务依据或清单已变化，请核对草稿后再决定是否重新生成。';
          return;
        }
      }
      if (!ownsAssistantRequest(activeRequest)) return;
      }
      if (v.resolved_scope) {
        const s = v.resolved_scope;
        const ids = (s.requested_refs || []);
        $('assistant-status').textContent += ' · 请求范围 ' + s.kind
          + '（' + ids.length + ' 项，清单版本 ' + String(s.ordinal_basis || '').slice(0, 8)
          + '）· 必要依赖 ' + ((s.dependency_refs || []).length)
          + ' 项 · 排除 ' + ((s.excluded_refs || []).length) + ' 项';
      }
      if (body.scope && body.scope.kind === 'refs') {
        const picked = body.scope.refs.map((id) => {
          const f = (state.facts || []).find((x) => String(x.fact_id) === id);
          return f ? fieldLabel(f.field_code || id) + '（' + factPeriodText(f)
            + '，' + factUnitText(f) + '）' : id;
        });
        $('assistant-status').textContent += ' · 本次手选：' + picked.join('、');
      }
      if (v.status === 'read') {
        // 只显示服务端按范围实际返回的事实条数；不额外展开任务全量事实。
        $('assistant-status').textContent += ' · 本次返回事实 '
          + ((v.data || {}).facts || []).length + ' 条';
      }
      if (v.logical_request_id) {
        $('assistant-status').textContent += ' · 逻辑请求 ' + v.logical_request_id;
      }
    } catch (e) {
      if (state.taskId !== body.task_id || state.loadEpoch !== submittedEpoch) {
        if (!canReattachAssistantRequest(activeRequest)) {
          if (ownsAssistantRequest(activeRequest)) $('assistant-status').textContent =
            '本次请求已结束；任务依据或清单已变化，请核对草稿后再决定是否重新生成。';
          return;
        }
      }
      if (!ownsAssistantRequest(activeRequest)) return;
      // 失败保留用户本次选择，重试必须由用户再次点击，不自动换角色/范围。
      if (e.status === 409) {
        state.view = null;
        $('assistant-status').textContent = '当前清单已变化，未执行本次请求；请重新选择任务并核对，输入已保留。';
      } else {
        $('assistant-status').textContent = '请求结果待核对：' + e.message + '；输入和范围已保留，请先核对状态再决定是否重试。';
      }
    } finally {
      if (ownsAssistantRequest(activeRequest)) {
        button.disabled = false;
        button.classList.remove('busy');
        cancelButton.hidden = true;
        cancelButton.onclick = null;
        state.assistantRequest = null;
      }
    }
  };
  $('assistant-mode').onchange = syncScopeControls;
  $('assistant-scope-all').onchange = syncScopeControls;
  $('assistant-scope-refs').onchange = syncScopeControls;
  syncScopeControls();
  $('btn-recalc').onclick = () => write('/api/recalc', { task_id: state.taskId },
    '已重算（重算不等于复核通过）');
  $('btn-preview').onclick = async () => {
    if (state.importing || !state.view || state.loadedTaskId !== state.taskId) {
      toast('任务视图尚未就绪，请重新选择任务。', 'err');
      return;
    }
    const kind = $('export-kind').value;
    const taskId = state.taskId;
    const epoch = state.loadEpoch;
    try {
      const p = await getJSON('/api/export/preview?task_id='
        + encodeURIComponent(taskId) + '&kind=' + kind);
      if (state.taskId !== taskId || state.loadEpoch !== epoch) return;
      state.preview = p;
      renderPreview(p);
    } catch (e) { toast('预览失败\n' + e.message, 'err'); }
  };
  try {
    await reloadAll();
  } catch (e) {
    toast('载入失败\n' + e.message, 'err');
  }
});
