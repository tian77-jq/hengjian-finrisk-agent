/* 工作流页面：只渲染 /api/workflow 与 /api/workflow/run 的结果。
 * 前端不判断业务、不推断状态——所有 status 都是服务端算出来的字符串。 */
(function () {
  "use strict";

  var TOKEN = (document.querySelector('meta[name="finrisk-token"]') || {}).content || "";
  var state = { workflows: [], coverage: {}, active: null, taskId: null, tasks: [], visit: 0, busy: false };
  var $ = function (id) { return document.getElementById(id); };

  function api(path, options) {
    var opt = options || {};
    var headers = { "X-Finrisk-Token": TOKEN };
    if (opt.body) { headers["Content-Type"] = "application/json"; }
    return fetch(path, {
      method: opt.method || "GET",
      headers: headers,
      body: opt.body ? JSON.stringify(opt.body) : undefined
    }).then(function (r) {
      return r.json().then(function (data) {
        if (!r.ok) { throw new Error((data && data.message) || ("HTTP " + r.status)); }
        return data;
      });
    });
  }

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) { node.className = cls; }
    if (text !== undefined && text !== null) { node.textContent = String(text); }
    return node;
  }

  var STATUS_LABEL = {
    completed: '执行结束',
    ready: "可执行", missing: "技能未登记", not_implemented: "有契约无执行体",
    needs_confirmation: "待人工确认", ok: "已完成", failed: "失败", skipped: "已跳过",
    runnable: "整链可编排", blocked: "整链不可运行",
    covered: "已覆盖", declared: "有契约无执行体", not_applicable: "不适用"
  };
  var STATUS_CLASS = {
    ready: "ok", ok: "ok", runnable: "ok", covered: "ok",
    needs_confirmation: "warn", declared: "warn", not_implemented: "warn",
    skipped: "warn", blocked: "bad", failed: "bad", missing: "bad"
  };

  function badge(status) {
    var cls = STATUS_CLASS[status] || "";
    return el("span", "tag " + cls, STATUS_LABEL[status] || status);
  }

  function syncRunControl() {
    var wf = state.workflows.filter(function(w) {return w.wf_id === state.active;})[0];
    var task = state.tasks.filter(function(t) {return t.task_id === state.taskId;})[0];
    var reason = !wf ? '正在读取工作流' : '';
    if (wf && wf.line !== 'wealth_edu' && wf.line !== 'shared') {
      if (!task) { reason = '请先选择任务'; }
      else if (task.task_type !== wf.line) {
        reason = '当前任务类型 ' + task.task_type + ' 与当前链 ' + wf.line + ' 不匹配，请重新选择任务或业务链。';
      }
    }
    $('run-guard').textContent = reason;
    $('btn-run').disabled = state.busy || Boolean(reason);
    $('btn-run').textContent = state.busy ? '运行中…' : '运行当前链';
  }

  // ---- 任务列表 -----------------------------------------------------------
  function renderTasks() {
    syncRunControl();
    var box = $("task-list");
    box.innerHTML = "";
    var active = state.workflows.filter(function(w) {return w.wf_id === state.active;})[0];
    if (active && active.line === 'wealth_edu') {
      $('task-meta').textContent='产品上下文：使用显式提供的产品材料或演练样例，不绑定财报任务。';
      return;
    }
    if (!state.tasks.length) {
      box.appendChild(el("div", "f-empty", "库里还没有任务。"));
    }
    state.tasks.forEach(function (t) {
      var item = el("div", "f-task" + (t.task_id === state.taskId ? " active" : ""));
      item.appendChild(el("div", "", t.display || t.task_id));
      item.appendChild(el("div", "tid", t.task_id + "｜" + (t.state || "")));
      item.addEventListener("click", function () {
        state.taskId = t.task_id;
        state.visit++;
        load();
      });
      box.appendChild(item);
    });
    var meta = $("task-meta");
    var cur = state.tasks.filter(function (t) { return t.task_id === state.taskId; })[0];
    if (cur) {
      meta.innerHTML = "";
      meta.appendChild(el("div", "", "类型：" + (cur.task_type || "—")));
      meta.appendChild(el("div", "", "期间：" + (cur.period || "—")));
      meta.appendChild(el("div", "", "关注：" + ((cur.focus || []).join("、") || "—")));
      meta.appendChild(el("div", "", "文件：" + (Array.isArray(cur.documents) ? cur.documents.length : "—")
        + "｜结论：" + (typeof cur.claims?.total === 'number' ? cur.claims.total : "—")));
    }
  }

  // ---- 覆盖卡片 -----------------------------------------------------------
  function renderCoverage() {
    var box = $("cover");
    box.innerHTML = "";
    var cov = state.coverage;
    var line = null;
    if (cov && cov.lines) {
      cov.lines.forEach(function (l) { if (l.workflow_id === state.active) { line = l; } });
    }
    if (!line) { return; }
    line.nodes.forEach(function (n) {
      var card = el("div", "f-cv");
      card.appendChild(el("div", "t", n.n + " · " + n.title));
      var s = el("div", "s", STATUS_LABEL[n.status] || n.status);
      card.appendChild(s);
      if (n.reason) { card.appendChild(el("div", "s", n.reason)); }
      box.appendChild(card);
    });
  }

  // ---- 主链 ---------------------------------------------------------------
  function renderChain() {
    var wf = state.workflows.filter(function (w) { return w.wf_id === state.active; })[0];
    var box = $("chain");
    box.innerHTML = "";
    if (!wf) { box.appendChild(el("div", "f-empty", "没有这条工作流")); return; }

    var exec = {};
    (wf.execution || []).forEach(function (r) { exec[r.skill_id] = r; });
    var nmap = {};
    var cov = state.coverage;
    if (cov && cov.lines) {
      cov.lines.forEach(function (l) {
        if (l.workflow_id !== wf.wf_id) { return; }
        l.nodes.forEach(function (n) {
          n.nodes.forEach(function (d) { nmap[d.skill_id] = n.n; });
        });
      });
    }
    var aux = {};
    if (cov && cov.lines) {
      cov.lines.forEach(function (l) {
        if (l.workflow_id !== wf.wf_id) { return; }
        (l.auxiliary || []).forEach(function (a) { aux[a.skill_id] = a.why; });
      });
    }

    var head = el("div", "f-card");
    head.appendChild(el("h2", "", wf.name + "｜" + wf.wf_id));
    var bar = el("div", "tags");
    bar.appendChild(badge(wf.status));
    bar.appendChild(el("span", "tag", "入口 " + wf.entry));
    bar.appendChild(el("span", "tag", "主产出 " + wf.terminal));
    bar.appendChild(el("span", "tag", wf.steps.length + " 步"));
    head.appendChild(bar);
    var notes = el("div", "f-note");
    (wf.notes || []).forEach(function (t) { notes.appendChild(el("div", "", "· " + t)); });
    if (wf.problems && wf.problems.length) {
      wf.problems.forEach(function (p) {
        notes.appendChild(el("div", "", "阻碍：" + p));
      });
    }
    head.appendChild(notes);
    box.appendChild(head);

    var chain = el("div", "f-chain");
    chain.style.marginTop = "12px";
    wf.steps.forEach(function (step) {
      var row = el("div", "f-step");
      row.appendChild(el("div", "seq", String(step.seq)));
      var mid = el("div");
      var title = el("div");
      title.appendChild(el("span", "nm", step.name));
      title.appendChild(el("span", "sid", step.skill_id));
      mid.appendChild(title);

      var tags = el("div", "tags");
      if (nmap[step.skill_id]) { tags.appendChild(el("span", "tag n", nmap[step.skill_id])); }
      var r = exec[step.skill_id] || {};
      if (r.mode) {
        var modeText = r.mode === "skill" ? "代码执行"
          : (r.mode === "router_skill" ? "路由+代码" : "模型节点");
        tags.appendChild(el("span", "tag mode", modeText));
      }
      if (r.ontology) {
        tags.appendChild(el("span", "tag", "本体 " + r.ontology.concepts.length + " 概念"));
      }
      if (r.model_role && r.model_role !== "none") {
        tags.appendChild(el("span", "tag", "模型：" + r.model_role));
      }
      if (r.model_connected === false && r.mode === "agent") {
        tags.appendChild(el("span", "tag bad", "模型未接通"));
      }
      if (step.optional) { tags.appendChild(el("span", "tag opt", "可选节点")); }
      if (aux[step.skill_id]) { tags.appendChild(el("span", "tag", "共用辅助")); }
      mid.appendChild(tags);

      if (r.note) { mid.appendChild(el("div", "why", r.note)); }
      if (aux[step.skill_id]) { mid.appendChild(el("div", "why", aux[step.skill_id])); }
      (step.reasons || []).forEach(function (why) {
        mid.appendChild(el("div", "why", "· " + why));
      });
      row.appendChild(mid);
      row.appendChild(badge(step.status));
      chain.appendChild(row);
    });
    box.appendChild(chain);
  }

  // ---- 运行 ---------------------------------------------------------------
  // 节点"跑完了"和"这一步的业务结论成立"是两件事。
  // needs_info / partial 必须单独显示，否则绿色的「已完成」会替缺输入背书。
  var OUT_LABEL = { needs_info: "跑完了·缺输入", partial: "跑完了·部分",
                    blocked: "跑完了·被阻断" };
  var OUT_CLASS = { needs_info: "warn", partial: "warn", blocked: "bad" };

  function outStatus(out) {
    if (!out || typeof out !== "object") { return null; }
    var s = out.status;
    return (typeof s === "string" && s !== "ok") ? s : null;
  }

  function stepBadge(step, out) {
    if (step.business_status && step.business_status !== 'not_evaluated') {
      return el('span', 'tag ' + (step.business_status === 'satisfied' ? 'ok' : 'warn'),
        businessLabel(step.business_status));
    }
    var gap = outStatus(out);
    if (step.status === "ok" && gap && OUT_LABEL[gap]) {
      return el("span", "tag " + OUT_CLASS[gap], OUT_LABEL[gap]);
    }
    return badge(step.status);
  }

  function businessLabel(status) {
    return ({satisfied:'核对条件满足',partial:'部分可核对',needs_info:'资料不足',
      blocked:'业务被阻断',failed:'执行失败',not_evaluated:'业务结果未核验'})[status] || status;
  }

  function renderRun(report) {
    var panel = $("run-panel");
    panel.hidden = false;
    panel.innerHTML = "";
    var head = el("h3", "", "运行结果");
    panel.appendChild(head);

    var outs = report.outputs || {};
    var gaps = (report.steps || []).filter(function (s) {
      return s.status === "ok" && outStatus(outs[s.skill_id]);
    });

    var bar = el("div", "tags");
    if (gaps.length && report.status === "completed") {
      bar.appendChild(el("span", "tag warn", "已完成（含缺口）"));
    } else {
      bar.appendChild(badge(report.status));
    }
    bar.appendChild(el("span", "tag", report.wf_id));
    bar.appendChild(el('span', 'tag', '执行状态：' + report.execution_status));
    bar.appendChild(el('span', 'tag ' + (report.business_status === 'satisfied' ? 'ok' : 'warn'),
      '业务状态：' + businessLabel(report.business_status)));
    bar.appendChild(el('span', 'tag', '交付状态：' + ({pending_confirmation:'待人工确认',
      not_requested:'未请求',not_written:'未写入',written:'文件已写入（资格另核）'})[report.delivery_status]));
    if (gaps.length) {
      bar.appendChild(el("span", "tag warn", gaps.length + " 步缺输入/仅部分"));
    }
    var inp = report.inputs || {};
    if (inp.product_source === "builtin_sample") {
      bar.appendChild(el("span", "tag warn", "使用内置样例产品（演示数据）"));
    }
    if (outs['calc.run']?.recalc) { bar.appendChild(el("span", "tag warn", "本次触发了重算")); }
    if (report.optional_failures && report.optional_failures.length) {
      bar.appendChild(el("span", "tag warn",
        "可选节点失败 " + report.optional_failures.length));
    }
    panel.appendChild(bar);

    if (report.error) {
      panel.appendChild(el("div", "f-err", report.error));
    }

    var list = el("div", "f-chain");
    list.style.marginTop = "10px";
    (report.steps || []).forEach(function (step) {
      var cls = step.status === "ok" ? "done-ok"
        : (step.status === "failed" ? "done-fail"
          : (step.status === "skipped" ? "done-skip" : ""));
      var row = el("div", "f-step " + cls);
      row.appendChild(el("div", "seq", String(step.seq)));
      var mid = el("div");
      mid.appendChild(el("span", "nm", step.name));
      mid.appendChild(el("span", "sid", step.skill_id));
      (step.reasons || []).forEach(function (why) {
        mid.appendChild(el("div", "why", "· " + why));
      });
      var out = (report.outputs || {})[step.skill_id];
      if (out && step.status === "ok") {
        mid.appendChild(el("div", "f-out", summarize(out)));
      }
      row.appendChild(mid);
      row.appendChild(stepBadge(step, out));
      list.appendChild(row);
    });
    panel.appendChild(list);
  }

  function summarize(value) {
    if (value === null || value === undefined) { return ""; }
    if (typeof value !== "object") { return String(value).slice(0, 300); }
    // 优先取"结论类"字段：直接甩一整段 JSON 会让人看不出这一步到底判了什么。
    var pick = ["verdict", "status", "gate_status", "one_line", "headline",
      "counts", "reasons", "policy"];
    var out = {};
    pick.forEach(function (k) {
      if (value[k] !== undefined && value[k] !== null) { out[k] = value[k]; }
    });
    if (!Object.keys(out).length) {
      Object.keys(value).slice(0, 4).forEach(function (k) {
        var v = value[k];
        if (v !== null && typeof v !== "object") { out[k] = v; }
      });
    }
    var text;
    try {
      text = JSON.stringify(out, null, 1);
    } catch (e) {
      return "(无法序列化)";
    }
    return text.length > 600 ? text.slice(0, 600) + " …" : text;
  }

  function runCurrent() {
    var btn = $("btn-run");
    if (btn.disabled) { return; }
    var visit = state.visit;
    var wf = state.workflows.filter(function(w) {return w.wf_id === state.active;})[0];
    state.busy = true;
    syncRunControl();
    api("/api/workflow/run", {
      method: "POST",
      body: {
        workflow_id: state.active,
        task_id: wf && wf.line === 'wealth_edu' ? null : state.taskId,
        query: $('opt-query').value,
        confirm: $("opt-confirm").checked,
        allow_recalc: $("opt-recalc").checked,
        include_web: $("opt-web").checked,
        use_sample: $("opt-sample").checked
      }
    }).then(function (report) {
      if (visit !== state.visit) { return; }
      renderRun(report);
      return load(true);
    }).catch(function (err) {
      if (visit !== state.visit) { return; }
      var panel = $("run-panel");
      panel.hidden = false;
      panel.innerHTML = "";
      panel.appendChild(el("h3", "", "运行被拒绝"));
      panel.appendChild(el("div", "f-err", err.message));
    }).then(function () {
      state.busy = false;
      syncRunControl();
    });
  }

  // ---- 装配 ---------------------------------------------------------------
  function renderTabs() {
    var box = $("tabs");
    box.innerHTML = "";
    state.workflows.forEach(function (wf) {
      var tab = el("div", "f-tab" + (wf.wf_id === state.active ? " on" : ""));
      tab.appendChild(el("span", "", wf.name + " "));
      tab.appendChild(el("span", "n", wf.steps.length + "步"));
      tab.addEventListener("click", function () {
        state.active = wf.wf_id;
        state.visit++;
        $("run-panel").hidden = true;
        renderTasks(); renderTabs(); renderChain(); renderCoverage();
      });
      box.appendChild(tab);
    });
  }

  function load(keepRun) {
    var visit = state.visit;
    var qs = state.taskId ? ("?task_id=" + encodeURIComponent(state.taskId)) : "";
    return api("/api/workflow" + qs).then(function (data) {
      if (visit !== state.visit) { return; }
      state.workflows = data.workflows || [];
      state.coverage = data.n_coverage || {};
      if (!state.active && state.workflows.length) {
        state.active = state.workflows[0].wf_id;
      }
      if (!state.workflows.filter(function (w) { return w.wf_id === state.active; }).length
          && state.workflows.length) {
        state.active = state.workflows[0].wf_id;
      }
      $("pill-skills").textContent = "技能 " + data.skills.implemented + "/"
        + data.skills.total + " 已实现";
      renderTasks(); renderTabs(); renderChain(); renderCoverage();
      if (!keepRun) { $("run-panel").hidden = true; }
    });
  }

  function boot() {
    api("/api/bootstrap").then(function (data) {
      state.tasks = (data.tasks || []).map(function (t) {
        return t;
      });
      $("pill-mode").textContent = (data.workspace && data.workspace.label) || "工作区";
      if (state.tasks.length) { state.taskId = state.tasks[0].task_id; }
      return load();
    }).catch(function (err) {
      $("chain").innerHTML = "";
      $("chain").appendChild(el("div", "f-err", "加载失败：" + err.message));
    });
    $("btn-run").addEventListener("click", runCurrent);
  }

  boot();
})();
