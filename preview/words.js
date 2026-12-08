// "Describe your strategy in words" for the Claude preview page.
// With Claude available (the page's `sample` capability) Claude writes the rules and the engine
// checks them; otherwise the keyword reader below is used. It is a JavaScript copy of
// parse_offline() in backend/strategy_ai.py.
import { validate } from "./engine.js";

const num = (re, text, dflt, int = Number.isInteger(dflt)) => { const m = text.match(re); return m ? (int ? Math.trunc(parseFloat(m[1])) : parseFloat(m[1])) : dflt; };

export function parseOffline(text, templates) {
  const t = text.toLowerCase();
  const le = [], lx = [], params = {}, space = {}, notes = [];
  let mas = [...t.matchAll(/(ema|sma|moving average)\s*\(?\s*(\d+)/g)].map((m) => [m[1], m[2]]);
  if (mas.length < 2) mas = [...t.matchAll(/(\d+)[- ]?(?:day |period |bar )?(ema|sma|moving average)/g)].map((m) => [m[2], m[1]]);
  if (t.includes("cross") && mas.length >= 2) {
    const kind = mas[0][0] === "ema" ? "ema" : "sma";
    const [a, b] = [parseInt(mas[0][1]), parseInt(mas[1][1])].sort((x, y) => x - y);
    Object.assign(params, { fast: a, slow: b });
    Object.assign(space, { fast: [Math.max(2, Math.floor(a / 2)), a * 2, 1], slow: [Math.max(a + 1, Math.floor(b / 2)), b * 2, 1] });
    le.push(`cross_up(${kind}({fast}), ${kind}({slow}))`); lx.push(`cross_down(${kind}({fast}), ${kind}({slow}))`);
    notes.push(`${kind.toUpperCase()} ${a}/${b} crossover`);
  } else if (/(above|over) (the )?(\d+)[- ]?(day |period |bar )?(ema|sma|moving average)/.test(t)) {
    const n = parseInt(t.match(/(above|over) (the )?(\d+)/)[3]);
    params.trend = n; space.trend = [Math.max(10, Math.floor(n / 2)), n * 2, 5];
    le.push("close > sma({trend})"); lx.push("close < sma({trend})"); notes.push(`price above SMA${n}`);
  }
  if (t.includes("rsi")) {
    params.rsi_n = num(/rsi\s*\(?\s*(\d+)/, t, 14); space.rsi_n = [2, 21, 1];
    const lo = num(/rsi[^.]*?(?:below|under|<)\s*(\d+)/, t, 30), hi = num(/rsi[^.]*?(?:above|over|>)\s*(\d+)/, t, 70);
    if (/rsi[^.]*?(below|under|<|oversold)/.test(t) || t.includes("oversold")) {
      Object.assign(params, { rsi_lo: lo, rsi_hi: hi }); Object.assign(space, { rsi_lo: [5, 45, 1], rsi_hi: [55, 95, 1] });
      le.push("rsi({rsi_n}) < {rsi_lo}"); lx.push("rsi({rsi_n}) > {rsi_hi}"); notes.push("RSI oversold entry");
    } else { le.push("rsi({rsi_n}) > 50"); notes.push("RSI above 50 filter"); }
  }
  if ((t.includes("break") || t.includes("new high") || t.includes("donchian")) && !t.includes("bollinger")) {
    const n = num(/(\d+)[- ]?(?:day|bar|period|candle)s?\s*(?:high|breakout|channel)/, t, 20);
    params.bo = n; space.bo = [Math.max(5, Math.floor(n / 2)), n * 2, 1];
    le.push("close > highest(high, {bo})"); lx.push("close < lowest(low, {bo})"); notes.push(`${n}-bar breakout`);
  }
  if (t.includes("bollinger")) {
    Object.assign(params, { bb_n: 20, bb_k: 2.0 }); Object.assign(space, { bb_n: [10, 40, 2], bb_k: [1.5, 3.0, 0.25] });
    if (/(above|over|breaks?|breakout)[^.]*upper|upper[^.]*(breakout|break)/.test(t)) { le.push("close > bb_upper({bb_n}, {bb_k})"); lx.push("close < bb_mid({bb_n})"); notes.push("Bollinger upper-band breakout"); }
    else { le.push("close < bb_lower({bb_n}, {bb_k})"); lx.push("close > bb_mid({bb_n})"); notes.push("Bollinger lower-band entry"); }
  }
  if (t.includes("macd")) { le.push("cross_up(macd(), macd_signal())"); lx.push("cross_down(macd(), macd_signal())"); notes.push("MACD cross"); }
  if (t.includes("stoch")) { params.st = 20; space.st = [5, 35, 1]; le.push("stoch_k(14) < {st}"); lx.push("stoch_k(14) > 80"); notes.push("stochastic oversold"); }
  if (t.includes("adx")) { params.adx_min = num(/adx[^.]*?(?:above|over|>)\s*(\d+)/, t, 25); space.adx_min = [15, 40, 1]; le.push("adx(14) > {adx_min}"); notes.push("ADX trend filter"); }
  if (t.includes("vwap")) { le.push("close > vwap()"); lx.push("close < vwap()"); notes.push("VWAP side"); }
  if (t.includes("trend") && t.includes("pullback") && !le.length) {
    const tpl = templates.find((x) => x.name.startsWith("Trend pullback"));
    return { ...tpl, description: text.slice(0, 200), allow_short: true, stop_atr: 2.0, take_profit_r: 2.0, explanation: "Matched the trend-pullback template." };
  }
  if (!le.length) {
    return { ...templates[0], name: "My strategy", description: text.slice(0, 200), allow_short: true, stop_atr: 2.0, take_profit_r: null,
      explanation: "I couldn't recognise specific rules with the keyword reader, so I started from an EMA 9/21 crossover. Edit the rules below." };
  }
  const longOnly = /long[- ]only|no short|only long|only buy|never short/.test(t);
  const stopPct = num(/(?:stop|sl)[^.]*?(\d+(?:\.\d+)?)\s*%/, t, 0.0, false);
  let stopAtr = num(/(\d+(?:\.\d+)?)\s*x?\s*atr/, t, 2.0, false);
  if (stopPct) { stopAtr = Math.max(0.5, Math.round(stopPct * 10) / 10); notes.push(`${stopPct}% stop mapped to ${stopAtr}x ATR`); }
  const tpR = num(/1\s*:\s*(\d+(?:\.\d+)?)/, t, 0.0, false) || num(/(\d+(?:\.\d+)?)\s*r\b/, t, 0.0, false) || num(/target\s*(?:of\s*)?(\d+(?:\.\d+)?)\s*(?:x|times)/, t, 0.0, false);
  const mirror = (expr) => {
    let e = expr.replaceAll("cross_up", "§").replaceAll("cross_down", "cross_up").replaceAll("§", "cross_down");
    e = e.replaceAll("highest(high", "¤").replaceAll("lowest(low", "highest(high").replaceAll("¤", "lowest(low");
    e = e.includes("bb_lower") ? e.replaceAll("bb_lower", "bb_upper") : e.replaceAll("bb_upper", "bb_lower");
    e = e.includes("close >") ? e.replaceAll("close > ", "close < ") : e.replaceAll("close < ", "close > ");
    e = e.replaceAll("rsi({rsi_n}) < {rsi_lo}", "rsi({rsi_n}) > {rsi_hi}").replaceAll("rsi({rsi_n}) > 50", "rsi({rsi_n}) < 50");
    return e.replaceAll("stoch_k(14) < {st}", "stoch_k(14) > 100 - {st}");
  };
  return { name: "My strategy: " + notes.slice(0, 2).join(", ").slice(0, 60), description: text.slice(0, 300), long_entry: le.join(" and "), long_exit: lx.join(" or "),
    short_entry: longOnly ? "" : le.map(mirror).join(" and "), short_exit: longOnly ? "" : lx.map(mirror).join(" or "), allow_short: !longOnly,
    stop_atr: stopAtr, take_profit_r: tpR || null, params, param_space: space,
    explanation: "Recognised: " + notes.join("; ") + (longOnly ? ". Long only." : ". Shorts mirror the long rules.") };
}

// ---- Claude (the page's `sample` capability), resolved once and never awaited for long
let samplePromise = null;
export function getSample(waitMs = 12000) {
  if (!samplePromise) samplePromise = window.claude?.use ? Promise.resolve(window.claude.use("sample")).catch(() => null) : Promise.resolve(null);
  return Promise.race([samplePromise, new Promise((r) => setTimeout(() => r(null), waitMs))]);
}

function toSpec(out) {
  const params = {}, space = {};
  for (const p of Array.isArray(out.params) ? out.params : []) {
    if (!p || typeof p.name !== "string") continue;
    params[p.name] = Number(p.value);
    space[p.name] = [Number(p.low), Number(p.high), Number(p.step) || 1];
  }
  const short = !!out.allow_short && !!String(out.short_entry || "").trim();
  return { name: String(out.name || "My strategy").slice(0, 80), description: String(out.description || "").slice(0, 300),
    long_entry: String(out.long_entry || "").trim(), long_exit: String(out.long_exit || "").trim(),
    short_entry: short ? String(out.short_entry).trim() : "", short_exit: short ? String(out.short_exit || "").trim() : "", allow_short: short,
    stop_atr: Number(out.stop_atr) || 2.0, take_profit_r: Number(out.take_profit_r) || null, params, param_space: space, explanation: String(out.explanation || "").slice(0, 600) };
}
function errorsOf(spec) {
  const errs = [];
  for (const k of ["long_entry", "long_exit", "short_entry", "short_exit"]) if (spec[k]) { const e = validate(spec[k], spec.params); if (e) errs.push(`${k}: ${e}`); }
  if (!spec.long_entry && !spec.short_entry) errs.push("needs an entry rule");
  return errs;
}

const SHAPE = `Reply with only one JSON object of this shape:
{"name": string, "description": string, "long_entry": string, "long_exit": string, "short_entry": string, "short_exit": string, "allow_short": boolean,
 "stop_atr": number, "take_profit_r": number, "params": [{"name": string, "value": number, "low": number, "high": number, "step": number}],
 "explanation": string (how the trader's words map to each rule, 1-3 sentences)}`;

// Returns a strategy spec written by Claude, or by the keyword reader when Claude is not available.
export async function fromText(text, guide, templates) {
  const offline = (why) => ({ ...parseOffline(text, templates), parsed_by: why });
  const sample = await getSample(4000);
  if (!sample) return offline("keyword reader; Claude is not available in this view");
  const ask = "You convert a trader's plain-English strategy into rules for a backtester. Keep the trader's intent exactly; choose sensible defaults only for what they did not say.\n"
    + guide + "\n\n" + SHAPE + "\n\nStrategy description:\n" + text.slice(0, 4000);
  try {
    let spec = toSpec(await sample.json(ask, { cache: false }));
    let errs = errorsOf(spec);
    if (errs.length) {          // one correction round with the checker's message
      spec = toSpec(await sample.json(ask + "\n\nYour previous rules failed validation: " + errs.join("; ") + ". Fix them and reply with the full JSON object again.", { cache: false }));
      errs = errorsOf(spec);
    }
    if (!errs.length) return { ...spec, parsed_by: "Claude" };
    return offline("keyword reader; Claude's rules did not pass the checker");
  } catch (e) {
    const why = { not_granted: "Claude was not allowed for this page", rate_limited: "Claude is busy or your usage limit was reached", refused: "Claude declined this text" }[e?.code] || "Claude could not answer just now";
    return offline(`keyword reader; ${why}`);
  }
}
