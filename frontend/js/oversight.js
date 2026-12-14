import { api, $, $$, h, esc, inr, num, signed, cls, timeStr, toast, onLive, isPreview } from "./ui.js";
import { state } from "./app.js";

// Oversight: how the desks decide and what stops them. Co-pilot trade cards and guardrails, the
// agents' votes against the consensus, the tamper-evident audit log, the post-trade journal, the
// economic calendar, cross-asset correlations and which model each agent uses.
const CSS = `
.ov-tabs{display:flex;gap:6px;flex-wrap:wrap;margin:0 0 12px}
.ov-grid{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(0,1fr);gap:12px}
@media(max-width:1000px){.ov-grid{grid-template-columns:1fr}}
.ov-card{border:1px solid #2b3160;border-radius:12px;padding:12px;margin-bottom:10px;background:#141832}
.ov-card.buy{border-left:4px solid var(--up,#22c79a)}.ov-card.sell{border-left:4px solid var(--down,#ff5c7a)}
.ov-card .row1{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.ov-card .big{font-size:17px;font-weight:800}
.vote{display:inline-flex;align-items:center;gap:4px;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700;margin:2px;border:1px solid #2b3160}
.vote.BUY{background:rgba(34,199,154,.15);color:#22c79a}.vote.SELL{background:rgba(255,92,122,.15);color:#ff5c7a}.vote.HOLD{background:rgba(139,144,184,.12);color:#8b90b8}
.cbar{display:flex;height:8px;border-radius:6px;overflow:hidden;background:#1c2040;margin:6px 0}
.cbar i{display:block;height:100%}
.ok{color:#22c79a;font-weight:700}.bad{color:#ff5c7a;font-weight:700}
.tagm{display:inline-block;font-size:11px;padding:1px 7px;border-radius:6px;margin:1px;background:rgba(255,92,122,.13);color:#ff9fb1}
.tagg{display:inline-block;font-size:11px;padding:1px 7px;border-radius:6px;margin:1px;background:rgba(34,199,154,.13);color:#7fe3c4}
.ov-form label{display:block;margin:8px 0 3px;font-size:12px;color:#8b90b8}
.ov-form input[type=number],.ov-form input[type=time],.ov-form select{width:100%}
.mk{display:inline-flex;gap:4px;align-items:center;margin:2px 8px 2px 0;font-size:12px}
.heat td{text-align:center;font-size:11px;padding:4px}
pre.json{white-space:pre-wrap;word-break:break-word;font-size:11px;max-height:60vh;overflow:auto;background:#0d1026;padding:10px;border-radius:8px}
.chain{font-family:ui-monospace,monospace;font-size:10px;color:#8b90b8}
`;

// In the Claude preview there is no server: the Oversight data comes from a recording of the real
// backend (preview/record_oversight.py, data_oversight.json) and changes stay in this browser tab.
// Executing a trade card places a real paper order on the preview's own broker.
let REC = null;
async function previewCall(path, opts = {}) {
  REC = REC || (await (await fetch("data_oversight.json")).json());
  const u = new URL(path, "https://x"), p = u.pathname, q = u.searchParams, method = opts.method || "GET", body = opts.body || {};
  const deskOf = (n) => REC.desks[n] || REC.desks.hybrid;
  let m;
  if ((m = p.match(/^\/api\/desk\/(\w+)\/cards\/(\w+)\/(execute|dismiss)$/))) {
    const c = REC.cards[m[1]].open.find((x) => x.id === m[2]);
    if (!c) throw new Error("This card is no longer open.");
    REC.cards[m[1]].open = REC.cards[m[1]].open.filter((x) => x !== c);
    if (m[3] === "dismiss") { c.status = "dismissed"; REC.cards[m[1]].closed.unshift(c); return c; }
    const fill = await api("/api/orders", { method: "POST", body: { account: m[1], market: c.market, side: c.side, qty: c.qty, type: "market", leverage: c.leverage, stop: c.stop, take_profit: c.take_profit } });
    Object.assign(c, { status: "executed", fill_price: fill.price, slippage_bps: (fill.price / c.price - 1) * 1e4 * (c.side === "buy" ? 1 : -1) });
    REC.cards[m[1]].closed.unshift(c);
    return { card: c, fill };
  }
  if ((m = p.match(/^\/api\/desk\/(\w+)\/cards$/))) return REC.cards[m[1]];
  if ((m = p.match(/^\/api\/desk\/(\w+)\/votes$/))) return REC.votes[m[1]];
  if ((m = p.match(/^\/api\/desk\/(\w+)\/settings$/))) {
    const d = deskOf(m[1]);
    if (body.mode) d.settings.mode = body.mode;
    if (body.daily_loss_limit != null) d.settings.daily_loss_limit = body.daily_loss_limit;
    if (body.guardrails) d.settings.guardrails = { ...d.settings.guardrails, ...body.guardrails };
    if (body.models) { d.settings.models = { ...d.settings.models, ...body.models }; REC.models.desks[m[1]] = d.settings.models; }
    return d;
  }
  if ((m = p.match(/^\/api\/desk\/(\w+)$/))) return deskOf(m[1]);
  if (p === "/api/models/train") throw new Error("Retraining needs the app's server. The preview shows the models as they were trained when it was recorded.");
  if (p === "/api/audit") {
    const k = q.get("kind"), c = q.get("cycle");
    return { entries: REC.audit.filter((e) => (!k || e.kind === k) && (!c || e.cycle === c)).slice(0, +(q.get("limit") || 300)) };
  }
  if ((m = p.match(/^\/api\/audit\/cycle\/(.+)$/))) return REC.cycles[decodeURIComponent(m[1])] || { entries: [], summary: {} };
  if (p === "/api/knowledge/search") {
    const words = (q.get("q") || "").toLowerCase().split(/\W+/).filter((w) => w.length > 2);
    const hits = REC.knowledge.passages.map((x) => ({ ...x, score: +(words.filter((w) => (x.title + " " + x.text).toLowerCase().includes(w)).length / (words.length || 1)).toFixed(3) }))
      .filter((x) => x.score > 0).sort((a, b) => b.score - a.score).slice(0, 5);
    return { hits };
  }
  if (p === "/api/knowledge" && method === "POST") {
    if (!body.title || (body.text || "").length < 20) throw new Error("give a title and at least a sentence of text");
    REC.knowledge.passages.push({ ...body, id: "p" + Date.now(), added: Date.now() / 1000, doc: "Added in the app" }); return {};
  }
  if ((m = p.match(/^\/api\/knowledge\/(\w+)$/)) && method === "DELETE") { REC.knowledge.passages = REC.knowledge.passages.filter((x) => x.id !== m[1]); return {}; }
  const key = { "/api/audit/verify": "verify", "/api/audit/stats": "stats", "/api/journal": "journal", "/api/journal/weekly": "weekly",
    "/api/models": "models", "/api/calendar": "calendar", "/api/correlation/pairs": "pairs", "/api/correlation/matrix": "matrix", "/api/knowledge": "knowledge", "/api/routing": "routing" }[p];
  if (key) return REC[key];
  throw new Error(`Not available in the preview: ${p}`);
}
const call = isPreview ? previewCall : api;
const left = (ts) => { const m = Math.round((ts - Date.now() / 1000) / 60); return m > 0 ? `expires in ${m} min` : "expired"; };
const TABS = [["exec", "Execution & guardrails"], ["votes", "Agent votes"], ["audit", "Audit log"], ["journal", "Journal"],
  ["macro", "Calendar & correlations"], ["knowledge", "Knowledge base"], ["models", "Trained models"], ["routing", "Model routing"]];

export async function renderOversight(view, arg) {
  if (!$("#ov-css")) document.head.appendChild(h(`<style id="ov-css">${CSS}</style>`));
  const tab = TABS.some(([k]) => k === arg) ? arg : "exec";
  view.innerHTML = `<div class="ov-tabs">${TABS.map(([k, t]) => `<a class="btn ${k === tab ? "primary" : ""}" href="#oversight/${k}">${t}</a>`).join("")}</div><div id="ov"></div>`;
  const el = $("#ov", view);
  const fns = { exec: execTab, votes: votesTab, audit: auditTab, journal: journalTab, macro: macroTab, knowledge: knowledgeTab, models: modelsTab, routing: routingTab };
  return (await fns[tab](el)) || null;
}

const voteChip = (r) => `<span class="vote ${r.vote}" title="${esc(r.why)}${r.evidence?.length ? "\n• " + r.evidence.map(esc).join("\n• ") : ""}">${esc(r.agent)} ${r.vote} <span class="mono" style="opacity:.75">${signed(r.score)}</span></span>`;
function consensusBar(v) {
  const n = v.rows.length || 1;
  return `<div class="cbar"><i style="width:${(100 * v.tally.BUY) / n}%;background:#22c79a"></i><i style="width:${(100 * v.tally.HOLD) / n}%;background:#4a4f78"></i><i style="width:${(100 * v.tally.SELL) / n}%;background:#ff5c7a"></i></div>`;
}
const evidenceHtml = (kb, cited = []) => kb?.length ? `<div class="muted" style="font-size:12px;margin-top:4px">Evidence retrieved for COS: ${kb.map((k) =>
  `<span class="pill" title="${esc(k.source)} · similarity ${k.score}" style="${cited.includes(k.id) ? "border-color:#f5b942;color:#f5b942" : ""}">${esc(k.title)}${cited.includes(k.id) ? " ✓ cited" : ""}</span>`).join(" ")}</div>` : "";
const finalTxt = (v) => `Consensus <b>${v.consensus}</b> (weighted ${signed(v.weighted_score)}) · COS call <b>${v.final}</b> · agreement ${v.agreement == null ? "—" : Math.round(v.agreement * 100) + "%"}${v.dissent.length ? ` · dissent: ${v.dissent.join(", ")}` : ""}`;

// ------------------------------------------------------------------ execution: mode, cards, guardrails
async function execTab(el) {
  let desk = sessionStorage.getItem("ov-desk") || "hybrid";
  async function draw() {
    const [d, cards] = await Promise.all([call(`/api/desk/${desk}`), call(`/api/desk/${desk}/cards`)]);
    const g = d.settings.guardrails || {}, mode = d.settings.mode || "autonomous";
    const allowed = new Set(g.allowed_markets?.length ? g.allowed_markets : d.settings.markets);
    el.innerHTML = `<div class="ov-grid"><div>
      <div class="panel"><div class="panel-h">Execution mode
        <span style="flex:1"></span><select id="ov-desk">${["hybrid", "algo"].map((n) => `<option value="${n}" ${n === desk ? "selected" : ""}>${n === "hybrid" ? "Hybrid desk" : "Algorithmic desk"}</option>`).join("")}</select></div>
        <div class="panel-b">
          <div class="mode-tabs" style="display:flex;gap:8px">
            <button class="btn ${mode === "copilot" ? "primary" : ""}" data-mode="copilot">Co-pilot: I click to execute</button>
            <button class="btn ${mode === "autonomous" ? "primary" : ""}" data-mode="autonomous">Autonomous: within my guardrails</button>
          </div>
          <p class="muted" style="margin:8px 0 0">${mode === "copilot"
            ? `The desk debates and RISK sizes the trade, then it stops: each approved order becomes a trade card below. Nothing reaches the paper broker until you press Execute; at that moment the card is checked again against your guardrails and the live price (refused if it moved more than ${d.settings.max_card_drift_pct}%). Cards expire after ${d.settings.card_ttl_min} minutes.`
            : "EXEC fills RISK-approved orders on its own, but only inside the guardrails on the right. Every check, pass or fail, is in the audit log."}</p>
        </div></div>
      <div class="panel" style="margin-top:12px"><div class="panel-h">Trade cards <span class="sub">${cards.open.length} waiting</span></div><div class="panel-b" id="ov-cards">
        ${cards.open.map(cardHtml).join("") || `<div class="empty">${mode === "copilot" ? "No cards yet. They appear when the desk wants to trade (press Run now on the AI Desk)." : "Switch to Co-pilot to get trade cards instead of automatic fills."}</div>`}
        ${cards.closed.length ? `<details style="margin-top:8px"><summary class="muted" style="cursor:pointer">Earlier cards (${cards.closed.length})</summary>
          <table class="t"><tr><th>Created</th><th>Market</th><th>Side</th><th>Qty</th><th>Status</th><th>Fill</th></tr>
          ${cards.closed.map((c) => `<tr><td>${timeStr(c.created)}</td><td>${esc(c.market)}</td><td>${c.side}</td><td>${num(c.qty, 4)}</td><td>${c.status}</td><td>${c.fill_price ? num(c.fill_price, c.decimals) + ` (${signed(c.slippage_bps, 1)} bps)` : "—"}</td></tr>`).join("")}</table></details>` : ""}
      </div></div>
    </div><div>
      <div class="panel"><div class="panel-h">Guardrails <span class="sub">checked before every new entry; exits are never blocked</span></div>
      <div class="panel-b ov-form">
        <label>Allowed tickers / pairs</label>
        <div>${d.settings.markets.map((m) => `<label class="mk"><input type="checkbox" value="${m}" ${allowed.has(m) ? "checked" : ""}>${m}</label>`).join("")}</div>
        <div class="grid2" style="display:grid;grid-template-columns:1fr 1fr;gap:8px">
          <div><label>Max daily loss (₹)</label><input type="number" id="g-loss" min="0" step="1000" value="${d.settings.daily_loss_limit}"></div>
          <div><label>Max new trades per day</label><input type="number" id="g-trades" min="0" step="1" value="${g.max_trades_per_day ?? 10}"></div>
          <div><label>Session start (IST, Mon–Fri)</label><input type="time" id="g-s0" value="${g.session_ist?.start || ""}"></div>
          <div><label>Session end (IST)</label><input type="time" id="g-s1" value="${g.session_ist?.end || ""}"></div>
          <div><label>Around high-impact releases</label><select id="g-ev">
            ${[["pause", "Pause new entries"], ["widen", "Trade with wider stop, half size"], ["off", "Ignore the calendar"]].map(([k, t]) => `<option value="${k}" ${g.event_action === k ? "selected" : ""}>${t}</option>`).join("")}</select></div>
          <div><label>Stop widening factor</label><input type="number" id="g-wid" min="1" max="4" step="0.1" value="${g.event_stop_widen ?? 1.5}"></div>
          <div><label>Window before / after (min)</label><div style="display:flex;gap:6px"><input type="number" id="g-b" min="0" value="${g.event_before_min ?? 30}"><input type="number" id="g-a" min="0" value="${g.event_after_min ?? 30}"></div></div>
          <div><label>Halve size if |correlation| with an open bet ≥</label><input type="number" id="g-corr" min="0" max="1" step="0.05" value="${g.correlation_limit ?? 0.7}"></div>
        </div>
        <p class="muted" style="font-size:12px">Leave the session times empty for no session filter. RISK's own limits (risk per trade, 10% per instrument, 25% per sector, drawdown brake) always apply as well.</p>
        <button class="btn primary" id="g-save">Save guardrails</button>
      </div></div>
    </div></div>`;
    $("#ov-desk", el).onchange = (e) => { desk = e.target.value; sessionStorage.setItem("ov-desk", desk); draw(); };
    $$("[data-mode]", el).forEach((b) => (b.onclick = async () => {
      await call(`/api/desk/${desk}/settings`, { method: "POST", body: { mode: b.dataset.mode } });
      toast(b.dataset.mode === "copilot" ? "Co-pilot mode: trades wait for your click" : "Autonomous mode: trades fill within your guardrails"); draw();
    }));
    $$("[data-exec]", el).forEach((b) => (b.onclick = async () => {
      b.disabled = true;
      try { const r = await call(`/api/desk/${desk}/cards/${b.dataset.exec}/execute`, { method: "POST" }); toast(`Filled at ${num(r.fill.price, 4)} (paper)`); }
      catch (e) { toast(e.message, true); }
      draw();
    }));
    $$("[data-dismiss]", el).forEach((b) => (b.onclick = async () => { await call(`/api/desk/${desk}/cards/${b.dataset.dismiss}/dismiss`, { method: "POST", body: {} }); draw(); }));
    $("#g-save", el).onclick = async () => {
      const s0 = $("#g-s0", el).value, s1 = $("#g-s1", el).value;
      const body = { daily_loss_limit: +$("#g-loss", el).value, guardrails: {
        allowed_markets: $$(".mk input:checked", el).map((x) => x.value), max_trades_per_day: +$("#g-trades", el).value,
        session_ist: s0 && s1 ? { start: s0, end: s1 } : null, event_action: $("#g-ev", el).value,
        event_stop_widen: +$("#g-wid", el).value, event_before_min: +$("#g-b", el).value, event_after_min: +$("#g-a", el).value,
        correlation_limit: +$("#g-corr", el).value } };
      if (!body.guardrails.allowed_markets.length) return toast("Allow at least one market", true);
      try { await call(`/api/desk/${desk}/settings`, { method: "POST", body }); toast("Guardrails saved (logged in the audit trail)"); draw(); }
      catch (e) { toast(e.message, true); }
    };
  }
  const cardHtml = (c) => {
    const m = state.byId[c.market] || { decimals: 2 }, dp = c.decimals ?? m.decimals, v = c.thesis?.votes;
    return `<div class="ov-card ${c.side}"><div class="row1"><span class="big">${c.side.toUpperCase()} ${num(c.qty, 4)} ${esc(c.market)}</span>
      <span class="muted">at ~${num(c.price, dp)} · ${c.leverage}x · ${left(c.expires)}</span><span style="flex:1"></span>
      <button class="btn" data-dismiss="${c.id}">Dismiss</button><button class="btn primary" data-exec="${c.id}">⚡ Execute</button></div>
      <div class="kv">Stop / target<b class="mono">${num(c.stop, dp)} / ${c.take_profit ? num(c.take_profit, dp) : "—"}</b></div>
      <div class="kv">Risk if stopped<b>${esc((c.risk?.checks || []).find((x) => x[0] === "Risk at stop")?.[2] || "—")}</b></div>
      <div class="muted" style="margin:6px 0">${esc(c.thesis?.say || "")}</div>
      ${v ? `${v.rows.map(voteChip).join("")}${consensusBar(v)}<div class="muted" style="font-size:12px">${finalTxt(v)}</div>` : ""}
      ${evidenceHtml(c.thesis?.knowledge, c.thesis?.citations)}
      ${c.minority_report ? `<div class="muted" style="font-size:12px">Minority report: ${esc(c.minority_report)}</div>` : ""}
      <details><summary class="muted" style="cursor:pointer;font-size:12px">RISK checks and the verified numbers</summary>
        ${(c.risk?.checks || []).map(([n, ok, d]) => `<div class="kv">${esc(n)}<b class="${ok ? "ok" : "bad"}">${ok ? "✓" : "✗"} ${esc(d)}</b></div>`).join("")}
        <div class="muted" style="font-size:12px">Size, stop and target come from the verified math tools (see Audit log → tool calls), never from a language model.</div></details></div>`;
  };
  await draw();
  const off = onLive((ev) => { if (ev.type === "card" && ev.desk === desk) draw(); });
  return off;
}

// ------------------------------------------------------------------ votes vs consensus (live)
async function votesTab(el) {
  let desk = sessionStorage.getItem("ov-desk") || "hybrid";
  async function draw() {
    const r = await call(`/api/desk/${desk}/votes?limit=25`);
    el.innerHTML = `<div class="panel"><div class="panel-h">Agent debate vs consensus <span class="sub">live: every decision, how each agent voted, and where COS landed</span>
      <span style="flex:1"></span><select id="ov-desk">${["hybrid", "algo"].map((n) => `<option value="${n}" ${n === desk ? "selected" : ""}>${n === "hybrid" ? "Hybrid desk" : "Algorithmic desk"}</option>`).join("")}</select></div>
      <div class="panel-b" id="ov-feed">${r.decisions.map(row).join("") || `<div class="empty">No decisions with votes yet. Press Run now on the AI Desk.</div>`}</div></div>
      <p class="muted">A vote is the agent's own score: BUY above +0.10, SELL below −0.10, HOLD in between. Hover a chip for the agent's reason and evidence. The consensus is the confidence-weighted average of the votes; COS's call also weighs the debate's commutator check, so the two can differ, and the feed shows when they do.</p>`;
    $("#ov-desk", el).onchange = (e) => { desk = e.target.value; sessionStorage.setItem("ov-desk", desk); draw(); };
  }
  const row = (d) => `<div class="ov-card ${d.votes.final === "BUY" ? "buy" : d.votes.final === "SELL" ? "sell" : ""}">
    <div class="row1"><b>${esc(d.market)}</b><span class="muted">${timeStr(d.time)}</span><span style="flex:1"></span><span class="pill">${esc(d.action.toUpperCase())} → ${esc(d.outcome || "")}</span></div>
    <div>${d.votes.rows.map(voteChip).join("")}</div>${consensusBar(d.votes)}<div class="muted" style="font-size:12px">${finalTxt(d.votes)}
    ${d.votes.consensus !== d.votes.final ? ` · <span class="bad">COS went against the consensus</span>` : ""}</div>${evidenceHtml(d.knowledge, d.citations)}</div>`;
  await draw();
  return onLive((ev) => {
    if (ev.type === "decision" && ev.desk === desk && ev.decision.votes) {
      const feed = $("#ov-feed", el); if (!feed) return;
      if (feed.querySelector(".empty")) feed.innerHTML = "";
      feed.prepend(h(row({ ...ev.decision, outcome: ev.decision.outcome?.type })));
    }
  });
}

// ------------------------------------------------------------------ audit log
async function auditTab(el) {
  const [ver, st] = await Promise.all([call("/api/audit/verify"), call("/api/audit/stats")]);
  const kinds = ["", "cycle", "node", "llm_call", "tool_call", "guardrail", "broker", "human", "settings", "journal"];
  el.innerHTML = `<div class="ov-grid"><div>
    <div class="panel"><div class="panel-h">Audit log <span class="sub">append-only, hash-chained</span><span style="flex:1"></span>
      <select id="a-kind">${kinds.map((k) => `<option value="${k}">${k || "all kinds"}</option>`).join("")}</select>
      <input id="a-cycle" placeholder="cycle id (optional)" style="width:180px"></div>
      <div class="panel-b" style="max-height:62vh;overflow:auto"><table class="t" id="a-rows"></table></div></div>
  </div><div>
    <div class="panel"><div class="panel-h">Integrity</div><div class="panel-b">
      <div class="kv">Chain check<b class="${ver.ok ? "ok" : "bad"}">${ver.ok ? `✓ intact (${ver.entries} entries)` : `✗ broken at entry ${ver.broken_at}: ${esc(ver.reason)}`}</b></div>
      <div class="kv">Head hash<b class="chain">${esc((ver.head || st.head || "").slice(0, 32))}…</b></div>
      <p class="muted" style="font-size:12px">Each entry stores the hash of the one before it, and its own hash covers its whole content. Editing, deleting or reordering any past entry breaks every hash after it, which this check finds. The app only ever appends to the file.</p>
      <div class="kv">Entries by kind<b>${Object.entries(st.by_kind).map(([k, n]) => `${k} ${n}`).join(" · ") || "—"}</b></div>
      <div class="kv">Model calls by route<b>${Object.entries(st.llm_calls_by_route).map(([k, n]) => `${esc(k)}: ${n}`).join("<br>") || "none yet (agents on offline rules)"}</b></div>
      <div class="kv">Tokens in / out<b>${num(st.llm_input_tokens, 0)} / ${num(st.llm_output_tokens, 0)}</b></div>
      <div class="kv">Model spend (list prices)<b>$${num(st.llm_cost_usd, 4)}</b></div>
    </div></div>
    <div class="panel" style="margin-top:12px"><div class="panel-h">Trace one decision</div><div class="panel-b">
      <select id="a-dec" style="width:100%"><option value="">Pick a decision…</option></select><div id="a-trace" style="margin-top:8px"></div></div></div>
  </div></div>`;
  const brief = (e) => {
    const d = e.data;
    switch (e.kind) {
      case "llm_call": return `${esc(d.agent)} → ${esc(d.model)} (${d.tier})${d.cached ? " · cache" : ""} · ${d.input_tokens ?? 0}/${d.output_tokens ?? 0} tok · $${num(d.cost_usd || 0, 5)}${d.error ? ` · <span class="bad">${esc(d.error)}</span>` : ""}`;
      case "tool_call": return `${esc(d.tool)}(${esc(Object.entries(d.inputs).map(([k, v]) => `${k}=${typeof v === "number" ? +v.toFixed(6) : v}`).join(", "))}) = <b>${esc(typeof d.output === "number" ? +d.output.toFixed(6) : d.output)}</b>`;
      case "node": return `node <b>${esc(d.node)}</b> ${esc(d.market || "")} · ${d.ms} ms`;
      case "guardrail": return d.checks ? `${esc(d.market)}: ${d.allowed ? '<span class="ok">allowed</span>' : `<span class="bad">blocked</span> · ${esc(d.reason)}`}` : esc(d.detail || d.action || "");
      case "broker": return `${esc(d.action)} ${d.rejected ? `<span class="bad">rejected: ${esc(d.rejected)}</span>` : ""}`;
      case "cycle": return `${esc(d.event)} ${esc(d.market || "")} ${d.action ? "→ " + esc(d.action) : ""}`;
      case "human": return esc(d.event);
      case "settings": return esc(Object.keys(d.after || {}).join(", "));
      case "journal": return `${esc(d.entry?.market)} ${inr(d.entry?.pnl_inr)} · ${(d.entry?.tags || []).map((t) => t.tag).join(", ")}`;
      default: return "";
    }
  };
  const rowsHtml = (rows) => `<tr><th>#</th><th>Time</th><th>Kind</th><th>Actor</th><th>What</th></tr>` + rows.map((e) =>
    `<tr data-seq="${e.seq}" style="cursor:pointer"><td class="mono">${e.seq}</td><td>${timeStr(e.ts)}</td><td>${e.kind}</td><td>${esc(e.actor)}</td><td>${brief(e)}</td></tr>`).join("");
  const showEntry = (e) => {
    const bg = h(`<div class="modal-bg"><div class="modal" style="width:min(820px,95vw)"><h3>Audit entry #${e.seq} · ${e.kind}</h3>
      <div class="chain">prev ${esc(e.prev)}<br>hash ${esc(e.hash)}</div><pre class="json">${esc(JSON.stringify(e.data, null, 2))}</pre>
      <div class="foot">${e.cycle ? `<button class="btn" id="m-cyc">Whole decision</button>` : ""}<button class="btn primary" id="m-close">Close</button></div></div></div>`);
    document.body.appendChild(bg);
    $("#m-close", bg).onclick = () => bg.remove();
    bg.onclick = (ev) => { if (ev.target === bg) bg.remove(); };
    if (e.cycle) $("#m-cyc", bg).onclick = () => { bg.remove(); $("#a-cycle", el).value = e.cycle; $("#a-kind", el).value = ""; load(); };
  };
  let rows = [];
  async function load() {
    const k = $("#a-kind", el).value, c = $("#a-cycle", el).value.trim();
    rows = (await call(`/api/audit?limit=300${k ? `&kind=${k}` : ""}${c ? `&cycle=${encodeURIComponent(c)}` : ""}`)).entries;
    $("#a-rows", el).innerHTML = rows.length ? rowsHtml(rows) : `<tr><td class="empty">No entries.</td></tr>`;
    $$("#a-rows tr[data-seq]", el).forEach((tr) => (tr.onclick = () => showEntry(rows.find((x) => x.seq === +tr.dataset.seq))));
  }
  $("#a-kind", el).onchange = load;
  $("#a-cycle", el).onchange = load;
  const decs = (await Promise.all(["hybrid", "algo"].map((n) => call(`/api/desk/${n}`).then((d) => d.decisions.map((x) => ({ ...x, desk: n })))))).flat()
    .filter((d) => d.cycle).sort((a, b) => b.time - a.time);
  $("#a-dec", el).innerHTML += decs.map((d, i) => `<option value="${i}">${d.desk} · ${esc(d.market)} · ${timeStr(d.time)} · ${d.action.toUpperCase()}</option>`).join("");
  $("#a-dec", el).onchange = async (ev) => {
    const d = decs[+ev.target.value]; if (!d) return;
    const r = await call(`/api/audit/cycle/${encodeURIComponent(d.cycle)}`), s = r.summary;
    $("#a-trace", el).innerHTML = `<div class="kv">Entries<b>#${s.first_seq} – #${s.last_seq} (${s.entries})</b></div>
      <div class="kv">Graph path<b>${s.nodes.map(esc).join(" → ")}</b></div>
      <div class="kv">Model calls<b>${s.llm_calls} · ${s.models.map(esc).join(", ") || "offline rules"} · $${num(s.llm_cost_usd, 5)}</b></div>
      <div class="kv">Verified math calls<b>${s.tool_calls.map(esc).join(", ") || "none (no order sized)"}</b></div>
      <div class="kv">Guardrail checks / broker messages<b>${s.guardrails} / ${s.broker}</b></div>
      <button class="btn small" id="a-show">Show every entry</button>`;
    $("#a-show", el).onclick = () => { $("#a-cycle", el).value = d.cycle; $("#a-kind", el).value = ""; load(); };
  };
  await load();
}

// ------------------------------------------------------------------ journal
async function journalTab(el) {
  const [w, j] = await Promise.all([call("/api/journal/weekly"), call("/api/journal?limit=100")]);
  el.innerHTML = `<div class="panel"><div class="panel-h">Weekly performance reviews <span class="sub">written from the numbers by rules, so nothing is invented</span></div><div class="panel-b">
    ${w.weeks.map((s) => `<div class="ov-card"><div class="row1"><b>${esc(s.week)}</b><span class="pill">${esc(s.account)}</span><span style="flex:1"></span><b class="${cls(s.pnl_inr)}">${inr(s.pnl_inr)}</b></div>
      <div style="margin:6px 0">${esc(s.summary)}</div>
      <div class="muted" style="font-size:12px">Trades ${s.trades} · win rate ${num(s.win_rate_pct, 0)}% · profit factor ${s.profit_factor == null ? "—" : num(s.profit_factor)} · avg ${s.avg_r == null ? "—" : signed(s.avg_r) + "R"}
      ${Object.keys(s.mistakes).length ? " · " + Object.entries(s.mistakes).map(([k, n]) => `<span class="tagm">${k.replace(/_/g, " ")} ×${n} (${inr(s.mistake_pnl_inr[k])})</span>`).join("") : ""}</div></div>`).join("") || `<div class="empty">No closed trades yet. The journal reviews each trade as soon as it closes.</div>`}
  </div></div>
  <div class="panel" style="margin-top:12px"><div class="panel-h">Every closed trade: thesis vs execution</div><div class="panel-b" style="max-height:60vh;overflow:auto">
    <table class="t"><tr><th>Closed</th><th>Account</th><th>Market</th><th>Thesis</th><th>Execution</th><th>P&L</th><th>R</th><th>Tags (with evidence)</th></tr>
    ${j.entries.filter((e) => !e.error).map((e) => `<tr><td>${timeStr(e.closed_at)}</td><td>${esc(e.account)}</td><td>${esc(e.market)} ${e.side}</td>
      <td style="max-width:260px">${esc((e.thesis.said || "").slice(0, 140))}<div class="muted" style="font-size:11px">score ${e.thesis.score == null ? "—" : signed(e.thesis.score)} · conv ${e.thesis.conviction == null ? "—" : num(e.thesis.conviction)} · plan ${e.thesis.planned_entry ? num(e.thesis.planned_entry, 4) : "—"} / stop ${e.thesis.planned_stop ? num(e.thesis.planned_stop, 4) : "—"} / tgt ${e.thesis.planned_target ? num(e.thesis.planned_target, 4) : "—"}${e.thesis.card ? " · via trade card" : ""}</div></td>
      <td>${num(e.execution.entry, 4)} → ${num(e.execution.exit, 4)}<div class="muted" style="font-size:11px">${esc(e.execution.exit_reason)} · held ${num(e.held_min, 0)} min</div></td>
      <td class="${cls(e.pnl_inr)}">${inr(e.pnl_inr)}</td><td>${e.r_multiple == null ? "—" : signed(e.r_multiple)}</td>
      <td>${e.tags.map((t) => `<span class="${t.kind === "good" ? "tagg" : "tagm"}" title="${esc(t.evidence)}">${t.tag.replace(/_/g, " ")}</span>`).join("") || "—"}</td></tr>`).join("") || `<tr><td colspan="8" class="empty">Nothing reviewed yet.</td></tr>`}
    </table></div></div>`;
}

// ------------------------------------------------------------------ calendar and correlations
async function macroTab(el) {
  const [cal, pairs, mx] = await Promise.all([call("/api/calendar?days=60"), call("/api/correlation/pairs?window=20"), call("/api/correlation/matrix?window=60")]);
  const col = (v) => v == null ? "#1c2040" : v >= 0 ? `rgba(34,199,154,${Math.abs(v) * 0.8})` : `rgba(255,92,122,${Math.abs(v) * 0.8})`;
  el.innerHTML = `<div class="ov-grid"><div>
    <div class="panel"><div class="panel-h">High-impact economic calendar <span class="sub">${cal.status.feed_events ? `feed: ${cal.status.feed_events} events` : "built-in official dates" + (cal.status.feed_error ? " (feed unreachable)" : "")}</span></div>
    <div class="panel-b" style="max-height:46vh;overflow:auto"><table class="t"><tr><th>When (your time)</th><th>Event</th><th>Window</th><th>Moves</th><th>Source</th></tr>
      ${cal.events.map((e) => `<tr style="${e.active ? "background:rgba(245,185,66,.12)" : ""}"><td>${timeStr(e.time)}${e.active ? ' <b style="color:#f5b942">NOW</b>' : ""}</td><td><b>${esc(e.title)}</b> <span class="muted">${esc(e.currency)}</span></td>
        <td>−${e.before_min} / +${e.after_min} min</td><td style="font-size:11px">${esc(e.markets.slice(0, 6).join(", "))}${e.markets.length > 6 ? ` +${e.markets.length - 6}` : ""}</td><td class="muted" style="font-size:11px">${esc(e.source)}</td></tr>`).join("")}
    </table></div></div>
    <p class="muted" style="font-size:12px">The desks pause new entries (or trade with a wider stop and half size) inside each window, and widen the stops of positions they already hold there. Set this per desk under Execution & guardrails.</p>
  </div><div>
    <div class="panel"><div class="panel-h">Cross-asset correlations <span class="sub">rolling 20 daily bars, log returns</span></div><div class="panel-b">
      <table class="t"><tr><th>Pair</th><th>Now</th><th>Avg</th><th>Range</th><th>z</th></tr>
      ${pairs.pairs.map((p) => p.error ? `<tr><td>${p.a} / ${p.b}</td><td colspan="4" class="muted">${esc(p.error)}</td></tr>` :
        `<tr title="${esc(p.why)}"><td><b>${p.a}</b> / <b>${p.b}</b><div class="muted" style="font-size:11px">${esc(p.why)}</div></td><td class="mono ${cls(p.latest)}">${signed(p.latest)}</td><td class="mono">${signed(p.mean)}</td>
        <td class="mono" style="font-size:11px">${signed(p.min)} … ${signed(p.max)}</td><td class="mono ${p.break ? "bad" : ""}">${p.z == null ? "—" : signed(p.z, 1)}${p.break ? " break" : ""}</td></tr>`).join("")}
      </table>${state.status.live ? "" : `<div class="notice" style="margin-top:8px">Demo prices are generated independently for each market, so these correlations are noise around zero. Connect Kite or Upstox to see the real relationships.</div>`}<p class="muted" style="font-size:12px">${esc(pairs.note)} |z| ≥ 2 marks a relationship that has broken from its usual range.</p></div></div>
    <div class="panel" style="margin-top:12px"><div class="panel-h">Desk markets, 60-day matrix</div><div class="panel-b" style="overflow:auto">
      <table class="heat"><tr><th></th>${mx.markets.map((m) => `<th style="font-size:10px">${m}</th>`).join("")}</tr>
      ${mx.markets.map((a, i) => `<tr><th style="font-size:10px;text-align:right">${a}</th>${mx.values[i].map((v) => `<td style="background:${col(v)}">${v == null ? "" : v.toFixed(2)}</td>`).join("")}</tr>`).join("")}</table>
      <p class="muted" style="font-size:12px">RISK uses these numbers: a new trade that repeats an open bet (|corr| above your limit, same effective direction) is cut to half size.</p></div></div>
  </div></div>`;
}

// ------------------------------------------------------------------ knowledge base
async function knowledgeTab(el) {
  const kb = await call("/api/knowledge");
  el.innerHTML = `<div class="ov-grid"><div>
    <div class="panel"><div class="panel-h">Knowledge base <span class="sub">${kb.passages.length} passages · ${esc(kb.index)}</span></div><div class="panel-b">
      <input id="k-q" placeholder="Search, e.g. RBI rate decision banks" style="width:100%"><div id="k-hits" style="margin-top:8px"></div>
      <details style="margin-top:10px"><summary class="muted" style="cursor:pointer">All passages</summary>
      ${kb.passages.map((p) => `<div class="ov-card"><div class="row1"><b>${esc(p.title)}</b><span class="pill">${p.kind}</span><span style="flex:1"></span>${p.added ? `<button class="btn small" data-del="${p.id}">Delete</button>` : ""}</div>
        <div style="font-size:13px;margin:4px 0">${esc(p.text.slice(0, 600))}${p.text.length > 600 ? "…" : ""}</div><div class="muted" style="font-size:11px">Source: ${esc(p.source)}</div></div>`).join("")}</details>
    </div></div>
  </div><div>
    <div class="panel"><div class="panel-h">Add a filing, playbook or rule</div><div class="panel-b ov-form">
      <label>Title</label><input id="k-t" style="width:100%" placeholder="e.g. Reliance Q2 FY27 results: segment commentary">
      <label>Kind</label><select id="k-kind"><option value="filing">Company filing</option><option value="playbook">Playbook</option><option value="policy">Central bank policy</option><option value="rules">My trading rule</option><option value="note">Note</option></select>
      <label>Source (link or document name)</label><input id="k-s" style="width:100%" placeholder="https://www.bseindia.com/...">
      <label>Text</label><textarea id="k-x" rows="9" style="width:100%" placeholder="Paste the passage the desk should be able to cite"></textarea>
      <button class="btn primary" id="k-add" style="margin-top:8px">Add to the knowledge base</button>
      <p class="muted" style="font-size:12px">Before every COS decision the desk retrieves the closest passages for the market, its sector and any release due soon. They go into COS's prompt with their ids, into the decision record, and into the audit log with their similarity scores. Your own strategies' words are always included as "My rule" passages.</p>
    </div></div></div></div>`;
  const search = async () => {
    const q = $("#k-q", el).value.trim(); if (!q) return ($("#k-hits", el).innerHTML = "");
    const r = await call(`/api/knowledge/search?q=${encodeURIComponent(q)}&k=5`);
    $("#k-hits", el).innerHTML = r.hits.map((p) => `<div class="ov-card"><div class="row1"><b>${esc(p.title)}</b><span class="pill">${p.kind}</span><span style="flex:1"></span><span class="mono muted">similarity ${p.score}</span></div>
      <div style="font-size:13px;margin:4px 0">${esc(p.text.slice(0, 500))}</div><div class="muted" style="font-size:11px">Source: ${esc(p.source)}</div></div>`).join("") || `<div class="empty">Nothing close enough.</div>`;
  };
  $("#k-q", el).onchange = search;
  $("#k-add", el).onclick = async () => {
    try { await call("/api/knowledge", { method: "POST", body: { title: $("#k-t", el).value, kind: $("#k-kind", el).value, source: $("#k-s", el).value, text: $("#k-x", el).value } });
      toast("Added. The desk can now retrieve it."); knowledgeTab(el); } catch (e) { toast(e.message, true); }
  };
  $$("[data-del]", el).forEach((b) => (b.onclick = async () => { await call(`/api/knowledge/${b.dataset.del}`, { method: "DELETE" }); knowledgeTab(el); }));
}

// ------------------------------------------------------------------ routing
async function routingTab(el) {
  const r = await call("/api/routing");
  el.innerHTML = `<div class="panel"><div class="panel-h">Latency and cost routing</div><div class="panel-b">
    <p>${esc(r.why)}</p>
    <table class="t"><tr><th>Agent</th><th>Provider</th><th>Tier</th><th>Model</th><th>Price (USD / M tokens, in / out)</th></tr>
    ${r.routes.map((x) => `<tr><td><b>${x.agent}</b></td><td>${esc(x.provider)}</td><td>${x.tier}</td><td class="mono">${esc(x.model)}</td><td>${x.price_usd_per_mtok ? `$${x.price_usd_per_mtok[0]} / $${x.price_usd_per_mtok[1]}` : "—"}</td></tr>`).join("")}</table>
    <div class="kv" style="margin-top:10px">Model calls so far<b>${Object.entries(r.spend.llm_calls_by_route).map(([k, n]) => `${esc(k)}: ${n}`).join(" · ") || "none"}</b></div>
    <div class="kv">Spend at list prices<b>$${num(r.spend.llm_cost_usd, 4)}</b></div>
    <p class="muted" style="font-size:12px">Change with ROUTE_FAST_MODEL, ANTHROPIC_MODEL and ROUTE_DEEP_AGENTS in .env. With AGENT_PROVIDER=offline the agents use transparent rules and no model is called. Every call, with its model, tokens, latency and cost, is in the audit log.</p>
  </div></div>`;
}

// ------------------------------------------------------------------ trained models
const pct = (x) => (x == null || isNaN(x) ? "—" : (x * 100).toFixed(1) + "%");
const MODEL_INFO = {
  xgb: ["XGBoost", "QUANT", "Gradient-boosted trees on 19 indicator features: chance the next bar closes higher. Counts as one more strategy in QUANT's score."],
  lstm: ["LSTM", "TECH", "Sequence model on the last 30 bars: chance the next bar closes higher. 35% of TECH's score."],
  rl: ["Reinforcement learning", "COS", "Policy-gradient agent that learns COS's weights on QUANT rules, XGBoost, TECH rules and the LSTM in place of the fixed blend."],
};
function metricsRow(name, t) {
  if (!t) return "";
  return `<tr><td>${name}</td><td>${t.n}</td><td><b>${pct(t.accuracy)}</b></td><td>${pct(t.majority_accuracy)}</td><td>${t.auc == null ? "—" : t.auc.toFixed(3)}</td>
    <td class="${cls(t.strategy_return_pct)}">${signed(t.strategy_return_pct, 2)}%</td><td>${signed(t.buy_hold_return_pct, 2)}%</td></tr>`;
}
function modelSet(b) {
  const m = b.meta, x = b.cards.xgb, l = b.cards.lstm, r = b.cards.rl;
  const wbar = r ? Object.entries(r.weights).map(([k, w]) => `<div class="kv">${esc(k.replace("_", " "))}<b><span style="display:inline-block;width:${Math.round(w * 160)}px;height:8px;background:#f5b942;border-radius:4px;vertical-align:middle"></span> ${w.toFixed(2)}</b></div>`).join("") : "";
  const rlRow = (name, v) => v ? `<tr><td>${name}</td><td>${signed(v.return_pct, 2)}%</td><td>${v.sharpe ?? "—"}</td><td>${v.hit_rate == null ? "—" : pct(v.hit_rate)}</td><td>${pct(v.long_share)} / ${pct(v.short_share)}</td></tr>` : "";
  return `<div class="ov-card"><div class="row1"><span class="big">${esc(b.market)} · ${esc(b.tf)}</span><span class="pill">${esc(m.source)}</span>
      <span class="muted" style="font-size:12px">trained ${timeStr(m.trained_at)} on ${m.bars} bars (${esc(m.history[0])} to ${esc(m.history[1])}) in ${m.train_seconds}s</span>
      <span style="flex:1"></span><button class="btn" data-retrain="${esc(b.market)}|${esc(b.tf)}">Retrain</button></div>
    ${m.source === "demo" ? `<div class="notice" style="margin:6px 0">${esc(m.data_note)}.</div>` : `<div class="muted" style="font-size:12px">${esc(m.data_note)}</div>`}
    <div class="muted" style="font-size:12px;margin:4px 0">${esc(m.split_method)}: train ${m.splits.train.bars} bars (${esc(m.splits.train.span[0])} to ${esc(m.splits.train.span[1])}),
      validation ${m.splits.val.bars} (${esc(m.splits.val.span[0])} to ${esc(m.splits.val.span[1])}), test ${m.splits.test.bars} (${esc(m.splits.test.span[0])} to ${esc(m.splits.test.span[1])}). Costs ${m.cost_per_side_bps} bps per side.</div>
    <table class="t"><tr><th>Out-of-sample test</th><th>Bars</th><th>Accuracy</th><th>Always-majority</th><th>AUC</th><th>Trading its sign</th><th>Buy &amp; hold</th></tr>
      ${metricsRow("XGBoost (QUANT)", x?.test)}${x?.walk_forward_test ? metricsRow(`XGBoost walk-forward (${x.walk_forward_test.refits} refits)`, x.walk_forward_test) : ""}${metricsRow("LSTM (TECH)", l?.test)}</table>
    ${x ? `<div class="muted" style="font-size:12px;margin-top:4px">XGBoost: ${x.trees} tree${x.trees === 1 ? "" : "s"} (depth ${x.params.max_depth}, early stopping on validation${x.trees < 5 ? "; validation loss stopped improving almost at once, so the model stays close to 50/50" : ""}). Top features: ${x.top_features.map((f) => `${esc(f.feature)} ${pct(f.gain_share)}`).join(", ")}. Deployed model: ${esc(x.deployed)}.</div>` : ""}
    ${l ? `<div class="muted" style="font-size:12px">LSTM: ${esc(l.model)}; best epoch ${l.best_epoch} of ${l.epochs_run}. Deployed model: ${esc(l.deployed)}.</div>` : ""}
    ${r ? `<div style="margin-top:8px"><b>COS's learned weights</b> <span class="muted" style="font-size:12px">(${esc(r.training)})</span>${wbar}
      <table class="t" style="margin-top:6px"><tr><th>Test period</th><th>Return</th><th>Sharpe</th><th>Hit rate</th><th>Long / short time</th></tr>
      ${rlRow("RL policy", r.test.rl)}${rlRow("Fixed equal blend", r.test.fixed_equal_blend)}<tr><td>Buy &amp; hold</td><td>${signed(r.test.buy_hold_return_pct, 2)}%</td><td></td><td></td><td></td></tr></table>
      ${!r.test.rl.long_share && !r.test.rl.short_share ? `<div class="muted" style="font-size:12px">The RL policy chose to stay flat: on this data no mix of the four signals paid for its trading costs, so its weights stay close to equal. COS uses the weights; RISK's entry threshold still decides whether to trade.</div>` : ""}</div>` : ""}
    ${Object.keys(m.errors || {}).length ? `<div class="bad" style="font-size:12px">${Object.entries(m.errors).map(([k, e]) => `${esc(k)}: ${esc(e)}`).join("; ")}</div>` : ""}
  </div>`;
}
async function modelsTab(el) {
  const r = await call("/api/models");
  const desks = r.desks || {};
  const sw = (desk, k) => `<label class="mk"><input type="checkbox" data-desk="${desk}" data-model="${k}" ${desks[desk]?.[k] ? "checked" : ""}> ${MODEL_INFO[k][0]} in ${MODEL_INFO[k][1]}</label>`;
  el.innerHTML = `<div class="ov-grid"><div>${r.models.length ? r.models.map(modelSet).join("") : `<div class="empty">No models trained yet. They train on a market's history the first time a desk with them switched on decides on that market, or run <span class="mono">python -m backend.ml.train</span>.</div>`}</div>
    <div><div class="panel"><div class="panel-h">Switches</div><div class="panel-b">
      ${Object.entries(MODEL_INFO).map(([k, [n, who, what]]) => `<p style="margin:4px 0 8px"><b>${n}</b> <span class="pill">${who}</span><br><span class="muted" style="font-size:12px">${what}</span></p>`).join("")}
      <div><b>Hybrid desk</b><br>${sw("hybrid", "xgb")}${sw("hybrid", "lstm")}${sw("hybrid", "rl")}</div>
      <div style="margin-top:8px"><b>Algorithmic desk</b><br>${sw("algo", "xgb")}</div>
      <p class="muted" style="font-size:12px;margin-top:10px">Switched off, the desk falls back to its rule-based agents and COS's fixed blend. The models only produce probabilities and weights: RISK still sizes every trade and sets every stop. Each model call is in the audit log (kind "model").</p>
    </div></div></div></div>`;
  $$("[data-model]", el).forEach((c) => (c.onchange = async () => {
    try { await call(`/api/desk/${c.dataset.desk}/settings`, { method: "POST", body: { models: { ...(desks[c.dataset.desk] || {}), [c.dataset.model]: c.checked } } });
      toast(`${MODEL_INFO[c.dataset.model][0]} ${c.checked ? "on" : "off"} for the ${c.dataset.desk === "hybrid" ? "Hybrid" : "Algorithmic"} desk`); modelsTab(el); } catch (e) { toast(e.message, true); }
  }));
  $$("[data-retrain]", el).forEach((b) => (b.onclick = async () => {
    const [market, tf] = b.dataset.retrain.split("|");
    b.disabled = true; b.textContent = "Training…";
    try { await call("/api/models/train", { method: "POST", body: { market, tf } }); toast(`Retrained ${market} ${tf}`); modelsTab(el); } catch (e) { toast(e.message, true); b.disabled = false; b.textContent = "Retrain"; }
  }));
}
