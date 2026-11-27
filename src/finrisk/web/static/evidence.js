/* 资料速查页：本地知识库 + （可选）公开网页。
 *
 * 三条原则：
 * 1. 页面不加工结论。命中的原文、分数、链接都由服务端原样带回，这里只排版；
 *    任何"看着像结论"的说法都不在页面里生成。
 * 2. 出网要显式。网页通道默认不勾，勾了才发请求——它真的会产生费用，
 *    而费用本系统观测不到，页面不写金额。
 * 3. 失败要看得见。某条通道报错就把原因显示出来，不能用空列表糊过去。
 */
(() => {
  const token = document.querySelector('meta[name="finrisk-token"]').content;
  const $ = (id) => document.getElementById(id);

  const state = { config: null, busy: false, lastBundle: null };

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

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function tag(text, kind) {
    return el("span", "e-tag" + (kind ? " " + kind : ""), text);
  }

  const STATUS_KIND = { ok: "ok", empty: "warn", unavailable: "bad", error: "bad",
    timeout: "bad", disabled: "warn", contract_only: "warn", rejected: "bad",
    invalid_input: "bad", invalid_response: "bad", provider_error: "bad",
    network_error: "bad", unknown: "warn" };

  const STATUS_TEXT = { ok: "有结果", empty: "没有命中", unavailable: "通道不可用",
    error: "执行失败", timeout: "超时", disabled: "未启用",
    contract_only: "只登记了契约", rejected: "调用被拒", invalid_input: "参数不合格",
    invalid_response: "响应不合格", provider_error: "服务端拒答",
    network_error: "网络未通", unknown: "未知" };

  function renderConfig(config) {
    state.config = config;
    const chips = $("e-chips");
    chips.innerHTML = "";
    const local = config.local || {};
    chips.appendChild(el("span", "e-chip " + (local.available ? "on" : "off"),
      local.available
        ? `本地知识库 ${local.chunk_count || "?"} 个片段 · 索引 ${String(local.index_sha256 || "").slice(0, 8)}`
        : "本地知识库不可用"));
    const web = config.web || {};
    const usable = web.credential_available_any || web.credential_available;
    chips.appendChild(el("span", "e-chip " + (usable ? "on" : "off"),
      usable ? `外网检索 ${web.provider || ""} · 需勾选才出网` : "外网检索无凭据"));
    chips.appendChild(el("span", "e-chip", "返回一律是候选，语义支持未复核"));

    $("e-local-desc").textContent = local.available
      ? `已发布索引 ${local.corpus_id || ""} ${local.corpus_version || ""}，${local.chunk_count || "?"} 个片段，不联网`
      : (local.reason || "索引文件不存在");
    $("e-local").disabled = true;
    $("e-web").disabled = !usable;
    $("e-web-desc").textContent = usable
      ? "会真实出网、产生费用（费用本系统观测不到）；结果只是候选"
      : "无可用凭据；勾了也不会发请求";
    $("e-status").textContent = local.available
      ? "通道状态读取完成。本地检索随时可用；网页检索需要你勾选。"
      : "本地索引不可用：检索会如实报错，不会返回空结果冒充「没有查到」。";
  }

  function hitNode(hit, kind) {
    const box = el("div", "e-hit");
    if (kind === "local") {
      box.appendChild(el("div", "h",
        `${hit.document_title || hit.source_file || "（无标题）"} · ${hit.section || "页未知"}`));
      const where = [hit.chunk_id, hit.page ? `第 ${hit.page} 页` : null,
        hit.date, hit.score === null || hit.score === undefined ? null
          : "score " + Number(hit.score).toFixed(4)].filter(Boolean).join(" · ");
      box.appendChild(el("div", "m", where));
      box.appendChild(el("div", "s", hit.snippet + (hit.snippet_truncated ? "…" : "")));
      box.appendChild(tag("候选 · 未回溯源 PDF", "warn"));
    } else {
      box.appendChild(el("div", "h", hit.title || "（无标题）"));
      const meta = [hit.site, String(hit.date || "").slice(0, 10),
        hit.authority === null || hit.authority === undefined ? null : "authority " + hit.authority]
        .filter(Boolean).join(" · ");
      box.appendChild(el("div", "m", meta));
      if (hit.url) {
        const link = el("a", null, hit.url);
        link.href = hit.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        const row = el("div", "m");
        row.appendChild(link);
        box.appendChild(row);
      }
      box.appendChild(el("div", "s", hit.snippet || hit.summary || ""));
      box.appendChild(tag(hit.url_allowed ? "候选 · 链接可达" : "候选 · 链接不合规", "warn"));
    }
    return box;
  }

  function detailNode(src) {
    const d = src.detail || {};
    const keys = [["command", "命令"], ["returncode", "返回码"], ["elapsed_ms", "耗时(ms)"],
      ["http_status", "HTTP"], ["cost", "费用"], ["total_results", "脚本报告总数"]];
    const box = el("div", "e-hit");
    box.appendChild(el("div", "m", "过程证据"));
    for (const [key, label] of keys) {
      if (d[key] === undefined || d[key] === null) continue;
      const value = Array.isArray(d[key]) ? d[key].join(" ") : d[key];
      box.appendChild(el("div", "s", `${label}：${value}`));
    }
    if (d.index && d.index.index_sha256) {
      box.appendChild(el("div", "s", `索引 SHA256：${d.index.index_sha256}`));
    }
    return box;
  }

  function renderBundle(bundle) {
    state.lastBundle = bundle;
    const root = $("e-result");
    root.innerHTML = "";
    root.classList.remove("e-empty");
    const showDetail = $("e-bothout").checked;
    for (const src of bundle.sources || []) {
      const box = el("div", "e-src");
      const head = el("div", "e-src-head");
      head.appendChild(el("span", "name", src.label));
      head.appendChild(tag(STATUS_TEXT[src.status] || src.status, STATUS_KIND[src.status]));
      head.appendChild(el("span", "e-tag", `命中 ${src.count}`));
      if (src.dispatched === false) head.appendChild(tag("未发出请求", "warn"));
      box.appendChild(head);
      if (src.reason) box.appendChild(el("div", "s", "原因：" + src.reason));
      if (!src.hits || src.hits.length === 0) {
        // 「查到了但没命中」和「通道压根没跑起来」必须分开说
        const text = src.status === "empty" ? "这条通道没有命中相关片段。"
          : src.status === "ok" ? "这条通道这次没有返回可展示的条目。"
            : "这条通道这次没有可用结果，原因见上。";
        box.appendChild(el("div", "e-empty", text));
      }
      for (const hit of src.hits || []) box.appendChild(hitNode(hit, src.name));
      if (showDetail) box.appendChild(detailNode(src));
      root.appendChild(box);
    }
    root.appendChild(el("p", "e-note", bundle.note || ""));
  }

  async function search() {
    if (state.busy) return;
    const query = $("e-query").value.trim();
    if (!query) { $("e-status").textContent = "先写一个检索词。"; return; }
    const wantWeb = $("e-web").checked && !$("e-web").disabled;
    state.busy = true;
    $("e-go").disabled = true;
    $("e-status").textContent = wantWeb ? "正在检索（含外网，可能稍慢）…" : "正在检索本地索引…";
    try {
      const bundle = await call("/api/evidence", { query, limit: 5, web: wantWeb });
      renderBundle(bundle);
      const summary = (bundle.sources || []).map((s) => `${s.label} ${STATUS_TEXT[s.status] || s.status}`).join("；");
      $("e-status").textContent = `完成：${summary}。`;
    } catch (err) {
      $("e-status").textContent = "检索没有完成：" + err.message;
    } finally {
      state.busy = false;
      $("e-go").disabled = false;
    }
  }

  function citeChip(cid) {
    const span = el("span", "e-cite", `[${cid}]`);
    return span;
  }

  function renderAnswer(answer) {
    const root = $("e-answer");
    root.textContent = "";
    root.className = "";

    const head = el("div", "e-ans-head");
    head.appendChild(tag(`状态 ${answer.status}`, answer.status === "answered" ? "ok"
      : (answer.status === "blocked" || answer.status === "refused" ? "bad" : "warn")));
    head.appendChild(tag(`作答 ${answer.writer === "writer" ? "写手（已过审计）"
      : (answer.writer === "writer_rejected" ? "写手（审计未过，已作废）" : "只搬原文")}`,
      answer.writer === "writer" ? "ok" : (answer.writer === "writer_rejected" ? "bad" : "warn")));
    if (answer.audit && typeof answer.audit.checked === "number") {
      head.appendChild(tag(`审计 ${answer.audit.checked} 个数字`, answer.audit.ok ? "ok" : "bad"));
    }
    root.appendChild(head);

    if (!answer.claims || answer.claims.length === 0) {
      root.appendChild(el("div", "e-empty",
        answer.status === "refused" ? "这一问没有可引用的片段，所以没有作答。" : "没有生成任何句子。"));
    }

    (answer.claims || []).forEach((claim) => {
      const row = el("div", "e-claim", claim.text);
      (claim.citations || []).forEach((cid) => row.appendChild(citeChip(cid)));
      root.appendChild(row);
    });

    if (answer.verbatim && answer.verbatim.length) {
      const box = el("div", "e-verb");
      box.appendChild(el("span", "cap", "原文照录（表格列间无分隔符，未拆列；请按引用回查原页）"));
      box.appendChild(document.createTextNode(
        answer.verbatim.map((v) => `[${v.cid}] ${v.line}`).join("\n")));
      root.appendChild(box);
    }

    if (answer.gaps && answer.gaps.length) {
      const list = el("ul", "e-gaps");
      answer.gaps.forEach((gap) => list.appendChild(el("li", "", gap)));
      root.appendChild(list);
    }

    if (answer.citations && answer.citations.length) {
      const list = el("ul", "e-cites");
      answer.citations.forEach((c) => {
        const where = c.locator ? ` · ${c.locator}` : "";
        list.appendChild(el("li", "", `[${c.cid}] ${c.label}${where} · ${c.title}（${c.evidence_status}／${c.semantic_support}）`));
      });
      root.appendChild(list);
    }

    const audit = el("div", "e-audit");
    audit.appendChild(document.createTextNode("数字审计："));
    const verdict = el("b", answer.audit && answer.audit.ok ? "" : "bad",
      answer.audit && answer.audit.ok ? "通过（每个数字都能翻回片段）" : "未通过，本答复不可引用");
    audit.appendChild(verdict);
    if (answer.audit && answer.audit.unbacked && answer.audit.unbacked.length) {
      audit.appendChild(document.createTextNode(
        "　未找到来源：" + answer.audit.unbacked.map((u) => u.surface).join("、")));
    }
    root.appendChild(audit);

    if (answer.boundary) {
      root.appendChild(el("div", "e-boundary", answer.boundary));
    }
  }

  async function ask() {
    if (state.busy) return;
    const question = $("e-question").value.trim();
    if (!question) { $("e-ask-status").textContent = "先写一个问题。"; return; }
    const entity = $("e-entity").value.trim();
    const wantWeb = $("e-web").checked && !$("e-web").disabled;
    state.busy = true;
    $("e-ask").disabled = true;
    $("e-ask-status").textContent = "正在检索并作答（只搬原文，不会编数）…";
    try {
      const answer = await call("/api/answer", { question, entity, limit: 4, web: wantWeb });
      renderAnswer(answer);
      $("e-ask-status").textContent = `完成：${answer.status}，引用 ${(answer.citations || []).length} 条。`;
    } catch (err) {
      $("e-ask-status").textContent = "回答没有完成：" + err.message;
    } finally {
      state.busy = false;
      $("e-ask").disabled = false;
    }
  }

  async function quality() {
    const out = $("e-quality-out");
    out.textContent = "正在跑场景（只查本地索引）…";
    try {
      const report = await call("/api/dialogue/quality", { scenario: "all" });
      const s = report.summary || {};
      const lines = [`共 ${s.turns} 轮：good ${s.verdicts.good} / weak ${s.verdicts.weak} / bad ${s.verdicts.bad}`];
      (report.reports || []).forEach((r) => {
        const bad = Object.keys(r.per_check || {}).filter((n) => r.per_check[n].failed > 0);
        lines.push(`${r.scenario}：${r.verdicts.good} 好 / ${r.verdicts.weak} 弱 / ${r.verdicts.bad} 差`
          + (bad.length ? `（未过：${bad.join("、")}）` : ""));
      });
      lines.push(s.note || "");
      out.textContent = lines.join("\n");
    } catch (err) {
      out.textContent = "没有跑成：" + err.message;
    }
  }

  function initTheme() {
    const key = "finrisk-theme";
    // 不用 URLSearchParams：Node 沙箱里没有这个全局，写在这里会让契约用例直接挂掉。
    const query = (typeof location !== "undefined" && location.search) ? location.search : "";
    const forcedMatch = /[?&]theme=(light|dark)/.exec(query);
    const forced = forcedMatch ? forcedMatch[1] : null;
    let saved = null;
    try { saved = localStorage.getItem(key); } catch (e) { saved = null; }
    const system = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
    const apply = (t) => {
      if (t === "dark") document.documentElement.dataset.theme = "dark";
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

  async function init() {
    initTheme();
    $("e-go").addEventListener("click", search);
    $("e-query").addEventListener("keydown", (e) => { if (e.key === "Enter") search(); });
    $("e-ask").addEventListener("click", ask);
    $("e-question").addEventListener("keydown", (e) => { if (e.key === "Enter") ask(); });
    $("e-quality").addEventListener("click", quality);
    $("e-bothout").addEventListener("change", () => {
      if (state.lastBundle) renderBundle(state.lastBundle);
    });
    try {
      renderConfig(await call("/api/evidence/config"));
    } catch (err) {
      $("e-status").textContent = "通道状态读取失败：" + err.message;
    }
  }

  init();
})();
