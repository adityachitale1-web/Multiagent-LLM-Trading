import { api, $, $$, h, esc, num, pct, cls, toast, makeChart, timeStr, tfLabel } from "./ui.js";
import { state } from "./app.js";
import { openChat } from "./chat.js";
import { can, profile } from "./profile.js";

const day = (ts) => new Date(ts * 1000).toLocaleDateString([], { year: "numeric", month: "short", day: "numeric" });
const copy = (x) => JSON.parse(JSON.stringify(x));
const DIRS = [["both", "Both"], ["long", "Long only"], ["short", "Short only"]];
const DESKS = [["hybrid", "Hybrid desk"], ["algo", "Algorithmic desk"]];
const RULES = [["long_entry", "Long entry"], ["long_exit", "Long exit"], ["short_entry", "Short entry"], ["short_exit", "Short exit"]];
const SOURCE = { default: "default · research", words: "written from your words", ready: "from a template", copy: "your copy", rules: "your rules" };
// what makes two strategies trade differently (the backend's same_logic)
const LOGIC = ["builtin", "long_entry", "long_exit", "short_entry", "short_exit", "params", "direction", "stop_atr", "take_profit_r", "vol_guard", "cooldown"];
const LONG_TF = ["1d", "1w"], SHORT_TF = ["1m", "3m"];   // daily/weekly bars: years; 1-3 minute bars: a few days at most
const periodsFor = (tf) => (LONG_TF.includes(tf) ? [[365, "1 year"], [1095, "3 years"], [0, "All"]]
  : SHORT_TF.includes(tf) ? [[1, "1 day"], [3, "3 days"], [7, "7 days"], [0, "All"]]
  : [[7, "7 days"], [30, "30 days"], [90, "90 days"], [0, "All"]]);
const defaultDays = (tf) => (LONG_TF.includes(tf) || SHORT_TF.includes(tf) ? 0 : 30);
// the "best for" labels (backend/strategies.py _fit) in words, and the filters over the strategy list
const STYLE = { trend: "Trend", reversion: "Mean reversion", breakout: "Breakout" };
const RISK = { calm: "calm", normal: "medium risk", wild: "high risk" };
const fitTags = (f) => (f && f.style ? [STYLE[f.style], (f.horizons || []).join(" / "), RISK[f.risk], f.tf, f.evidence ? "research-backed" : ""].filter(Boolean) : []);
const FILTERS = [["all", "All"], ["trend", "Trend"], ["reversion", "Mean reversion"], ["breakout", "Breakout"], ["intraday", "Intraday"], ["mine", "Mine"]];
const passes = (s, k) => k === "all" || (k === "mine" ? s.source !== "default" : k === "intraday" ? (s.fit?.horizons || []).includes("intraday") : s.fit?.style === k);
const CLOCK = ["last_entry", "flat_at"];   // settings that are a time of day in India, HHMM
const trim = (v) => String(Math.round(Number(v) * 1000) / 1000);
// a rule with its settings filled in: rsi({rsi_n}) < {rsi_lo}  ->  rsi(14) < 30
const filled = (rule, params) => String(rule || "").replace(/\{(\w+)\}/g, (all, k) => (params[k] == null ? all : trim(params[k])));

function modal(html, wide = false) {
  const bg = h(`<div class="modal-bg"><div class="modal${wide ? " sf-modal" : ""}">${html}</div></div>`);
  bg.onmousedown = (e) => { if (e.target === bg) bg.remove(); };
  document.body.appendChild(bg);
  return bg;
}

// A minus / value / plus control. `set` receives the clamped number.
// With `clock` the value is a time of day written HHMM (1430 = 2:30 PM) and `step` is in minutes.
function stepper(el, { min, max, step, value, unit = "", clock = false }, set) {
  const dec = clock ? 0 : Math.max(0, (String(step).split(".")[1] || "").length);
  const mins = (v) => Math.floor(v / 100) * 60 + Math.min(59, v % 100), hhmm = (m) => Math.floor(m / 60) * 100 + (m % 60);
  const clamp = clock ? (v) => hhmm(Math.min(mins(max), Math.max(mins(min), Math.round(mins(v) / step) * step)))
    : (v) => Math.min(max, Math.max(min, Math.round(v / step) * step));
  const show = (v) => (dec ? Number(v).toFixed(dec).replace(/\.?0+$/, "") : String(Math.round(v)));
  el.innerHTML = `<button type="button" class="st-b" data-d="-1" aria-label="less">−</button><input inputmode="decimal" value="${show(value)}">${unit ? `<span class="st-u">${esc(unit)}</span>` : ""}<button type="button" class="st-b" data-d="1" aria-label="more">+</button>`;
  const box = $("input", el);
  let cur = Number(value);
  const put = (v) => { cur = clamp(Number.isFinite(v) ? v : cur); box.value = show(cur); set(Number(show(cur))); };
  $$(".st-b", el).forEach((b) => (b.onclick = () => put(clock ? hhmm(mins(cur) + Number(b.dataset.d) * step) : cur + Number(b.dataset.d) * step)));
  box.onchange = () => put(parseFloat(box.value));
}

export async function renderStrategies(view, arg) {
  let data = await api("/api/strategies");
  let selId = data.strategies[0]?.id;
  let form = null, filter = "all";

  view.innerHTML = `<div class="slib">
    <div class="panel"><div class="panel-h">My strategies <span class="sub" id="scount"></span><span style="flex:1"></span><button class="btn primary small" id="newbtn">+ New strategy</button></div>
      <div class="panel-b"><div class="sfilter" id="sfilter"></div><div id="slist"></div></div></div>
    <div class="panel"><div class="panel-b" id="sdetail"></div></div></div>`;

  function drawList() {
    const shown = data.strategies.filter((s) => passes(s, filter));
    $("#scount").textContent = shown.length === data.strategies.length ? `${data.strategies.length}` : `${shown.length} of ${data.strategies.length}`;
    $("#sfilter").innerHTML = FILTERS.map(([k, t]) => `<button type="button" class="${k === filter ? "on" : ""}" data-f="${k}">${t}</button>`).join("");
    $$("#sfilter button").forEach((b) => (b.onclick = () => { filter = b.dataset.f; drawList(); }));
    $("#slist").innerHTML = shown.map((s) => `<div class="scard ${s.id === selId ? "sel" : ""}" data-id="${s.id}">
      <b>${esc(s.name)}</b><span class="badge">${SOURCE[s.source] || SOURCE.rules}</span>${(profile().profile?.plan?.strategies || []).includes(s.id) ? `<span class="badge rec">recommended for you</span>` : ""}
      <small>${esc(s.description || "")}</small>
      ${fitTags(s.fit).length ? `<small class="sfit">${fitTags(s.fit).map(esc).join(" · ")}</small>` : ""}
      ${s.last_backtest?.summary ? `<small>Last test ${s.last_backtest.summary.market} ${s.last_backtest.summary.tf}: ${s.last_backtest.summary.trades ? `Sharpe <b class="${cls(s.last_backtest.summary.sharpe)}">${num(s.last_backtest.summary.sharpe)}</b>, return ${pct(s.last_backtest.summary.total_return_pct, 1)}, ${s.last_backtest.summary.trades} trades` : `<b class="down">no trades</b>`}</small>` : ""}
    </div>`).join("");
    $$(".scard").forEach((c) => (c.onclick = () => { selId = c.dataset.id; drawList(); drawDetail(); }));
  }
  async function reload(pick) {
    data = await api("/api/strategies");
    if (pick) selId = pick;
    if (!data.strategies.some((s) => s.id === selId)) selId = data.strategies[0]?.id;
    drawList();
  }

  function drawDetail() {
    if (form) form.close();
    form = null;
    const s = data.strategies.find((x) => x.id === selId);
    if (!s) { $("#sdetail").innerHTML = `<div class="empty">No strategy selected.</div>`; return; }
    form = strategyForm($("#sdetail"), s, { saved: s });
  }

  // ---------------------------------------------------------------- the strategy form
  // One form for a new strategy (in a dialog) and for a saved one (in the page): name, type, settings
  // with steppers, trade direction, exits, safety, rules, and a test on past data.
  function strategyForm(root, init, o = {}) {
    const saved = o.saved || null, isDefault = saved?.source === "default";
    const st = copy(init);
    st.params = st.params || {}; st.param_space = st.param_space || {};
    st.direction = st.direction || (st.allow_short === false ? "long" : "both");
    st.stop_atr = Number(st.stop_atr) || 0; st.take_profit_r = Number(st.take_profit_r) || 0;
    st.cooldown = st.cooldown !== false; st.vol_guard = !!st.vol_guard; st.builtin = st.builtin || null;
    const logic = () => JSON.stringify([st.name, ...LOGIC.map((k) => st[k] ?? null)]);
    const first = copy(st), firstLogic = logic();
    const last = saved?.last_backtest?.summary;
    const tf0 = state.timeframes.includes(st.tf) ? st.tf : last?.tf || "1d";
    const test = { market: state.byId[st.market] ? st.market : last?.market || "GOLD", tf: tf0, days: defaultDays(tf0), tune: false, wf: false };
    let chart = null, editRules = !!o.editRules, running = false;
    const q = (sel) => $(sel, root), qa = (sel) => $$(sel, root);

    root.innerHTML = `<div class="sf ${o.dialog ? "" : "wide"}">
      <div class="sf-main">
        ${o.dialog ? `<h3>${saved ? "Edit strategy" : "New strategy"}</h3>` : ""}
        ${o.note ? `<div class="notice">${esc(o.note)}</div>` : ""}
        <div class="sf-row"><span>Name</span><input class="sf-name" maxlength="80" value="${esc(st.name || "My strategy")}"></div>
        <div class="sf-type"></div>
        <div class="sf-sec"><h4>Settings <a class="sf-defaults">Defaults</a></h4><div class="sf-settings"></div><div class="sf-tuned"></div></div>
        <div class="sf-row sf-line"><span>Trade</span><div class="seg sf-dir">${DIRS.map(([k, l]) => `<button type="button" data-k="${k}">${l}</button>`).join("")}</div></div>
        <div class="sf-sec"><h4>Exits</h4>
          <div class="sf-row"><span>Stop loss</span><span class="sf-range">0–10</span><div class="stepper" data-x="stop"></div></div>
          <div class="sf-help">How far a trade may move against you before it closes, in multiples of the average bar range (ATR). 0 = no stop. A closer exit of the strategy's own comes first.</div>
          <div class="sf-row"><span>Take profit</span><span class="sf-range">0–10</span><div class="stepper" data-x="tp"></div></div>
          <div class="sf-help">Target at this many times the stop distance. 0 = none (it exits by its rules).</div>
          <div class="sf-help dim">Exits apply in tests. On a desk, RISK places the stop and target from the desk's own setup.</div></div>
        <div class="sf-sec"><h4>Safety</h4>
          <div class="sf-row"><span>Skip wild markets</span><button type="button" class="switch" data-s="vol_guard" role="switch"></button></div>
          <div class="sf-help">Skips a trade that would open while bars are more than twice their usual size. Open trades still exit by their rules. Works in tests and on the desk.</div>
          <div class="sf-row"><span>Wait after a stop</span><button type="button" class="switch" data-s="cooldown" role="switch"></button></div>
          <div class="sf-help">After a stop-out, waits for the signal to reset before taking the same side again. Used in tests.</div></div>
        <div class="sf-sec sf-rules"></div>
      </div>
      <div class="sf-test"><div class="sf-sec"><h4>Test on past data</h4>
        <div class="sf-row"><div class="seg sf-days"></div><button type="button" class="btn sf-run">Run test</button></div>
        <div class="sf-on">Tests on <select class="sf-mkt">${state.markets.map((m) => `<option value="${m.id}">${m.id} · ${esc(m.name)}</option>`).join("")}</select>
          <select class="sf-tf">${state.timeframes.map((t) => `<option value="${t}">${tfLabel(t)}</option>`).join("")}</select> bars</div>
        <div class="sf-on" ${can("tuning") ? "" : "hidden"}><label><input type="checkbox" class="sf-tune"> Let the AI tune the settings</label> <label><input type="checkbox" class="sf-wf"> Walk-forward</label> <span class="dim sf-allonly"></span></div>
        <div class="sf-help">See how this strategy would have traded on past prices, after Indian trading costs, with every order filled at the next bar's open.</div>
        <div class="sf-out"></div></div></div>
      <div class="sf-foot">
        <div class="sf-desks" hidden>Use it on ${DESKS.map(([k, l]) => `<button type="button" class="btn small" data-d="${k}">${l}</button>`).join("")}<button type="button" class="btn small" data-d="both">Both desks</button></div>
        <div class="sf-btns">${o.dialog ? `<button type="button" class="btn sf-back">Back</button>` : saved && !isDefault ? `<button type="button" class="btn bad sf-del">Delete</button>` : ""}
          <button type="button" class="btn sf-save">${isDefault ? "Save as my copy" : "Save"}</button>
          <button type="button" class="btn primary sf-use">${isDefault ? "Use on my desk" : "Save and use on my desk"}</button></div>
      </div></div>`;

    // ---- type
    function drawType() {
      const tpl = data.templates.find((t) => t.name === st.type);
      const name = st.type || (st.builtin ? saved?.name || st.builtin : "Your own rules");
      const line = tpl?.description || (st.builtin || st.type === "Read from your words" ? st.description : "") || "";
      q(".sf-type").innerHTML = `<div class="sf-row"><span><span class="muted">Type</span> <b>${esc(name)}</b></span><a class="sf-change">Change</a></div>
        ${line ? `<div class="sf-help">${esc(line)}</div>` : ""}${st.citation ? `<div class="sf-help">Evidence: ${esc(st.citation)}</div>` : ""}${saved?.fit?.why ? `<div class="sf-help">Best for: ${esc(saved.fit.why)} (${esc(fitTags(saved.fit).join(", "))}).</div>` : ""}
        ${(o.userText || saved?.user_text) ? `<details class="sf-help"><summary>Your words</summary>“${esc(o.userText || saved.user_text)}”</details>` : ""}`;
      q(".sf-change").onclick = () => pickType((t) => {
        Object.assign(st, { type: t.name, description: t.description || "", builtin: null, citation: "", params: copy(t.params), param_space: copy(t.param_space || {}) });
        RULES.forEach(([k]) => (st[k] = t[k] || ""));
        if (!saved && (!q(".sf-name").value.trim() || q(".sf-name").value === first.name)) { st.name = t.name; q(".sf-name").value = t.name; }
        drawType(); drawSettings(); drawRules();
      }, true);
    }

    // ---- settings: one stepper per tunable number
    function rangeOf(k) {
      const v = Number(st.params[k]), sp = st.param_space[k];
      if (CLOCK.includes(k)) return { min: 915, max: 1530, step: 15, clock: true };
      const r = sp ? { min: Number(sp[0]), max: Number(sp[1]), step: Number(sp[2]) || 1 }
        : Number.isInteger(v) ? { min: 1, max: Math.max(50, v * 5), step: 1 } : { min: 0, max: Math.max(10, v * 5), step: 0.25 };
      return { min: Math.min(r.min, v), max: Math.max(r.max, v), step: r.step };
    }
    function drawSettings() {
      const keys = Object.keys(st.params);
      q(".sf-settings").innerHTML = keys.length ? keys.map((k) => {
        const info = data.setting_info?.[k] || { label: k, help: `Used in the rules as {${k}}.` }, r = rangeOf(k);
        return `<div class="sf-row"><span>${esc(info.label)}</span><span class="sf-range">${trim(r.min)}–${trim(r.max)}</span><div class="stepper" data-k="${esc(k)}"></div></div><div class="sf-help">${esc(info.help)}</div>`;
      }).join("") : `<div class="sf-help">This strategy has no adjustable numbers. To make one adjustable, write it in a rule as {name}, for example rsi({length}) < 30.</div>`;
      qa(".sf-settings .stepper").forEach((el) => { const k = el.dataset.k; stepper(el, { ...rangeOf(k), value: st.params[k] }, (v) => { st.params[k] = v; if (!editRules) drawRules(); changed(); }); });
      q(".sf-tune").disabled = !Object.keys(st.param_space).length || test.days !== 0;
    }

    // ---- settings an earlier "Let the AI tune" run left on the saved strategy: the desks use those where they exist
    function drawTuned() {
      const tuned = Object.entries(saved?.last_backtest?.tuned_params || {});
      q(".sf-tuned").innerHTML = tuned.length ? `<div class="notice">AI-tuned settings are in use on ${tuned.map(([k, v]) => `<b>${esc(k.replace("|", " "))}</b> (${esc(Object.entries(v).map(([a, b]) => `${a} ${trim(b)}`).join(", "))})`).join("; ")}. On those markets the desks trade the tuned numbers, not the ones above. <a class="sf-cleartuned">Use my settings everywhere</a></div>` : "";
      if (q(".sf-cleartuned")) q(".sf-cleartuned").onclick = async () => { await api(`/api/strategies/${saved.id}/tuning`, { method: "DELETE" }); delete saved.last_backtest.tuned_params; drawTuned(); toast("The desks now use the settings shown here."); reload(); };
    }

    // ---- rules: shown with the numbers filled in; "Edit" opens the rule text
    function syncParams() {            // the settings follow the {names} used in the rules
      const used = new Set(RULES.flatMap(([k]) => [...String(st[k] || "").matchAll(/\{(\w+)\}/g)].map((m) => m[1])));
      used.forEach((k) => { if (!(k in st.params)) st.params[k] = 10; });
      Object.keys(st.params).forEach((k) => { if (!used.has(k)) { delete st.params[k]; delete st.param_space[k]; } });
      drawSettings();
    }
    function drawRules() {
      const box = q(".sf-rules");
      if (st.builtin) { box.innerHTML = `<h4>Rules</h4><div class="sf-help">Built-in rule set from the research (${esc(st.builtin)}). Its numbers are the settings above. To write different rules, use Change next to Type.</div>`; return; }
      if (!editRules) {
        box.innerHTML = `<h4>Rules <a class="sf-edit">Edit</a></h4>` + RULES.map(([k, l]) => (st[k] ? `<div class="sf-rule"><span>${l}</span><code>${esc(filled(st[k], st.params))}</code></div>` : "")).join("")
          + (RULES.some(([k]) => st[k]) ? "" : `<div class="sf-help">No rules yet. Click Edit to write them.</div>`);
        q(".sf-edit").onclick = () => { editRules = true; drawRules(); };
        return;
      }
      box.innerHTML = `<h4>Rules <a class="sf-edit">Done</a></h4>`
        + RULES.map(([k, l]) => `<div class="field"><label>${l}</label><textarea rows="2" data-r="${k}" spellcheck="false">${esc(st[k] || "")}</textarea></div>`).join("")
        + `<div class="sf-help">Write a number as {name} to get a stepper for it under Settings when you click Done, for example rsi({length}) < {level}.</div>
          <details class="sf-help"><summary>Rule language reference</summary><pre class="code" style="white-space:pre-wrap">${esc(data.guide)}</pre></details>`;
      qa("textarea[data-r]").forEach((t) => (t.oninput = () => { st[t.dataset.r] = t.value.trim(); changed(); }));   // settings catch up on Done, test or save
      q(".sf-edit").onclick = () => { syncParams(); editRules = false; drawRules(); };
    }

    // ---- the simple controls
    const drawDir = () => qa(".sf-dir button").forEach((b) => b.classList.toggle("on", b.dataset.k === st.direction));
    qa(".sf-dir button").forEach((b) => (b.onclick = () => { st.direction = b.dataset.k; drawDir(); changed(); }));
    const drawSwitches = () => qa(".switch").forEach((b) => { b.classList.toggle("on", !!st[b.dataset.s]); b.setAttribute("aria-checked", !!st[b.dataset.s]); });
    qa(".switch").forEach((b) => (b.onclick = () => { st[b.dataset.s] = !st[b.dataset.s]; drawSwitches(); changed(); }));
    const drawExits = () => {
      stepper(q('[data-x="stop"]'), { min: 0, max: 10, step: 0.5, value: st.stop_atr, unit: "× ATR" }, (v) => { st.stop_atr = v; changed(); });
      stepper(q('[data-x="tp"]'), { min: 0, max: 10, step: 0.5, value: st.take_profit_r, unit: "× stop" }, (v) => { st.take_profit_r = v; changed(); });
    };
    q(".sf-name").oninput = () => { st.name = q(".sf-name").value; changed(); };
    q(".sf-defaults").onclick = () => {
      Object.assign(st, copy({ params: first.params, param_space: first.param_space, direction: first.direction, stop_atr: first.stop_atr, take_profit_r: first.take_profit_r, vol_guard: first.vol_guard, cooldown: first.cooldown }));
      drawSettings(); drawDir(); drawSwitches(); drawExits(); if (!editRules) drawRules(); changed();
    };
    function changed() {
      const dirty = logic() !== firstLogic;
      q(".sf-save").disabled = !!saved && !dirty;
      root.querySelector(".sf").classList.toggle("dirty", dirty);
    }

    // ---- test on past data
    function drawTest() {
      q(".sf-mkt").value = test.market; q(".sf-tf").value = test.tf;
      q(".sf-days").innerHTML = periodsFor(test.tf).map(([d, l]) => `<button type="button" data-d="${d}" class="${d === test.days ? "on" : ""}">${l}</button>`).join("");
      qa(".sf-days button").forEach((b) => (b.onclick = () => { test.days = Number(b.dataset.d); drawTest(); }));
      const all = test.days === 0;
      q(".sf-tune").disabled = !Object.keys(st.param_space).length || !all; q(".sf-wf").disabled = !all;
      if (!all) { q(".sf-tune").checked = q(".sf-wf").checked = false; }
      q(".sf-allonly").textContent = all ? "" : "(these two need the All period)";
    }
    q(".sf-mkt").onchange = () => { test.market = q(".sf-mkt").value; };
    q(".sf-tf").onchange = () => { test.tf = q(".sf-tf").value; if (!periodsFor(test.tf).some(([d]) => d === test.days)) test.days = defaultDays(test.tf); drawTest(); };

    const spec = () => ({ description: st.description || "", type: st.type || "", market: test.market, tf: test.tf, builtin: st.builtin, citation: st.citation || "",
      params: st.params, param_space: st.param_space, direction: st.direction, allow_short: st.direction !== "long",
      stop_atr: st.stop_atr || null, take_profit_r: st.take_profit_r || null, vol_guard: st.vol_guard, cooldown: st.cooldown,
      long_entry: st.long_entry || "", long_exit: st.long_exit || "", short_entry: st.short_entry || "", short_exit: st.short_exit || "" });

    async function runTest() {
      if (running) return;
      if (editRules) syncParams();
      const out = q(".sf-out"), tune = q(".sf-tune").checked, wf = q(".sf-wf").checked;
      running = true; q(".sf-run").disabled = true; q(".sf-run").textContent = "Testing…";
      out.innerHTML = `<div class="muted">Running…${tune ? " Tuning tries 40 settings on the training window, keeps the best 8 for validation, then tests once." : ""}</div>`;
      try {
        const r = await api("/api/strategies/test", { method: "POST", body: { id: saved?.id, name: st.name, spec: spec(), market: test.market, tf: test.tf, days: test.days, tune, walk_forward: wf } });
        const m = r.full.metrics, bh = r.buy_and_hold;
        const card = (k, v, fmt = num) => `<div class="metric"><small>${k}</small><b class="${cls(v)}">${fmt(v)}</b></div>`;
        let html = (r.warnings || []).map((w) => `<div class="notice ${["contradiction", "never", "no_side", "no_trades"].includes(w.kind) ? "bad" : ""}">${esc(w.text)}</div>`).join("")
          + `<div class="muted" style="margin:8px 0">${r.market} · ${r.tf} · ${r.bars} bars (${num(r.days, 0)} days) · ${({ kite: "Kite", upstox: "Upstox" }[r.source] || "demo data")} · round-trip cost ${num(r.round_trip_cost_bps, 1)} bps</div>
          <div class="metrics">${card("Total return", m.total_return_pct, (v) => pct(v, 1))}${card("Sharpe", m.sharpe)}${card("Max drawdown", m.max_drawdown_pct, (v) => pct(v, 1))}${card("Trades", m.trades, (v) => v ?? 0)}
          ${card("CAGR", m.cagr_pct, (v) => pct(v, 1))}${card("Sortino", m.sortino)}${card("Win rate", m.win_rate_pct, (v) => pct(v, 0).replace("+", ""))}${card("Buy & hold Sharpe", bh.sharpe)}</div>
          <div class="sf-chart"></div>`;
        if (r.tuning) {
          const t = r.tuning;
          html += `<div class="panel" style="margin-top:12px"><div class="panel-h">How the AI fitted your settings <span class="sub">${t.trials} trials</span><span style="flex:1"></span><button type="button" class="btn small sf-usetuned">Use these settings</button></div><div class="panel-b">
            <div class="kv">Yours<b class="mono">${esc(JSON.stringify(t.original_params))}</b></div><div class="kv">Chosen<b class="mono">${esc(JSON.stringify(t.best_params))}</b></div>
            <table class="t"><tr><th></th><th>Sharpe</th><th>Return</th><th>Max DD</th><th>Trades</th></tr>
            ${[["Train (fit)", t.train], ["Validation (choose)", t.validation], ["Test (once)", t.test], ["Test, your settings", t.test_with_original_params], ["Test, buy & hold", t.test_buy_and_hold]].map(([k, x]) =>
              `<tr><td>${k}</td><td class="${cls(x.sharpe)}">${num(x.sharpe)}</td><td>${pct(x.total_return_pct, 1)}</td><td>${pct(x.max_drawdown_pct, 1)}</td><td>${x.trades}</td></tr>`).join("")}</table>
            ${(t.test_with_original_params.sharpe ?? 0) > (t.test.sharpe ?? 0) ? `<div class="notice">Honest result: your own settings did better on the untouched test window than the tuned ones. Tuning fitted the past, not the future, so treat the tuned settings with care.</div>` : ""}
            <div class="muted" style="margin-top:6px">Windows: train ${day(t.windows.train[0])}–${timeStr(t.windows.train[1])}, validation to ${day(t.windows.valid[1])}, test to ${day(t.windows.test[1])}.</div></div></div>`;
        }
        if (r.walk_forward?.metrics) {
          const w = r.walk_forward.metrics;
          html += `<div class="muted" style="margin-top:8px">Walk-forward (${r.walk_forward.windows} windows, re-fit each time): Sharpe <b class="${cls(w.sharpe)}">${num(w.sharpe)}</b>, return ${pct(w.total_return_pct, 1)}, max DD ${pct(w.max_drawdown_pct, 1)}.</div>`;
        }
        out.innerHTML = html;
        if (chart) chart.remove();
        chart = makeChart(q(".sf-chart"));
        chart.addLineSeries({ color: "#6c7bff", lineWidth: 2, title: "strategy" }).setData(r.full.equity);
        if (r.walk_forward?.equity) chart.addLineSeries({ color: "#f5b942", lineWidth: 1, title: "walk-forward" }).setData(r.walk_forward.equity);
        chart.timeScale().fitContent();
        if (q(".sf-usetuned")) q(".sf-usetuned").onclick = () => { Object.assign(st.params, r.tuning.best_params); drawSettings(); if (!editRules) drawRules(); changed(); toast("Settings updated to the tuned ones. Run the test again, then save."); };
        if (saved && logic() === firstLogic) reload();           // the list shows the last test of a saved strategy
      } catch (e) { out.innerHTML = `<div class="notice bad">${esc(e.message)}</div>`; }
      running = false; q(".sf-run").disabled = false; q(".sf-run").textContent = "Run test";
    }
    q(".sf-run").onclick = runTest;

    // ---- save, delete, use on a desk
    async function save(desks) {
      if (editRules) syncParams();
      const name = (st.name || "").trim() || "My strategy";
      const body = { name, source: o.source || saved?.source || "rules", user_text: o.userText || saved?.user_text || "", spec: spec() };
      try {
        let s = saved;
        if (isDefault) {
          if (logic() !== firstLogic || !desks) s = await api("/api/strategies", { method: "POST", body: { ...body, source: "copy", user_text: "", name: name === saved.name ? `${name} (my settings)` : name } });
        } else s = await api(saved ? `/api/strategies/${saved.id}` : "/api/strategies", { method: saved ? "PUT" : "POST", body });
        for (const d of desks || []) {
          const cur = (await api(`/api/desk/${d}`)).settings.strategies;
          if (!cur.includes(s.id)) await api(`/api/desk/${d}/settings`, { method: "POST", body: { strategies: [...cur, s.id] } });
        }
        const where = (desks || []).map((d) => DESKS.find(([k]) => k === d)[1]).join(" and the ");
        toast(s.already_saved ? "This strategy was already saved, so there is still one copy." + (where ? ` It is on the ${where}.` : "") : desks ? `Saved. ${s.name} is now on the ${where}.` : "Saved.");
        if (o.dialog) o.dialog.remove();
        close();
        await reload(s.id); drawDetail();
      } catch (e) { toast(e.message, true); }
    }
    q(".sf-save").onclick = () => save(null);
    q(".sf-use").onclick = () => { q(".sf-desks").hidden = !q(".sf-desks").hidden; };
    qa(".sf-desks button").forEach((b) => (b.onclick = () => save(b.dataset.d === "both" ? DESKS.map(([k]) => k) : [b.dataset.d])));
    if (q(".sf-back")) q(".sf-back").onclick = () => { close(); o.dialog.remove(); if (o.back) o.back(); };
    if (q(".sf-del")) q(".sf-del").onclick = async () => {
      if (!confirm(`Delete "${saved.name}"? Desks that use it will stop using it.`)) return;
      await api(`/api/strategies/${saved.id}`, { method: "DELETE" });
      close(); await reload(); drawDetail();
    };

    function close() { if (chart) chart.remove(); chart = null; }
    drawType(); drawSettings(); drawTuned(); drawRules(); drawDir(); drawSwitches(); drawExits(); drawTest(); changed();
    return { close };
  }

  // ---------------------------------------------------------------- new strategy: pick a type first
  // done(template) is called for a ready type. With `only` (the Change link) the other ways in are hidden.
  function pickType(done, only = false) {
    const bg = modal(`<h3>${only ? "Change type" : "New strategy"}</h3><p class="muted">${only ? "Pick a ready type. Its rules and settings replace the current ones." : "Pick a type to start from, or bring your own."}</p>
      ${data.templates.map((t, i) => `<div class="opt" data-i="${i}"><b>${esc(t.name)}</b><span>${esc(t.description || t.long_entry)}</span></div>`).join("")}
      ${only ? "" : `<div class="opt" data-w="words"><b>Describe it in words</b><span>Say what you want in plain English. The rules are written for you; you check and test them.</span></div>
      <div class="opt" data-w="rules"><b>Write your own rules</b><span>Set your own conditions, like “cross_up(ema(9), ema(21)) and rsi(14) > 50”.</span></div>
      <div class="opt" data-w="chat"><b>✦ Talk it through with Claude</b><span>Describe it in the chat. Claude writes the rules, tests them after costs and puts the strategy on a desk for you.</span></div>`}
      <div class="foot"><button class="btn" id="nb-close">Back</button></div>`);
    $("#nb-close", bg).onclick = () => bg.remove();
    $$(".opt", bg).forEach((o) => (o.onclick = () => {
      bg.remove();
      if (o.dataset.i != null) return done(copy(data.templates[+o.dataset.i]));
      ({ chat: () => openChat(), words: wordsFlow, rules: () => openNew({ ...blank(), type: "Your own rules" }, { editRules: true, source: "rules" }) })[o.dataset.w]();
    }));
  }
  const blank = () => ({ name: "My strategy", long_entry: "", long_exit: "", short_entry: "", short_exit: "", params: {}, param_space: {}, direction: "both", stop_atr: 2, take_profit_r: 0 });
  function openNew(spec, o = {}) {
    const bg = modal("", true);
    strategyForm($(".modal", bg), spec, { ...o, dialog: bg, back: startNew });
  }
  const startNew = () => pickType((t) => openNew({ ...blank(), ...t, type: t.name }, { source: "ready" }));
  $("#newbtn").onclick = startNew;
  if (arg === "new") { history.replaceState(null, "", "#strategies"); startNew(); }   // from the Setup tab

  function wordsFlow() {
    const bg = modal(`<h3>Describe your strategy</h3>
      <p class="muted">For example: “Buy when the 9 EMA crosses above the 21 EMA and RSI is above 50. Long only. 2% stop, target 1:2.”</p>
      <textarea id="w-text" rows="6" style="width:100%;font-family:var(--sans);font-size:13px"></textarea>
      <div class="foot"><button class="btn" id="w-cancel">Back</button><button class="btn primary" id="w-go">✦ Write the rules</button></div>`);
    $("#w-cancel", bg).onclick = () => { bg.remove(); startNew(); };
    $("#w-go", bg).onclick = async () => {
      const text = $("#w-text", bg).value.trim();
      if (!text) return;
      $("#w-go", bg).disabled = true; $("#w-go", bg).textContent = "Thinking…";
      try {
        const spec = await api("/api/strategies/from-text", { method: "POST", body: { text } });
        bg.remove();
        openNew({ ...blank(), ...spec }, { source: "words", userText: text, note: [spec.explanation, spec.parsed_by ? `Read by: ${spec.parsed_by}.` : "", "Check the rules below and run a test before you save."].filter(Boolean).join(" ") });
      } catch (e) { toast(e.message, true); $("#w-go", bg).disabled = false; $("#w-go", bg).textContent = "✦ Write the rules"; }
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
  return () => { window.removeEventListener("navtark:changed", onChanged); if (form) form.close(); };
}
