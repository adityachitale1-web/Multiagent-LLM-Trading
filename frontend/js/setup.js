// Setup tab: what each part of the dashboard is for, the trader's profile (retail or institutional),
// a short goals quiz, and the plan it leads to: three strategies that fit, the desk settings to match,
// and what to do with the trader's own strategies. "Apply plan" puts it on a desk.
// The recommendations are worked out here in the page, so they also work in the preview.
import { api, $, $$, h, esc, inr, toast } from "./ui.js";
import { state } from "./app.js";
import { openChat } from "./chat.js";
import { PROFILES, FEATURES, profile, can, saveProfile } from "./profile.js";

// ---------------------------------------------------------------- the goals quiz
export const QUESTIONS = [
  { id: "goal", q: "What is your primary investment objective?", options: [
    ["growth", "Capital growth", "Maximise long-term returns; higher volatility is acceptable"],
    ["steady", "Balanced growth", "Outperform fixed deposits or the benchmark index with moderate volatility"],
    ["protect", "Capital preservation", "Limit losses and hedge or diversify existing holdings"],
    ["active", "Active trading income", "Generate returns from frequent short-term positions"]] },
  { id: "horizon", q: "What is your typical holding period?", options: [
    ["intraday", "Intraday", "Positions are opened and closed within the same session"],
    ["swing", "Short to medium term", "Several days to a few weeks (swing trading)"],
    ["position", "Medium to long term", "Several weeks to months (position trading)"]] },
  { id: "drawdown", q: "What is the maximum drawdown (peak-to-trough decline in portfolio value) you are prepared to tolerate before reducing risk?", options: [
    ["5", "Up to 5%", "Very low risk tolerance"], ["10", "Up to 10%", "Low to moderate risk tolerance"],
    ["20", "Up to 20%", "Moderate to high risk tolerance"], ["30", "30% or more", "High risk tolerance"]] },
  { id: "markets", q: "Which asset classes do you intend to trade?", multi: true, options: [
    ["equities", "Equities", "NSE-listed stocks and indices such as NIFTY 50 and BANK NIFTY"],
    ["commodities", "Commodities", "MCX futures: gold, silver, crude oil and others"],
    ["forex", "Currencies", "NSE currency futures, including USD/INR and other rupee pairs"]] },
  { id: "style", q: "Which market view best reflects your investment approach?", options: [
    ["trend", "Momentum / trend following", "Prices that are rising tend to keep rising, and falling prices tend to keep falling"],
    ["reversion", "Mean reversion", "Prices that move sharply away from their average tend to revert to it"],
    ["breakout", "Breakout", "Significant moves begin when price breaks out of its recent trading range"],
    ["unsure", "No strong view", "Prefer strategies supported by published research"]] },
  { id: "experience", q: "How would you describe your trading experience?", options: [
    ["new", "Beginner", "Less than one year of active trading"], ["some", "Intermediate", "One to three years of active trading"],
    ["pro", "Professional", "Trade or manage capital in a professional capacity"]] },
  { id: "involvement", q: "What level of automation do you prefer?", options: [
    ["signals", "Decision support", "The desk provides signals and rationale; I execute trades myself"],
    ["auto", "Automated execution", "The desk opens and closes positions on its own (paper trading only)"]] },
  { id: "watch", q: "How many instruments do you intend to monitor at one time?", options: [
    ["few", "Two to three (Recommended)", "A concentrated watchlist allows every signal to be reviewed"],
    ["handful", "Four to six", "A small, diversified basket"], ["all", "Seven or more", "Broad diversification across instruments"]] },
  { id: "own", q: "Do you currently follow a trading strategy of your own?", options: [
    ["none", "No", "Recommend suitable strategies for me"],
    ["words", "Yes, defined conceptually", "I can describe it, but have not formalised entry and exit rules"],
    ["rules", "Yes, with defined rules", "I have explicit entry and exit criteria"],
    ["saved", "Yes, already saved in Navtark", "It is available on the Strategies page"]] },
];

// The strategies the quiz picks from: the three research defaults and the ready-made templates.
const CANDIDATES = [
  { key: "tsmom", id: "tsmom", style: "trend", horizons: ["swing", "position"], risk: "normal", level: "simple", evidence: true, cross: true,
    why: "Trend following with 130+ years of evidence across stocks, commodities and currencies (Hurst, Ooi and Pedersen 2017)" },
  { key: "reversal", id: "reversal", style: "reversion", horizons: ["swing", "intraday"], risk: "calm", level: "simple", evidence: true,
    why: "Buys sharp pullbacks only inside an uptrend, with quick exits (Lehmann 1990; Connors and Alvarez 2009)" },
  { key: "breakout", id: "breakout", style: "breakout", horizons: ["swing", "position"], risk: "wild", level: "simple", evidence: true, cross: true,
    why: "The Donchian channel rule managed-futures funds use; catches big moves early, with a 2x ATR stop" },
  { key: "EMA crossover", template: "EMA crossover", style: "trend", horizons: ["intraday", "swing"], risk: "normal", level: "simple",
    why: "The simplest trend rule there is: easy to follow and to explain" },
  { key: "MACD momentum", template: "MACD momentum", style: "trend", horizons: ["swing", "position"], risk: "normal", level: "advanced",
    why: "Momentum entries only on the side of the long trend, which filters out many false signals" },
  { key: "Bollinger mean reversion", template: "Bollinger mean reversion", style: "reversion", horizons: ["intraday", "swing"], risk: "calm", level: "simple",
    why: "Buys below the lower band and sells above the upper one; works best in markets that move sideways" },
  { key: "Trend pullback (Stoch + ADX)", template: "Trend pullback (Stoch + ADX)", style: "trend", also: "reversion", horizons: ["swing"], risk: "calm", level: "advanced",
    why: "Waits for a dip inside a strong trend, so it buys trend strength at a better price" },
  { key: "VWAP reversion (intraday)", template: "VWAP reversion (intraday)", style: "reversion", horizons: ["intraday"], risk: "normal", level: "advanced",
    why: "Fades moves that stretch far from the day's average price; an intraday desk favourite" },
  { key: "Opening range breakout (intraday)", template: "Opening range breakout (intraday)", style: "breakout", horizons: ["intraday"], risk: "wild", level: "advanced",
    why: "Trades the break of the recent range on the side of VWAP; fast intraday moves" },
];

const TF = { intraday: "15m", swing: "1h", position: "1d" };
const RISK = { 5: 0.25, 10: 0.5, 20: 1.0, 30: 1.5 };
const HOME_MARKETS = ["RELIANCE", "HDFCBANK", "NIFTY50", "GOLD", "CRUDEOIL", "USDINR"];

// Score every candidate against the answers; returns the best three (at most one per style while
// there are other styles left) with the reasons each scored.
// Built-in strategies (by id) and templates (by name) carry `fit` ({style, horizons, risk, level,
// evidence, why}) from the strategy library; the table above covers the ones from before that existed
// and is overridden by a strategy's own fit. A built-in strategy wins over a template of the same name.
export function candidates(templates = [], strategies = []) {
  const fromFit = (o, f) => ({ ...o, style: f.style || o.style || "trend", also: f.also ?? o.also, horizons: f.horizons || o.horizons || ["swing"],
    risk: f.risk || o.risk || "normal", level: f.level || o.level || "advanced", evidence: f.evidence ?? o.evidence ?? false,
    cross: f.cross ?? ((f.markets || []).length > 1 || o.cross), why: f.why || o.why || "" });
  const out = [], seen = new Set();
  for (const s of strategies.filter((x) => x.source === "default")) {
    const base = CANDIDATES.find((c) => c.id === s.id);
    if (!base && !s.fit) continue;
    out.push(fromFit(base || { key: s.id, id: s.id, why: s.description }, s.fit || {}));
    seen.add(s.name); seen.add(s.id);
  }
  for (const c of CANDIDATES.filter((x) => x.id && !seen.has(x.id) && !strategies.length)) { out.push(c); seen.add(c.id); }
  // Once the library's built-in strategies carry fit data, they already cover the templates' ideas
  // (often under a slightly different name), so templates are only offered for older libraries.
  const builtInLibrary = strategies.filter((x) => x.source === "default" && x.fit).length > 3;
  for (const t of builtInLibrary ? [] : templates.length ? templates : CANDIDATES.filter((c) => c.template).map((c) => ({ name: c.template }))) {
    if (seen.has(t.name)) continue;
    const base = CANDIDATES.find((c) => c.template === t.name);
    out.push(fromFit(base || { key: t.name, template: t.name, why: t.description }, t.fit || {}));
    seen.add(t.name);
  }
  return out;
}

// Every strategy in the library scored against the answers, best first. The first three (`top`) are
// the recommendation: at most one per style while there are other styles left. The rest (`more`)
// stay on offer, so the trader can add any of them to the plan.
export function rankAll(answers, kind, templates = [], strategies = []) {
  const scored = score(answers, kind, candidates(templates, strategies)).sort((x, y) => y.s - x.s);
  const top = [];
  while (top.length < 3 && scored.length) {
    const used = new Set(top.map((p) => p.c.style));
    scored.sort((x, y) => (y.s - (used.has(y.c.style) ? 1.5 : 0)) - (x.s - (used.has(x.c.style) ? 1.5 : 0)));
    top.push(scored.shift());
  }
  const best = top[0]?.s || 1;
  const label = (p) => ({ ...p, fit: p.s >= Math.max(5, best * 0.8) ? "Strong fit" : p.s >= 2.5 ? "Good fit" : p.s >= 0 ? "Fair fit" : "Weak fit" });
  return { top: top.map(label), more: scored.sort((x, y) => y.s - x.s).map(label) };
}

export const recommend = (answers, kind, templates = [], strategies = []) => rankAll(answers, kind, templates, strategies).top;

function score(answers, kind, list) {
  const a = answers || {}, dd = Number(a.drawdown || 10);
  return list.map((c) => {
    let s = 0; const why = [];
    const add = (pts, text) => { s += pts; if (pts > 0 && text) why.push(text); };
    if (a.style === c.style) add(3, `consistent with your ${{ trend: "momentum / trend-following", reversion: "mean-reversion", breakout: "breakout" }[c.style]} view`);
    else if (a.style === c.also) add(1.5, "partly consistent with your market view");
    else if (a.style === "unsure" && c.evidence) add(2, "backed by published research");
    if (a.horizon) c.horizons.includes(a.horizon) ? add(2, `suited to ${{ intraday: "an intraday", swing: "a short-to-medium-term", position: "a medium-to-long-term" }[a.horizon]} holding period`) : add(a.horizon === "position" && c.horizons[0] === "intraday" ? -4 : -2);
    if (dd <= 10) add(c.risk === "calm" ? 1.5 : c.risk === "wild" ? -1.5 : 0, "keeps volatility within your drawdown limit");
    if (dd >= 30 && c.risk === "wild") add(1, "suited to your tolerance for deeper drawdowns");
    if (a.goal === "growth" && c.style !== "reversion") add(1, "targets large moves, in line with a growth objective");
    if (a.goal === "steady" && c.evidence) add(1, "long and consistent track record");
    if (a.goal === "protect") add(c.risk === "calm" ? 1.5 : c.evidence ? 0.5 : 0, "prioritises small, controlled losses");
    if (a.goal === "active" && c.horizons.includes("intraday")) add(1.5, "high trading frequency, suited to active income");
    if (a.experience === "new") add(c.level === "simple" ? 1 : -1, "straightforward rules, suited to newer traders");
    if (a.experience === "pro" && c.level === "advanced") add(0.5);
    if (kind === "institutional" && c.evidence) add(1.5, "supported by peer-reviewed evidence, suitable for investment committee review");
    if (kind === "retail" && c.level === "simple") add(0.5);
    if ((a.markets || []).length > 1 && c.cross) add(0.5, "works across asset classes");
    return { c, s, why };
  });
}

// Desk settings that follow from the answers, within the profile's limits.
export function planFor(answers, kind, markets, capital = 1000000) {
  const a = answers || {}, dd = Number(a.drawdown || 10), lim = PROFILES[kind]?.limits;
  const classes = (a.markets && a.markets.length ? a.markets : ["equities", "commodities", "forex"]);
  let n = { few: 3, handful: 6, all: 99 }[a.watch || "handful"];
  if (lim) n = Math.min(n, lim.markets);
  const pool = classes.map((c) => markets.filter((m) => m.asset_class === c)
    .sort((x, y) => (HOME_MARKETS.indexOf(y.id) >= 0) - (HOME_MARKETS.indexOf(x.id) >= 0)).map((m) => m.id));
  const chosen = [];
  for (let i = 0; chosen.length < n && pool.some((p) => p[i]); i++) pool.forEach((p) => { if (p[i] && chosen.length < n) chosen.push(p[i]); });
  let leverage = dd <= 10 ? { equities: 1, commodities: 2, forex: 5 } : { equities: 1, commodities: 5, forex: 10 };
  if (lim) leverage = Object.fromEntries(Object.entries(leverage).map(([k, v]) => [k, Math.min(v, lim.leverage[k])]));
  let maxOpen = { few: 2, handful: 4, all: 6 }[a.watch || "handful"] + (kind === "institutional" ? 2 : 0);
  if (lim) maxOpen = Math.min(maxOpen, lim.max_open);
  return {
    desk: "hybrid",
    timeframe: TF[a.horizon] || "1h",
    risk_per_trade: RISK[dd] ?? 0.5,
    max_open: maxOpen,
    daily_loss_limit: Math.max(1000, Math.round((capital * dd) / 100 / 5 / 1000) * 1000),
    leverage,
    markets: chosen.length ? chosen : HOME_MARKETS.slice(0, n),
    autonomous: a.involvement === "auto",
  };
}

// ---------------------------------------------------------------- the page
const GUIDE = [
  ["setup", "⚙️", "Setup", "You are here. Your investor profile, the investment questionnaire and your plan. You can revisit and update your answers at any time.",
    { retail: "Start here: the quiz picks strategies that suit you and sets the desk up for you.", institutional: "Record the mandate: risk budget, markets and horizon. Apply it to either desk." }],
  ["trade", "📈", "Trade", "Live charts for NSE stocks, MCX commodities and rupee currency pairs, and a paper account where you place your own orders, with stops and targets.",
    { retail: "Act on the desk's signals here, one position or several per market.", institutional: "A manual book to compare against the desks on the Results tab." }],
  ["desk", "🤖", "AI Desk", "Nine AI agents (fundamentals, technicals, news, bull, bear, quant, risk, execution and COS, the portfolio manager) debate every closed bar. COS makes the call and RISK can veto it. The speech bubbles show the debate.",
    { retail: "Read COS's call and the reasons as your signal feed. Switch the desk on to let it paper-trade for you.", institutional: "Run the Hybrid desk (LLM agents plus algorithms) against the Algorithmic desk, with portfolio limits and the decision graph as the audit trail." }],
  ["strategies", "🧩", "Strategies", "The three research-backed default strategies, ready-made templates, and your own. Describe a strategy in words, edit its settings, and test it on past data before a desk trades it.",
    { retail: "Write your idea in plain English; the test tells you if it would ever trade.", institutional: "Tune settings and check them with walk-forward tests before they reach a desk." }],
  ["results", "🏁", "Results", "Equity curves of the Hybrid desk, the Algorithmic desk and your own trades side by side, with returns, win rates and drawdowns.",
    { retail: "See whether following the desk beats your own trades.", institutional: "The live test of the project's question: does adding LLM agents beat the algorithms alone?" }],
  ["chat", "✦", "Ask Claude", "The chat at the bottom right. Ask about a market, a signal or a strategy, or describe a strategy and Claude writes the rules and puts them on a desk.",
    { retail: "Ask why the desk made a call, in plain English.", institutional: "Turn a written mandate or research note into rules the desks can trade." }],
];

export async function renderSetup(view, arg) {
  const p = profile();
  const saved = p.profile || {};
  let kind = p.kind || null, answers = { ...(saved.answers || {}) }, step = 0;
  let tab = arg === "quiz" ? "quiz" : arg === "plan" && Object.keys(answers).length ? "plan" : arg === "guide" ? "guide" : !kind ? "welcome" : Object.keys(answers).length ? "plan" : "quiz";

  view.innerHTML = `<div class="setup">
    <div class="panel setup-head">
      <div><h2>Welcome to Navtark</h2><div class="sub">A paper-money trading desk where nine AI agents and three research-backed algorithms trade Indian stocks, commodities and currencies, and explain every call.</div></div>
      <span style="flex:1"></span>
      <div class="mode-tabs" id="su-tabs"><button data-t="welcome">1 · Who you are</button><button data-t="quiz">2 · Investment questionnaire</button><button data-t="plan">3 · Your plan</button><button data-t="guide">Dashboard guide</button></div>
    </div>
    <div id="su-body"></div></div>`;

  const body = $("#su-body", view);
  const go = (t) => { tab = t; draw(); };
  $$("#su-tabs button", view).forEach((b) => (b.onclick = () => {
    if (b.dataset.t !== "welcome" && b.dataset.t !== "guide" && !kind) return toast("Please select your investor profile first", true);
    if (b.dataset.t === "plan" && !quizDone()) return toast("Please complete the questionnaire first", true);
    go(b.dataset.t);
  }));
  const quizDone = () => QUESTIONS.every((q) => (q.multi ? (answers[q.id] || []).length : answers[q.id]));

  function draw() {
    $$("#su-tabs button", view).forEach((b) => b.classList.toggle("active", b.dataset.t === tab));
    ({ welcome: drawWelcome, quiz: drawQuiz, plan: drawPlan, guide: drawGuide })[tab]();
  }

  // ---- 1. profile
  function drawWelcome() {
    body.innerHTML = `<div class="panel panel-b">
      <h3 style="margin-top:0">Select your investor profile</h3>
      ${p.locked ? `<p class="muted">Your profile was selected at registration. An administrator can change it from the Admin page.</p>` : `<p class="muted">Your profile determines the features available to you, the default risk limits and the strategies recommended.</p>`}
      <div class="su-kinds">${Object.entries(PROFILES).map(([k, x]) => `<button class="su-kind ${kind === k ? "on" : ""}" data-k="${k}" ${p.locked && kind !== k ? "disabled" : ""} style="--c:${x.color}">
        <span class="su-ico">${x.icon}</span><b>${esc(x.label)}</b><small>${esc(x.blurb)}</small></button>`).join("")}</div>
      <h3>What each profile gets</h3>
      <table class="t su-feat"><tr><th>Feature</th>${Object.values(PROFILES).map((x) => `<th>${esc(x.short)}</th>`).join("")}</tr>
        ${FEATURES.map(([f, name, help]) => `<tr><td><b>${esc(name)}</b><br><small class="muted">${esc(help)}</small></td>${Object.values(PROFILES).map((x) => `<td class="${x.features.includes(f) ? "up" : "dim"}">${x.features.includes(f) ? "✓" : f === "all_markets" ? "up to 6" : "—"}</td>`).join("")}</tr>`).join("")}
        <tr><td><b>Leverage</b><br><small class="muted">Most the desk may use per asset class (stocks / commodities / currencies)</small></td>${Object.values(PROFILES).map((x) => `<td>${x.limits ? `${x.limits.leverage.equities}x / ${x.limits.leverage.commodities}x / ${x.limits.leverage.forex}x` : "you set it"}</td>`).join("")}</tr>
      </table>
      <div class="foot"><button class="btn" id="su-guide">View the dashboard guide</button><button class="btn primary" id="su-next" ${kind ? "" : "disabled"}>Continue to the questionnaire →</button></div></div>`;
    $$(".su-kind", body).forEach((b) => (b.onclick = async () => {
      if (p.locked) return;
      kind = b.dataset.k;
      try { await saveProfile({ profile: kind, answers: saved.answers || {}, plan: saved.plan || {} }); } catch (e) { toast(e.message, true); }
      drawWelcome();
    }));
    $("#su-guide", body).onclick = () => go("guide");
    $("#su-next", body).onclick = () => { step = 0; go("quiz"); };
  }

  // ---- 2. quiz, one question at a time
  function drawQuiz() {
    const q = QUESTIONS[step], val = answers[q.id];
    const on = (v) => (q.multi ? (val || []).includes(v) : val === v);
    body.innerHTML = `<div class="panel panel-b su-quiz">
      <div class="su-prog"><div style="width:${((step + 1) / QUESTIONS.length) * 100}%"></div></div>
      <div class="muted">Question ${step + 1} of ${QUESTIONS.length}${q.multi ? " · select all that apply" : ""}</div>
      <h3>${esc(q.q)}</h3>
      <div class="su-opts">${q.options.map(([v, label, sub]) => `<button class="su-opt ${on(v) ? "on" : ""}" data-v="${v}"><b>${esc(label)}</b><small>${esc(sub)}</small></button>`).join("")}</div>
      <div class="foot"><button class="btn" id="su-back">← Back</button><span style="flex:1"></span>
        <button class="btn primary" id="su-fwd" ${q.multi ? ((val || []).length ? "" : "disabled") : val ? "" : "disabled"}>${step === QUESTIONS.length - 1 ? "View my plan →" : "Next →"}</button></div></div>`;
    const next = () => { if (step < QUESTIONS.length - 1) { step++; drawQuiz(); } else finish(); };
    $$(".su-opt", body).forEach((b) => (b.onclick = () => {
      if (q.multi) { const s = new Set(answers[q.id] || []); s.has(b.dataset.v) ? s.delete(b.dataset.v) : s.add(b.dataset.v); answers[q.id] = [...s]; drawQuiz(); }
      else { answers[q.id] = b.dataset.v; setTimeout(next, 120); b.classList.add("on"); }
    }));
    $("#su-back", body).onclick = () => { if (step > 0) { step--; drawQuiz(); } else go("welcome"); };
    $("#su-fwd", body).onclick = next;
  }
  async function finish() {
    try { await saveProfile({ profile: kind, answers, plan: saved.plan || {} }); } catch (e) { toast(e.message, true); }
    go("plan");
  }

  // ---- 3. plan
  async function drawPlan() {
    body.innerHTML = `<div class="empty">Preparing your plan…</div>`;
    const [lib, acct] = await Promise.all([api("/api/strategies"), api("/api/account/hybrid").catch(() => ({}))]);
    const { top: picks, more } = rankAll(answers, kind, lib.templates, lib.strategies);
    const extra = new Set((saved.plan?.extra || []).filter((k) => more.some((r) => r.c.key === k)));
    const nameOf = (r) => (r.c.id ? lib.strategies.find((z) => z.id === r.c.id)?.name : r.c.template) || r.c.key;
    const plan = planFor(answers, kind, state.markets, acct.starting_capital || 1000000);
    const mine = lib.strategies.filter((s) => s.source !== "default");
    const keep = new Set(mine.filter((s) => (saved.plan?.own || []).includes(s.id)).map((s) => s.id));
    const x = PROFILES[kind];
    // The desks are shared by everyone; with sign-in on only admins change them (backend/auth.py).
    const runsDesks = !state.user || state.user.role === "admin";
    const deskName = { hybrid: "Hybrid desk", algo: "Algorithmic desk" };
    if (!can("algo_desk")) plan.desk = "hybrid";
    else if (plan.autonomous && ["rules", "saved"].includes(answers.own)) plan.desk = "algo";
    const ownNote = {
      none: "You said you don't have a strategy of your own yet, so the plan uses the three above.",
      words: "You have an idea in words. Describe it to Claude and it writes the rules; then test it on the Strategies page and add it here.",
      rules: "You have exact rules. Write them in the strategy form (or paste them to Claude), test them, and add them to this plan.",
      saved: mine.length ? "Tick your saved strategies to trade them alongside the recommended ones." : "You said you have saved strategies, but none are saved yet. Add one on the Strategies page.",
    }[answers.own || "none"];

    body.innerHTML = `<div class="su-plan">
      <div class="panel"><div class="panel-h">Recommended strategies <span class="sub">for ${kind === "institutional" ? "an" : "a"} ${esc(x.label.toLowerCase())} · ${esc(QUESTIONS[0].options.find((o) => o[0] === answers.goal)?.[1] || "")}</span></div>
        <div class="panel-b su-picks">${picks.map((r, i) => {
          const s = r.c.id ? lib.strategies.find((z) => z.id === r.c.id) : lib.templates.find((t) => t.name === r.c.template);
          return `<div class="su-pick"><div class="kv"><b>${i + 1}. ${esc(s?.name || r.c.key)}</b><span class="pill ${r.fit === "Strong fit" ? "buy" : "hold"}">${r.fit}</span></div>
            <small class="badge">${r.c.id ? "default · research" : "template"}</small>
            <p>${esc(r.c.why)}.</p>
            ${r.why.length ? `<ul>${r.why.slice(0, 3).map((w) => `<li>${esc(w[0].toUpperCase() + w.slice(1))}</li>`).join("")}</ul>` : ""}
          </div>`;
        }).join("")}</div>
        <div class="panel-h su-more-h">More strategies that suit you <span class="sub">${more.length} more in the library, best fit first. Tick any to add them to your plan.</span></div>
        <div class="panel-b su-more">${more.map((r) => `<label class="su-mrow" title="${esc(r.c.why)}"><input type="checkbox" data-k="${esc(r.c.key)}" ${extra.has(r.c.key) ? "checked" : ""}>
          <span><b>${esc(nameOf(r))}</b><small>${esc(r.c.why)}</small></span>
          <span class="su-tags">${esc(r.c.style)} · ${esc(r.c.horizons.join(", "))}</span><span class="pill ${r.fit === "Strong fit" ? "buy" : r.fit === "Weak fit" ? "sell" : "hold"}">${r.fit}</span></label>`).join("")}</div></div>
      <div class="su-side">
        <div class="panel"><div class="panel-h">Desk settings <span class="sub">${deskName[plan.desk]}</span></div><div class="panel-b">
          <div class="kv">Profile<b style="color:${x.color}">${x.icon} ${esc(x.label)}</b></div>
          <div class="kv">Desk<b>${deskName[plan.desk]}${plan.autonomous ? " · trades on its own (paper)" : " · signals for you"}</b></div>
          <div class="kv">Bars<b>${plan.timeframe}</b></div>
          <div class="kv">Risk per trade<b>${plan.risk_per_trade}% of equity</b></div>
          <div class="kv">Max open positions<b>${plan.max_open}</b></div>
          <div class="kv">Daily loss limit<b>${inr(plan.daily_loss_limit)}</b></div>
          <div class="kv">Leverage (stocks / cmd / fx)<b>${plan.leverage.equities}x / ${plan.leverage.commodities}x / ${plan.leverage.forex}x</b></div>
          <div class="kv">Markets<b style="text-align:right">${plan.markets.join(", ")}</b></div>
        </div></div>
        <div class="panel"><div class="panel-h">Your own strategies <span class="sub">${mine.length} saved</span></div><div class="panel-b">
          <p class="muted" style="margin-top:0">${esc(ownNote)}</p>
          ${mine.map((s) => `<label class="su-own"><input type="checkbox" data-id="${s.id}" ${keep.has(s.id) ? "checked" : ""}> ${esc(s.name)}</label>`).join("")}
          <div class="su-ownbtns">${answers.own === "words" || answers.own === "rules" || !mine.length ? `<button class="btn small" id="su-claude">✦ Describe it to Claude</button><button class="btn small" id="su-form">Open the strategy form</button>` : ""}</div>
        </div></div>
      </div></div>
      <div class="panel panel-b su-apply">
        <span class="muted">${runsDesks ? `Apply puts these strategies and settings on the ${deskName[plan.desk]}${plan.autonomous ? " and starts it" : ""}. Paper money only; you can change anything later.`
          : "The desks are shared and run by the admins. Saving keeps this plan on your profile and adds the recommended strategies to the Strategies page, so you can test them and trade their signals on the Trade tab."}</span>
        <span style="flex:1"></span>
        <button class="btn" id="su-retake">Revise my answers</button>
        <button class="btn primary" id="su-applybtn">${runsDesks ? "Apply my plan" : "Save my plan"}</button></div>`;

    $$(".su-more input", body).forEach((c) => (c.onchange = () => (c.checked ? extra.add(c.dataset.k) : extra.delete(c.dataset.k))));
    $$(".su-own input", body).forEach((c) => (c.onchange = () => (c.checked ? keep.add(c.dataset.id) : keep.delete(c.dataset.id))));
    if ($("#su-claude", body)) $("#su-claude", body).onclick = () => openChat("Here is my trading strategy in my own words: ");
    if ($("#su-form", body)) $("#su-form", body).onclick = () => (location.hash = "#strategies/new");
    $("#su-retake", body).onclick = () => { step = 0; go("quiz"); };
    $("#su-applybtn", body).onclick = async (e) => {
      e.target.disabled = true;
      try {
        const ids = [];
        for (const r of [...picks, ...more.filter((x) => extra.has(x.c.key))]) {
          if (r.c.id) { ids.push(r.c.id); continue; }
          const t = lib.templates.find((z) => z.name === r.c.template);
          const s = await api("/api/strategies", { method: "POST", body: { name: t.name, source: "ready",
            spec: { ...t, type: t.name, direction: "both", stop_atr: 2.0, take_profit_r: 2.0, tf: plan.timeframe, market: plan.markets[0] } } });
          ids.push(s.id);
        }
        const strategies = [...ids, ...keep];
        const { desk, autonomous, ...settings } = plan;
        if (runsDesks) {
          await api(`/api/desk/${desk}/settings`, { method: "POST", body: { ...settings, strategies } });
          if (autonomous) await api(`/api/desk/${desk}/start`, { method: "POST" }).catch((err) => toast(err.message, true));
          localStorage.setItem("navtark.desk", desk);
        }
        await saveProfile({ profile: kind, answers, plan: { ...plan, strategies, own: [...keep], extra: [...extra], applied_at: runsDesks ? Date.now() / 1000 : null } });
        toast(runsDesks ? `Plan applied to the ${deskName[desk]}` : "Plan saved. Your recommended strategies are on the Strategies page.");
        location.hash = runsDesks ? "#desk" : "#strategies";
      } catch (err) { toast(err.message, true); e.target.disabled = false; }
    };
  }

  // ---- guide
  function drawGuide() {
    const k = kind || "retail";
    body.innerHTML = `<div class="panel panel-b">
      <h3 style="margin-top:0">How the dashboard works</h3>
      <p class="muted">Everything runs on paper money: no real order is ever sent. Prices are live from Upstox (or Kite) when an admin switches the <b>Live / Demo</b> control at the top to Live and logs in, otherwise demo prices.${kind ? ` Tips below are for a <b>${esc(PROFILES[k].label.toLowerCase())}</b>.` : ""}</p>
      <div class="su-guide">${GUIDE.map(([r, ico, name, text, tips]) => `<div class="su-gcard" data-r="${r}"><div class="su-gi">${ico}</div><div><b>${name}</b><p>${esc(text)}</p>
        ${kind ? `<p class="su-tip">${esc(tips[k] || "")}</p>` : ""}</div></div>`).join("")}</div>
      <div class="foot">${kind ? "" : `<button class="btn primary" id="su-start">Choose my profile →</button>`}</div></div>`;
    $$(".su-gcard", body).forEach((c) => (c.onclick = () => {
      if (c.dataset.r === "chat") openChat(); else if (c.dataset.r !== "setup") location.hash = "#" + c.dataset.r;
    }));
    if ($("#su-start", body)) $("#su-start", body).onclick = () => go("welcome");
  }

  draw();
}
