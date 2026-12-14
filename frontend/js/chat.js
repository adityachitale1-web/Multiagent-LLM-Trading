// Ask Claude: the chat panel on every page (floating button) and on the AI Desk header.
//
// Its main job is to take a trader's strategy in their own words, write it in the app's rule
// language, save it, test it and put it on a desk so the agents trade with it. It can also answer
// questions about what the desk is doing.
//
// The tools below are the app's own REST API, called from the browser, so Claude can only do what
// the buttons on the page can do (paper money only). Two ways to reach Claude:
//   * the app on your computer: POST /api/chat relays one turn to the Claude API (key stays in .env)
//   * the preview inside Claude: the page's `sample` capability, on the viewer's own Claude account
// With neither, the panel falls back to the built-in keyword reader for strategies.
import { api, $, h, esc, isPreview } from "./ui.js";

const changed = (what) => window.dispatchEvent(new CustomEvent("navtark:changed", { detail: { what } }));
const pick = (o, keys) => Object.fromEntries(keys.filter((k) => o && o[k] != null).map((k) => [k, o[k]]));
const METRICS = ["total_return_pct", "sharpe", "max_drawdown_pct", "trades", "win_rate_pct"];
const DESK_NAME = { hybrid: "Hybrid", algo: "Algorithmic" };
const deskOf = (x) => (String(x || "").toLowerCase().startsWith("a") ? "algo" : "hybrid");

// ------------------------------------------------------------------ tools (shared by both transports)
function strategyBody(i) {
  const params = {}, space = {};
  for (const p of Array.isArray(i.params) ? i.params : []) {
    if (!p || !p.name) continue;
    params[p.name] = Number(p.value);
    if (p.low != null && p.high != null) space[p.name] = [Number(p.low), Number(p.high), Number(p.step) || 1];
  }
  const short = i.allow_short !== false && !!(i.short_entry || "").trim();
  return { name: String(i.name || "My strategy").slice(0, 80), source: "words", user_text: String(i.trader_words || "").slice(0, 1000),
    spec: { description: String(i.description || i.trader_words || "").slice(0, 300), long_entry: (i.long_entry || "").trim(), long_exit: (i.long_exit || "").trim(),
      short_entry: short ? i.short_entry.trim() : "", short_exit: short ? (i.short_exit || "").trim() : "", allow_short: short,
      stop_atr: Number(i.stop_atr) || 2, take_profit_r: Number(i.take_profit_r) || null, params, param_space: space,
      direction: short ? "both" : "long", type: String(i.type || "Read from your words").slice(0, 80), market: String(i.market || i.test_market || ""), tf: String(i.tf || i.test_timeframe || "") } };
}

async function backtest(id, market, tf, tune) {
  const r = await api(`/api/strategies/${id}/backtest`, { method: "POST", body: { market, tf, tune: !!tune, walk_forward: false } });
  const out = { market: r.market, timeframe: r.tf, bars: r.bars, data: ({ kite: "Kite", upstox: "Upstox" }[r.source] || "demo data"), after_costs: true,
    strategy: pick(r.full.metrics, METRICS), buy_and_hold: pick(r.buy_and_hold, METRICS) };
  if (r.tuning) out.tuning = { chosen_settings: r.tuning.best_params, original_settings: r.tuning.original_params,
    untouched_test_window: { tuned: pick(r.tuning.test, METRICS), original: pick(r.tuning.test_with_original_params, METRICS), buy_and_hold: pick(r.tuning.test_buy_and_hold, METRICS) },
    note: "The desks now use the chosen settings for this market and timeframe." };
  if (r.warnings?.length) out.warnings = r.warnings.map((w) => w.text);     // e.g. rules that can never be true together: tell the trader
  changed("strategies");
  return out;
}

async function deskSummary(name) {
  const d = await api(`/api/desk/${name}`), s = d.settings;
  return { desk: name, status: d.status, markets: s.markets, timeframe: s.timeframe, strategies: s.strategies, llm_weight: s.weights?.llm,
    risk_per_trade_pct: s.risk_per_trade, max_open: s.max_open, stop_atr: s.stop_atr, take_profit_r: s.take_profit_r, entry_threshold: s.entry_threshold };
}

async function setDesk(i, note = () => {}) {
  const name = deskOf(i.desk), d = await api(`/api/desk/${name}`), body = {};
  if (Array.isArray(i.strategy_ids)) {
    const ids = i.strategy_ids.map(String), cur = d.settings.strategies;
    body.strategies = i.strategy_mode === "replace" ? ids : i.strategy_mode === "remove" ? cur.filter((x) => !ids.includes(x)) : [...new Set([...cur, ...ids])];
    if (!body.strategies.length) throw new Error("A desk needs at least one strategy.");
  }
  if (Array.isArray(i.markets) && i.markets.length) body.markets = i.markets.map((m) => String(m).toUpperCase());
  if (i.timeframe) body.timeframe = String(i.timeframe);
  for (const k of ["risk_per_trade", "max_open", "stop_atr", "take_profit_r", "entry_threshold"]) if (i[k] != null && !Number.isNaN(Number(i[k]))) body[k] = Number(i[k]);
  if (i.llm_weight != null && name === "hybrid") { const w = Math.max(0, Math.min(1, Number(i.llm_weight))); body.weights = { llm: w, algo: +(1 - w).toFixed(2) }; }
  if (Object.keys(body).length) { note(`Updating the ${DESK_NAME[name]} desk…`); await api(`/api/desk/${name}/settings`, { method: "POST", body }); }
  const act = { start: "start", pause: "pause", run_now: "run" }[i.action];
  if (act) { note(act === "run" ? "Asking the desk for a decision now…" : `${act === "start" ? "Starting" : "Pausing"} the ${DESK_NAME[name]} desk…`); await api(`/api/desk/${name}/${act}`, { method: "POST" }); }
  changed("desk");
  const out = await deskSummary(name);
  if (act === "run") out.note = "A decision cycle is running; the agents' conversation appears on the AI Desk page.";
  return out;
}

const STRATEGY_FIELDS = {
  name: { type: "string", description: "Short name the trader will recognise" },
  description: { type: "string", description: "One sentence on what it does" },
  trader_words: { type: "string", description: "The trader's own description, as they wrote it" },
  long_entry: { type: "string", description: "Rule that opens a long" }, long_exit: { type: "string", description: "Rule that closes a long" },
  short_entry: { type: "string", description: "Rule that opens a short; empty if long only" }, short_exit: { type: "string" },
  allow_short: { type: "boolean" },
  stop_atr: { type: "number", description: "Stop distance in ATR multiples (2 if the trader did not say)" },
  take_profit_r: { type: "number", description: "Target as a multiple of the stop distance; 0 for none" },
  params: { type: "array", description: "Tunable numbers used in the rules as {name}", items: { type: "object", required: ["name", "value"],
    properties: { name: { type: "string" }, value: { type: "number" }, low: { type: "number" }, high: { type: "number" }, step: { type: "number" } } } },
};

export const TOOLS = [
  { name: "save_strategy",
    description: "Check and save the trader's strategy as rules (pass id to change an existing one of theirs). Optionally backtest it after costs and put it on a desk in the same call. Returns the saved id, the backtest numbers and the desk's new setup. A rule that fails the check comes back as an error naming the rule: fix it and call again.",
    schema: { type: "object", required: ["name", "long_entry"], properties: { ...STRATEGY_FIELDS,
      id: { type: "string", description: "Only to update a strategy that already exists" },
      test_market: { type: "string", description: "Market id to backtest on, e.g. GOLD. Omit to skip the test." },
      test_timeframe: { type: "string", enum: ["1m", "3m", "5m", "15m", "1h", "4h", "1d", "1w"] },
      tune: { type: "boolean", description: "Let the tuner fit the params (train, validation, one test)" },
      add_to_desk: { type: "string", enum: ["none", "hybrid", "algo", "both"], description: "Which desk should trade it" },
      only_this_strategy: { type: "boolean", description: "true: the desk trades this strategy alone; false: alongside its current ones" } } },
    async run(i, note) {
      const body = strategyBody(i);
      note(`Checking and saving “${body.name}”…`);
      const s = i.id ? await api(`/api/strategies/${i.id}`, { method: "PUT", body }) : await api("/api/strategies", { method: "POST", body });
      changed("strategies");
      const out = { saved: { id: s.id, name: s.name } };
      if (i.test_market) {
        const mk = String(i.test_market).toUpperCase(), tf = i.test_timeframe || "1d";
        note(`Backtesting on ${mk} ${tf}${i.tune ? " and tuning the settings" : ""}…`);
        try { out.backtest = await backtest(s.id, mk, tf, i.tune && Object.keys(body.spec.param_space).length > 0); }
        catch (e) { out.backtest = { error: e.message }; }
      }
      const desks = i.add_to_desk === "both" ? ["hybrid", "algo"] : ["hybrid", "algo"].includes(i.add_to_desk) ? [i.add_to_desk] : [];
      if (desks.length) out.desks = [];
      for (const d of desks) out.desks.push(await setDesk({ desk: d, strategy_ids: [s.id], strategy_mode: i.only_this_strategy ? "replace" : "add" }, note));
      return out;
    } },
  { name: "backtest_strategy",
    description: "Backtest a saved strategy on one market and timeframe after Indian trading costs, optionally tuning its settings. Returns return, Sharpe, drawdown and trades next to buy and hold.",
    schema: { type: "object", required: ["id", "market"], properties: { id: { type: "string" }, market: { type: "string" },
      timeframe: { type: "string", enum: ["1m", "3m", "5m", "15m", "1h", "4h", "1d", "1w"] }, tune: { type: "boolean" } } },
    async run(i, note) {
      const mk = String(i.market).toUpperCase(), tf = i.timeframe || "1d";
      note(`Backtesting on ${mk} ${tf}${i.tune ? " and tuning the settings" : ""}…`);
      return backtest(String(i.id), mk, tf, i.tune);
    } },
  { name: "set_desk",
    description: "Change what a desk trades and how: its strategies (add, replace or remove), markets, timeframe, risk and thresholds, the weight on the LLM side (hybrid only), and start, pause or ask for a decision now. Returns the desk's setup afterwards.",
    schema: { type: "object", required: ["desk"], properties: { desk: { type: "string", enum: ["hybrid", "algo"] },
      strategy_ids: { type: "array", items: { type: "string" } }, strategy_mode: { type: "string", enum: ["add", "replace", "remove"] },
      markets: { type: "array", items: { type: "string" } }, timeframe: { type: "string", enum: ["1m", "3m", "5m", "15m", "1h", "4h", "1d", "1w"] },
      risk_per_trade: { type: "number", description: "% of equity risked per trade" }, max_open: { type: "number" },
      stop_atr: { type: "number" }, take_profit_r: { type: "number" }, entry_threshold: { type: "number", description: "|score| needed to open, 0 to 1" },
      llm_weight: { type: "number", description: "0 to 1; the algorithmic side gets the rest" },
      action: { type: "string", enum: ["start", "pause", "run_now"] } } },
    run: (i, note) => setDesk(i, note) },
  { name: "get_decisions",
    description: "The desk's most recent decisions: market, call, score, what each strategy said, COS's reasoning and what RISK and EXEC did. Use it to explain why the desk traded or passed.",
    schema: { type: "object", required: ["desk"], properties: { desk: { type: "string", enum: ["hybrid", "algo"] }, market: { type: "string" }, limit: { type: "number" } } },
    async run(i, note) {
      note("Reading the desk's decisions…");
      const d = await api(`/api/desk/${deskOf(i.desk)}`), mk = i.market && String(i.market).toUpperCase();
      const list = d.decisions.filter((x) => !mk || x.market === mk).slice(0, Math.min(Number(i.limit) || 5, 10));
      return { desk: deskOf(i.desk), status: d.status, decisions: list.map((x) => ({ market: x.market, timeframe: x.tf, time: new Date(x.time * 1000).toISOString(), price: x.price,
        call: x.action, score: +Number(x.score).toFixed(3), conviction: +Number(x.conviction).toFixed(3), cos: x.cos_say,
        strategies: (x.strategies || []).map((s) => ({ name: s.name, signal: s.target, trader_own: !!s.yours })),
        analysts: (x.analysts || []).map((a) => ({ agent: a.agent, score: a.score, say: (a.say || "").slice(0, 160) })),
        debate: x.debate?.rounds ? pick(x.debate, ["score", "delta", "rounds", "diagnosis", "unsettled"]) : undefined, minority_report: x.minority_report || undefined,
        outcome: x.outcome?.type === "trade" ? pick(x.outcome, ["type", "side", "qty", "avg_price"]) : pick(x.outcome || {}, ["type", "reason"]) })) };
    } },
  { name: "get_market",
    description: "Latest price, day change and recent headlines for one market.",
    schema: { type: "object", required: ["market"], properties: { market: { type: "string" } } },
    async run(i, note) {
      const mk = String(i.market).toUpperCase();
      note(`Looking at ${mk}…`);
      const [q, n] = await Promise.all([api(`/api/quote/${mk}`), api(`/api/news/${mk}`).catch(() => ({ items: [] }))]);
      return { ...pick(q, ["id", "price", "change_pct", "high_24h", "low_24h", "source"]), headlines: (n.items || []).slice(0, 5).map((x) => x.title) };
    } },
];
const TOOL = Object.fromEntries(TOOLS.map((t) => [t.name, t]));

// ------------------------------------------------------------------ what Claude is told
let _static = null;
async function context() {
  if (!_static) { const [m, s] = await Promise.all([api("/api/markets"), api("/api/strategies")]); _static = { markets: m.markets, guide: s.guide }; }
  const [lib, hy, al] = await Promise.all([api("/api/strategies"), deskSummary("hybrid"), deskSummary("algo")]);
  const strat = (s) => `- ${s.id} | ${s.name} | ${s.source === "default" ? "default (research)" : "the trader's own"}`
    + (s.kind === "builtin" ? ` | built-in ${s.builtin}` : ` | long: ${s.long_entry || "-"} / exit: ${s.long_exit || "-"} | short: ${s.short_entry || "-"} / exit: ${s.short_exit || "-"}`)
    + ` | params ${JSON.stringify(s.params)} | stop ${s.stop_atr ?? "-"}xATR${s.user_text ? ` | their words: "${s.user_text.slice(0, 200)}"` : ""}`
    + (s.last_backtest?.summary ? ` | last test ${s.last_backtest.summary.market} ${s.last_backtest.summary.tf}: Sharpe ${s.last_backtest.summary.sharpe}` : "");
  return `You are Claude, the assistant built into Navtark, a paper-trading app for Indian markets (NSE stocks and indices, MCX commodity futures, NSE currency futures). Everything here is paper money: no real order can be sent, and nothing you say is investment advice.

THE DESK. Nine agents trade each market on every closed bar. QUANT runs the desk's strategies and averages their signals (+1 long, -1 short, 0 flat). FUND, TECH and NEWS analyse. BULL and BEAR debate until the order of arguments stops changing the answer. COS, the portfolio manager, makes the call. RISK sizes it or refuses it. EXEC fills it in slices.
- Algorithmic desk: the strategies alone decide (COS follows QUANT's score).
- Hybrid desk: COS blends the LLM side (debate and analysts, weight llm_weight) with QUANT's score (the rest).
So a trader's strategy reaches the agents by being on a desk's strategy list: QUANT trades its signal, the debate sees its reading, and COS says how its call relates to it. For the desk to trade ONLY the trader's logic, put that strategy alone on the Algorithmic desk; to give it more say on the Hybrid desk, lower llm_weight.

YOUR MAIN JOB: turn the trader's strategy into rules the desk trades.
1. Read what they wrote. Keep their intent exactly. Choose sensible defaults for anything they left out and say which ones you chose. Ask a question only if there is no entry condition at all.
2. Write the rules in the rule language below. Use {name} placeholders with a search range for numbers worth tuning.
3. Call save_strategy once: save, backtest (test_market = the market they named, else the desk's first market; test_timeframe = the desk's timeframe unless they said otherwise; tune true when there are params) and, if they asked to trade it, add_to_desk in the same call. If they did not say whether to trade it, save and test, then ask which desk.
4. Report honestly in a few short lines: the rules in plain words, then return, Sharpe, max drawdown and number of trades against buy and hold, after costs. If it loses money or has too few trades to judge, say so plainly. If tuning chose new settings, say whether they beat the original ones on the untouched test window.
5. Say where it now trades and how to watch it (AI Desk page, Run now).
For other questions (why did the desk buy, what is my setup, what does this indicator mean) answer from the state below or use get_decisions and get_market. Do not invent prices or results.

STYLE: plain English, short paragraphs, no tables, no headings. Rule text goes in backticks.

${_static.guide}
Each rule is one line. cross_up/cross_down take two series. "100 - {x}" style arithmetic is fine. Short rules usually mirror the long ones.

MARKETS (id = name, class): ${_static.markets.map((m) => `${m.id} = ${m.name} (${m.asset_class})`).join("; ")}
TIMEFRAMES: 5m, 15m, 1h, 1d

STRATEGY LIBRARY NOW:
${lib.strategies.map(strat).join("\n")}

DESKS NOW:
${JSON.stringify(hy)}
${JSON.stringify(al)}`;
}

// ------------------------------------------------------------------ transports
const turns = [];        // what the trader and Claude said, as plain text (kept for the preview transport)
let apiMsgs = [];        // the same conversation in Claude API form, with tool calls (app transport)
let status = null;       // { mode: "claude" | "preview" | "basic", label }
let samplePromise = null;
function getSample() {
  if (!samplePromise) {
    const use = window.claude?.use ? Promise.resolve(window.claude.use("sample")).catch(() => null) : Promise.resolve(null);
    samplePromise = Promise.race([use, new Promise((r) => setTimeout(() => r(null), 12000))]);
  }
  return samplePromise;
}
async function findMode() {
  if (isPreview) {
    const s = await getSample();
    const lim = s ? await s.limits().catch(() => null) : null;      // the chat needs page tools; without them use the keyword reader
    return s && lim?.tools ? { mode: "preview", label: "Claude · runs on your Claude account in this preview" } : { mode: "basic", label: "Basic mode · Claude is not available in this view" };
  }
  const st = await api("/api/status").catch(() => ({}));
  return st.chat?.claude ? { mode: "claude", label: `Claude · ${st.chat.model}` } : { mode: "basic", label: "Basic mode · add ANTHROPIC_API_KEY to .env to connect Claude" };
}

const SAMPLE_ERRORS = { not_granted: "Claude was not allowed for this page, so I can't answer here. Reload and allow it to use the chat.",
  sampling_disabled: "Claude is not available for this account.", rate_limited: "Claude is busy or your usage limit was reached. Try again in a little while.",
  session_expired: "Your Claude session expired. Sign in again and reload.", refused: "Claude declined that request. Try asking it differently.",
  tools_unavailable: "This view of the preview can't let Claude use the app's tools." };

// Preview: one `sample` call does the whole turn, calling the page's tools itself.
async function previewTurn(ui, signal) {
  const sample = await getSample();
  const rules = await context();
  const input = [{ role: "user", content: rules + "\n\nThe trader's messages follow. Answer the last one." }, ...turns.slice(-12)];
  const tools = TOOLS.map((t) => ({ name: t.name, description: t.description, inputSchema: t.schema,
    execute: async (i) => { const out = await t.run(i || {}, ui.note); ui.did(t.name); return out; } }));
  try {
    const r = await sample(input, { tools, signal, cache: false, onText: ({ text }) => ui.text(text) });
    ui.text(r.text + (r.truncated ? "\n\n(The answer was cut short.)" : ""));
    return r.text;
  } catch (e) {
    if (e?.code === "cancelled") return e.text || "";
    if (["not_granted", "sampling_disabled", "not_declared", "capability_disabled", "capability_removed"].includes(e?.code)) status = { mode: "basic", label: "Basic mode · Claude was not allowed here" };
    throw new Error(SAMPLE_ERRORS[e?.code] || "Claude could not answer just now. Try again.");
  }
}

// App: the backend relays each turn to the Claude API; tool calls run here and go back as results.
async function appTurn(ui, signal) {
  const system = await context();
  const tools = TOOLS.map((t) => ({ name: t.name, description: t.description, input_schema: t.schema }));
  let said = "";
  for (let round = 0; round < 8; round++) {
    if (signal.aborted) break;
    const r = await api("/api/chat", { method: "POST", body: { system, messages: apiMsgs, tools } });
    if (!r.content?.length) break;
    apiMsgs.push({ role: "assistant", content: r.content });
    const text = r.content.filter((b) => b.type === "text").map((b) => b.text).join("\n").trim();
    if (text) { said += (said ? "\n\n" : "") + text; ui.text(said); }
    const uses = r.content.filter((b) => b.type === "tool_use");
    if (!uses.length) break;
    const results = [];
    for (const u of uses) {
      let content, bad = false;
      try { content = JSON.stringify(await TOOL[u.name].run(u.input || {}, ui.note)); ui.did(u.name); }
      catch (e) { content = `Error: ${e.message}`; bad = true; }
      results.push({ type: "tool_result", tool_use_id: u.id, content, ...(bad ? { is_error: true } : {}) });
    }
    apiMsgs.push({ role: "user", content: results });
  }
  return said;
}

// No Claude: read the strategy with the built-in keyword reader and offer to put it on a desk.
async function basicTurn(ui, text) {
  ui.note("Reading your strategy with the built-in keyword reader…");
  const spec = await api("/api/strategies/from-text", { method: "POST", body: { text } });
  if (/couldn't recognise/.test(spec.explanation || "") && !/claude/i.test(spec.parsed_by || "")) {
    // not a strategy the keyword reader understands: say what it can do, and show the desks as they are
    const [hy, al] = await Promise.all([deskSummary("hybrid"), deskSummary("algo")]);
    const lib = Object.fromEntries((await api("/api/strategies")).strategies.map((s) => [s.id, s.name]));
    const line = (d) => `**${DESK_NAME[d.desk]} desk** (${d.status}): ${d.markets.join(", ")} on ${d.timeframe} bars, trading ${d.strategies.map((id) => lib[id] || id).join(", ")}.`;
    const msg = ["Claude isn't connected here, so I can only read strategy descriptions with the built-in keyword reader, and I didn't find rules in that message.",
      "Try naming the conditions, for example: `Buy when the 20 EMA crosses above the 50 EMA and RSI is above 55. Stop 2 ATR, target 1:2.`", line(hy), line(al)].join("\n");
    ui.text(msg);
    return msg;
  }
  const fill = (rule) => String(rule || "-").replace(/\{(\w+)\}/g, (all, k) => (spec.params?.[k] == null ? all : spec.params[k]));   // rsi({rsi_n}) -> rsi(14)
  const lines = [`Claude isn't connected here, so I used the built-in keyword reader${spec.parsed_by && !/keyword/i.test(spec.parsed_by) ? ` (${spec.parsed_by})` : ""}. ${spec.explanation || ""}`,
    `**${spec.name}**`, `Long entry: \`${fill(spec.long_entry)}\``, `Long exit: \`${fill(spec.long_exit)}\``];
  if (spec.short_entry) lines.push(`Short entry: \`${fill(spec.short_entry)}\``, `Short exit: \`${fill(spec.short_exit)}\``);
  lines.push(`Stop ${spec.stop_atr ?? 2} x ATR${spec.take_profit_r ? `, target ${spec.take_profit_r}R` : ""}.${spec.market || spec.tf ? ` I will test it on ${[spec.market, spec.tf && `${spec.tf} bars`].filter(Boolean).join(", ")}, as you wrote.` : ""}`, "Shall I save it and put it on a desk?");
  const input = { ...spec, trader_words: text, params: Object.entries(spec.params || {}).map(([name, value]) => ({ name, value, low: spec.param_space?.[name]?.[0], high: spec.param_space?.[name]?.[1], step: spec.param_space?.[name]?.[2] })) };
  let savedId = null;                 // a second button press updates the same strategy instead of saving a copy
  const save = (desk) => async (note) => {
    const d = await deskSummary(desk === "none" ? "hybrid" : desk);
    const out = await TOOL.save_strategy.run({ ...input, ...(savedId ? { id: savedId } : {}), test_market: spec.market || d.markets[0], test_timeframe: spec.tf || d.timeframe, tune: false, add_to_desk: desk }, note);
    savedId = out.saved?.id || savedId;
    const b = out.backtest || {};
    const r1 = (v, k = 1) => (v == null ? "n/a" : Number(v).toFixed(k));
    return `Saved **${out.saved.name}**.` + (b.strategy ? ` Backtest on ${b.market} ${b.timeframe} after costs: return ${r1(b.strategy.total_return_pct)}%, Sharpe ${r1(b.strategy.sharpe, 2)}, max drawdown ${r1(b.strategy.max_drawdown_pct)}%, ${b.strategy.trades} trades (buy and hold Sharpe ${r1(b.buy_and_hold?.sharpe, 2)}).` : b.error ? ` The backtest did not run: ${b.error}` : "")
      + ((b.warnings || []).length ? "\n" + b.warnings.map((w) => `**Check this:** ${w}`).join("\n") + "\n" : "")
      + (desk !== "none" ? ` It is now on the ${DESK_NAME[desk]} desk next to its other strategies. Open AI Desk and press Run now to see the agents use it.` : " You can add it to a desk from AI Desk, Strategies.");
  };
  ui.text(lines.join("\n"));
  ui.actions([["Save and add to the Hybrid desk", save("hybrid")], ["Save and add to the Algorithmic desk", save("algo")], ["Save only", save("none")]]);
  return lines.join("\n");
}

// ------------------------------------------------------------------ panel
// Claude's text is escaped first; only this small set of marks is then turned into formatting.
function format(text) {
  const inline = (s) => esc(s).replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
  const out = [];
  let list = null;
  for (const raw of String(text).split("\n")) {
    const li = raw.match(/^\s*(?:[-*•]|\d+[.)])\s+(.*)$/);
    if (li) { if (!list) { list = []; out.push(list); } list.push(`<li>${inline(li[1])}</li>`); continue; }
    list = null;
    const hd = raw.match(/^#{1,4}\s+(.*)$/);
    out.push(raw.trim() ? (hd ? `<p><b>${inline(hd[1])}</b></p>` : `<p>${inline(raw)}</p>`) : "");
  }
  return out.map((x) => (Array.isArray(x) ? `<ul>${x.join("")}</ul>` : x)).join("");
}
const IDEAS = ["Buy when the 9 EMA crosses above the 21 EMA and RSI is above 50. Long only, 2 ATR stop, target 1:2. Test it on gold and add it to the algorithmic desk.",
  "What is each desk trading right now, and with which strategies?", "Make the hybrid desk trade only my strategy, then ask it for a decision on GOLD."];
const DID = { save_strategy: "Strategy saved", backtest_strategy: "Backtest done", set_desk: "Desk updated", get_decisions: "Read the desk's decisions", get_market: "Checked the market" };

let panel = null, busy = null;
export function openChat(prefill) {
  if (!panel) build();
  panel.classList.add("open");
  document.body.classList.add("chat-open");
  $("#chat-fab").classList.add("hide");
  const box = $("#chat-in", panel);
  if (prefill) box.value = prefill;
  box.focus();
  if (!status) findMode().then((s) => { status = s; drawStatus(); });
}
function drawStatus() { if (panel && status) $("#chat-mode", panel).textContent = status.label; }

function build() {
  panel = h(`<aside class="chat" aria-label="Ask Claude">
    <div class="chat-h"><div><b>✦ Ask Claude</b><small id="chat-mode">connecting…</small></div><span style="flex:1"></span>
      <button class="btn small" id="chat-new" title="Start a new conversation">New</button><button class="btn small" id="chat-x" title="Close">✕</button></div>
    <div class="chat-log" id="chat-log"></div>
    <div class="chat-f"><textarea id="chat-in" rows="3" placeholder="Describe your strategy, or ask about the desk…"></textarea>
      <div class="chat-fb"><small>Paper money only. Not investment advice.</small><span style="flex:1"></span><button class="btn primary" id="chat-send">Send</button></div></div></aside>`);
  document.body.appendChild(panel);
  const log = $("#chat-log", panel), box = $("#chat-in", panel), send = $("#chat-send", panel);
  const scroll = () => (log.scrollTop = log.scrollHeight);
  const intro = () => {
    log.innerHTML = "";
    const el = h(`<div class="chat-intro"><p>Tell me your strategy in your own words. I'll write it as rules, test it after costs, and put it on a desk so the agents trade with it. You can also ask why the desk made a call.</p>
      ${IDEAS.map((t, i) => `<button class="chat-idea" data-i="${i}">${esc(t)}</button>`).join("")}</div>`);
    el.querySelectorAll(".chat-idea").forEach((b) => (b.onclick = () => { box.value = IDEAS[+b.dataset.i]; box.focus(); }));
    log.appendChild(el);
  };
  intro();
  $("#chat-x", panel).onclick = () => { panel.classList.remove("open"); document.body.classList.remove("chat-open"); $("#chat-fab").classList.remove("hide"); };
  $("#chat-new", panel).onclick = () => { if (busy) busy.abort(); turns.length = 0; apiMsgs = []; intro(); };

  async function ask() {
    if (busy) { busy.abort(); return; }
    const text = box.value.trim();
    if (!text) return;
    $(".chat-intro", log)?.remove();
    box.value = "";
    log.appendChild(h(`<div class="chat-msg me">${esc(text)}</div>`));
    const bubble = h(`<div class="chat-msg ai"><div class="chat-notes"></div><div class="chat-body"><span class="chat-think">Thinking</span></div></div>`);
    log.appendChild(bubble); scroll();
    const body = $(".chat-body", bubble), notes = $(".chat-notes", bubble);
    const ui = {
      text: (t) => { body.innerHTML = format(t); scroll(); },
      note: (t) => { notes.querySelectorAll(".now").forEach((n) => n.remove()); notes.appendChild(h(`<div class="chat-note now">${esc(t)}</div>`)); scroll(); },
      did: (name) => { notes.querySelectorAll(".now").forEach((n) => n.remove()); notes.appendChild(h(`<div class="chat-note">✓ ${esc(DID[name] || name)}</div>`)); scroll(); },
      actions: (list) => {
        const row = h(`<div class="chat-actions"></div>`);
        list.forEach(([label, fn]) => { const b = h(`<button class="btn small">${esc(label)}</button>`); b.onclick = async () => {
          row.querySelectorAll("button").forEach((x) => (x.disabled = true));
          const reply = h(`<div class="chat-msg ai"><div class="chat-notes"></div><div class="chat-body"><span class="chat-think">Working</span></div></div>`); log.appendChild(reply); scroll();
          const note = (t) => { $(".chat-body", reply).innerHTML = `<span class="chat-think">${esc(t)}</span>`; scroll(); };
          try { $(".chat-body", reply).innerHTML = format(await fn(note)); } catch (e) { $(".chat-body", reply).innerHTML = `<span class="down">${esc(e.message)}</span>`; }
          scroll();
        }; row.appendChild(b); });
        bubble.appendChild(row); scroll();
      },
    };
    busy = new AbortController();
    send.textContent = "Stop";
    try {
      if (!status) { status = await findMode(); drawStatus(); }
      turns.push({ role: "user", content: text });
      apiMsgs.push({ role: "user", content: text });
      const said = status.mode === "preview" ? await previewTurn(ui, busy.signal) : status.mode === "claude" ? await appTurn(ui, busy.signal) : await basicTurn(ui, text);
      if (said) turns.push({ role: "assistant", content: said }); else { turns.pop(); if (body.querySelector(".chat-think")) body.innerHTML = `<span class="muted">Stopped.</span>`; }
    } catch (e) {
      turns.pop();
      while (apiMsgs.length && !(apiMsgs[apiMsgs.length - 1].role === "user" && typeof apiMsgs[apiMsgs.length - 1].content === "string")) apiMsgs.pop();
      apiMsgs.pop();
      body.innerHTML = `<span class="down">${esc(e.message)}</span>`;
      drawStatus();
    } finally {
      notes.querySelectorAll(".now").forEach((n) => n.remove());
      busy = null; send.textContent = "Send"; scroll();
    }
  }
  send.onclick = ask;
  box.onkeydown = (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); if (!busy) ask(); } };
}

export function mountChat() {
  const fab = h(`<button class="chat-fab" id="chat-fab" title="Describe your strategy or ask about the desk">✦ Ask Claude</button>`);
  fab.onclick = () => openChat();
  document.body.appendChild(fab);
}
