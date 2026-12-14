// Preview backend for the Claude page: everything the FastAPI server does, answered in the browser.
// Prices, headlines and the analysts' and debaters' words are recorded from the real app (demo price
// feed, offline rule-based agents). Strategies are live: engine.js is a JavaScript copy of the
// backend's rule language, backtester and tuner, so your own strategies are checked, tested and
// traded here, and QUANT, COS, RISK and EXEC decide afresh on every cycle.
// No network calls, paper money only. Built into the preview by preview/build.py.
import * as E from "./engine.js";
import { fromText } from "./words.js";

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

// ------------------------------------------------------------------ bars for the strategy engine
const frames = {};
function frame(mid, tf) {          // closed bars only, as columns
  const key = `${mid}|${tf}`;
  if (!frames[key]) {
    const raw = D.candles[key] || fail(`No candles for ${mid} ${tf}`);
    const f = { time: [], open: [], high: [], low: [], close: [], volume: [] };
    for (const [t, o, h, l, c, v] of raw.slice(0, -1)) { f.time.push(t); f.open.push(o); f.high.push(h); f.low.push(l); f.close.push(c); f.volume.push(v ?? 0); }
    frames[key] = f;
  }
  return frames[key];
}

// ------------------------------------------------------------------ desks
// One cycle = the recorded analysts and debate for that market, then QUANT, COS, RISK and EXEC worked
// out live (same formulas as backend/desk.py, agents.py and risk.py) from the strategies on the desk,
// the desk's settings, the current price and the paper account.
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

const sg = (x, k = 2) => (x >= 0 ? "+" : "") + x.toFixed(k);
const money = (x, k = 0) => Number(x).toLocaleString("en-US", { minimumFractionDigits: k, maximumFractionDigits: k });
const gnum = (x, k = 6) => String(+Number(x).toPrecision(k));
const clip = (x, lo = -1, hi = 1) => Math.max(lo, Math.min(hi, x));
const sideWord = (t) => (t > 0 ? "long" : t < 0 ? "short" : "stay flat");

function quantView(rows, base) {
  if (!rows.length) return { ...base, score: 0, confidence: 0, say: "No strategies selected.", evidence: [] };
  const sc = clip(rows.reduce((t, r) => t + r.target, 0) / rows.length);
  const parts = rows.map((r) => `${r.name} ${sg(r.target)}`);
  const agree = rows.filter((r) => sc !== 0 && Math.sign(r.target) === Math.sign(sc)).length;
  return { ...base, score: sc, confidence: 0.3 + 0.6 * (sc ? agree / rows.length : 0.2),
    say: parts.join("; ") + `. Algo score ${sg(sc)}` + (sc ? `, ${agree}/${rows.length} agree.` : "."), evidence: parts };
}

function cosDecide(analysts, quant, debate, weights, hybrid, trader) {
  const llm = hybrid ? debate.score || 0 : 0;
  const cs = analysts.reduce((t, v) => t + v.confidence, 0);
  const avg = analysts.length ? analysts.reduce((t, v) => t + v.score * v.confidence, 0) / (cs + 1e-9) : 0;
  const blend = hybrid ? clip((weights.llm ?? 0.5) * (0.6 * llm + 0.4 * avg) + (weights.algo ?? 0.5) * quant.score) : quant.score;
  const delta = debate.delta || 0, unsettled = !!debate.unsettled;
  const conviction = Math.abs(blend) * (1 - Math.min(delta, 0.9)) * (unsettled ? 0.5 : 1);
  const action = blend > 0 ? "buy" : blend < 0 ? "sell" : "hold";
  const lean = { buy: "long", sell: "short", hold: "flat" }[action];
  const note = trader.length ? ` Your ${trader.length === 1 ? "strategy" : "strategies"}: ` + trader.slice(0, 3).map((t) => `'${t.name}' says ${sideWord(t.target)}`).join(", ") + "." : "";
  const say = (hybrid ? `Blend ${sg(blend)} (debate ${sg(llm)}, analysts ${sg(avg)}, algos ${sg(quant.score)}); δ ${delta.toFixed(2)}${unsettled ? " unsettled" : ""}. Leaning ${lean}, conviction ${conviction.toFixed(2)}.`
    : `Algorithms say ${sg(quant.score)}. Leaning ${lean}, conviction ${conviction.toFixed(2)}.`) + note;
  return { action, score: blend, conviction, say, minority: hybrid ? debate.minority || "" : "" };
}

// RISK: sizes the trade or refuses it (backend/risk.py; the demo feed has no exchange hours).
function riskEvaluate(acct, m, direction, conviction, atr, price, st) {
  const eq = acct.equity, f = fx(m.currency), checks = [], reasons = [];
  const lev = Math.max(1, Math.min(+(st.leverage?.[m.asset_class] ?? 1), m.max_leverage));
  const check = (name, ok, detail) => { checks.push([name, !!ok, detail]); return ok; };
  const veto = (why) => ({ verdict: "veto", qty: 0, leverage: lev, stop: null, take_profit: null, reasons: [why], checks });
  const same = acct.positions.filter((x) => x.market === m.id);
  if (!check("Daily loss limit", acct.today_pnl > -st.daily_loss_limit, `today ₹${money(acct.today_pnl)} vs limit -₹${money(st.daily_loss_limit)}`)) return veto("Daily loss limit reached: desk takes no new trades today.");
  if (!check("Max open positions", acct.positions.length < st.max_open || same.length, `${acct.positions.length} open, max ${st.max_open}`)) return veto(`Desk is full (${st.max_open} positions).`);
  if (same.length && same[0].qty > 0 === direction > 0) { check("No pyramiding", false, "already positioned in this direction"); return veto("Already holding this direction; no adding."); }
  if (!check("Stop distance", atr > 0, `ATR ${gnum(atr || 0, 4)}`)) return veto("No volatility estimate yet (ATR missing).");
  let mult = clip(Math.abs(conviction), 0, 1), verdict = "approve";
  if (acct.drawdown_pct <= -15) { mult *= 0.5; reasons.push("Drawdown brake: account >15% below peak, size halved."); verdict = "resize"; }
  check("Drawdown brake", acct.drawdown_pct > -15, `drawdown ${acct.drawdown_pct.toFixed(1)}%`);
  const stopMult = +(st.stop_atr ?? 2), stopDist = stopMult * atr;
  let qty = (eq * st.risk_per_trade) / 100 * mult / (stopDist * f);
  const maxMargin = eq * 0.1, margin = (qty * price * f) / lev;
  if (margin > maxMargin) { qty = (maxMargin * lev) / (price * f); reasons.push("Capped at 10% of equity per instrument."); verdict = "resize"; }
  check("Instrument cap 10%", true, `margin ₹${money(Math.min(margin, maxMargin))} of ₹${money(maxMargin)}`);
  const sectorMargin = acct.positions.filter((x) => mkt(x.market).sector === m.sector).reduce((t, x) => t + x.margin_inr, 0);
  const room = eq * 0.25 - sectorMargin;
  if (room <= 0) { check("Sector cap 25%", false, `${m.sector} already at ₹${money(sectorMargin)}`); return veto(`${m.sector} sector already uses 25% of equity.`); }
  if ((qty * price * f) / lev > room) { qty = (room * lev) / (price * f); reasons.push(`Trimmed to stay under the 25% ${m.sector} sector cap.`); verdict = "resize"; }
  check("Sector cap 25%", true, `${m.sector} margin after trade within cap`);
  if ((qty * price * f) / lev > acct.cash * 0.98) { qty = (acct.cash * 0.98 * lev) / (price * f); reasons.push("Trimmed to available paper cash."); verdict = "resize"; }
  qty = +(Math.floor(qty / m.lot + 1e-9) * m.lot).toFixed(8);
  if (qty <= 0) { check("Minimum size", false, "size rounds to zero"); return veto("Position would be smaller than one lot."); }
  const stop = price - direction * stopDist;
  const tp = st.take_profit_r ? price + direction * stopDist * +st.take_profit_r : null;
  if (!reasons.length) reasons.push(`Risking ${(st.risk_per_trade * mult).toFixed(2)}% of equity with a ${gnum(stopMult)}xATR stop.`);
  return { verdict, qty, leverage: lev, stop, take_profit: tp, reasons, checks };
}

async function cycle(d, mid) {
  const evs = d.cycleFor[mid];
  if (!evs) return;
  const name = d.name, hybrid = name === "hybrid", m = mkt(mid), st = d.settings, tf = st.timeframe;
  const rec = evs.find((e) => e.type === "decision").decision;
  const out = (ev) => { const e = { ...clone(ev), desk: name, ts: Date.now() / 1000 }; if (e.type === "agent_state") setAgent(d, e); if (e.type === "speech") d.transcript.push(e); emit(e); return e; };
  const state = (agent, stt, value = "", detail = "") => out({ type: "agent_state", agent, state: stt, value, detail });
  const say = async (agent, to, text, kind) => { out({ type: "speech", agent, to, text, kind, market: mid }); await pace(d, text); };
  const fmt = (x) => money(x, m.decimals);
  d.busy_market = mid;
  try {
    const f = frame(mid, tf), snap = E.snapshot(f), price = px(mid);
    // QUANT: the desk's strategies on closed bars, with tuned settings where a backtest fitted them
    const qres = [];
    for (const sid of st.strategies) {
      const s = STRATS.find((x) => x.id === sid);
      if (!s) continue;
      const tgt = E.target(s, f, s.last_backtest?.tuned_params?.[`${mid}|${tf}`] || null);
      const row = { id: s.id, name: s.name, target: tgt[tgt.length - 1] };
      if (s.source !== "default") Object.assign(row, { yours: true, words: (s.user_text || s.description || "").slice(0, 300),
        rules: Object.fromEntries(["long_entry", "long_exit", "short_entry", "short_exit"].filter((k) => s[k]).map((k) => [k, s[k]])) });
      qres.push(row);
    }
    const quant = quantView(qres, rec.quant);
    // recorded part of the cycle: the frame, the analysts and the debate
    let framed = false;
    for (const ev of evs) {
      if (d.status === "stopped") return;
      if (ev.type === "agent_state" && ev.agent === "COS") break;
      if (ev.type === "cycle_start") { out(ev); continue; }
      if (ev.type === "speech" && ev.agent === "COS" && !framed) {
        framed = true;
        await say("COS", "ALL", `New ${tf} bar on ${m.name} at ${fmt(price)} (demo data). ${hybrid ? "Analysts, your reads please." : "QUANT, run the strategies."}`, "frame");
      } else if (ev.type === "agent_state" && ev.agent === "QUANT" && ev.state === "done") state("QUANT", "done", sg(quant.score), quant.say.slice(0, 80));
      else if (ev.type === "speech" && ev.agent === "QUANT") await say("QUANT", "COS", quant.say, "analysis");
      else { out(ev); if (ev.type === "speech") await pace(d, ev.text); }
    }
    // COS
    state("COS", "working", "", "deciding");
    const analysts = hybrid ? rec.analysts : [], debate = hybrid ? rec.debate : { score: 0, delta: 0, rounds: 0, unsettled: false };
    const call = cosDecide(analysts, quant, debate, st.weights || {}, hybrid, qres.filter((r) => r.yours));
    state("COS", "done", call.action.toUpperCase(), call.say.slice(0, 80));
    await say("COS", "RISK", call.say, "decision");
    const outcome = await act(d, m, call, snap, price, { say, state, fmt });
    const raw = D.candles[`${mid}|${tf}`].slice(-80);
    const dec = { ...clone(rec), id: `${mid}-${f.time[f.time.length - 1]}-${name}-${d.cycles}`, tf, bar_time: f.time[f.time.length - 1], time: now(), price,
      action: call.action, score: call.score, conviction: call.conviction, cos_say: call.say, minority_report: call.minority, quant, strategies: qres,
      outcome, snapshot: snap, path: [...(rec.path || []).slice(0, (rec.path || []).indexOf("cos") + 1), "risk", ...(outcome.type === "trade" || outcome.type === "failed" ? ["exec"] : []), "record"], chart: raw.map(([time, open, high, low, close]) => ({ time, open, high, low, close })) };
    d.decisions.unshift(dec); d.cycles += 1;
    emit({ type: "decision", desk: name, decision: dec, ts: Date.now() / 1000 });
  } catch (e) {
    console.error(e);
    await say("COS", "ALL", `Cycle on ${m.name} failed: ${e.message}`, "error");
  } finally {
    d.busy_market = null;
    d.agents.filter((x) => x.state === "working").forEach((x) => state(x.id, "idle"));
    emit({ type: "cycle_end", market: mid, desk: name, ts: Date.now() / 1000 });
    emit({ type: "account", desk: name });
  }
}

// What the desk does with COS's call (Desk.act in backend/desk.py).
async function act(d, m, call, snap, price, { say, state, fmt }) {
  const st = d.settings, name = d.name, acct = BROKER.accts[name], score = call.score;
  const direction = call.action === "buy" ? 1 : call.action === "sell" ? -1 : 0;
  const position = acct.positions.find((x) => x.market === m.id);
  if (position) {
    const held = position.qty > 0 ? 1 : -1;
    if (direction === -held && Math.abs(score) >= st.exit_threshold) {
      state("EXEC", "working", "", "closing");
      const r = BROKER.close(acct, position, Math.abs(position.qty), price, "signal flip");
      emit({ type: "broker_event", account: name });
      await say("EXEC", "COS", `Closed ${m.name} ${held > 0 ? "long" : "short"} at ${fmt(price)}, P&L ₹${money(r.pnl_inr)}.`, "exec");
      state("EXEC", "done", "CLOSED", m.name);
    } else {
      await say("RISK", "COS", `Already ${held > 0 ? "long" : "short"} ${m.name}; the call doesn't reverse it. Holding.`, "risk");
      return { type: "hold", reason: "existing position kept" };
    }
  }
  if (direction === 0 || Math.abs(score) < st.entry_threshold || call.conviction <= 0) {
    await say("RISK", "COS", `Score ${sg(score)} is inside the ±${(+st.entry_threshold).toFixed(2)} no-trade band. No order.`, "risk");
    state("RISK", "done", "PASS", "no trade");
    return { type: "no_trade", reason: "below entry threshold" };
  }
  state("RISK", "working", "", "sizing");
  const dec = riskEvaluate(BROKER.snapshot(name), m, direction, call.conviction, snap.atr14, price, st);
  state("RISK", "done", dec.verdict.toUpperCase(), dec.reasons.join("; ").slice(0, 80));
  if (dec.verdict === "veto") { await say("RISK", "COS", "No. " + dec.reasons.join(" "), "risk"); return { type: "veto", risk: dec }; }
  await say("RISK", "EXEC", `${dec.verdict === "approve" ? "Approved" : "Approved, resized"}: ${direction > 0 ? "buy" : "sell"} ${gnum(dec.qty)} ${m.id} at ${gnum(dec.leverage)}x`
    + (dec.stop ? `, stop ${fmt(dec.stop)}` : "") + (dec.take_profit ? `, target ${fmt(dec.take_profit)}` : "") + ". " + dec.reasons.join(" "), "risk");
  state("EXEC", "working", "", "TWAP");
  const n = Math.max(1, Math.trunc(st.twap_slices ?? 3));
  let slices = Array.from({ length: n }, () => Math.floor(dec.qty / n / m.lot + 1e-9) * m.lot);
  slices[n - 1] = +(dec.qty - slices.slice(0, -1).reduce((t, x) => t + x, 0)).toFixed(8);
  slices = slices.filter((x) => x > 0);
  const fills = [];
  let filled = 0, notional = 0;
  for (let i = 0; i < slices.length; i++) {
    try {
      const r = BROKER.marketOrder(name, m.id, direction > 0 ? "buy" : "sell", slices[i], dec.leverage, dec.stop, dec.take_profit, name === "hybrid" ? "COS" : "QUANT");
      fills.push({ qty: slices[i], price: r.price }); filled += slices[i]; notional += slices[i] * r.price;
    } catch (e) { await say("EXEC", "RISK", `Slice ${i + 1} rejected: ${e.message}`, "exec"); break; }
    if (i < slices.length - 1 && +st.pace > 0) await sleep(1500 * +st.pace);
  }
  if (!fills.length) { state("EXEC", "done", "FAILED", ""); return { type: "failed" }; }
  const avg = notional / filled, shortfall = (avg / price - 1) * 1e4 * direction;
  await say("EXEC", "COS", `Filled ${gnum(filled)} ${m.id} in ${fills.length} TWAP slices, average ${fmt(avg)} vs arrival ${fmt(price)} (${sg(shortfall, 1)} bps slippage).`, "exec");
  state("EXEC", "done", "FILLED", `${gnum(filled)} ${m.id}`);
  return { type: "trade", side: direction > 0 ? "buy" : "sell", qty: filled, avg_price: avg, arrival: price, shortfall_bps: shortfall, fills, risk: dec };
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
      await cycle(d, mid);
      await sleep(800);
    }
  } finally { d.working = false; }
}
function setStatus(d, status, note) { d.status = status; d.status_note = note; emit({ type: "desk_status", desk: d.name, status, note }); }

// ------------------------------------------------------------------ strategies
let STRATS = null;
function ruleStrategy(b, id, keep = {}) {
  const sp = { builtin: keep.builtin, citation: keep.citation, ...(b.spec || {}) };
  const s = E.strategyFromSpec(b.name, sp, keep.source || b.source || "rules", b.user_text || keep.user_text || "", id);
  const errs = E.validateStrategy(s);
  if (errs.length) fail(errs.join("; "));
  return s;
}
// One test of a strategy on demo bars (the backend's _backtest). `saved` is the stored record to remember the result on.
async function runTest(s, b, saved) {
  const mk = mkt(b.market || "GOLD"), tf = b.tf || "1d", ac = mk.asset_class, f = frame(mk.id, tf), n = f.close.length;
  await tick0();
  const start = E.windowStart(f, b.days || 0), whole = start === 0, span = n ? (f.time[n - 1] - f.time[start]) / 86400 : 0;
  const out = { source: "demo", market: mk.id, tf, bars: n - start, days: Math.round(span * 10) / 10, days_asked: b.days || 0, round_trip_cost_bps: E.roundTripBps(ac, tf) };
  out.full = E.run(f, s, ac, tf, { start });
  out.buy_and_hold = E.buyAndHold(f, ac, tf, start).metrics;
  out.warnings = E.diagnose(s, f, null, start, out.full.metrics.trades || 0);
  if (b.days && span < b.days * 0.9) out.warnings.push({ kind: "short_history", text: `You asked for ${b.days} days, but only ${Math.round(span)} days of ${tf} history are available for ${mk.id}, so the test used all of it.` });
  const lb = saved ? saved.last_backtest || {} : {}, tunable = Object.keys(s.param_space || {}).length > 0;
  if (b.tune && tunable && whole) {
    await tick0();
    out.tuning = E.tune(f, s, ac, tf);
    if (saved) (lb.tuned_params = lb.tuned_params || {})[`${mk.id}|${tf}`] = out.tuning.best_params;
  }
  if (b.walk_forward && whole) { await tick0(); out.walk_forward = E.walkForward(f, s, ac, tf, { trials: tunable ? 10 : 0 }); }
  if (saved) {
    lb.summary = { market: mk.id, tf, ...Object.fromEntries(["sharpe", "total_return_pct", "max_drawdown_pct", "trades"].map((k) => [k, out.full.metrics[k]])) };
    saved.last_backtest = lb;
  }
  return out;
}
const tick0 = () => sleep(20);     // let the page paint between heavy steps

// ------------------------------------------------------------------ routes
// ------------------------------------------------------------------ sign-in (demo: no real Google or passwords)
// The app's sign-in (backend/auth.py) in the browser: users live in this page's storage only.
const ADMINS = { aditya: "Aditya Chitale", geetanjali: "Geetanjali Dwivedi", karan: "Karan Baid" };
const ADMIN_ONLY = [
  ["POST", /^\/api\/providers$/], ["POST", /^\/api\/account\/[^/]+\/reset$/],
  ["POST", /^\/api\/account\/(?!manual$)[^/]+\/close-all$/], ["POST", /^\/api\/positions\/(?!manual\/)[^/]+\/.+$/],
  ["DELETE", /^\/api\/orders\/(?!manual\/)[^/]+\/.+$/], ["POST", /^\/api\/desk\/[^/]+\/settings$/],
  ["GET", /^\/api\/admin(\/.*)?$/], ["POST", /^\/api\/admin(\/.*)?$/], ["POST", /^\/api\/data\/source$/],
];
const previewStatus = () => ({ ...D.status, data_source: store("navtark_demo_source") || "demo", preview: true, live: false, provider: "demo",
  kite: { configured: false, connected: false }, upstox: { configured: false, connected: false }, data_errors: {}, sessions: sessionsNow() });
// exchange sessions in IST, Monday to Friday, as backend/markets.py is_open
function sessionsNow() {
  const ist = new Date(Date.now() + 330 * 60000), wd = ist.getUTCDay(), t = ist.getUTCHours() * 60 + ist.getUTCMinutes();
  const mo = ist.getUTCMonth() + 1, winter = [11, 12, 1, 2].includes(mo) || (mo === 3 && ist.getUTCDate() < 10);
  const open = (a, b) => wd >= 1 && wd <= 5 && t >= a && t < b;
  return { equities: { label: "NSE stocks and indices", hours: "9:15 AM to 3:30 PM IST", open: open(555, 930) },
    forex: { label: "NSE currency futures", hours: "9:00 AM to 5:00 PM IST", open: open(540, 1020) },
    commodities: { label: "MCX commodities", hours: "9:00 AM to 11:30 PM IST (11:55 PM in winter)", open: open(540, winter ? 1435 : 1410) } };
}
const store = (k, v) => (v === undefined ? JSON.parse(localStorage.getItem(k) || "null") : localStorage.setItem(k, JSON.stringify(v)));
const me = () => store("navtark_demo_user");
const users = () => store("navtark_demo_users") || {};
function remember(user, profile) {
  const all = users(), rec = all[user.id] || { first_seen: now(), logins: 0 };
  Object.assign(rec, { name: user.name, email: user.email, role: user.role, provider: user.provider, last_seen: now(), logins: rec.logins + 1 });
  if (!rec.profile && profile) rec.profile = profile;
  all[user.id] = rec; store("navtark_demo_users", all);
  const u = { ...user, profile: rec.profile || null };
  store("navtark_demo_user", u); return u;
}
const authRoutes = [
  ["GET", /^\/api\/auth\/me$/, () => ({ user: me() ? { ...me(), profile: users()[me().id]?.profile || me().profile } : null,
    auth: { enabled: true, google: true, password: true, preview: true } })],
  ["POST", /^\/api\/auth\/login$/, (m, b) => {
    const u = String(b.username || "").trim().toLowerCase();
    if (!ADMINS[u] || !b.password) fail("Wrong username or password. Only the three admins sign in with a password; everyone else uses Google.");
    return { user: remember({ id: `admin:${u}`, name: ADMINS[u], email: "", role: "admin", provider: "password" }, b.profile) };
  }],
  ["POST", /^\/api\/auth\/demo_google$/, (m, b) => {
    const email = String(b.email || "").trim().toLowerCase();
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) fail("Type an email address");
    return { user: remember({ id: `google:${email}`, name: b.name || email.split("@")[0], email, role: "trader", provider: "google" }, b.profile) };
  }],
  ["POST", /^\/api\/auth\/logout$/, () => { localStorage.removeItem("navtark_demo_user"); return { ok: true }; }],
  ["POST", /^\/api\/auth\/profile$/, (m, b) => {
    const u = me() || fail("Please sign in first."), all = users();
    if (all[u.id]?.profile) fail("Your profile was set when you signed up. Ask an admin to change it.");
    all[u.id] = { ...(all[u.id] || {}), profile: b.profile }; store("navtark_demo_users", all);
    return { user: { ...u, profile: b.profile } };
  }],
  ["GET", /^\/api\/admin\/users$/, () => ({ users: Object.entries(users()).map(([id, v]) => ({ id, ...v })).sort((a, b) => b.last_seen - a.last_seen),
    admins: Object.entries(ADMINS).map(([username, name]) => ({ username, name, password_set: true })), admin_emails_set: 0 })],
  ["POST", /^\/api\/admin\/users\/profile$/, (m, b) => {
    const all = users(); if (all[b.id]) all[b.id].profile = b.profile; store("navtark_demo_users", all);
    return { users: Object.entries(all).map(([id, v]) => ({ id, ...v })) };
  }],
];

// The Setup tab's profile per user, kept in this browser (the app keeps it on the server, backend/profile.py).
// When the preview's sign-in has a user, their sign-up choice of retail or institutional wins (locked).
const readLS = (k, d) => { try { return JSON.parse(localStorage.getItem(k) || "null") ?? d; } catch (e) { return d; } };
let PROFILES = readLS("navtark.preview.profiles", {});
const keepProfiles = () => { try { localStorage.setItem("navtark.preview.profiles", JSON.stringify(PROFILES)); } catch (e) { /* storage off: keep it for this visit */ } };
function profileUser() {
  const u = readLS("navtark_demo_user", null);
  if (!u) return { id: "local", kind: null };
  const kind = readLS("navtark_demo_users", {})[u.id]?.profile || u.profile || null;
  return { id: u.id, kind: ["retail", "institutional"].includes(kind) ? kind : null };
}
const profileOut = () => { const u = profileUser(), rec = PROFILES[u.id] || null;
  return { user: u.id, kind: u.kind || rec?.profile || null, locked: !!u.kind, profile: rec }; };

const routes = [
  ["GET", /^\/api\/profile$/, () => profileOut()],
  ["PUT", /^\/api\/profile$/, (m, b) => {
    if (!["retail", "institutional"].includes(b.profile)) fail("profile must be one of: retail, institutional");
    const u = profileUser();
    PROFILES[u.id] = { profile: u.kind || b.profile, answers: b.answers || {}, plan: b.plan || {}, updated_at: Date.now() / 1000 }; keepProfiles(); return profileOut();
  }],
  ["DELETE", /^\/api\/profile$/, () => { delete PROFILES[profileUser().id]; keepProfiles(); return { ok: true }; }],
  ["GET", /^\/api\/markets$/, () => D.markets],
  ["GET", /^\/api\/status$/, () => previewStatus()],
  // the Live / Demo switch: the preview can remember the choice but cannot reach Upstox, so prices stay demo
  ["POST", /^\/api\/data\/source$/, (m, b) => {
    if (!["auto", "upstox", "kite", "demo"].includes(b.source)) fail("data source must be auto, upstox, kite or demo");
    store("navtark_demo_source", b.source);
    return previewStatus();
  }],
  ["GET", /^\/api\/quotes$/, () => Object.values(Q).map((q) => ({ ...q }))],
  ["GET", /^\/api\/quote\/(\w+)$/, (m) => ({ ...(Q[m[1]] || fail("Unknown market")) })],
  ["GET", /^\/api\/candles\/(\w+)$/, (m, b, qs) => {
    const tf = qs.get("tf") || "1h", lim = +(qs.get("limit") || 600);
    const raw = D.candles[`${m[1]}|${tf}`] || fail("No candles");
    const c = raw.slice(-lim).map(([time, open, high, low, close, volume = 0]) => ({ time, open, high, low, close, volume }));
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
  ["GET", /^\/api\/desk\/(\w+)\/graph$/, (m) => ({ ...(D.graph?.[m[1]] || fail("Unknown desk")), tracing: null, last_cycle: null })],
  ["POST", /^\/api\/desk\/(\w+)\/settings$/, (m, b) => {
    const d = DESKS[m[1]] || fail("Unknown desk");
    const clean = Object.fromEntries(Object.entries(b).filter(([k]) => k in d.settings));
    if (clean.markets) { clean.markets.forEach((id) => mkt(id)); if (!clean.markets.length) fail("pick at least one market"); }
    if (clean.timeframe && !D.markets.timeframes.includes(clean.timeframe)) fail("bad timeframe");
    if (clean.strategies) clean.strategies = clean.strategies.filter((id) => STRATS.some((x) => x.id === id));
    Object.assign(d.settings, clean); return pub(d);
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
  ["POST", /^\/api\/strategies\/from-text$/, (m, b) => fromText(String(b.text || ""), D.strategies.guide, D.strategies.templates, D.markets.markets)],
  ["POST", /^\/api\/strategies\/test$/, async (m, b) => {
    const saved = b.id ? STRATS.find((x) => x.id === b.id) : null;
    if (!b.spec && !saved) fail("Not found");
    const s = b.spec ? ruleStrategy({ name: b.name, spec: b.spec }, saved ? saved.id : "test", saved || {}) : saved;
    return runTest(s, b, saved && E.sameLogic(saved, s) ? saved : null);
  }],
  ["POST", /^\/api\/strategies$/, (m, b) => {
    const s = ruleStrategy(b, "u_" + Math.random().toString(16).slice(2, 10));
    const twin = STRATS.find((x) => x.source !== "default" && x.name === s.name && E.sameLogic(x, s));   // two clicks keep one copy
    if (twin) return { ...clone(twin), already_saved: true };
    STRATS.push(s);
    return s;
  }],
  ["PUT", /^\/api\/strategies\/(\w+)$/, (m, b) => {
    const i = STRATS.findIndex((x) => x.id === m[1]);
    if (i < 0) fail("Not found");
    if (STRATS[i].source === "default") fail("Default strategies can't be edited. Save your changes as a copy instead.");
    const s = ruleStrategy(b, m[1], STRATS[i]);
    if (E.sameLogic(STRATS[i], s)) s.last_backtest = STRATS[i].last_backtest;
    STRATS[i] = s;
    return s;
  }],
  ["DELETE", /^\/api\/strategies\/(\w+)\/tuning$/, (m) => {
    const s = STRATS.find((x) => x.id === m[1]) || fail("Not found");
    if (s.last_backtest) delete s.last_backtest.tuned_params;
    return s;
  }],
  ["DELETE", /^\/api\/strategies\/(\w+)$/, (m) => {
    STRATS = STRATS.filter((x) => x.id !== m[1]);
    Object.values(DESKS).forEach((d) => { const left = d.settings.strategies.filter((x) => x !== m[1]); d.settings.strategies = left.length ? left : ["tsmom", "reversal", "breakout"]; });
    return { ok: true };
  }],
  ["POST", /^\/api\/strategies\/(\w+)\/backtest$/, async (m, b) => {
    const s = STRATS.find((x) => x.id === m[1]) || fail("Not found");
    return runTest(s, b, s);
  }],
];

export async function mockApi(path, method = "GET", body = {}) {
  await ready;
  const u = new URL(path, "https://x");
  if (!u.pathname.startsWith("/api/auth/")) {
    if (!me()) throw new Error("Please sign in first.");
    if (me().role !== "admin" && ADMIN_ONLY.some(([mth, re]) => mth === method && re.test(u.pathname)))
      throw new Error("Only admins can do this. Ask Aditya, Geetanjali or Karan.");
  }
  for (const [mth, re, fn] of [...authRoutes, ...routes]) {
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
