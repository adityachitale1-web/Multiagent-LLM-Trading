// Preview backend for the Claude page: everything the FastAPI server does, answered in the browser
// from data recorded out of the real app (demo price feed, offline rule-based agents).
// No network calls, paper money only. Built into the preview by preview/build.py.
window.confirm = () => true; // dialogs are not available inside Claude
try { window.localStorage.getItem("x"); } catch {
  const mem = {};
  try { Object.defineProperty(window, "localStorage", { value: { getItem: (k) => mem[k] ?? null, setItem: (k, v) => (mem[k] = String(v)), removeItem: (k) => delete mem[k] } }); } catch {}
}

const ready = fetch("data.json").then((r) => r.json());
let D = null;
const now = () => Math.floor(Date.now() / 1000);
const clone = (x) => JSON.parse(JSON.stringify(x));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const live = new Set();
const emit = (ev) => live.forEach((fn) => fn(ev));
class HttpError extends Error {}
const fail = (msg) => { throw new HttpError(msg); };

// ------------------------------------------------------------------ prices
const Q = {}, base = {};
const VOL = { equities: 0.0006, commodities: 0.0007, forex: 0.00018 };
function mkt(id) { return D.byId[id] || fail(`Unknown market ${id}`); }
function px(id) { return Q[id].price; }
function fx(cur) {
  if (cur === "INR") return 1;
  if (cur === "JPY") return px("JPYINR") / 100;   // JPYINR is quoted per 100 yen
  return px("USDINR");
}
function tick() {
  const out = [];
  for (const m of D.markets.markets) {
    const q = Q[m.id];
    const r = (Math.random() - 0.5) * 2 * VOL[m.asset_class];
    const p = +(q.price * (1 + r)).toFixed(m.decimals + 1);
    q.price = p; q.high_24h = Math.max(q.high_24h, p); q.low_24h = Math.min(q.low_24h, p);
    q.change = p - base[m.id].prev; q.change_pct = (p / base[m.id].prev - 1) * 100; q.time = now();
    out.push({ ...q });
  }
  emit({ type: "ticks", quotes: out });
  BROKER.checkTriggers();
}

// ------------------------------------------------------------------ paper broker
const COST = { equities: 0.0012, commodities: 0.0004, forex: 0.00012 };
const START = 1000000;
const newAcct = (name) => ({ name, cash: START, positions: [], orders: [], history: [], costs_paid: 0, peak: START, curve: [{ time: now() - 60, value: START }] });
let seq = 1;
const BROKER = {
  accts: { hybrid: newAcct("hybrid"), algo: newAcct("algo"), manual: newAcct("manual") },
  upnl(p) { const m = mkt(p.market); return (px(p.market) - p.entry) * p.qty * fx(m.currency); },
  snapshot(name) {
    const a = this.accts[name] || fail("Unknown account");
    let margin = 0, u = 0;
    const pos = a.positions.map((p) => {
      const m = mkt(p.market), price = px(p.market), un = this.upnl(p);
      margin += p.margin_inr; u += un;
      return { ...p, price, unrealized_inr: un, name: m.name, asset_class: m.asset_class, currency: m.currency,
        notional_inr: Math.abs(p.qty) * price * fx(m.currency), return_pct: (price / p.entry - 1) * 100 * Math.sign(p.qty) * p.leverage };
    });
    const equity = a.cash + margin + u;
    a.peak = Math.max(a.peak, equity);
    return { name, cash: a.cash, margin, unrealized: u, equity, starting_capital: START, return_pct: (equity / START - 1) * 100,
      today_pnl: equity - START, drawdown_pct: (equity / a.peak - 1) * 100, positions: pos, orders: clone(a.orders),
      history: a.history.slice(-100).reverse(), costs_paid: a.costs_paid,
      wins: a.history.filter((h) => h.pnl_inr > 0).length, losses: a.history.filter((h) => h.pnl_inr <= 0).length,
      equity_curve: a.curve.slice(-500) };
  },
  record() {
    const t = now();
    for (const n of Object.keys(this.accts)) {
      const a = this.accts[n];
      if (a.curve.length && t <= a.curve[a.curve.length - 1].time) continue;
      a.curve.push({ time: t, value: Math.round(this.snapshot(n).equity * 100) / 100 });
    }
  },
  close(a, p, qty, price, reason) {
    const m = mkt(p.market), f = fx(m.currency), s = Math.sign(p.qty);
    const pnl = (price - p.entry) * qty * s * f;
    const fee = qty * price * f * COST[m.asset_class];
    const share = qty / Math.abs(p.qty);
    a.cash += p.margin_inr * share + pnl - fee; a.costs_paid += fee;
    a.history.push({ market: p.market, side: s > 0 ? "long" : "short", qty, entry: p.entry, exit: price, pnl_inr: pnl - fee,
      return_pct: (price / p.entry - 1) * 100 * s * p.leverage, reason, tag: p.tag, opened_at: p.opened_at, closed_at: now() });
    p.margin_inr *= 1 - share; p.qty -= qty * s;
    if (Math.abs(p.qty) < 1e-9) a.positions = a.positions.filter((x) => x !== p);
    return { action: "close", market: p.market, qty: -qty * s, price, pnl_inr: pnl - fee, reason };
  },
  marketOrder(name, mid, side, qty, lev = 1, stop = null, tp = null, tag = "manual", price = null, net = name !== "manual") {
    const a = this.accts[name], m = mkt(mid);
    if (!(qty > 0)) fail("Quantity must be above zero");
    lev = Math.max(1, Math.min(+lev || 1, m.max_leverage));
    price = price ?? px(mid);
    const signed = side === "buy" ? qty : -qty;
    const fills = [];
    const ex = net ? a.positions.find((p) => p.market === mid) : null;
    let rest = qty;
    if (ex && Math.sign(ex.qty) !== Math.sign(signed)) {
      const cq = Math.min(Math.abs(ex.qty), qty);
      fills.push(this.close(a, ex, cq, price, tag === "manual" ? "manual" : "signal"));
      rest = qty - cq;
    }
    if (rest > 1e-9) {
      const f = fx(m.currency), notional = rest * price * f, margin = notional / lev, fee = notional * COST[m.asset_class];
      if (margin + fee > a.cash) fail(`Not enough free paper cash: needs ₹${Math.round(margin + fee).toLocaleString("en-IN")}, have ₹${Math.round(a.cash).toLocaleString("en-IN")}`);
      a.cash -= margin + fee; a.costs_paid += fee;
      const same = net ? a.positions.find((p) => p.market === mid) : null;
      if (same) {
        const tot = Math.abs(same.qty) + rest;
        same.entry = (same.entry * Math.abs(same.qty) + price * rest) / tot; same.qty += Math.sign(signed) * rest; same.margin_inr += margin;
      } else a.positions.push({ id: "p" + seq++, market: mid, qty: Math.sign(signed) * rest, entry: price, leverage: lev, stop, take_profit: tp, tag, opened_at: now(), margin_inr: margin });
      fills.push({ action: "open", market: mid, qty: Math.sign(signed) * rest, price, fee_inr: fee });
    }
    emit({ type: "broker_event", account: name });
    return { ok: true, price, fills };
  },
  checkTriggers() {
    for (const [name, a] of Object.entries(this.accts)) {
      for (const p of [...a.positions]) {
        const price = px(p.market), long = p.qty > 0;
        if (p.stop && (long ? price <= p.stop : price >= p.stop)) { this.close(a, p, Math.abs(p.qty), price, "stop loss"); emit({ type: "broker_event", account: name }); }
        else if (p.take_profit && (long ? price >= p.take_profit : price <= p.take_profit)) { this.close(a, p, Math.abs(p.qty), price, "take profit"); emit({ type: "broker_event", account: name }); }
      }
      for (const o of [...a.orders]) {
        const price = px(o.market), buy = o.side === "buy";
        const hit = o.type === "limit" ? (buy ? price <= o.price : price >= o.price) : (buy ? price >= o.price : price <= o.price);
        if (hit) {
          a.orders = a.orders.filter((x) => x !== o);
          try { this.marketOrder(name, o.market, o.side, o.qty, o.leverage, o.stop, o.take_profit, o.tag); } catch (e) { console.warn(e); }
        }
      }
    }
  },
};

// ------------------------------------------------------------------ desks (replay of recorded agent cycles)
const DESKS = {};
function makeDesk(name) {
  const rec = D.desks[name];
  const d = { ...clone(rec.init), queue: [], working: false };
  d.cycleFor = Object.fromEntries(rec.cycles.map((c) => [c.market, c.events]));
  return d;
}
const pub = (d) => ({ name: d.name, status: d.status, status_note: d.status_note, settings: d.settings, agents: d.agents,
  decisions: d.decisions.slice(0, 50), transcript: d.transcript.slice(-150), busy_market: d.busy_market, cycles: d.cycles, brains: d.brains });
function setAgent(d, ev) { const a = d.agents.find((x) => x.id === ev.agent); if (a) Object.assign(a, { state: ev.state, value: ev.value, detail: ev.detail }); }

async function replay(d, mid) {
  const evs = d.cycleFor[mid];
  if (!evs) return;
  const name = d.name, acct = BROKER.accts[name], m = mkt(mid);
  const out = (ev) => { const e = { ...clone(ev), desk: name, ts: Date.now() / 1000 }; if (e.type === "agent_state") setAgent(d, e); if (e.type === "speech") { d.transcript.push(e); } emit(e); return e; };
  const say = async (agent, to, text, kind) => { out({ type: "speech", agent, to, text, kind, market: mid }); await pace(d, text); };
  let override = null;
  for (let i = 0; i < evs.length; i++) {
    const ev = evs[i];
    if (d.status === "stopped") break;
    if (ev.type === "cycle_start") { d.busy_market = mid; out(ev); continue; }
    if (ev.type === "cycle_end") { d.busy_market = null; out(ev); continue; }
    // RISK checks the live paper account before it sizes: no pyramiding, max open positions.
    if (ev.type === "agent_state" && ev.agent === "RISK" && ev.state === "working" && !override) {
      const dec = evs.find((e) => e.type === "decision").decision;
      if (dec.outcome.type === "trade") {
        const held = acct.positions.find((p) => p.market === mid);
        const want = dec.outcome.side === "buy" ? 1 : -1;
        if (held && Math.sign(held.qty) === want) override = { type: "hold", reason: "existing position kept", say: `Already ${want > 0 ? "long" : "short"} ${m.name}; the call doesn't reverse it. Holding.`, value: "HOLD" };
        else if (!held && acct.positions.length >= d.settings.max_open) override = { type: "veto", reason: `Desk is full (${acct.positions.length} positions).`, say: `No. Desk is full (${acct.positions.length} positions).`, value: "VETO" };
        if (held && Math.sign(held.qty) !== want) {
          const r = BROKER.close(acct, held, Math.abs(held.qty), px(mid), "signal");
          emit({ type: "broker_event", account: name });
          await say("EXEC", "COS", `Closed ${m.name} ${want > 0 ? "short" : "long"} at ${px(mid).toFixed(m.decimals)}, P&L ₹${Math.round(r.pnl_inr).toLocaleString("en-IN")}.`, "exec");
        }
      }
      if (override) {
        out(ev);
        out({ type: "agent_state", agent: "RISK", state: "done", value: override.value, detail: override.reason });
        await say("RISK", "COS", override.say, "risk");
        // skip the recorded RISK/EXEC steps; jump to the decision
        i = evs.findIndex((e) => e.type === "decision") - 1;
        continue;
      }
    }
    if (ev.type === "decision") {
      const dec = clone(ev.decision);
      dec.time = now();
      if (override) dec.outcome = { type: override.type, reason: override.reason };
      else if (dec.outcome.type === "trade") {
        const o = dec.outcome;
        try { BROKER.marketOrder(name, mid, o.side, o.qty, o.risk?.leverage || 1, o.risk?.stop || null, o.risk?.take_profit || null, name, o.avg_price); }
        catch (e) { dec.outcome = { type: "veto", reason: e.message }; }
      }
      d.decisions.unshift(dec); d.cycles += 1;
      emit({ type: "decision", desk: name, decision: dec, ts: Date.now() / 1000 });
      emit({ type: "account", desk: name });
      continue;
    }
    out(ev);
    if (ev.type === "speech") await pace(d, ev.text);
  }
  d.busy_market = null;
}
async function pace(d, text) { const p = +d.settings.pace; if (p > 0) await sleep(1000 * p * Math.min(4.5, Math.max(1.4, text.length / 28))); else await sleep(30); }

async function worker(d) {
  if (d.working) return;
  d.working = true;
  try {
    while (true) {
      if (!d.queue.length) {
        if (d.status !== "running") break;
        await sleep(6000);
        if (d.status === "running" && !d.queue.length) d.queue.push(...d.settings.markets);
        continue;
      }
      const mid = d.queue.shift();
      await replay(d, mid);
      await sleep(800);
    }
  } finally { d.working = false; }
}
function setStatus(d, status, note) { d.status = status; d.status_note = note; emit({ type: "desk_status", desk: d.name, status, note }); }

// ------------------------------------------------------------------ strategies
let STRATS = null;
const BUILTIN_BT = (sid, mid) => D.backtests[`${sid}|${mid}`];

// ------------------------------------------------------------------ routes
const routes = [
  ["GET", /^\/api\/markets$/, () => D.markets],
  ["GET", /^\/api\/status$/, () => ({ ...D.status, data_source: "demo", preview: true, live: false, upstox: { configured: false, connected: false } })],
  ["GET", /^\/api\/quotes$/, () => Object.values(Q).map((q) => ({ ...q }))],
  ["GET", /^\/api\/quote\/(\w+)$/, (m) => ({ ...(Q[m[1]] || fail("Unknown market")) })],
  ["GET", /^\/api\/candles\/(\w+)$/, (m, b, qs) => {
    const tf = qs.get("tf") || "1h", lim = +(qs.get("limit") || 600);
    const raw = D.candles[`${m[1]}|${tf}`] || fail("No candles");
    const c = raw.slice(-lim).map(([time, open, high, low, close]) => ({ time, open, high, low, close, volume: 0 }));
    const last = c[c.length - 1], p = px(m[1]);
    c[c.length - 1] = { ...last, close: p, high: Math.max(last.high, p), low: Math.min(last.low, p) };
    return { source: "demo", candles: c };
  }],
  ["GET", /^\/api\/news\/(\w+)$/, (m) => ({ source: "demo", items: D.news[m[1]] || [] })],
  ["GET", /^\/api\/fundamentals\/(\w+)$/, (m) => D.fund[m[1]] || {}],
  ["POST", /^\/api\/providers$/, () => fail("The preview runs the offline agents only. Claude and Ollama work in the full app.")],
  ["GET", /^\/api\/account\/(\w+)$/, (m) => BROKER.snapshot(m[1])],
  ["POST", /^\/api\/account\/(\w+)\/reset$/, (m) => { BROKER.accts[m[1]] = newAcct(m[1]); return { ok: true }; }],
  ["POST", /^\/api\/account\/(\w+)\/close-all$/, (m) => {
    const a = BROKER.accts[m[1]] || fail("Unknown account");
    const out = [...a.positions].map((p) => BROKER.close(a, p, Math.abs(p.qty), px(p.market), "manual"));
    emit({ type: "broker_event", account: m[1] });
    return { closed: out.length, pnl_inr: out.reduce((t, x) => t + x.pnl_inr, 0) };
  }],
  ["POST", /^\/api\/orders$/, (m, b) => {
    if (b.type === "market") return BROKER.marketOrder(b.account, b.market, b.side, +b.qty, b.leverage, b.stop, b.take_profit, "you");
    if (!(b.price > 0)) fail("Price required");
    const o = { id: "o" + seq++, market: b.market, side: b.side, qty: +b.qty, type: b.type, price: +b.price, leverage: b.leverage || 1, stop: b.stop || null, take_profit: b.take_profit || null, tag: "manual", created_at: now() };
    BROKER.accts[b.account].orders.push(o);
    return o;
  }],
  ["DELETE", /^\/api\/orders\/(\w+)\/(\w+)$/, (m) => { const a = BROKER.accts[m[1]]; a.orders = a.orders.filter((o) => o.id !== m[2]); return { ok: true }; }],
  ["POST", /^\/api\/positions\/(\w+)\/(\w+)\/close$/, (m) => {
    const a = BROKER.accts[m[1]], p = a.positions.find((x) => x.id === m[2]) || fail("Position not found");
    const r = BROKER.close(a, p, Math.abs(p.qty), px(p.market), "manual"); emit({ type: "broker_event", account: m[1] }); return r;
  }],
  ["POST", /^\/api\/positions\/(\w+)\/(\w+)\/tpsl$/, (m, b) => { const p = BROKER.accts[m[1]].positions.find((x) => x.id === m[2]) || fail("Position not found"); Object.assign(p, { stop: b.stop ?? p.stop, take_profit: b.take_profit ?? p.take_profit }); return { ok: true }; }],
  ["GET", /^\/api\/desk\/(\w+)$/, (m) => pub(DESKS[m[1]] || fail("Unknown desk"))],
  ["POST", /^\/api\/desk\/(\w+)\/settings$/, (m, b) => {
    const d = DESKS[m[1]] || fail("Unknown desk");
    if (b.strategies) b.strategies.forEach((s) => { if (!["tsmom", "reversal", "breakout"].includes(s)) fail("The preview's recorded debates use the three default strategies. Your own strategies run in the full app."); });
    if (b.timeframe && b.timeframe !== d.settings.timeframe) fail("The preview recorded 1h debates only. Other timeframes run in the full app.");
    Object.assign(d.settings, b); return pub(d);
  }],
  ["POST", /^\/api\/desk\/(\w+)\/(start|pause|stop|run)$/, (m, b, qs) => {
    const d = DESKS[m[1]] || fail("Unknown desk"), act = m[2];
    if (act === "start") { setStatus(d, "running", ""); if (!d.queue.length) d.queue.push(...d.settings.markets); worker(d); }
    if (act === "pause") setStatus(d, "paused", "Paused by you");
    if (act === "stop") {
      d.queue = []; setStatus(d, "stopped", "Stopped by you; positions closed");
      const a = BROKER.accts[d.name]; [...a.positions].forEach((p) => BROKER.close(a, p, Math.abs(p.qty), px(p.market), "desk stopped"));
      emit({ type: "account", desk: d.name });
      setTimeout(() => { if (d.status === "stopped") setStatus(d, "paused", "Press Start to run the desk"); }, 1500);
    }
    if (act === "run") { const mk = qs.get("market"); d.queue.push(...(mk ? [mk] : d.settings.markets)); worker(d); }
    return pub(d);
  }],
  ["GET", /^\/api\/strategies$/, () => ({ ...D.strategies, strategies: clone(STRATS) })],
  ["POST", /^\/api\/strategies\/from-text$/, (m, b) => {
    const key = Object.keys(D.examples).find((k) => k.toLowerCase().replace(/\W/g, "") === (b.text || "").toLowerCase().replace(/\W/g, ""));
    if (!key) fail("This preview can only read the three example descriptions shown in the box. The full app reads any description you type.");
    return { ...clone(D.examples[key]), parsed_by: "offline parser (recorded)" };
  }],
  ["POST", /^\/api\/strategies$/, (m, b) => {
    const s = { id: "u" + seq++, name: b.name, kind: "rules", source: b.source || "user", user_text: b.user_text || "", citation: "", builtin: null, last_backtest: null, take_profit_r: null, stop_atr: 2, ...b.spec };
    STRATS.push(s); return s;
  }],
  ["PUT", /^\/api\/strategies\/(\w+)$/, (m, b) => { const s = STRATS.find((x) => x.id === m[1]) || fail("Not found"); Object.assign(s, { name: b.name }, b.spec); return s; }],
  ["DELETE", /^\/api\/strategies\/(\w+)$/, (m) => { STRATS = STRATS.filter((x) => x.id !== m[1]); return { ok: true }; }],
  ["POST", /^\/api\/strategies\/(\w+)\/backtest$/, async (m, b) => {
    const s = STRATS.find((x) => x.id === m[1]) || fail("Not found");
    const r = BUILTIN_BT(s.id, b.market);
    if (!r) fail("The preview has backtests recorded for the three default strategies only. Run the full app to test and tune your own.");
    await sleep(b.tune ? 900 : 300);
    const out = clone(r);
    if (!b.tune) delete out.tuning;
    if (!b.walk_forward) delete out.walk_forward;
    const lb = s.last_backtest || {};
    if (out.tuning) (lb.tuned_params = lb.tuned_params || {})[`${b.market}|1d`] = out.tuning.best_params;
    lb.summary = { market: b.market, tf: "1d", ...Object.fromEntries(["sharpe", "total_return_pct", "max_drawdown_pct", "trades"].map((k) => [k, out.full.metrics[k]])) };
    s.last_backtest = lb;
    if (b.tf !== "1d") setTimeout(() => emit({ type: "preview_note", text: "The preview recorded daily (1d) backtests, so this shows 1d. Other timeframes run in the full app." }), 50);
    return out;
  }],
];

export async function mockApi(path, method = "GET", body = {}) {
  await ready;
  const u = new URL(path, "https://x");
  for (const [mth, re, fn] of routes) {
    const m = u.pathname.match(re);
    if (m && mth === method) {
      try { return clone(await fn(m, body || {}, u.searchParams)); }
      catch (e) { throw new Error(e.message); }
    }
  }
  throw new Error(`Not available in the preview: ${method} ${u.pathname}`);
}

export function startLive(fn) { live.add(fn); }

ready.then((data) => {
  D = data;
  D.byId = Object.fromEntries(D.markets.markets.map((m) => [m.id, m]));
  for (const [id, q] of Object.entries(D.quotes)) { Q[id] = { ...q }; base[id] = { prev: q.price - q.change }; }
  STRATS = clone(D.strategies.strategies);
  DESKS.hybrid = makeDesk("hybrid");
  DESKS.algo = makeDesk("algo");
  tick();
  setInterval(tick, 3000);
  setInterval(() => BROKER.record(), 15000);
});
