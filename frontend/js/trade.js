import { api, $, $$, h, esc, inr, num, pct, cls, signed, ago, timeStr, toast, marketIcon, onLive, latestQuotes, makeChart, TF_SECONDS, tfLabel } from "./ui.js";
import { state } from "./app.js";

let sel = localStorage.getItem("navtark.market") || "GOLD";
let tf = localStorage.getItem("navtark.tf") || "1h";
if (!TF_SECONDS[tf]) tf = "1h";
let cls_ = "all";
// Stocks and indices trade in quantity (shares); commodities and forex trade in lots.
const qtyName = (m) => (m.asset_class === "equities" ? "Quantity" : "Lot size");

export async function renderTrade(view, arg) {
  if (arg && state.byId[arg]) sel = arg;
  if (!state.byId[sel]) sel = "GOLD";   // a market saved by an older version may be gone
  view.innerHTML = `
  <div class="trade">
    <section class="panel mlist">
      <input class="search" id="msearch" placeholder="Search markets…" />
      <div class="tabs" id="ctabs">
        ${["all", "equities", "commodities", "forex"].map((c) => `<button class="tab ${c === cls_ ? "active" : ""}" data-c="${c}">${c[0].toUpperCase() + c.slice(1)}</button>`).join("")}
      </div>
      <div class="mrows" id="mrows"></div>
    </section>
    <section class="center">
      <div class="panel mhead" id="mhead"></div>
      <div class="panel chartwrap">
        <div class="chart-tools">
          <div class="tabs" id="tftabs">${state.timeframes.map((t) => `<button class="tab ${t === tf ? "active" : ""}" data-tf="${t}">${tfLabel(t)}</button>`).join("")}</div>
          <span class="spacer" style="flex:1"></span>
          <label class="muted"><input type="checkbox" id="ov-sma" checked /> SMA 20/50</label>
          <label class="muted"><input type="checkbox" id="ov-trades" checked /> My trades</label>
          <span class="chip" id="srcchip">—</span>
        </div>
        <div id="chart"></div>
      </div>
      <div class="panel bottom">
        <div class="panel-h"><div class="tabs" id="btabs">
          <button class="tab active" data-b="positions">Positions</button><button class="tab" data-b="orders">Orders</button>
          <button class="tab" data-b="history">History</button><button class="tab" data-b="news">News</button></div>
          <span class="spacer" style="flex:1"></span>
          <select id="acctsel" title="Which paper account to show">
            <option value="manual">My paper account</option><option value="hybrid">Hybrid desk account</option><option value="algo">Algorithmic desk account</option>
          </select>
        </div>
        <div class="panel-b" id="bpanel"></div>
      </div>
    </section>
    <aside class="side">
      <div class="panel panel-b" id="orderbox"></div>
      <div class="panel panel-b" id="about"></div>
    </aside>
  </div>`;

  const chart = makeChart($("#chart"));
  const candles = chart.addCandlestickSeries({ upColor: "#22c79a", downColor: "#ff5c7a", wickUpColor: "#22c79a", wickDownColor: "#ff5c7a", borderVisible: false });
  const sma20 = chart.addLineSeries({ color: "#6c7bff", lineWidth: 1, priceLineVisible: false, lastValueVisible: false });
  const sma50 = chart.addLineSeries({ color: "#f5b942", lineWidth: 1, priceLineVisible: false, lastValueVisible: false });
  let bars = [];
  let lastTick = null;     // the last streamed price, so a stale price after the close opens no new bar
  let quotes = {};
  let bottomTab = "positions";
  let account = "manual";
  let side = "buy", otype = "market", tpsl = false;

  // ---------- market list
  async function loadQuotes() {
    const list = await api("/api/quotes");
    list.forEach((q) => (quotes[q.id] = q));
    drawList();
    drawHead();
  }
  function drawList() {
    const q = $("#msearch").value.toLowerCase();
    const rows = state.markets.filter((m) => (cls_ === "all" || m.asset_class === cls_) && (!q || (m.id + m.name).toLowerCase().includes(q)));
    $("#mrows").innerHTML = rows.map((m) => {
      const x = quotes[m.id];
      return `<div class="mrow ${m.id === sel ? "sel" : ""}" data-id="${m.id}">${marketIcon(m)}
        <div class="nm"><b>${esc(m.id)}</b><span>${esc(m.name)}</span></div>
        <div class="px">${x ? num(x.price, m.decimals) : "…"}<span class="${cls(x?.change_pct)}">${x ? pct(x.change_pct) : ""}</span></div></div>`;
    }).join("");
    $$(".mrow").forEach((r) => (r.onclick = () => select(r.dataset.id)));
  }
  $("#msearch").oninput = drawList;
  $$("#ctabs .tab").forEach((b) => (b.onclick = () => { cls_ = b.dataset.c; $$("#ctabs .tab").forEach((x) => x.classList.toggle("active", x === b)); drawList(); }));

  function drawHead() {
    const m = state.byId[sel], q = quotes[sel] || latestQuotes[sel];
    $("#mhead").innerHTML = `${marketIcon(m)}
      <div><h2>${esc(m.id)}</h2><span class="muted">${esc(m.name)} · ${m.asset_class} · ${m.currency}</span></div>
      <div class="bigpx ${cls(q?.change_pct)}">${q ? num(q.price, m.decimals) : "…"}</div>
      <div class="${cls(q?.change)}">${q ? signed(q.change, m.decimals) + " (" + pct(q.change_pct) + ")" : ""}</div>
      <span style="flex:1"></span>
      <div class="stat"><small>24h high</small><b class="mono">${q ? num(q.high_24h, m.decimals) : "—"}</b></div>
      <div class="stat"><small>24h low</small><b class="mono">${q ? num(q.low_24h, m.decimals) : "—"}</b></div>
      <button class="btn primary" id="askdesk" title="Run the hybrid agent desk on this market now">✦ Ask the desk</button>`;
    $("#askdesk").onclick = async () => {
      await api(`/api/desk/hybrid/run?market=${sel}`, { method: "POST" });
      toast("The hybrid desk is analysing " + sel + ". Watch it on the AI Desk page.");
      location.hash = "#desk";
    };
  }

  // ---------- chart
  async function loadChart(fit = true) {
    const d = await api(`/api/candles/${sel}?tf=${tf}&limit=700`);
    bars = d.candles.map((c) => ({ time: c.time, open: c.open, high: c.high, low: c.low, close: c.close }));
    candles.setData(bars);
    lastTick = bars.length ? bars[bars.length - 1].close : null;
    $("#srcchip").textContent = { kite: "Kite live", upstox: "Upstox live" }[d.source] || "Demo data";
    const sma = (n) => bars.map((b, i) => i < n - 1 ? null : { time: b.time, value: bars.slice(i - n + 1, i + 1).reduce((s, x) => s + x.close, 0) / n }).filter(Boolean);
    const show = $("#ov-sma").checked;
    sma20.setData(show ? sma(20) : []); sma50.setData(show ? sma(50) : []);
    await drawMarkers();
    if (fit) chart.timeScale().fitContent();
  }
  async function drawMarkers() {
    if (!$("#ov-trades").checked) { candles.setMarkers([]); return; }
    const a = await api(`/api/account/${account}`);
    // a trade belongs to the last bar that opened at or before it (4h and 1W bars are not clock-aligned)
    const snap = (t) => { let b = -1; for (const x of bars) { if (x.time > t) break; b = x.time; } return b; };
    const mk = [];
    a.positions.filter((p) => p.market === sel).forEach((p) => mk.push({ time: snap(p.opened_at), position: p.qty > 0 ? "belowBar" : "aboveBar", color: p.qty > 0 ? "#22c79a" : "#ff5c7a", shape: p.qty > 0 ? "arrowUp" : "arrowDown", text: (p.qty > 0 ? "BUY " : "SELL ") + Math.abs(p.qty) }));
    a.history.filter((x) => x.market === sel).slice(0, 30).forEach((x) => mk.push({ time: snap(x.closed_at), position: "aboveBar", color: "#8b90b8", shape: "circle", text: "exit " + inr(x.pnl_inr) }));
    const first = bars.length ? bars[0].time : 0;
    candles.setMarkers(mk.filter((m) => m.time >= first).sort((a, b) => a.time - b.time));
  }
  $$("#tftabs .tab").forEach((b) => (b.onclick = () => { tf = b.dataset.tf; localStorage.setItem("navtark.tf", tf); $$("#tftabs .tab").forEach((x) => x.classList.toggle("active", x === b)); loadChart(); }));
  $("#ov-sma").onchange = () => loadChart(false);
  $("#ov-trades").onchange = drawMarkers;

  // ---------- order box
  function drawOrder() {
    const m = state.byId[sel];
    const q = quotes[sel] || latestQuotes[sel];
    const px = q?.price || 0;
    $("#orderbox").innerHTML = `
      <div class="bs"><button class="buy ${side === "buy" ? "on" : ""}" data-s="buy">Buy</button><button class="sell ${side === "sell" ? "on" : ""}" data-s="sell">Sell</button></div>
      <div class="tabs" style="margin-top:10px">${["market", "limit", "stop"].map((t) => `<button class="tab ${t === otype ? "active" : ""}" data-t="${t}">${t[0].toUpperCase() + t.slice(1)}</button>`).join("")}</div>
      ${otype !== "market" ? `<div class="field"><label>${otype} price (${m.currency})</label><input type="number" id="oprice" step="any" value="${px.toFixed(m.decimals)}" /></div>` : ""}
      <div class="field"><label>${qtyName(m)} (step ${m.lot})</label><input type="number" id="oqty" step="${m.lot}" min="${m.lot}" value="${m.lot * (m.asset_class === "equities" ? 10 : m.asset_class === "forex" ? 100 : 1)}" />
        <div class="quick">${[1, 10, 100, 1000].map((k) => `<button data-q="${(m.lot * k).toFixed(4).replace(/\.?0+$/, "")}">${(m.lot * k).toFixed(4).replace(/\.?0+$/, "")}</button>`).join("")}</div></div>
      <div class="field"><label>Leverage (max ${m.max_leverage}x for ${m.asset_class})</label><input type="number" id="olev" min="1" max="${m.max_leverage}" value="1" /></div>
      <div class="row" style="border:0"><span>Take profit / Stop loss</span><input type="checkbox" id="otpsl" ${tpsl ? "checked" : ""} /></div>
      ${tpsl ? `<div class="grid2"><div class="field"><label>Stop loss</label><input type="number" id="osl" step="any" value="${(px * (side === "buy" ? 0.98 : 1.02)).toFixed(m.decimals)}" /></div>
        <div class="field"><label>Take profit</label><input type="number" id="otp" step="any" value="${(px * (side === "buy" ? 1.04 : 0.96)).toFixed(m.decimals)}" /></div></div>` : ""}
      <div id="osum" style="margin-top:10px"></div>
      <button class="btn ${side === "buy" ? "good" : "bad"} place" id="oplace">${side === "buy" ? "Buy" : "Sell"} ${esc(m.id)} (paper)</button>
      <div class="muted" style="font-size:11px;margin-top:6px">Paper order in your manual account. Each order opens its own position, so you can hold several in the same market. Costs include taxes, fees and slippage.</div>`;
    $$("#orderbox .bs button").forEach((b) => (b.onclick = () => { side = b.dataset.s; drawOrder(); }));
    $$("#orderbox .tabs .tab").forEach((b) => (b.onclick = () => { otype = b.dataset.t; drawOrder(); }));
    $$("#orderbox .quick button").forEach((b) => (b.onclick = () => { $("#oqty").value = b.dataset.q; summary(); }));
    $("#otpsl").onchange = (e) => { tpsl = e.target.checked; drawOrder(); };
    ["#oqty", "#olev"].forEach((s) => ($(s).oninput = summary));
    $("#oplace").onclick = place;
    summary();
  }
  async function summary() {
    const m = state.byId[sel], q = quotes[sel] || latestQuotes[sel];
    if (!q) return;
    const qty = +$("#oqty").value || 0, lev = Math.max(1, Math.min(+$("#olev").value || 1, m.max_leverage));
    const fx = m.currency === "INR" ? 1 : m.currency === "JPY" ? (quotes.JPYINR?.price || latestQuotes.JPYINR?.price || 58) / 100 : (quotes.USDINR?.price || latestQuotes.USDINR?.price || 89);
    const notional = qty * q.price * fx;
    $("#osum").innerHTML = `<div class="kv">Notional value<b>${inr(notional)}</b></div><div class="kv">Margin needed<b>${inr(notional / lev)}</b></div>
      <div class="kv">Leverage<b>1:${lev}</b></div><div class="kv">Value of 1% move<b>${inr(notional * 0.01)}</b></div>`;
  }
  async function place() {
    const m = state.byId[sel];
    const body = { account: "manual", market: sel, side, qty: +$("#oqty").value, type: otype, leverage: +$("#olev").value || 1 };
    if (otype !== "market") body.price = +$("#oprice").value;
    if (tpsl) { body.stop = +$("#osl").value || null; body.take_profit = +$("#otp").value || null; }
    try {
      const r = await api("/api/orders", { method: "POST", body });
      toast(otype === "market" ? `Filled ${side} ${body.qty} ${m.id} at ${num(r.price, m.decimals)} (paper)` : `${otype} order placed`);
      account = "manual"; $("#acctsel").value = "manual";
      drawBottom(); drawMarkers();
    } catch (e) { toast(e.message, true); }
  }

  // ---------- bottom panel
  $$("#btabs .tab").forEach((b) => (b.onclick = () => { bottomTab = b.dataset.b; $$("#btabs .tab").forEach((x) => x.classList.toggle("active", x === b)); drawBottom(); }));
  $("#acctsel").onchange = (e) => { account = e.target.value; drawBottom(); drawMarkers(); };
  async function drawBottom() {
    const el = $("#bpanel");
    if (bottomTab === "news") {
      const n = await api(`/api/news/${sel}`);
      el.innerHTML = n.items.length ? n.items.map((x) => `<div class="newsitem"><a href="${esc(x.url)}" target="_blank" rel="noopener">${esc(x.title)}</a><br>
        <small>${esc(x.source)} · ${ago(x.time)} · tone <span class="${cls(x.score)}">${signed(x.score)}</span></small></div>`).join("") : `<div class="empty">No headlines.</div>`;
      return;
    }
    const a = await api(`/api/account/${account}`);
    if (bottomTab === "positions") {
      el.innerHTML = a.positions.length ? `<table class="t"><tr><th>Market</th><th>Side</th><th>Qty / lots</th><th>Entry</th><th>Price</th><th>Stop</th><th>Target</th><th>P&L</th><th>By</th><th>${a.positions.length > 1 ? `<button class="btn small" id="closeall">Close all</button>` : ""}</th></tr>
        ${a.positions.map((p) => `<tr><td><a href="#trade/${p.market}">${p.market}</a></td><td class="${p.qty > 0 ? "up" : "down"}">${p.qty > 0 ? "Long" : "Short"} ${p.leverage}x</td>
        <td class="mono">${num(Math.abs(p.qty), 4)}</td><td class="mono">${num(p.entry, 4)}</td><td class="mono">${num(p.price, 4)}</td>
        <td class="mono">${p.stop ? num(p.stop, 4) : "—"}</td><td class="mono">${p.take_profit ? num(p.take_profit, 4) : "—"}</td>
        <td class="mono ${cls(p.unrealized_inr)}">${inr(p.unrealized_inr)}</td><td>${esc(p.tag)}</td>
        <td><button class="btn small" data-close="${p.id}">Close</button></td></tr>`).join("")}</table>`
        : `<div class="empty">No open positions in this account. Use Buy / Sell to open one.</div>`;
      if ($("#closeall", el)) $("#closeall", el).onclick = async () => { try { const r = await api(`/api/account/${account}/close-all`, { method: "POST" }); toast(`Closed ${r.closed} positions, P&L ${inr(r.pnl_inr)}`); drawBottom(); drawMarkers(); } catch (e) { toast(e.message, true); } };
      $$("[data-close]", el).forEach((b) => (b.onclick = async () => { try { const r = await api(`/api/positions/${account}/${b.dataset.close}/close`, { method: "POST" }); toast(`Closed, P&L ${inr(r.pnl_inr)}`); drawBottom(); drawMarkers(); } catch (e) { toast(e.message, true); } }));
    } else if (bottomTab === "orders") {
      el.innerHTML = a.orders.length ? `<table class="t"><tr><th>Market</th><th>Side</th><th>Type</th><th>Qty / lots</th><th>Price</th><th>Placed</th><th></th></tr>
        ${a.orders.map((o) => `<tr><td>${o.market}</td><td>${o.side}</td><td>${o.type}</td><td>${o.qty}</td><td class="mono">${num(o.price, 4)}</td><td>${ago(o.created_at)}</td>
        <td><button class="btn small" data-cancel="${o.id}">Cancel</button></td></tr>`).join("")}</table>` : `<div class="empty">No pending orders.</div>`;
      $$("[data-cancel]", el).forEach((b) => (b.onclick = async () => { await api(`/api/orders/${account}/${b.dataset.cancel}`, { method: "DELETE" }); drawBottom(); }));
    } else {
      el.innerHTML = a.history.length ? `<table class="t"><tr><th>Closed</th><th>Market</th><th>Side</th><th>Qty / lots</th><th>Entry</th><th>Exit</th><th>P&L</th><th>Reason</th><th>By</th></tr>
        ${a.history.map((x) => `<tr><td>${timeStr(x.closed_at)}</td><td>${x.market}</td><td>${x.side}</td><td>${num(x.qty, 4)}</td><td class="mono">${num(x.entry, 4)}</td><td class="mono">${num(x.exit, 4)}</td>
        <td class="mono ${cls(x.pnl_inr)}">${inr(x.pnl_inr)}</td><td>${esc(x.reason)}</td><td>${esc(x.tag)}</td></tr>`).join("")}</table>` : `<div class="empty">No closed trades yet.</div>`;
    }
  }

  // ---------- about box
  async function drawAbout() {
    const m = state.byId[sel];
    const [d5, d1h, d1d, f] = await Promise.all([api(`/api/candles/${sel}?tf=5m&limit=300`), api(`/api/candles/${sel}?tf=1h&limit=30`), api(`/api/candles/${sel}?tf=1d&limit=30`), api(`/api/fundamentals/${sel}`)]);
    const ch = (arr, n) => { const c = arr.candles; if (c.length <= n) return null; return (c[c.length - 1].close / c[c.length - 1 - n].close - 1) * 100; };
    const perf = [["5M", ch(d5, 1)], ["1H", ch(d5, 12)], ["4H", ch(d1h, 4)], ["1D", ch(d1d, 1)]];
    const day = d5.candles.slice(-78);
    const lo = Math.min(...day.map((c) => c.low)), hi = Math.max(...day.map((c) => c.high)), last = day[day.length - 1]?.close;
    const fpairs = m.asset_class === "equities" && f.pe != null ? [["P/E", num(f.pe, 1)], ["Sector P/E", f.sector_pe], ["ROE", pct((f.roe || 0) * 100, 1)], ["Earnings growth", pct((f.earnings_growth || 0) * 100, 1)], ["Debt/Equity", num(f.debt_to_equity, 0)]]
      : [["Value (z vs 3y)", signed(f.value_z)], ["1-year return", pct((f.ret_1y || 0) * 100, 1)]];
    $("#about").innerHTML = `<b style="font-size:14px">About ${esc(m.id)}</b><p class="muted" style="margin:6px 0 10px">${esc(m.about || m.name)}</p>
      <div class="tfperf">${perf.map(([k, v]) => `<div><div class="muted">${k}</div><b class="${cls(v)}">${v == null ? "—" : pct(v)}</b></div>`).join("")}</div>
      <div class="kv" style="margin-top:10px"><span>${num(lo, m.decimals)} low</span><span>${num(hi, m.decimals)} high</span></div>
      <div class="range"><i style="left:${hi > lo ? ((last - lo) / (hi - lo)) * 100 : 50}%"></i></div>
      <div style="margin-top:10px">${fpairs.map(([k, v]) => `<div class="kv">${k}<b>${v}</b></div>`).join("")}
      <div class="kv">Asset class<b>${m.asset_class}</b></div><div class="kv">Sector<b>${esc(m.sector)}</b></div>
      <div class="kv">Data<b>${esc({ kite: "Kite", upstox: "Upstox" }[f.source] || f.source)}</b></div></div>`;
  }

  async function select(id) {
    sel = id; localStorage.setItem("navtark.market", id);
    drawList(); drawHead(); drawOrder(); loadChart(); drawBottom(); drawAbout();
  }

  await loadQuotes();
  await select(sel);

  // ---------- live updates
  const off = onLive((ev) => {
    if (ev.type === "ticks") {
      ev.quotes.forEach((q) => (quotes[q.id] = q));
      const q = quotes[sel];
      if (q && bars.length) {
        const last = bars[bars.length - 1], step = TF_SECONDS[tf], now = Math.floor(Date.now() / 1000);
        // On 1m to 1h charts a new bar opens when its time comes and the price has moved (a stale price
        // after the close opens nothing). 4h, 1D and 1W bars follow sessions, so the minute reload opens them.
        if (step <= 3600 && now >= last.time + step && q.price !== lastTick) {
          const bar = { time: last.time + Math.floor((now - last.time) / step) * step, open: last.close, high: Math.max(last.close, q.price), low: Math.min(last.close, q.price), close: q.price };
          bars.push(bar);
          candles.update(bar);
        } else {
          const upd = { ...last, close: q.price, high: Math.max(last.high, q.price), low: Math.min(last.low, q.price) };
          bars[bars.length - 1] = upd;
          candles.update(upd);
        }
      }
      lastTick = q?.price;
      drawHead(); drawList();
    }
    if (ev.type === "broker_event" || ev.type === "decision") { drawBottom(); drawMarkers(); }
  });
  const iv = setInterval(() => { loadQuotes(); if (bottomTab === "positions") drawBottom(); }, 30000);
  const iv2 = setInterval(() => loadChart(false), 60000);
  return () => { off(); clearInterval(iv); clearInterval(iv2); chart.remove(); };
}
