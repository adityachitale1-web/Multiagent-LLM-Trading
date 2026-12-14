import { api, $, $$, h, esc, inr, num, pct, cls, signed, ago, timeStr, toast, onLive, latestQuotes, makeChart } from "./ui.js";
import { state } from "./app.js";
import { openChat } from "./chat.js";
import { can, info as profileInfo } from "./profile.js";

let mode = localStorage.getItem("navtark.desk") || "hybrid";

// Seat positions on the floor (percent of width / height)
const SEATS = {
  COS: [50, 31], FUND: [15, 42], TECH: [10, 62], NEWS: [17, 82],
  BULL: [85, 42], BEAR: [90, 62], QUANT: [83, 82], RISK: [37, 91], EXEC: [63, 91],
};

// Original little desk-bot avatars, one accessory per role.
function avatar(id, color) {
  const acc = {
    COS: `<path d="M20 9 l5 6 5-8 5 8 5-6 -2 10 h-16z" fill="#f5b942" stroke="#8a5d00" stroke-width="1"/>`,
    BULL: `<path d="M14 22 q-8 -4 -6 -12 q4 6 10 7z M50 22 q8 -4 6 -12 q-4 6 -10 7z" fill="#e9e2c8"/>`,
    BEAR: `<circle cx="17" cy="16" r="6" fill="${color}"/><circle cx="47" cy="16" r="6" fill="${color}"/><circle cx="17" cy="16" r="3" fill="#0006"/><circle cx="47" cy="16" r="3" fill="#0006"/>`,
    NEWS: `<line x1="32" y1="12" x2="32" y2="3" stroke="#ccc" stroke-width="2"/><circle cx="32" cy="3" r="3" fill="${color}"/>`,
    TECH: `<path d="M18 52 l7-6 5 3 8-8 7 4" stroke="#fff" stroke-width="2" fill="none"/>`,
    FUND: `<rect x="24" y="5" width="16" height="9" rx="2" fill="#7a5a3a"/><rect x="29" y="3" width="6" height="4" rx="1" fill="none" stroke="#7a5a3a" stroke-width="1.5"/>`,
    QUANT: `<text x="32" y="12" font-size="9" text-anchor="middle" fill="#fff" font-family="monospace">01</text>`,
    RISK: `<path d="M32 4 l9 4 v6 q0 7 -9 10 q-9 -3 -9 -10 v-6z" fill="#ff9f43" stroke="#7a3d00"/>`,
    EXEC: `<path d="M35 3 l-8 11 h6 l-4 9 10-13 h-6z" fill="#fff36b"/>`,
  }[id] || "";
  const square = id === "QUANT" || id === "EXEC";
  return `<svg viewBox="0 0 64 64" style="--c:${color}">
    <ellipse cx="32" cy="60" rx="18" ry="3" fill="#0007"/>
    ${square ? `<rect x="12" y="14" width="40" height="38" rx="9" fill="${color}"/>` : `<circle cx="32" cy="34" r="21" fill="${color}"/>`}
    <rect x="18" y="24" width="28" height="17" rx="7" fill="#101330"/>
    <circle class="eye" cx="26" cy="32.5" r="3" fill="#bff"/><circle class="eye" cx="38" cy="32.5" r="3" fill="#bff"/>
    ${acc}
  </svg>`;
}

export async function renderDesk(view) {
  mode = localStorage.getItem("navtark.desk") || mode;   // the Setup tab may have picked a desk
  if (!can("algo_desk")) mode = "hybrid";          // retail traders get the Hybrid desk only
  view.innerHTML = `
  <div class="panel deskhead">
    <svg width="34" height="34" viewBox="0 0 32 32"><circle cx="16" cy="16" r="15" fill="#1b1f45" stroke="#4a55b5"/><path d="M8 20 l5-6 4 3 7-8" stroke="#9d6cff" stroke-width="2.4" fill="none"/></svg>
    <div><h2 id="dk-title">NAVTARK AI DESK</h2><div class="sub" id="dk-sub">—</div></div>
    <div class="mode-tabs" id="modetabs"><button data-m="hybrid">Hybrid · LLM + algos</button><button data-m="algo">Algorithmic</button></div>
    <span class="statuspill" id="dk-status">—</span>
    <span class="chip mono" id="dk-clock">--:--</span>
    <span style="flex:1"></span>
    <button class="btn good" id="dk-start">▶ Start</button>
    <button class="btn" id="dk-pause">❚❚ Pause</button>
    <button class="btn bad" id="dk-stop" title="Pause and close every position of this desk">■ Stop</button>
    <button class="btn" id="dk-run" title="Run one decision cycle on every desk market now">⚡ Run now</button>
    <button class="btn" id="dk-setup">Setup</button>
    <button class="btn" id="dk-strats">Strategies</button>
    <button class="btn primary" id="dk-ask" title="Describe your strategy in your own words; Claude writes the rules and puts them on this desk">✦ Ask Claude</button>
  </div>
  <div class="notice" id="dk-notice">—</div>
  <div class="tape"><div class="inner" id="tape"></div></div>
  <div class="deskgrid">
    <div>
      <div class="floor" id="floor">
        <div class="wall"></div>
        <span class="chip live" id="floor-live"><span class="dot"></span>PAPER · LIVE DESK</span>
        <div class="screen"><span class="lbl" id="scr-lbl">waiting for a bar</span><span class="lbl2" id="scr-lbl2"></span><div id="scr-chart" style="position:absolute;inset:14px 0 0 0"></div></div>
        <div class="table-oval"><div class="center-txt" id="table-txt">The desk is quiet.<br>Press Start or Run now.</div></div>
        <svg class="links" id="links"></svg>
      </div>
    </div>
    <div class="rightcol">
      <div class="cards" id="cards"></div>
      <div class="panel">
        <div class="balance"><div class="kv" style="padding:0"><span>BALANCE · <span id="bal-name"></span> account</span><span id="bal-wl" class="mono"></span></div>
          <div class="big" id="bal-eq">—</div>
          <div class="kv" style="padding:0"><span>today <b id="bal-today"></b> · open <b id="bal-open"></b></span><span id="bal-ret"></span></div></div>
        <div id="eqchart"></div>
      </div>
    </div>
  </div>
  <div class="bottomgrid">
    <div class="panel"><div class="panel-h">AI · ANALYSIS <span class="sub" id="an-sub"></span><span style="flex:1"></span><select id="an-pick"></select></div>
      <div class="panel-b" id="analysis"><div class="empty">No decisions yet.</div></div></div>
    <div style="display:flex;flex-direction:column;gap:12px">
      <div class="panel"><div class="panel-h">desk.py <span class="sub">every rule the desk follows</span><span style="flex:1"></span><button class="btn small" id="dk-flow" title="The desk's LangGraph graph and the steps of its latest decision">Decision graph</button></div><div class="code" id="code"></div></div>
      <div class="panel"><div class="panel-h">Transcript <span class="sub">everything the agents said</span></div><div class="log" id="log"></div></div>
    </div>
  </div>`;

  // ------------------------------------------------------------ floor & seats
  const floor = $("#floor");
  let desk = null;
  let roster = [];
  const seatEls = {};
  const bubbles = [];
  let eqChart = null, eqSeries = null, scrChart = null, scrSeries = null, anChart = null;

  function buildSeats() {
    $$(".seat", floor).forEach((e) => e.remove());
    roster.forEach((a) => {
      const [x, y] = SEATS[a.id];
      const el = h(`<div class="seat ${a.active ? "" : "off"}" style="left:${x}%;top:${y}%;--c:${a.color}">
        <div class="av">${avatar(a.id, a.color)}</div><div class="nm" style="color:${a.color}">${a.id === "COS" ? "COS ★" : a.name}</div>
        <div class="st" data-st>${a.active ? a.state : "hybrid only"}</div></div>`);
      el.title = `${a.title}: ${a.role}`;
      floor.appendChild(el);
      seatEls[a.id] = el;
    });
  }

  function seatXY(id) {
    const [x, y] = SEATS[id] || [50, 50];
    return [(x / 100) * floor.clientWidth, (y / 100) * floor.clientHeight];
  }

  function showBubble(ev) {
    const a = roster.find((r) => r.id === ev.agent) || { color: "#ccc", name: ev.agent };
    const text = ev.text || "";
    const W = Math.max(170, Math.min(300, 120 + text.length * 1.15, floor.clientWidth * 0.48));
    const fs = text.length > 220 ? 11 : text.length > 140 ? 11.5 : 12.5;
    const to = ev.to && ev.to !== "ALL" ? `→ ${ev.to}` : ev.to === "ALL" ? "→ desk" : "";
    const b = h(`<div class="bubble k-${ev.kind || "talk"}" style="--c:${a.color};width:${W}px;font-size:${fs}px">
      <div class="who"><span>${esc(ev.agent)}</span><span>${esc(to)}${ev.market ? " · " + esc(ev.market) : ""}</span></div>${esc(text)}</div>`);
    floor.appendChild(b);
    const [sx, sy] = seatXY(ev.agent);
    const bh = b.offsetHeight, FW = floor.clientWidth, FH = floor.clientHeight;
    const xr = sx / FW;
    let left, top, tail;
    if (xr < 0.3) { left = sx + 46; top = sy - bh / 2; tail = "tail-left"; }            // left seats: bubble to the right
    else if (xr > 0.7) { left = sx - 46 - W; top = sy - bh / 2; tail = "tail-right"; }  // right seats: bubble to the left
    else if (sy < FH * 0.5) { left = sx - W / 2; top = sy + 54; tail = "tail-up"; }     // COS: below
    else { left = sx - W / 2; top = sy - 50 - bh; tail = "tail-down"; }                 // bottom seats: above
    left = Math.min(Math.max(8, left), FW - W - 8);
    top = Math.max(8, Math.min(top, FH - bh - 8));
    b.style.left = left + "px"; b.style.top = top + "px";
    b.classList.add(tail);
    if (tail === "tail-left" || tail === "tail-right") b.style.setProperty("--ty", Math.max(10, Math.min(bh - 22, sy - top - 6)) + "px");
    else b.style.setProperty("--tx", Math.max(12, Math.min(W - 24, sx - left - 6)) + "px");
    bubbles.push(b);
    while (bubbles.length > 2) bubbles.shift().remove();
    bubbles.forEach((x, i) => x.classList.toggle("old", i === bubbles.length - 2));
    // speaking highlight + link line
    Object.values(seatEls).forEach((s) => s.classList.remove("speaking"));
    seatEls[ev.agent]?.classList.add("speaking");
    const links = $("#links");
    links.innerHTML = "";
    const targets = ev.to === "ALL" ? roster.filter((r) => r.active && r.id !== ev.agent).map((r) => r.id) : ev.to && SEATS[ev.to] ? [ev.to] : [];
    targets.forEach((t) => {
      const [tx, ty] = seatXY(t);
      links.insertAdjacentHTML("beforeend", `<line x1="${sx}" y1="${sy}" x2="${tx}" y2="${ty}" stroke="${a.color}" stroke-width="${ev.to === "ALL" ? 1 : 2}" opacity="${ev.to === "ALL" ? 0.35 : 0.8}"/>`);
    });
  }

  function setSeatState(agent, st, value) {
    const el = seatEls[agent];
    if (!el) return;
    el.classList.toggle("working", st === "working");
    const r = roster.find((x) => x.id === agent);
    if (r && r.active) el.querySelector("[data-st]").textContent = value ? `${st} · ${value}` : st;
  }

  // ------------------------------------------------------------ right column
  function drawCards() {
    $("#cards").innerHTML = roster.map((a) => {
      const v = parseFloat(a.value);
      const w = isNaN(v) ? (a.state === "done" ? 100 : a.state === "working" ? 50 : 0) : Math.abs(v) * 100;
      return `<div class="acard ${a.active ? "" : "off"}" style="--c:${a.color}" title="${esc(a.role)}">
        <div class="h">${a.id === "COS" ? "COS ★" : a.name} <small>${a.tag}</small></div>
        <div class="r">${esc(a.title)}</div>
        <div class="v"><span>■ ${a.active ? a.state.toUpperCase() : "HYBRID ONLY"}</span><b>${esc(a.value || "–")}</b></div>
        <div class="bar"><i style="width:${Math.min(100, w)}%"></i></div>
        <div class="d">${esc(a.detail || a.role)}</div></div>`;
    }).join("");
  }

  async function drawBalance() {
    const a = await api(`/api/account/${mode}`);
    $("#bal-name").textContent = mode === "hybrid" ? "hybrid" : "algorithmic";
    $("#bal-eq").textContent = inr(a.equity);
    $("#bal-eq").className = "big " + cls(a.equity - a.starting_capital);
    $("#bal-today").innerHTML = `<span class="${cls(a.today_pnl)}">${inr(a.today_pnl)}</span>`;
    $("#bal-open").innerHTML = `<span class="${cls(a.unrealized)}">${inr(a.unrealized)}</span>`;
    $("#bal-ret").innerHTML = `<span class="${cls(a.return_pct)}">${pct(a.return_pct)}</span>`;
    $("#bal-wl").textContent = `${a.wins}W ${a.losses}L · ${a.positions.length} open`;
    if (!eqChart) {
      eqChart = makeChart($("#eqchart"), { rightPriceScale: { visible: true, borderColor: "#262b4d" }, timeScale: { visible: true, borderColor: "#262b4d", timeVisible: true } });
      eqSeries = eqChart.addAreaSeries({ lineColor: "#ff7a59", topColor: "#ff7a5944", bottomColor: "#ff7a5900", lineWidth: 2, priceFormat: { type: "price", precision: 0, minMove: 1 } });
    }
    const pts = a.equity_curve.length ? a.equity_curve : [{ time: Math.floor(Date.now() / 1000), value: a.equity }];
    eqSeries.setData(pts);
    eqChart.timeScale().fitContent();
  }

  function drawCode() {
    const s = desk.settings;
    const str = (v) => `<span class="s">"${esc(v)}"</span>`;
    const n = (v) => `<span class="n">${esc(v)}</span>`;
    $("#code").innerHTML =
`<span class="k">DESK</span> = {  <span class="c"># ${mode === "hybrid" ? "LLM agents + algorithms" : "algorithms only"} · cycles run: ${desk.cycles}</span>
  markets          [${s.markets.map(str).join(", ")}]
  timeframe        ${str(s.timeframe)}
  strategies       [${s.strategies.map(str).join(", ")}]
  risk_per_trade   ${n(s.risk_per_trade + "%")}       <span class="c"># stop = ${s.stop_atr} x ATR</span>
  leverage         ${n(`eq ${s.leverage.equities}x · cmd ${s.leverage.commodities}x · fx ${s.leverage.forex}x`)}
  max_open         ${n(s.max_open)}
  daily_loss_limit ${n(inr(s.daily_loss_limit))}   <span class="c"># pauses new trades</span>
  entry / exit     ${n(s.entry_threshold)} / ${n(s.exit_threshold)}   <span class="c"># |score| to open / reverse</span>
  take_profit      ${n(s.take_profit_r + "R")}
${mode === "hybrid" ? `  weights θ        ${n(`LLM ${s.weights.llm} · algo ${s.weights.algo}`)}
  debate           ${n(`δ ≤ ${s.delta_threshold} to consolidate · max ${s.max_rounds} rounds`)}
  brains           ${str(desk.brains.agents)} · COS ${str(desk.brains.cos)}
` : ""}  execution        ${n(`TWAP ${s.twap_slices} slices`)}
}`;
  }

  function logLine(ev) {
    const a = roster.find((r) => r.id === ev.agent) || { color: "#ccc" };
    const el = h(`<div><b style="color:${a.color}">${esc(ev.agent)}</b> <span class="dim">${ev.to ? "→ " + esc(ev.to) : ""} ${ev.market ? "· " + esc(ev.market) : ""} · ${new Date(ev.ts * 1000).toLocaleTimeString()}</span><br>${esc(ev.text)}</div>`);
    const log = $("#log");
    log.prepend(el);
    while (log.children.length > 150) log.lastChild.remove();
  }

  // ------------------------------------------------------------ analysis panel
  function drawAnalysisPicker() {
    const sel = $("#an-pick");
    const cur = sel.value;
    sel.innerHTML = desk.decisions.map((d, i) => `<option value="${i}">${esc(d.market)} · ${timeStr(d.time)} · ${d.action.toUpperCase()}</option>`).join("");
    if (cur && +cur < desk.decisions.length) sel.value = cur;
    sel.onchange = () => drawAnalysis(desk.decisions[+sel.value]);
  }
  function drawAnalysis(d) {
    if (!d) { $("#an-sub").textContent = ""; $("#analysis").innerHTML = `<div class="empty">No decisions yet. Press Run now.</div>`; return; }
    const m = state.byId[d.market];
    const o = d.outcome || {};
    const db = d.debate || {};
    $("#an-sub").textContent = `${d.market} ${d.tf} · ${timeStr(d.bar_time)}`;
    const rows = [
      ["Call", `<span class="pill ${d.action}">${d.action.toUpperCase()}</span> score ${signed(d.score)} · conviction ${num(d.conviction)}`],
      ["Outcome", `<span class="pill ${o.type}">${esc((o.type || "").replace("_", " "))}</span> ${o.type === "trade" ? `${o.side} ${num(o.qty, 4)} @ ${num(o.avg_price, m.decimals)} (${signed(o.shortfall_bps, 1)} bps)` : esc(o.reason || (o.risk?.reasons || []).join(" "))}`],
      ["Algorithms", d.strategies.map((s) => `${esc(s.name)} <b class="${cls(s.target)}">${signed(s.target)}</b>`).join(" · ")],
    ];
    if (d.analysts.length) {
      rows.push(["Analysts", d.analysts.map((v) => `${v.agent} <b class="${cls(v.score)}">${signed(v.score)}</b>`).join(" · ")]);
      rows.push(["Debate", `BULL ${signed(db.bull)} vs BEAR ${signed(db.bear)} → ${signed(db.score)} · ${db.rounds} round(s) · δ ${num(db.delta, 3)} (≤ ${db.threshold}) · ${esc(db.diagnosis || "")}${db.unsettled ? " · <b class='down'>unsettled</b>" : ""}`]);
    }
    if (d.minority_report) rows.push(["Minority report", esc(d.minority_report)]);
    $("#analysis").innerHTML = `
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px">
        <div><div class="kv"><b>${esc(d.name)}</b><span class="mono">${num(d.price, m.decimals)}</span></div><div id="anchart"></div></div>
        <div>${rows.map(([k, v]) => `<div style="padding:5px 0;border-bottom:1px solid #1c2040"><span class="muted" style="font-size:11px">${k}</span><div>${v}</div></div>`).join("")}</div>
      </div>
      <div style="margin-top:10px"><span class="muted">COS:</span> ${esc(d.cos_say)}</div>
      ${d.debate_transcript?.length ? `<details style="margin-top:10px"><summary class="muted" style="cursor:pointer">Debate transcript (${d.debate_transcript.length} steps)</summary>
        <table class="t">${d.debate_transcript.map((t) => t.phase === "commutator"
          ? `<tr><td>R${t.round}</td><td colspan="2"><b>Commutator</b>: A ${signed(t.a)} / B ${signed(t.b)} → δ ${num(t.delta, 3)}, evidence share ${Math.round(t.evidence_share * 100)}% → ${esc(t.diagnosis)}</td></tr>`
          : `<tr><td>R${t.round}</td><td><b>${t.agent}</b> ${signed(t.score)}<br><small class="muted">${esc(t.phase)}</small></td><td>${esc(t.say)}${t.because ? `<br><small class="muted">because: ${esc(t.because)}</small>` : ""}</td></tr>`).join("")}</table></details>` : ""}`;
    if (anChart) anChart.remove();
    anChart = makeChart($("#anchart"), { timeScale: { visible: false }, rightPriceScale: { visible: false }, handleScroll: false, handleScale: false });
    const s = anChart.addCandlestickSeries({ upColor: "#22c79a", downColor: "#ff5c7a", wickUpColor: "#22c79a", wickDownColor: "#ff5c7a", borderVisible: false });
    s.setData(d.chart);
    if (o.type === "trade") s.setMarkers([{ time: d.chart[d.chart.length - 1].time, position: o.side === "buy" ? "belowBar" : "aboveBar", color: o.side === "buy" ? "#22c79a" : "#ff5c7a", shape: o.side === "buy" ? "arrowUp" : "arrowDown", text: o.side.toUpperCase() }]);
    if (o.risk?.stop) s.createPriceLine({ price: o.risk.stop, color: "#ff5c7a", lineStyle: 2, lineWidth: 1, title: "SL" });
    if (o.risk?.take_profit) s.createPriceLine({ price: o.risk.take_profit, color: "#22c79a", lineStyle: 2, lineWidth: 1, title: "TP" });
    anChart.timeScale().fitContent();
  }

  async function drawScreen(marketId) {
    if (!marketId) return;
    const d = await api(`/api/candles/${marketId}?tf=${desk.settings.timeframe}&limit=60`);
    if (!scrChart) {
      scrChart = makeChart($("#scr-chart"), { timeScale: { visible: false }, rightPriceScale: { visible: false }, handleScroll: false, handleScale: false, grid: { vertLines: { visible: false }, horzLines: { visible: false } } });
      scrSeries = scrChart.addCandlestickSeries({ upColor: "#22c79a", downColor: "#ff5c7a", wickUpColor: "#22c79a", wickDownColor: "#ff5c7a", borderVisible: false });
    }
    scrSeries.setData(d.candles.map((c) => ({ time: c.time, open: c.open, high: c.high, low: c.low, close: c.close })));
    scrChart.timeScale().fitContent();
    $("#scr-lbl").textContent = `${marketId} ${desk.settings.timeframe} · live setup`;
  }

  function drawTape() {
    const q = desk.settings.markets.map((id) => latestQuotes[id]).filter(Boolean);
    if (!q.length) return;
    const html = q.map((x) => `<span>${x.id} ${num(x.price, state.byId[x.id].decimals)} <b class="${cls(x.change_pct)}">${x.change_pct >= 0 ? "▲" : "▼"}${Math.abs(x.change_pct).toFixed(2)}%</b></span>`).join("");
    $("#tape").innerHTML = html + html;
  }

  function drawHeader() {
    $("#dk-title").textContent = mode === "hybrid" ? "NAVTARK AI DESK · HYBRID" : "NAVTARK AI DESK · ALGORITHMIC";
    $("#dk-sub").textContent = `${desk.status.toUpperCase()} · ${desk.settings.timeframe} bars · ${desk.settings.markets.length} markets · ${desk.cycles} cycles`;
    const st = $("#dk-status");
    st.textContent = desk.status === "running" ? "LIVE" : "PAUSED";
    st.className = "statuspill " + desk.status;
    $("#dk-notice").textContent = desk.busy_market ? `Working on ${desk.busy_market}…` : desk.status === "running"
      ? `Desk running: it decides on every closed ${desk.settings.timeframe} bar. Use Run now to trigger a cycle immediately.` : `Desk paused: ${desk.status_note}`;
    $$("#modetabs button").forEach((b) => b.classList.toggle("active", b.dataset.m === mode));
    if (!can("algo_desk")) {
      $("#dk-title").textContent = "NAVTARK AI DESK · SIGNALS";
      $("#dk-notice").textContent = (desk.status === "running" ? "The desk is trading your plan on paper. " : (state.user && state.user.role !== "admin" ? "Your signal feed: read COS's call and the reasons below, then trade it on the Trade tab. " : "Your signal feed: read COS's call and the reasons below, then trade it on the Trade tab, or press Start to let the desk paper-trade it. ")) + $("#dk-notice").textContent;
    }
  }

  async function load() {
    desk = await api(`/api/desk/${mode}`);
    roster = desk.agents;
    buildSeats(); drawCards(); drawHeader(); drawCode(); drawTape();
    $("#log").innerHTML = "";
    desk.transcript.forEach(logLine);
    drawAnalysisPicker();
    drawAnalysis(desk.decisions[0]);
    drawBalance();
    drawScreen(desk.busy_market || desk.decisions[0]?.market || desk.settings.markets[0]);
    $("#table-txt").innerHTML = "<div>" + (desk.decisions[0] ? `Last call: <b>${desk.decisions[0].market}</b> ${desk.decisions[0].action.toUpperCase()}<br>score ${signed(desk.decisions[0].score)}` : "The desk is quiet.<br>Press Start or Run now.") + "</div>";
  }

  // ------------------------------------------------------------ controls
  // With sign-in on, only admins run the shared desks (start, pause, stop, run now, setup): say so where
  // the buttons would be, instead of leaving them missing without a word.
  if (state.user && state.user.role !== "admin") {
    $("#dk-setup").hidden = true;
    $("#dk-start").before(h(`<span class="dk-adminnote" title="The desks are shared by every user">🔒 Desk controls (Start, Pause, Stop, Run now, Setup) are reserved for the administrators: Aditya, Geetanjali and Karan. You can follow every decision live here.</span>`));
  }
  // what the profile does not include (see profile.js)
  if (!can("algo_desk")) $('#modetabs button[data-m="algo"]').hidden = true;
  if (!can("decision_graph")) $("#dk-flow").hidden = true;
  $$("#modetabs button").forEach((b) => (b.onclick = () => { mode = b.dataset.m; localStorage.setItem("navtark.desk", mode); bubbles.splice(0).forEach((x) => x.remove()); $("#links").innerHTML = ""; load(); }));
  const act = (a) => async () => {
    try { desk = await api(`/api/desk/${mode}/${a}`, { method: "POST" }); roster = desk.agents; drawHeader(); if (a === "run") toast("Cycle queued for every desk market."); if (a === "stop") drawBalance(); }
    catch (e) { toast(e.message, true); }
  };
  $("#dk-start").onclick = act("start"); $("#dk-pause").onclick = act("pause"); $("#dk-run").onclick = act("run");
  $("#dk-stop").onclick = () => { if (confirm("Stop the desk and close all of its paper positions?")) act("stop")(); };
  $("#dk-setup").onclick = () => setupModal();
  $("#dk-strats").onclick = () => strategyModal();
  $("#dk-ask").onclick = () => openChat();
  $("#dk-flow").onclick = () => flowModal();
  const onChanged = (e) => { if (e.detail?.what === "desk") load(); };
  window.addEventListener("navtark:changed", onChanged);

  function modal(html) {
    const bg = h(`<div class="modal-bg"><div class="modal">${html}</div></div>`);
    bg.onclick = (e) => { if (e.target === bg) bg.remove(); };
    document.body.appendChild(bg);
    return bg;
  }

  function setupModal() {
    const s = JSON.parse(JSON.stringify(desk.settings));
    const lim = profileInfo()?.limits, pro = can("portfolio_limits");   // retail: fewer markets, capped leverage, simple risk
    const bg = modal(`<h3>Desk setup · ${mode === "hybrid" ? "Hybrid" : "Algorithmic"}</h3>
      <p class="muted">${mode === "hybrid" ? "Nine agents" : "QUANT, COS, RISK and EXEC"} watch your markets on every closed bar. COS makes the call; RISK can always refuse.</p>
      <b>Markets <span class="muted" id="mcount"></span></b>
      ${["equities", "commodities", "forex"].map((c) => `<div class="muted" style="margin:8px 0 4px;text-transform:capitalize">${c}</div>
        <div class="mgrid">${state.markets.filter((m) => m.asset_class === c).map((m) => `<button data-m="${m.id}" class="${s.markets.includes(m.id) ? "on" : ""}">${m.id}<br><small class="muted">${esc(m.name)}</small></button>`).join("")}</div>`).join("")}
      <div class="row"><span>Timeframe</span><div class="tabs" id="su-tf">${state.timeframes.map((t) => `<button class="tab ${t === s.timeframe ? "active" : ""}" data-t="${t}">${t}</button>`).join("")}</div></div>
      <div class="row"><span>Risk per trade (% of equity)</span><input type="number" step="0.1" min="0.1" max="5" id="su-risk" value="${s.risk_per_trade}"></div>
      ${pro ? "" : `<p class="muted">Your ${esc(profileInfo()?.label.toLowerCase() || "")} profile keeps this simple: up to ${lim.markets} markets, ${lim.max_open} open positions and leverage of at most ${lim.leverage.equities}x / ${lim.leverage.commodities}x / ${lim.leverage.forex}x. Portfolio limits and the debate settings come with the institutional profile.</p>`}
      <div class="row" ${pro ? "" : "hidden"}><span>Leverage: equities / commodities / forex</span><span><input type="number" min="1" max="5" id="su-le" value="${s.leverage.equities}" style="width:60px"> <input type="number" min="1" max="20" id="su-lc" value="${s.leverage.commodities}" style="width:60px"> <input type="number" min="1" max="30" id="su-lf" value="${s.leverage.forex}" style="width:60px"></span></div>
      <div class="row" ${pro ? "" : "hidden"}><span>Max open positions</span><input type="number" min="1" max="10" id="su-max" value="${s.max_open}"></div>
      <div class="row" ${pro ? "" : "hidden"}><span>Daily loss limit (₹, pauses new trades)</span><input type="number" min="1000" step="1000" id="su-loss" value="${s.daily_loss_limit}"></div>
      <div class="row"><span>Stop (x ATR) / target (R)</span><span><input type="number" step="0.5" min="0.5" id="su-stop" value="${s.stop_atr}" style="width:70px"> <input type="number" step="0.5" min="0" id="su-tp" value="${s.take_profit_r}" style="width:70px"></span></div>
      <div class="row" ${pro ? "" : "hidden"}><span>Entry threshold |score|</span><input type="number" step="0.05" min="0" max="1" id="su-entry" value="${s.entry_threshold}"></div>
      ${mode === "hybrid" && pro ? `<div class="row"><span>Weight on LLM side θ (algo = 1 − θ)</span><input type="number" step="0.05" min="0" max="1" id="su-w" value="${s.weights.llm}"></div>
      <div class="row"><span>Debate: δ threshold / max rounds</span><span><input type="number" step="0.01" min="0" id="su-d" value="${s.delta_threshold}" style="width:70px"> <input type="number" min="1" max="5" id="su-r" value="${s.max_rounds}" style="width:60px"></span></div>` : ""}
      <div class="row"><span>Speech pace (0 = instant, 1 = readable)</span><input type="number" step="0.25" min="0" max="3" id="su-pace" value="${s.pace}"></div>
      <div class="foot"><button class="btn" id="su-cancel">Cancel</button><button class="btn primary" id="su-save">Save setup</button></div>`);
    const count = () => ($("#mcount", bg).textContent = `${s.markets.length} selected`);
    count();
    $$(".mgrid button", bg).forEach((b) => (b.onclick = () => { const id = b.dataset.m; s.markets = s.markets.includes(id) ? s.markets.filter((x) => x !== id) : [...s.markets, id]; b.classList.toggle("on"); count(); }));
    $$("#su-tf .tab", bg).forEach((b) => (b.onclick = () => { s.timeframe = b.dataset.t; $$("#su-tf .tab", bg).forEach((x) => x.classList.toggle("active", x === b)); }));
    $("#su-cancel", bg).onclick = () => bg.remove();
    $("#su-save", bg).onclick = async () => {
      const v = (id) => +$(id, bg).value;
      Object.assign(s, { risk_per_trade: v("#su-risk"), max_open: v("#su-max"), daily_loss_limit: v("#su-loss"), stop_atr: v("#su-stop"),
        take_profit_r: v("#su-tp"), entry_threshold: v("#su-entry"), pace: v("#su-pace"),
        leverage: { equities: v("#su-le"), commodities: v("#su-lc"), forex: v("#su-lf") } });
      if (lim) {
        s.leverage = Object.fromEntries(Object.entries(s.leverage).map(([k, x]) => [k, Math.min(x, lim.leverage[k] ?? x)]));
        s.max_open = Math.min(s.max_open, lim.max_open);
        if (s.markets.length > lim.markets) return toast(`Pick at most ${lim.markets} markets with the retail profile`, true);
      }
      if (mode === "hybrid" && pro) Object.assign(s, { weights: { llm: v("#su-w"), algo: +(1 - v("#su-w")).toFixed(2) }, delta_threshold: v("#su-d"), max_rounds: v("#su-r") });
      try { desk = await api(`/api/desk/${mode}/settings`, { method: "POST", body: s }); bg.remove(); toast("Setup saved"); load(); }
      catch (e) { toast(e.message, true); }
    };
  }

  // The desk's decision cycle is a LangGraph state graph: show its nodes, the route the latest decision took
  // through them, and the checkpoint saved after every step.
  const NODE_INFO = { frame: ["COS", "frames the new bar"], quant: ["QUANT", "runs the desk's strategies"], fund: ["FUND", "fundamentals"], tech: ["TECH", "indicators"],
    news: ["NEWS", "headlines"], reports: ["ALL", "analysts report in turn"], openings: ["BULL · BEAR", "independent openings"],
    debate_round: ["BULL · BEAR · COS", "cross-examination, then the commutator check"], synthesis: ["COS", "closes the debate, keeps the minority report"],
    cos: ["COS", "blends the views and makes the call"], risk: ["RISK", "sizes the trade or refuses it"], exec: ["EXEC", "fills the order in TWAP slices"], record: ["DESK", "saves the decision"] };
  async function flowModal() {
    let g;
    try { g = await api(`/api/desk/${mode}/graph`); } catch (e) { return toast(e.message, true); }
    const steps = g.last_cycle?.steps || [], ran = steps.length ? steps[steps.length - 1].ran : (desk.decisions[0]?.path || []);
    const count = (n) => ran.filter((x) => x === n).length;
    const par = ["quant", "fund", "tech", "news"].filter((n) => g.nodes.includes(n));
    const chip = (n) => `<div class="fnode ${count(n) ? "ran" : ""}"><b>${esc(n)}${count(n) > 1 ? ` ×${count(n)}` : ""}${n === "debate_round" ? " ⟲" : ""}</b><small>${esc(NODE_INFO[n]?.[0] || "")}</small><span>${esc(NODE_INFO[n]?.[1] || "")}</span></div>`;
    const order = ["frame", par, "reports", "openings", "debate_round", "synthesis", "cos", "risk", "exec", "record"].filter((x) => Array.isArray(x) ? x.length : g.nodes.includes(x));
    const fnum = (v, d = 2) => (v == null ? "" : signed(v, d));
    const bg = modal(`<h3>How a decision flows · ${mode === "hybrid" ? "Hybrid" : "Algorithmic"} desk</h3>
      <p class="muted">The desk's cycle is a <b>LangGraph</b> state graph. Each agent is a node; ${par.length > 1 ? "QUANT and the analysts run in parallel, the debate is a loop that ends when the commutator check passes, and " : ""}RISK routes an approved order to EXEC and everything else straight to the record. Highlighted nodes ran in the latest decision${desk.decisions[0] ? ` (${esc(desk.decisions[0].market)})` : ""}.</p>
      <div class="flow">${order.map((x) => Array.isArray(x) ? `<div class="fpar">${x.map(chip).join("")}</div>` : chip(x)).join('<div class="farrow">↓</div>')}</div>
      ${steps.length ? `<details style="margin-top:12px" open><summary class="muted" style="cursor:pointer">Checkpoints of the latest decision (${steps.length} saved steps)</summary>
        <table class="t"><tr><th>Step</th><th>Just ran</th><th>Next</th><th>QUANT</th><th>Round · δ</th><th>Call</th><th>Outcome</th></tr>
        ${steps.map((st, i) => { const before = i ? steps[i - 1].ran.length : 0; return `<tr><td>${st.step}</td><td>${esc(st.ran.slice(before).join(", ") || "start")}</td><td class="muted">${esc(st.next.join(", ") || "end")}</td>
          <td>${fnum(st.quant)}</td><td>${st.debate_round ? `${st.debate_round} · ${num(st.delta, 3)}` : ""}</td><td>${st.call ? `${esc(st.call)} ${fnum(st.score)}` : ""}</td><td>${esc(st.outcome || "")}</td></tr>`; }).join("")}</table></details>`
        : `<p class="muted">Run a cycle (Run now) to see its checkpoints here.</p>`}
      ${g.tracing ? `<p class="muted" style="margin-top:10px">${g.tracing.langsmith
        ? `<b style="color:var(--up)">LangSmith tracing is on.</b> Each decision is sent to project <b>${esc(g.tracing.project)}</b>. <a href="${esc(g.tracing.url)}" target="_blank" rel="noopener">Open LangSmith</a>`
        : `LangSmith tracing is off. ${esc(g.tracing.note || "")} To see every run step by step in LangSmith, run python connect_langsmith.py once and restart the app (see the README).`}</p>` : ""}
      <details style="margin-top:8px"><summary class="muted" style="cursor:pointer">Mermaid source (paste into a report or README)</summary><pre class="code" style="white-space:pre-wrap">${esc(g.mermaid)}</pre></details>
      <div class="foot"><button class="btn" id="fl-close">Close</button></div>`);
    $("#fl-close", bg).onclick = () => bg.remove();
  }

  async function strategyModal() {
    const { strategies } = await api("/api/strategies");
    let chosen = [...desk.settings.strategies];
    const bg = modal(`<h3>Strategies this desk runs</h3>
      <p class="muted">QUANT averages the signals of the strategies you pick, the debate sees each reading, and COS says how its call relates to your own strategies. The three defaults are the best-evidenced rules from the research; yours appear here once saved. To trade only your logic, pick just your strategy on the Algorithmic desk.</p>
      ${strategies.map((s) => `<div class="opt ${chosen.includes(s.id) ? "sel" : ""}" data-id="${s.id}"><b>${esc(s.name)} ${s.source === "default" ? '<span class="badge">default</span>' : '<span class="badge">yours</span>'}</b>
        <span>${esc(s.description || s.user_text || "")}${s.citation ? `<br><i>${esc(s.citation)}</i>` : ""}</span></div>`).join("")}
      <div class="foot"><a class="btn" href="#strategies">+ New strategy</a><button class="btn" id="st-ask">✦ Describe one to Claude</button><span style="flex:1"></span><button class="btn" id="st-close">Close</button><button class="btn primary" id="st-save">Use selected</button></div>`);
    $$(".opt", bg).forEach((o) => (o.onclick = () => { const id = o.dataset.id; chosen = chosen.includes(id) ? chosen.filter((x) => x !== id) : [...chosen, id]; o.classList.toggle("sel"); }));
    $("#st-close", bg).onclick = () => bg.remove();
    $("#st-save", bg).onclick = async () => {
      if (!chosen.length) return toast("Pick at least one strategy", true);
      desk = await api(`/api/desk/${mode}/settings`, { method: "POST", body: { strategies: chosen } }); bg.remove(); load();
    };
    $("a.btn", bg).onclick = () => bg.remove();
    $("#st-ask", bg).onclick = () => { bg.remove(); openChat(); };
  }

  // ------------------------------------------------------------ live events
  const clock = setInterval(() => {
    const ist = new Date(Date.now() + (330 + new Date().getTimezoneOffset()) * 60000);
    $("#dk-clock").textContent = ist.toTimeString().slice(0, 5) + " IST";
  }, 1000);
  const off = onLive((ev) => {
    if (ev.type === "ticks") { drawTape(); return; }
    if (ev.desk !== mode) return;
    if (ev.type === "speech") { showBubble(ev); logLine(ev); }
    else if (ev.type === "agent_state") {
      const r = roster.find((x) => x.id === ev.agent);
      if (r) { Object.assign(r, { state: ev.state, value: ev.value, detail: ev.detail }); setSeatState(ev.agent, ev.state, ev.value); drawCards(); }
    } else if (ev.type === "cycle_start") {
      desk.busy_market = ev.market; drawHeader(); drawScreen(ev.market);
      $("#scr-lbl2").textContent = "ANALYSING";
      $("#table-txt").innerHTML = "<div>" + (`Deliberating on <b>${esc(ev.market)}</b>…`) + "</div>";
    } else if (ev.type === "cycle_end") {
      desk.busy_market = null; drawHeader(); $("#scr-lbl2").textContent = "";
      Object.values(seatEls).forEach((s) => s.classList.remove("speaking"));
    } else if (ev.type === "decision") {
      desk.decisions.unshift(ev.decision); desk.cycles += 1;
      drawAnalysisPicker(); $("#an-pick").value = "0"; drawAnalysis(ev.decision); drawCode();
      const d = ev.decision;
      $("#table-txt").innerHTML = "<div>" + (`Last call: <b>${d.market}</b> <span class="pill ${d.action}">${d.action.toUpperCase()}</span><br>score ${signed(d.score)}${d.debate?.rounds ? ` · δ ${num(d.debate.delta, 3)}` : ""}`) + "</div>";
    } else if (ev.type === "account") { drawBalance(); }
    else if (ev.type === "desk_status") { desk.status = ev.status; desk.status_note = ev.note; drawHeader(); }
  });
  await load();
  const iv = setInterval(drawBalance, 30000);
  return () => { off(); clearInterval(clock); clearInterval(iv); window.removeEventListener("navtark:changed", onChanged); [eqChart, scrChart, anChart].forEach((c) => c && c.remove()); };
}
