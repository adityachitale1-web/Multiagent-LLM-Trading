import { api, $, $$, h, esc, num, pct, signed, cls, toast, makeChart, timeStr } from "./ui.js";
import { state } from "./app.js";
import { openChat } from "./chat.js";

const day = (ts) => new Date(ts * 1000).toLocaleDateString([], { year: "numeric", month: "short", day: "numeric" });

export async function renderStrategies(view) {
  let data = await api("/api/strategies");
  let selId = data.strategies[0]?.id;
  let btChart = null;

  view.innerHTML = `<div class="slib">
    <div class="panel"><div class="panel-h">My strategies <span class="sub" id="scount"></span><span style="flex:1"></span><button class="btn primary small" id="newbtn">+ New strategy</button></div>
      <div class="panel-b" id="slist"></div></div>
    <div class="panel"><div class="panel-b" id="sdetail"></div></div></div>`;

  function drawList() {
    $("#scount").textContent = `${data.strategies.length}`;
    $("#slist").innerHTML = data.strategies.map((s) => `<div class="scard ${s.id === selId ? "sel" : ""}" data-id="${s.id}">
      <b>${esc(s.name)}</b>${s.source === "default" ? '<span class="badge">default · research</span>' : `<span class="badge">${s.source === "words" ? "written from your words" : s.source === "ready" ? "from template" : "your rules"}</span>`}
      <small>${esc(s.description || s.user_text || "")}</small>
      ${s.last_backtest?.summary ? `<small>Last test ${s.last_backtest.summary.market} ${s.last_backtest.summary.tf}: Sharpe <b class="${cls(s.last_backtest.summary.sharpe)}">${num(s.last_backtest.summary.sharpe)}</b>, return ${pct(s.last_backtest.summary.total_return_pct, 1)}</small>` : ""}
    </div>`).join("");
    $$(".scard").forEach((c) => (c.onclick = () => { selId = c.dataset.id; drawList(); drawDetail(); }));
  }

  function rulesBlock(s) {
    if (s.kind === "builtin") return `<div class="code">${esc(s.builtin)}(${Object.entries(s.params).map(([k, v]) => `${k}=${v}`).join(", ")})</div>`;
    const row = (k, v) => v ? `<div class="kv" style="align-items:flex-start"><span style="min-width:90px">${k}</span><code class="mono" style="color:#c9cbff;text-align:right">${esc(v)}</code></div>` : "";
    return row("Long entry", s.long_entry) + row("Long exit", s.long_exit) + row("Short entry", s.short_entry) + row("Short exit", s.short_exit)
      + `<div class="kv">Parameters<b class="mono">${esc(JSON.stringify(s.params))}</b></div><div class="kv">Stop / target<b>${s.stop_atr ?? "—"} x ATR / ${s.take_profit_r ? s.take_profit_r + "R" : "none"}</b></div>`;
  }

  function drawDetail() {
    const s = data.strategies.find((x) => x.id === selId);
    if (!s) { $("#sdetail").innerHTML = `<div class="empty">No strategy selected.</div>`; return; }
    const tuned = s.last_backtest?.tuned_params || {};
    $("#sdetail").innerHTML = `
      <div style="display:flex;align-items:center;gap:10px"><h3 style="margin:0">${esc(s.name)}</h3><span style="flex:1"></span>
        ${s.source !== "default" ? `<button class="btn small" id="sedit">Edit rules</button><button class="btn small bad" id="sdel">Delete</button>` : ""}</div>
      <p class="muted">${esc(s.description)}</p>
      ${s.citation ? `<p><span class="muted">Evidence:</span> ${esc(s.citation)}</p>` : ""}
      ${s.user_text ? `<p><span class="muted">Your words:</span> “${esc(s.user_text)}”</p>` : ""}
      ${rulesBlock(s)}
      ${Object.keys(tuned).length ? `<div class="muted" style="margin-top:8px">AI-tuned settings in use: ${Object.entries(tuned).map(([k, v]) => `<b>${esc(k)}</b> ${esc(JSON.stringify(v))}`).join(" · ")}</div>` : ""}
      <div class="panel" style="margin-top:14px"><div class="panel-h">Backtest & fit to market <span class="sub">fills at next bar open · Indian costs · test window used once</span></div>
        <div class="panel-b">
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
            <select id="btm">${state.markets.map((m) => `<option value="${m.id}" ${m.id === "GOLD" ? "selected" : ""}>${m.id} · ${esc(m.name)}</option>`).join("")}</select>
            <select id="bttf">${state.timeframes.map((t) => `<option ${t === "1d" ? "selected" : ""}>${t}</option>`).join("")}</select>
            <label class="muted"><input type="checkbox" id="bttune" ${Object.keys(s.param_space || {}).length ? "checked" : "disabled"}> Let the AI tune settings</label>
            <label class="muted"><input type="checkbox" id="btwf"> Walk-forward</label>
            <button class="btn primary" id="btrun">Run backtest</button>
          </div>
          <div id="btout" style="margin-top:12px"></div>
        </div></div>`;
    $("#btrun").onclick = () => runBt(s);
    if ($("#sdel")) $("#sdel").onclick = async () => { if (!confirm("Delete this strategy?")) return; await api(`/api/strategies/${s.id}`, { method: "DELETE" }); data = await api("/api/strategies"); selId = data.strategies[0]?.id; drawList(); drawDetail(); };
    if ($("#sedit")) $("#sedit").onclick = () => editor({ ...s }, s.id);
  }

  async function runBt(s) {
    const out = $("#btout");
    out.innerHTML = `<div class="muted">Running… tuning tries 40 settings on the training window, keeps the best 8 for validation, then tests once.</div>`;
    try {
      const r = await api(`/api/strategies/${s.id}/backtest`, { method: "POST", body: { market: $("#btm").value, tf: $("#bttf").value, tune: $("#bttune").checked, walk_forward: $("#btwf").checked } });
      const m = r.full.metrics, bh = r.buy_and_hold;
      const card = (k, v, fmt = num) => `<div class="metric"><small>${k}</small><b class="${cls(v)}">${fmt(v)}</b></div>`;
      let html = `<div class="muted" style="margin-bottom:8px">${r.market} · ${r.tf} · ${r.bars} bars · ${({ kite: "Kite", upstox: "Upstox" }[r.source] || "demo data")} · round-trip cost ${num(r.round_trip_cost_bps, 1)} bps</div>
        <div class="metrics">${card("Total return", m.total_return_pct, (v) => pct(v, 1))}${card("Sharpe", m.sharpe)}${card("Max drawdown", m.max_drawdown_pct, (v) => pct(v, 1))}${card("Trades", m.trades, (v) => v)}
        ${card("CAGR", m.cagr_pct, (v) => pct(v, 1))}${card("Sortino", m.sortino)}${card("Win rate", m.win_rate_pct, (v) => pct(v, 0).replace("+", ""))}${card("Buy & hold Sharpe", bh.sharpe)}</div>
        <div id="btchart" style="margin-top:10px"></div>`;
      if (r.tuning) {
        const t = r.tuning;
        html += `<div class="panel" style="margin-top:12px"><div class="panel-h">How the AI fitted your settings <span class="sub">${t.trials} trials</span></div><div class="panel-b">
          <div class="kv">Original<b class="mono">${esc(JSON.stringify(t.original_params))}</b></div><div class="kv">Chosen<b class="mono">${esc(JSON.stringify(t.best_params))}</b></div>
          <table class="t"><tr><th></th><th>Sharpe</th><th>Return</th><th>Max DD</th><th>Trades</th></tr>
          ${[["Train (fit)", t.train], ["Validation (choose)", t.validation], ["Test (once)", t.test], ["Test, original settings", t.test_with_original_params], ["Test, buy & hold", t.test_buy_and_hold]].map(([k, x]) =>
            `<tr><td>${k}</td><td class="${cls(x.sharpe)}">${num(x.sharpe)}</td><td>${pct(x.total_return_pct, 1)}</td><td>${pct(x.max_drawdown_pct, 1)}</td><td>${x.trades}</td></tr>`).join("")}</table>
          ${(t.test_with_original_params.sharpe ?? 0) > (t.test.sharpe ?? 0) ? `<div class="notice">Honest result: your original settings did better on the untouched test window than the tuned ones. Tuning fitted the past, not the future, so treat the tuned settings with care.</div>` : ""}
          <div class="muted" style="margin-top:6px">Windows: train ${day(t.windows.train[0])}–${timeStr(t.windows.train[1])}, validation to ${day(t.windows.valid[1])}, test to ${day(t.windows.test[1])}. The desks now use the chosen settings on ${r.market} ${r.tf}.</div></div></div>`;
      }
      if (r.walk_forward?.metrics) {
        const w = r.walk_forward.metrics;
        html += `<div class="muted" style="margin-top:8px">Walk-forward (${r.walk_forward.windows} windows, re-fit each time): Sharpe <b class="${cls(w.sharpe)}">${num(w.sharpe)}</b>, return ${pct(w.total_return_pct, 1)}, max DD ${pct(w.max_drawdown_pct, 1)}.</div>`;
      }
      out.innerHTML = html;
      if (btChart) btChart.remove();
      btChart = makeChart($("#btchart"));
      const a = btChart.addLineSeries({ color: "#6c7bff", lineWidth: 2, title: "strategy" });
      a.setData(r.full.equity);
      if (r.walk_forward?.equity) btChart.addLineSeries({ color: "#f5b942", lineWidth: 1, title: "walk-forward" }).setData(r.walk_forward.equity);
      btChart.timeScale().fitContent();
      data = await api("/api/strategies"); drawList();
    } catch (e) { out.innerHTML = `<div class="down">${esc(e.message)}</div>`; }
  }

  // ---------------------------------------------------------------- new strategy flow
  function modal(html) {
    const bg = h(`<div class="modal-bg"><div class="modal">${html}</div></div>`);
    bg.onclick = (e) => { if (e.target === bg) bg.remove(); };
    document.body.appendChild(bg);
    return bg;
  }
  $("#newbtn").onclick = () => {
    const bg = modal(`<h3>New strategy</h3><p class="muted">How do you want to build it?</p>
      <div class="opt" data-w="chat"><b>✦ Talk it through with Claude</b><span>Describe it in the chat. Claude writes the rules, tests them after costs and puts the strategy on a desk for you.</span></div>
      <div class="opt" data-w="words"><b>Describe it in words</b><span>Say what you want in plain English. The AI writes the rules; you check and test them.</span></div>
      <div class="opt" data-w="ready"><b>Start from a ready strategy</b><span>Pick one of ${data.templates.length} templates and adjust its settings.</span></div>
      <div class="opt" data-w="rules"><b>Write your own rules</b><span>Set your own conditions, like “cross_up(ema(9), ema(21)) and rsi(14) > 50”.</span></div>
      <div class="foot"><button class="btn" id="nb-close">Back</button></div>`);
    $("#nb-close", bg).onclick = () => bg.remove();
    $$(".opt", bg).forEach((o) => (o.onclick = () => { bg.remove(); ({ chat: () => openChat(), words: wordsFlow, ready: readyFlow, rules: () => editor(blank(), null, "rules") })[o.dataset.w](); }));
  };
  const blank = () => ({ name: "My strategy", long_entry: "", long_exit: "", short_entry: "", short_exit: "", params: {}, param_space: {}, allow_short: true, stop_atr: 2, take_profit_r: 2 });

  function wordsFlow() {
    const bg = modal(`<h3>Describe your strategy</h3>
      <p class="muted">For example: “Buy when the 9 EMA crosses above the 21 EMA and RSI is above 50. Long only. 2% stop, target 1:2.”</p>
      <textarea id="w-text" rows="5" style="font-family:var(--sans);font-size:13px"></textarea>
      <div class="foot"><button class="btn" id="w-cancel">Cancel</button><button class="btn primary" id="w-go">✦ Write the rules</button></div>`);
    $("#w-cancel", bg).onclick = () => bg.remove();
    $("#w-go", bg).onclick = async () => {
      const text = $("#w-text", bg).value.trim();
      if (!text) return;
      $("#w-go", bg).disabled = true; $("#w-go", bg).textContent = "Thinking…";
      try { const spec = await api("/api/strategies/from-text", { method: "POST", body: { text } }); bg.remove(); editor(spec, null, "words", text); }
      catch (e) { toast(e.message, true); $("#w-go", bg).disabled = false; }
    };
  }

  function readyFlow() {
    const bg = modal(`<h3>Start from a ready strategy</h3>${data.templates.map((t, i) => `<div class="opt" data-i="${i}"><b>${esc(t.name)}</b><span class="mono">${esc(t.long_entry)}</span></div>`).join("")}
      <div class="foot"><button class="btn" id="r-cancel">Cancel</button></div>`);
    $("#r-cancel", bg).onclick = () => bg.remove();
    $$(".opt", bg).forEach((o) => (o.onclick = () => { bg.remove(); const t = data.templates[+o.dataset.i]; editor({ ...blank(), ...JSON.parse(JSON.stringify(t)) }, null, "ready"); }));
  }

  function editor(spec, existingId, source = "rules", userText = "") {
    const bg = modal(`<h3>${existingId ? "Edit" : "Check"} the rules</h3>
      ${spec.explanation ? `<p class="muted">${esc(spec.explanation)}${spec.parsed_by ? ` <i>(${esc(spec.parsed_by)})</i>` : ""}</p>` : ""}
      <div class="field"><label>Name</label><input id="e-name" value="${esc(spec.name || "My strategy")}"></div>
      ${["long_entry", "long_exit", "short_entry", "short_exit"].map((k) => `<div class="field"><label>${k.replace("_", " ")}</label><textarea id="e-${k}" rows="2">${esc(spec[k] || "")}</textarea></div>`).join("")}
      <div class="field"><label>Tunable parameters (JSON: name → value). Use them in rules as {name}.</label><textarea id="e-params" rows="2">${esc(JSON.stringify(spec.params || {}))}</textarea></div>
      <div class="field"><label>Search ranges for the AI tuner (JSON: name → [low, high, step])</label><textarea id="e-space" rows="2">${esc(JSON.stringify(spec.param_space || {}))}</textarea></div>
      <div class="grid2"><div class="field"><label>Stop (x ATR)</label><input type="number" step="0.5" id="e-stop" value="${spec.stop_atr ?? 2}"></div>
        <div class="field"><label>Take profit (R, 0 = none)</label><input type="number" step="0.5" id="e-tp" value="${spec.take_profit_r ?? 0}"></div></div>
      <label class="muted"><input type="checkbox" id="e-short" ${spec.allow_short !== false ? "checked" : ""}> Allow short trades</label>
      <details style="margin-top:8px"><summary class="muted" style="cursor:pointer">Rule language reference</summary><pre class="code" style="white-space:pre-wrap">${esc(data.guide)}</pre></details>
      <div class="foot"><button class="btn" id="e-cancel">Cancel</button><button class="btn primary" id="e-save">Save strategy</button></div>`);
    $("#e-cancel", bg).onclick = () => bg.remove();
    $("#e-save", bg).onclick = async () => {
      let params, space;
      try { params = JSON.parse($("#e-params", bg).value || "{}"); space = JSON.parse($("#e-space", bg).value || "{}"); }
      catch { return toast("Parameters must be valid JSON", true); }
      const body = { name: $("#e-name", bg).value, source, user_text: userText, spec: {
        description: spec.description || userText, params, param_space: space, allow_short: $("#e-short", bg).checked,
        stop_atr: +$("#e-stop", bg).value || null, take_profit_r: +$("#e-tp", bg).value || null,
        long_entry: $("#e-long_entry", bg).value.trim(), long_exit: $("#e-long_exit", bg).value.trim(),
        short_entry: $("#e-short_entry", bg).value.trim(), short_exit: $("#e-short_exit", bg).value.trim() } };
      try {
        const s = await api(existingId ? `/api/strategies/${existingId}` : "/api/strategies", { method: existingId ? "PUT" : "POST", body });
        bg.remove(); toast("Saved. Run a backtest to let the AI fit its settings, then add it to a desk.");
        data = await api("/api/strategies"); selId = s.id; drawList(); drawDetail();
      } catch (e) { toast(e.message, true); }
    };
  }

  drawList(); drawDetail();
  const onChanged = async (e) => {
    if (e.detail?.what !== "strategies") return;
    const before = new Set(data.strategies.map((s) => s.id));
    data = await api("/api/strategies");
    const added = data.strategies.find((s) => !before.has(s.id));
    if (added) selId = added.id;
    drawList(); if (added) drawDetail();
  };
  window.addEventListener("navtark:changed", onChanged);
  return () => { window.removeEventListener("navtark:changed", onChanged); if (btChart) btChart.remove(); };
}
