/* 第三类业务页面：产品要素核对 + 多轮上下文。
 *
 * 两条原则：
 * 1. 页面不算数。所有判定都由服务端 `finrisk.wealth.review` 给，前端只负责
 *    收集字段和展示结果——否则"页面说通过、服务端说不行"就会互相打架。
 * 2. 样例不是案例。载入样例只在表单里填值，标题与状态区都写明来源。
 */
(() => {
  const token = document.querySelector('meta[name="finrisk-token"]').content;
  const $ = (id) => document.getElementById(id);

  const state = { options: null, sampleNote: "", session: null, busy: false,
    lastReview: null };

  async function call(url, body) {
    const response = await fetch(url, {
      method: body ? "POST" : "GET",
      headers: { "X-Finrisk-Token": token, ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
    const data = await response.json().catch(() => ({ message: "响应不是 JSON" }));
    if (!response.ok) throw new Error(data.message || data.error || `HTTP ${response.status}`);
    return data;
  }

  function fill(select, entries, selected) {
    select.innerHTML = "";
    for (const [value, label] of entries) {
      const opt = document.createElement("option");
      opt.value = value;
      opt.textContent = label;
      if (String(value) === String(selected)) opt.selected = true;
      select.appendChild(opt);
    }
  }

  function setStatus(text) { $("w-status").textContent = text; }

  function applyOptions(options) {
    fill($("p-type"), Object.entries(options.product_types));
    fill($("p-rating"), options.risk_ratings.map((r) => [r, r]));
    fill($("p-freq"), Object.entries(options.open_frequencies));
    fill($("i-tol"), options.tolerances.map((c) => [c, c]));
    // 只做显示翻译：值仍然是服务端认的 low/medium/high，中文标签不参与判定。
    const LIQ = { low: "低（近期不动这笔钱）", medium: "中", high: "高（可能随时要用）" };
    fill($("i-liq"), options.liquidity_needs.map((v) => [v, LIQ[v] || v]));
  }

  function readProduct() {
    return {
      product_code: $("p-code").value.trim(),
      full_name: $("p-name").value.trim(),
      issuer: $("p-issuer").value.trim(),
      product_type: $("p-type").value,
      risk_rating: $("p-rating").value,
      inception_date: $("p-date").value.trim(),
      currency: "CNY",
      fees: {
        management_fee: $("p-mgmt").value === "" ? null : Number($("p-mgmt").value),
        custody_fee: $("p-cust").value === "" ? null : Number($("p-cust").value),
        subscription_fee: $("p-sub").value === "" ? null : Number($("p-sub").value),
        service_fee: $("p-svc").value === "" ? null : Number($("p-svc").value),
      },
      benchmark: $("p-bench").value.trim(),
      open_frequency: $("p-freq").value,
      lockup_days: $("p-lock").value === "" ? null : Number($("p-lock").value),
    };
  }

  function readInvestor() {
    const blank = ["i-tol", "i-liq", "i-hor", "i-exp"].every((id) => $(id).value === "");
    if (blank) return null;                       // 全空 = 没给，不是"默认低风险"
    return {
      tolerance: $("i-tol").value,
      liquidity_need: $("i-liq").value,
      horizon_years: $("i-hor").value === "" ? null : Number($("i-hor").value),
      experience_years: $("i-exp").value === "" ? null : Number($("i-exp").value),
    };
  }

  function writeProduct(p) {
    $("p-code").value = p.product_code ?? "";
    $("p-name").value = p.full_name ?? "";
    $("p-issuer").value = p.issuer ?? "";
    $("p-type").value = p.product_type ?? $("p-type").value;
    $("p-rating").value = p.risk_rating ?? $("p-rating").value;
    $("p-date").value = p.inception_date ?? "";
    $("p-bench").value = p.benchmark ?? "";
    $("p-freq").value = p.open_frequency ?? $("p-freq").value;
    $("p-lock").value = p.lockup_days ?? "";
    const fees = p.fees || {};
    for (const [id, key] of [["p-mgmt", "management_fee"], ["p-cust", "custody_fee"],
                             ["p-sub", "subscription_fee"], ["p-svc", "service_fee"]]) {
      $(id).value = fees[key] ?? "";
    }
  }

  function writeInvestor(inv) {
    $("i-tol").value = inv.tolerance;
    $("i-liq").value = inv.liquidity_need;
    $("i-hor").value = inv.horizon_years;
    $("i-exp").value = inv.experience_years;
  }

  const LEVEL_TEXT = { block: "拦截", warn: "提示", info: "说明" };

  function renderFindings(rows) {
    const box = $("w-findings");
    box.innerHTML = "";
    if (!rows.length) {
      const p = document.createElement("div");
      p.className = "w-empty";
      p.textContent = "要素检查未发现问题——这只代表材料内部自洽，不代表合规或可销售。";
      box.appendChild(p);
      return;
    }
    for (const row of rows) {
      const div = document.createElement("div");
      div.className = "w-finding";
      const lv = document.createElement("span");
      lv.className = `w-lv ${row.level}`;
      lv.textContent = LEVEL_TEXT[row.level] || row.level;
      const body = document.createElement("div");
      const msg = document.createElement("div");
      msg.textContent = row.message;
      const code = document.createElement("div");
      code.className = "w-code";
      code.textContent = `${row.code} · ${row.field}`;
      body.append(msg, code);
      div.append(lv, body);
      box.appendChild(div);
    }
  }

  function render(payload) {
    const verdict = $("w-verdict");
    verdict.className = `w-verdict ${payload.verdict}`;
    const labels = { passed: "能出结论", blocked: "不能出结论", needs_info: "信息不足" };
    verdict.innerHTML = "";
    const title = document.createElement("div");
    title.className = "t";
    title.textContent = `${labels[payload.verdict] || payload.verdict}：${payload.headline || ""}`;
    const sub = document.createElement("div");
    sub.className = "w-empty";
    const s = payload.summary;
    sub.textContent = `拦截 ${s.block} · 提示 ${s.warn} · 说明 ${s.info}；`
      + `产品 ${payload.identity.product_code || "（无代码）"} / ${payload.identity.risk_rating || "（无等级）"}`;
    verdict.append(title, sub);

    renderFindings([...(payload.identity_findings || []), ...(payload.elements.findings || [])]);

    const suit = payload.suitability;
    const suitBox = $("w-suit");
    suitBox.className = suit.verdict === "mismatch" || suit.verdict === "insufficient" ? "" : "";
    suitBox.innerHTML = "";
    const line = document.createElement("div");
    line.textContent = payload.suitability.one_line || suit.verdict;
    suitBox.appendChild(line);
    if (suit.gaps && suit.gaps.length) {
      const ul = document.createElement("ul");
      ul.className = "w-bound";
      for (const gap of suit.gaps) {
        const li = document.createElement("li");
        li.textContent = gap;
        ul.appendChild(li);
      }
      suitBox.appendChild(ul);
    }
    const meta = document.createElement("div");
    meta.className = "w-code";
    meta.textContent = `verdict=${suit.verdict} · 产品 ${suit.product_rating || "—"} · 承受 ${suit.tolerance || "—"}`;
    suitBox.appendChild(meta);

    const bound = $("w-boundary");
    bound.innerHTML = "";
    for (const item of payload.boundary || []) {
      const li = document.createElement("li");
      li.textContent = item;
      bound.appendChild(li);
    }
  }

  // ---- 主题：与主工作台同一套键，不另开一份偏好 --------------------------
  function initTheme() {
    const key = "finrisk-theme";
    const forced = new URLSearchParams(location.search).get("theme");
    let saved = null;
    try { saved = localStorage.getItem(key); } catch (e) { saved = null; }
    const system = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
    const apply = (t) => {
      if (t === "dark") document.documentElement.dataset.theme = "dark";
      else if (t === "light") document.documentElement.dataset.theme = "light";
      else delete document.documentElement.dataset.theme;
      const btn = $("theme-toggle");
      if (btn) btn.textContent = document.documentElement.dataset.theme === "dark" ? "☀️ 浅色" : "🌙 深色";
    };
    const initial = (forced === "light" || forced === "dark") ? forced
      : (saved === "dark" || saved === "light" ? saved : system);
    apply(initial);
    const btn = $("theme-toggle");
    if (btn) btn.onclick = () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      apply(next);
      try { localStorage.setItem(key, next); } catch (e) { /* 本机单用户 */ }
    };
  }

  async function boot() {
    initTheme();
    try {
      const data = await call("/api/wealth/sample");
      state.options = data.options;
      state.sampleNote = data.note;
      applyOptions(data.options);
      writeProduct(data.product);
      writeInvestor(data.investor);
      setStatus(`${data.note}｜字段已填好，点「开始核对」才判定。`);
      $("w-badges").innerHTML = `<span class="pill">判定由服务端完成</span>`
        + `<span class="pill">不给购买建议</span>`
        + `<span class="pill">不做收益预测</span>`;
    } catch (err) {
      setStatus(`初始化失败：${err.message}`);
    }
  }

  async function doReview() {
    if (state.busy) return;
    state.busy = true;
    setStatus("核对中……");
    try {
      const payload = await call("/api/wealth/review", {
        product: readProduct(),
        investor: readInvestor(),
      });
      render(payload);
      state.lastReview = payload;
      setStatus(`核对完成：${payload.verdict}。结论只看要素与适当性，不评价产品优劣。`);
      $("btn-deliver").disabled = true;      // 换了核对结果，旧预览必须作废
      $("w-deliver-preview").hidden = true;
      $("w-deliver-note").textContent =
        "核对结果已更新：请重新预览草稿。正式交付需要人工逐条复核，当前为 0 条，因此只能出草稿。";
    } catch (err) {
      setStatus(`核对失败：${err.message}`);
    } finally {
      state.busy = false;
    }
  }

  // ---- 交付：先预览，再确认 ---------------------------------------------
  function signoff() {
    return {
      reviewer: $("w-signer").value.trim(),
      decision: "approve",
      signed_at: $("w-signed-at").value.trim(),
    };
  }

  async function deliverPreview() {
    if (!state.lastReview) {
      $("w-deliver-note").textContent = "先做一次核对，才有可交付的内容。";
      return;
    }
    $("w-deliver-note").textContent = "正在检查交付条件…";
    try {
      const payload = await call("/api/deliver", {
        review: { ...state.lastReview, human_reviewed: false },
        signoff: signoff(),
        kind: "draft",
        confirm: false,
      });
      const box = $("w-deliver-preview");
      box.hidden = false;
      box.textContent = payload.preview;
      $("btn-deliver").disabled = false;
      const warn = (payload.warnings || []).join("；");
      $("w-deliver-note").textContent = `预览就绪（未落盘）：摘要 ${payload.digest.slice(0, 16)}`
        + (warn ? `；${warn}` : ""); 
    } catch (err) {
      $("btn-deliver").disabled = true;
      $("w-deliver-note").textContent = "不能交付：" + err.message;
    }
  }

  async function deliverWrite() {
    if (!state.lastReview) return;
    $("btn-deliver").disabled = true;
    $("w-deliver-note").textContent = "正在写文件…";
    try {
      const payload = await call("/api/deliver", {
        review: { ...state.lastReview, human_reviewed: false },
        signoff: signoff(),
        kind: "draft",
        confirm: true,
      });
      $("w-deliver-note").textContent =
        `已写入 ${payload.names.join("、")}；摘要 ${payload.digest.slice(0, 16)}。`
        + "这只证明文件写成功了，不证明结论被复核过。";
    } catch (err) {
      $("w-deliver-note").textContent = "写入被拒绝：" + err.message;
      $("btn-deliver").disabled = false;
    }
  }

  // ---- 多轮上下文 -------------------------------------------------------
  function appendMsg(text, meta, mine) {
    const div = document.createElement("div");
    div.className = `w-msg${mine ? " me" : ""}`;
    const m = document.createElement("div");
    m.className = "meta";
    m.textContent = meta;
    const body = document.createElement("div");
    body.textContent = text;
    div.append(m, body);
    $("w-chat").appendChild(div);
    $("w-chat").scrollTop = $("w-chat").scrollHeight;
  }

  const ACTION_TEXT = {
    inherit: "沿用上一轮",
    override: "更新了条件",
    clarify: "需要问清楚",
    switch_task: "换任务",
    empty_input: "空输入",
  };

  async function chat() {
    const input = $("w-chat-input");
    const text = input.value.trim();
    if (!text) return;
    input.value = "";
    appendMsg(text, "我", true);
    try {
      if (!state.session) {
        const opened = await call("/api/dialogue/open", { line: "wealth_edu" });
        state.session = opened.session_id;
      }
      const slots = {};
      const code = $("p-code").value.trim();
      if (code) slots.entity = code;
      const turn = await call("/api/dialogue/turn", {
        session_id: state.session, utterance: text, slots,
      });
      const eff = turn.effective || {};
      const parts = [];
      if (eff.entity) parts.push(`主体 ${eff.entity}`);
      if (eff.metrics && eff.metrics.length) parts.push(`指标 ${eff.metrics.join("、")}`);
      const head = `[${ACTION_TEXT[turn.action] || turn.action}] 第 ${turn.turn} 轮`;
      let reply;
      if (turn.clarification) {
        reply = `${turn.clarification.question}（原因：${turn.clarification.reason}）`;
      } else {
        reply = `记下了：${parts.length ? parts.join("；") : "本轮没有新的条件"}。`
          + `当前生效条件 ${Object.keys(eff).filter((k) => eff[k] && String(eff[k]).length).length} 项。`;
      }
      appendMsg(reply, head, false);
    } catch (err) {
      appendMsg(`出错：${err.message}`, "错误", false);
    }
  }

  $("btn-review").addEventListener("click", doReview);
  $("btn-deliver-preview").addEventListener("click", deliverPreview);
  $("btn-deliver").addEventListener("click", deliverWrite);
  $("btn-sample").addEventListener("click", async () => {
    const data = await call("/api/wealth/sample");
    writeProduct(data.product);
    writeInvestor(data.investor);
    setStatus(`${data.note}｜已载入正常样例。`);
  });
  $("btn-broken").addEventListener("click", async () => {
    const data = await call("/api/wealth/sample");
    writeProduct(data.broken_product);
    writeInvestor({ tolerance: "C2", liquidity_need: "high", horizon_years: 0.5, experience_years: 0.2 });
    setStatus("已载入故障样例：它能演示产品「挡住」，而不是「放过」。");
  });
  $("btn-clear-inv").addEventListener("click", () => {
    for (const id of ["i-hor", "i-exp"]) $(id).value = "";
    $("i-tol").selectedIndex = -1;
    $("i-liq").selectedIndex = -1;
    setStatus("投资者信息已清空：这种情况下核对会给「信息不足」，不会默认放行。");
  });
  $("btn-chat").addEventListener("click", chat);
  $("w-chat-input").addEventListener("keydown", (e) => { if (e.key === "Enter") chat(); });

  const launchPrompt = new URLSearchParams(location.search).get("prompt");
  if (launchPrompt) $("w-chat-input").value = launchPrompt;

  boot();
})();
