// JavaScript port of the app's algorithmic core for the Claude preview page, where there is no
// Python server: indicators, the rule language, strategies, costs, the backtester and the tuner.
// It mirrors backend/indicators.py, rules.py, strategies.py, costs.py, backtest.py and tuner.py;
// preview/verify.py checks that both give the same signals and metrics on the same bars.
//
// A "frame" is {time, open, high, low, close, volume}: equal-length arrays, oldest bar first.
// Series are plain arrays of numbers with NaN for "no value yet".

export class RuleError extends Error {}

const nan = (n) => new Array(n).fill(NaN);
const isNum = (x) => typeof x === "number" && !Number.isNaN(x);
const sign = (x) => (Number.isNaN(x) ? NaN : Math.sign(x));

// ---------------------------------------------------------------- rolling / ewm helpers
function roll(s, n, minP, agg) {
  n = Math.trunc(n);
  const out = nan(s.length);
  for (let i = 0; i < s.length; i++) {
    const vals = [];
    for (let j = Math.max(0, i - n + 1); j <= i; j++) if (isNum(s[j])) vals.push(s[j]);
    if (i >= n - 1 || minP < n) { if (vals.length >= minP) out[i] = agg(vals); }
  }
  return out;
}
const mean = (v) => v.reduce((a, b) => a + b, 0) / v.length;
const std = (v) => { if (v.length < 2) return NaN; const m = mean(v); return Math.sqrt(v.reduce((a, b) => a + (b - m) * (b - m), 0) / (v.length - 1)); };
const median = (v) => { const a = [...v].sort((x, y) => x - y), k = a.length >> 1; return a.length % 2 ? a[k] : (a[k - 1] + a[k]) / 2; };
function ewm(s, alpha, minP) {
  const out = nan(s.length);
  let y = NaN, cnt = 0;
  for (let i = 0; i < s.length; i++) {
    if (isNum(s[i])) { y = Number.isNaN(y) ? s[i] : (1 - alpha) * y + alpha * s[i]; cnt++; }
    if (cnt >= minP) out[i] = y;
  }
  return out;
}
const shift = (s, k) => s.map((_, i) => (i - k >= 0 && i - k < s.length ? s[i - k] : NaN));
const diff = (s) => s.map((v, i) => (i ? v - s[i - 1] : NaN));
const zip = (a, b, f) => a.map((v, i) => f(v, b[i]));

// ---------------------------------------------------------------- indicators
export const ind = {
  sma: (s, n) => roll(s, n, Math.trunc(n), mean),
  ema: (s, n) => ewm(s, 2 / (Math.trunc(n) + 1), Math.trunc(n)),
  rsi(c, n = 14) {
    const d = diff(c);
    const up = ewm(d.map((x) => (Number.isNaN(x) ? NaN : Math.max(x, 0))), 1 / n, n);
    const dn = ewm(d.map((x) => (Number.isNaN(x) ? NaN : Math.max(-x, 0))), 1 / n, n);
    return up.map((u, i) => (Number.isNaN(u) ? NaN : dn[i] === 0 ? 100 : 100 - 100 / (1 + u / dn[i])));
  },
  trueRange(f) {
    return f.close.map((_, i) => {
      const hl = f.high[i] - f.low[i];
      if (!i) return hl;
      const pc = f.close[i - 1];
      return Math.max(hl, Math.abs(f.high[i] - pc), Math.abs(f.low[i] - pc));
    });
  },
  atr(f, n = 14) { return ewm(ind.trueRange(f), 1 / n, n); },
  macd(c, fast = 12, slow = 26, signal = 9) {
    const line = zip(ind.ema(c, fast), ind.ema(c, slow), (a, b) => a - b);
    const sig = ewm(line, 2 / (signal + 1), signal);
    return [line, sig, zip(line, sig, (a, b) => a - b)];
  },
  bollinger(c, n = 20, k = 2) {
    const mid = ind.sma(c, n), sd = roll(c, n, Math.trunc(n), std);
    return [zip(mid, sd, (m, s) => m + k * s), mid, zip(mid, sd, (m, s) => m - k * s)];
  },
  adx(f, n = 14) {
    const up = diff(f.high), dn = diff(f.low).map((x) => -x);
    const plus = up.map((u, i) => (u > dn[i] && u > 0 ? u : 0)), minus = dn.map((d, i) => (d > up[i] && d > 0 ? d : 0));
    const tr = ind.atr(f, n);
    const pdi = zip(ewm(plus, 1 / n, n), tr, (a, b) => (100 * a) / b), mdi = zip(ewm(minus, 1 / n, n), tr, (a, b) => (100 * a) / b);
    const dx = zip(pdi, mdi, (p, m) => (p + m === 0 ? NaN : (100 * Math.abs(p - m)) / (p + m)));
    return ewm(dx, 1 / n, n);
  },
  stoch(f, n = 14, d = 3) {
    const lo = roll(f.low, n, n, (v) => Math.min(...v)), hi = roll(f.high, n, n, (v) => Math.max(...v));
    const k = f.close.map((c, i) => (hi[i] - lo[i] === 0 ? NaN : (100 * (c - lo[i])) / (hi[i] - lo[i])));
    return [k, roll(k, d, d, mean)];
  },
  vwap(f) {   // session VWAP, resets each UTC day
    const out = nan(f.close.length);
    let day = null, pv = 0, v = 0;
    for (let i = 0; i < out.length; i++) {
      const d = Math.floor(f.time[i] / 86400);
      if (d !== day) { day = d; pv = 0; v = 0; }
      pv += ((f.high[i] + f.low[i] + f.close[i]) / 3) * f.volume[i];
      v += f.volume[i];
      out[i] = v === 0 ? NaN : pv / v;
    }
    return out;
  },
  realizedVol(c, n = 20) { return roll(diff(c.map(Math.log)), n, Math.max(5, Math.floor(n / 2)), std); },
};

// Latest indicator values (backend/indicators.py snapshot), used by the desk and the chat.
export function snapshot(f) {
  const c = f.close, n = c.length, last = (s) => s[s.length - 1];
  const [ml, ms, mh] = ind.macd(c), [bu, bm, bl] = ind.bollinger(c), a = ind.atr(f);
  const out = {
    close: c[n - 1], rsi14: last(ind.rsi(c, 14)), rsi2: last(ind.rsi(c, 2)), sma20: last(ind.sma(c, 20)), sma50: last(ind.sma(c, 50)),
    sma200: n >= 200 ? last(ind.sma(c, 200)) : NaN, ema9: last(ind.ema(c, 9)), ema21: last(ind.ema(c, 21)),
    macd: last(ml), macd_signal: last(ms), macd_hist: last(mh), macd_hist_prev: mh[n - 2], bb_upper: last(bu), bb_mid: last(bm), bb_lower: last(bl),
    atr14: last(a), atr_pct: (last(a) / c[n - 1]) * 100, adx14: last(ind.adx(f)),
    ret_20: n > 21 ? c[n - 1] / c[n - 21] - 1 : 0, ret_60: n > 61 ? c[n - 1] / c[n - 61] - 1 : 0,
    high_55: Math.max(...f.high.slice(-56, -1)), low_55: Math.min(...f.low.slice(-56, -1)), vwap: last(ind.vwap(f)),
  };
  return Object.fromEntries(Object.entries(out).map(([k, v]) => [k, Number.isFinite(v) ? v : null]));
}

// ---------------------------------------------------------------- rule language
const SERIES = ["open", "high", "low", "close", "volume"];
const isArr = Array.isArray;
const toNum = (x) => (x === true ? 1 : x === false ? 0 : x);
const asSeries = (x, n) => (isArr(x) ? x : new Array(n).fill(toNum(x)));
const asBool = (x, n) => asSeries(x, n).map((v) => (typeof v === "boolean" ? v : isNum(v) && v !== 0));

function functions(f) {
  const n = f.close.length, c = f.close, int = Math.trunc;
  const src = (x) => (x == null ? c : asSeries(x, n).map(toNum));
  const cross = (a, b, up) => {
    const A = src(a), B = src(b);
    return A.map((v, i) => i > 0 && (up ? v > B[i] && A[i - 1] <= B[i - 1] : v < B[i] && A[i - 1] >= B[i - 1]));
  };
  // [parameter names, implementation]; arguments may be given by position or by name
  return {
    sma: [["n", "src"], (a) => ind.sma(src(a.src), int(a.n))],
    ema: [["n", "src"], (a) => ind.ema(src(a.src), int(a.n))],
    rsi: [["n", "src"], (a) => ind.rsi(src(a.src), int(a.n ?? 14))],
    atr: [["n"], (a) => ind.atr(f, int(a.n ?? 14))],
    adx: [["n"], (a) => ind.adx(f, int(a.n ?? 14))],
    macd: [["f", "s", "g"], (a) => ind.macd(c, int(a.f ?? 12), int(a.s ?? 26), int(a.g ?? 9))[0]],
    macd_signal: [["f", "s", "g"], (a) => ind.macd(c, int(a.f ?? 12), int(a.s ?? 26), int(a.g ?? 9))[1]],
    macd_hist: [["f", "s", "g"], (a) => ind.macd(c, int(a.f ?? 12), int(a.s ?? 26), int(a.g ?? 9))[2]],
    bb_upper: [["n", "k"], (a) => ind.bollinger(c, int(a.n ?? 20), +(a.k ?? 2))[0]],
    bb_mid: [["n", "k"], (a) => ind.bollinger(c, int(a.n ?? 20), +(a.k ?? 2))[1]],
    bb_lower: [["n", "k"], (a) => ind.bollinger(c, int(a.n ?? 20), +(a.k ?? 2))[2]],
    stoch_k: [["n", "d"], (a) => ind.stoch(f, int(a.n ?? 14), int(a.d ?? 3))[0]],
    stoch_d: [["n", "d"], (a) => ind.stoch(f, int(a.n ?? 14), int(a.d ?? 3))[1]],
    vwap: [[], () => ind.vwap(f)],
    // highest/lowest of the PREVIOUS n bars (the current bar is excluded, so a breakout can trigger)
    highest: [["src", "n"], (a) => shift(roll(src(a.src), int(a.n), int(a.n), (v) => Math.max(...v)), 1), 2],
    lowest: [["src", "n"], (a) => shift(roll(src(a.src), int(a.n), int(a.n), (v) => Math.min(...v)), 1), 2],
    roc: [["n", "src"], (a) => { const s = src(a.src), k = int(a.n); return s.map((v, i) => (i >= k ? (v / s[i - k] - 1) * 100 : NaN)); }],
    zscore: [["n", "src"], (a) => { const s = src(a.src), m = ind.sma(s, int(a.n)), sd = roll(s, int(a.n), int(a.n), std); return s.map((v, i) => (v - m[i]) / sd[i]); }],
    prev: [["x", "k"], (a) => shift(src(a.x), int(a.k ?? 1)), 1],
    cross_up: [["a", "b"], (a) => cross(a.a, a.b, true), 2],
    cross_down: [["a", "b"], (a) => cross(a.a, a.b, false), 2],
    abs: [["x"], (a) => src(a.x).map(Math.abs), 1],
    // session helpers (a session is one UTC day, which holds the whole NSE and MCX trading day)
    bar_of_day: [[], () => session(f).k],
    or_high: [["n"], (a) => openingRange(f, int(a.n), true), 1],
    or_low: [["n"], (a) => openingRange(f, int(a.n), false), 1],
    prev_day_high: [[], () => prevDay(f, "high")],
    prev_day_low: [[], () => prevDay(f, "low")],
    prev_day_close: [[], () => prevDay(f, "close")],
    ist_time: [[], () => f.time.map((t) => { const m = Math.floor((((t + 19800) % 86400) + 86400) % 86400 / 60); return Math.floor(m / 60) * 100 + (m % 60); })],
  };
}

// day number and bar-of-day index for every bar (backend/rules.py _day, _bar_of_day)
function session(f) {
  const day = f.time.map((t) => Math.floor(t / 86400)), k = [];
  day.forEach((d, i) => k.push(i > 0 && d === day[i - 1] ? k[i - 1] + 1 : 0));
  return { day, k };
}
function openingRange(f, n, high) {
  const { day, k } = session(f), src = high ? f.high : f.low, rng = {};
  day.forEach((d, i) => { if (k[i] < n) rng[d] = rng[d] === undefined ? src[i] : high ? Math.max(rng[d], src[i]) : Math.min(rng[d], src[i]); });
  return day.map((d, i) => (k[i] >= n ? rng[d] : NaN));
}
function prevDay(f, col) {
  const { day } = session(f), per = new Map();
  day.forEach((d, i) => {
    const v = f[col][i], p = per.get(d);
    per.set(d, p === undefined ? v : col === "high" ? Math.max(p, v) : col === "low" ? Math.min(p, v) : v);
  });
  const days = [...per.keys()], before = new Map(days.map((d, j) => [d, j > 0 ? per.get(days[j - 1]) : NaN]));
  return day.map((d) => before.get(d));
}
const REQUIRED = { sma: 1, ema: 1, roc: 1, zscore: 1 };
export const FUNCTION_NAMES = Object.keys(functions({ time: [0], open: [1], high: [1], low: [1], close: [1], volume: [1] })).sort();

export function normalise(expr) {
  let e = expr.trim().replace(/\bAND\b/g, "and").replace(/\bOR\b/g, "or").replace(/\bNOT\b/g, "not");
  if (!e.includes(" and ") && !e.includes(" or ")) {
    let m = e.match(/^(.+?)\s+cross(?:es)?[ _]above\s+(.+)$/);
    if (m) e = `cross_up(${m[1]}, ${m[2]})`;
    m = e.match(/^(.+?)\s+cross(?:es)?[ _]below\s+(.+)$/);
    if (m) e = `cross_down(${m[1]}, ${m[2]})`;
  }
  return e;
}
export function substitute(expr, params) {
  return expr.replace(/\{(\w+)\}/g, (_, k) => {
    if (!(k in params)) throw new RuleError(`Unknown parameter {${k}}`);
    return String(params[k]);
  });
}

function tokenize(text) {
  const out = [], re = /\s*(?:(\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+)|([A-Za-z_]\w*)|(<=|>=|==|!=|[-+*/()<>,=]))/y;
  let i = 0;
  while (i < text.length) {
    if (/^\s*$/.test(text.slice(i))) break;
    re.lastIndex = i;
    const m = re.exec(text);
    if (!m) throw new RuleError(`Could not read rule: '${text}' (invalid syntax)`);
    if (m[1] !== undefined) out.push({ t: "num", v: parseFloat(m[1]) });
    else if (m[2] !== undefined) out.push({ t: "name", v: m[2] });
    else out.push({ t: "op", v: m[3] });
    i = re.lastIndex;
  }
  return out;
}

// Recursive-descent parser for the Python expression subset the backend allows.
function parse(text) {
  const tk = tokenize(text);
  let p = 0;
  const peek = () => tk[p], isOp = (v) => tk[p] && tk[p].t === "op" && tk[p].v === v, isKw = (v) => tk[p] && tk[p].t === "name" && tk[p].v === v;
  const bad = () => { throw new RuleError(`Could not read rule: '${text}' (invalid syntax)`); };
  const or = () => { const vals = [and()]; while (isKw("or")) { p++; vals.push(and()); } return vals.length > 1 ? { k: "bool", op: "or", vals } : vals[0]; };
  const and = () => { const vals = [not()]; while (isKw("and")) { p++; vals.push(not()); } return vals.length > 1 ? { k: "bool", op: "and", vals } : vals[0]; };
  const not = () => { if (isKw("not")) { p++; return { k: "not", x: not() }; } return cmp(); };
  const cmp = () => {
    const first = arith(), ops = [], rest = [];
    while (tk[p] && tk[p].t === "op" && ["<", ">", "<=", ">=", "==", "!="].includes(tk[p].v)) { ops.push(tk[p++].v); rest.push(arith()); }
    return ops.length ? { k: "cmp", first, ops, rest } : first;
  };
  const arith = () => { let x = term(); while (isOp("+") || isOp("-")) { const op = tk[p++].v; x = { k: "bin", op, a: x, b: term() }; } return x; };
  const term = () => { let x = unary(); while (isOp("*") || isOp("/")) { const op = tk[p++].v; x = { k: "bin", op, a: x, b: unary() }; } return x; };
  const unary = () => { if (isOp("-")) { p++; return { k: "neg", x: unary() }; } if (isOp("+")) { p++; return unary(); } return atom(); };
  const atom = () => {
    const t = peek();
    if (!t) bad();
    if (t.t === "num") { p++; return { k: "const", v: t.v }; }
    if (isOp("(")) { p++; const x = or(); if (!isOp(")")) bad(); p++; return x; }
    if (t.t === "name") {
      if (["and", "or", "not"].includes(t.v)) bad();
      p++;
      if (!isOp("(")) return { k: "name", v: t.v };
      p++;
      const args = [], kwargs = {};
      while (!isOp(")")) {
        if (tk[p] && tk[p].t === "name" && tk[p + 1] && tk[p + 1].t === "op" && tk[p + 1].v === "=") { const key = tk[p].v; p += 2; kwargs[key] = or(); }
        else args.push(or());
        if (isOp(",")) p++; else if (!isOp(")")) bad();
      }
      p++;
      return { k: "call", fn: t.v, args, kwargs };
    }
    return bad();
  };
  const tree = or();
  if (p < tk.length) bad();
  return tree;
}

const CMP = { ">": (a, b) => a > b, "<": (a, b) => a < b, ">=": (a, b) => a >= b, "<=": (a, b) => a <= b, "==": (a, b) => a === b, "!=": (a, b) => a !== b && !(Number.isNaN(a) && Number.isNaN(b)) };
const BIN = { "+": (a, b) => a + b, "-": (a, b) => a - b, "*": (a, b) => a * b, "/": (a, b) => a / b };

// Evaluate a rule to an array of booleans, one per bar.
export function evaluate(expr, f, params = {}) {
  const n = f.close.length;
  if (!expr || !expr.trim()) return new Array(n).fill(false);
  const tree = parse(substitute(normalise(expr), params));
  const funcs = functions(f);
  const ev = (node) => {
    switch (node.k) {
      case "const": return node.v;
      case "name":
        if (SERIES.includes(node.v)) return f[node.v];
        if (node.v === "True" || node.v === "False") return node.v === "True";
        throw new RuleError(`Unknown name '${node.v}'. Use open, high, low, close, volume or a function.`);
      case "bool": {
        const vals = node.vals.map((v) => asBool(ev(v), n));
        return vals.reduce((a, b) => a.map((x, i) => (node.op === "and" ? x && b[i] : x || b[i])));
      }
      case "not": return asBool(ev(node.x), n).map((x) => !x);
      case "neg": { const v = ev(node.x); return isArr(v) ? v.map((x) => -toNum(x)) : -toNum(v); }
      case "cmp": {
        let left = ev(node.first), out = null;
        node.ops.forEach((op, i) => {
          const right = ev(node.rest[i]);
          const L = asSeries(left, n).map(toNum), Rr = asSeries(right, n).map(toNum);
          const r = L.map((x, j) => (Number.isNaN(x) || Number.isNaN(Rr[j]) ? op === "!=" : CMP[op](x, Rr[j])));
          out = out ? out.map((x, j) => x && r[j]) : r;
          left = right;
        });
        return out;
      }
      case "bin": {
        const a = ev(node.a), b = ev(node.b), op = BIN[node.op];
        if (!isArr(a) && !isArr(b)) return op(toNum(a), toNum(b));
        const A = asSeries(a, n), B = asSeries(b, n);
        return A.map((x, i) => op(toNum(x), toNum(B[i])));
      }
      case "call": {
        const def = funcs[node.fn];
        if (!def) throw new RuleError(`Unknown function '${node.fn}'. Available: ${FUNCTION_NAMES.join(", ")}`);
        const [names, fn, need = REQUIRED[node.fn] || 0] = def;
        if (node.args.length > names.length) throw new RuleError(`Could not evaluate rule '${expr}': ${node.fn}() takes at most ${names.length} arguments`);
        const a = {};
        node.args.forEach((x, i) => (a[names[i]] = ev(x)));
        for (const [k, v] of Object.entries(node.kwargs)) {
          if (!names.includes(k)) throw new RuleError(`Could not evaluate rule '${expr}': ${node.fn}() has no argument '${k}'`);
          if (a[k] !== undefined) throw new RuleError(`Could not evaluate rule '${expr}': ${node.fn}() got '${k}' twice`);
          a[k] = ev(v);
        }
        if (names.slice(0, need).some((k) => a[k] === undefined)) throw new RuleError(`Could not evaluate rule '${expr}': ${node.fn}() is missing an argument`);
        for (const k of ["n", "k", "d", "f", "s", "g"]) if (a[k] !== undefined && node.fn !== "prev" && isArr(a[k])) throw new RuleError(`Could not evaluate rule '${expr}': ${node.fn}() needs a number for '${k}'`);
        return fn(a);
      }
    }
    throw new RuleError("Not allowed in a rule");
  };
  const res = ev(tree);
  return isArr(res) ? asBool(res, n) : new Array(n).fill(Boolean(toNum(res)));
}

let _synthetic = null;
export function validate(expr, params = {}) {
  if (!_synthetic) {
    const t = [...Array(300).keys()];
    _synthetic = { time: t.map((x) => x * 3600), open: t.map((x) => 100 + Math.sin(x / 7)), high: t.map((x) => 101 + Math.sin(x / 7)),
      low: t.map((x) => 99 + Math.sin(x / 7)), close: t.map((x) => 100 + Math.sin(x / 7 + 0.3)), volume: t.map(() => 1000) };
  }
  try { evaluate(expr, _synthetic, params); return null; }
  catch (e) { return e instanceof RuleError ? e.message : `Could not evaluate rule '${expr}': ${e.message}`; }
}

// ---------------------------------------------------------------- strategies
// both | long | short (a strategy saved before the Trade switch existed has only allow_short)
export const directionOf = (s) => (["both", "long", "short"].includes(s.direction) ? s.direction : s.allow_short === false ? "long" : "both");
// True where the bar range (ATR 14) is more than twice its own median over the last 100 bars.
export function wildBars(f) {
  const a = ind.atr(f, 14), usual = roll(a, 100, 20, median);
  return a.map((v, i) => isNum(v) && isNum(usual[i]) && v > 2 * usual[i]);
}
// Drop every trade that would have opened on a wild bar; trades already open are left alone.
export function skipWildEntries(raw, wild) {
  const out = new Array(raw.length).fill(0);
  let skipping = false, prev = 0;
  for (let i = 0; i < raw.length; i++) {
    const sg = Math.sign(raw[i]);
    if (sg !== prev) skipping = sg !== 0 && wild[i];
    out[i] = skipping ? 0 : raw[i];
    prev = sg;
  }
  return out;
}
function ruleTarget(s, f, p) {
  const n = f.close.length, none = new Array(n).fill(false), dir = directionOf(s);
  const le = s.long_entry && dir !== "short" ? evaluate(s.long_entry, f, p) : none, lx = s.long_exit ? evaluate(s.long_exit, f, p) : none;
  const se = s.short_entry && dir !== "long" ? evaluate(s.short_entry, f, p) : none, sx = s.short_exit ? evaluate(s.short_exit, f, p) : none;
  const pos = new Array(n).fill(0);
  let cur = 0;
  for (let i = 0; i < n; i++) {
    if (cur > 0 && (lx[i] || se[i])) cur = 0;
    else if (cur < 0 && (sx[i] || le[i])) cur = 0;
    if (cur === 0) { if (le[i]) cur = 1; else if (se[i]) cur = -1; }
    pos[i] = cur;
  }
  return pos;
}
const BUILTINS = {
  tsmom(f, p) {
    const c = f.close, looks = [p.look_short, p.look_mid, p.look_long].map(Math.trunc);
    const sig = c.map((v, i) => looks.reduce((t, k) => t + (i >= k ? sign(v / c[i - k] - 1) : NaN), 0) / looks.length);
    const vol = ind.realizedVol(c, Math.trunc(p.vol_window)), tv = roll(vol, 250, 20, median), mx = Math.max(...looks);
    return c.map((_, i) => (i >= mx ? sig[i] * Math.min(tv[i] / vol[i], 1) : 0)).map((v, i) => (Number.isNaN(tv[i] / vol[i]) && i >= mx ? NaN : v));
  },
  reversal: (f, p) => ruleTarget({ long_entry: "close > sma({trend}) and rsi({rsi_len}) < {entry_low}", long_exit: "close > sma({exit_ma})",
    short_entry: "close < sma({trend}) and rsi({rsi_len}) > 100 - {entry_low}", short_exit: "close < sma({exit_ma})" }, f, p),
  breakout: (f, p) => ruleTarget({ long_entry: "close > highest(high, {entry})", long_exit: "close < lowest(low, {exit})",
    short_entry: "close < lowest(low, {entry})", short_exit: "close > highest(high, {exit})" }, f, p),
};
// Target position per bar in [-1, 1] (Strategy.target in the backend).
export function target(s, f, params = null) {
  const p = { ...s.params, ...(params || {}) };
  let out = s.kind === "builtin" ? BUILTINS[s.builtin](f, p) : ruleTarget(s, f, p);
  const dir = directionOf(s);
  if (dir === "long") out = out.map((v) => Math.max(v, 0));
  else if (dir === "short") out = out.map((v) => Math.min(v, 0));
  out = out.map((v) => (Number.isNaN(v) ? 0 : Math.max(-1, Math.min(1, v))));
  return s.vol_guard ? skipWildEntries(out, wildBars(f)) : out;
}
// Mirrors new_rule_strategy() in the backend: a full strategy record from a spec the form or the chat sends.
export function strategyFromSpec(name, sp, source, userText = "", id = "u_" + Math.random().toString(16).slice(2, 10)) {
  const builtin = Object.keys(BUILTINS).includes(sp.builtin) ? sp.builtin : null;
  const direction = ["both", "long", "short"].includes(sp.direction) ? sp.direction : sp.allow_short === false ? "long" : "both";
  return { id, name: name || "My strategy", description: sp.description || "", kind: builtin ? "builtin" : "rules", params: { ...(sp.params || {}) }, param_space: { ...(sp.param_space || {}) },
    builtin, long_entry: sp.long_entry || "", long_exit: sp.long_exit || "", short_entry: sp.short_entry || "", short_exit: sp.short_exit || "",
    allow_short: direction !== "long", stop_atr: sp.stop_atr === undefined ? 2.0 : sp.stop_atr, take_profit_r: sp.take_profit_r ?? null,
    source, citation: builtin ? sp.citation || "" : "", user_text: userText, last_backtest: null, direction,
    type: String(sp.type || "").slice(0, 80), market: String(sp.market || "").slice(0, 20), tf: String(sp.tf || "").slice(0, 4),
    vol_guard: !!sp.vol_guard, cooldown: sp.cooldown !== false };
}
const LOGIC = ["kind", "builtin", "long_entry", "long_exit", "short_entry", "short_exit", "params", "direction", "stop_atr", "take_profit_r", "vol_guard", "cooldown"];
export const sameLogic = (a, b) => LOGIC.every((k) => JSON.stringify(a[k] ?? null) === JSON.stringify(b[k] ?? null));

// ---------------------------------------------------------------- warnings about a test (backend/diagnose.py)
export function splitAnd(expr) {
  const parts = [], re = /[()]|\band\b|\bor\b/g;
  let depth = 0, last = 0, m;
  while ((m = re.exec(expr))) {
    if (m[0] === "(") depth++;
    else if (m[0] === ")") depth--;
    else if (depth === 0) {
      if (m[0] === "or") return [expr.trim()];
      parts.push(expr.slice(last, m.index).trim());
      last = m.index + m[0].length;
    }
  }
  parts.push(expr.slice(last).trim());
  return parts.filter(Boolean);
}
const shown = (expr, p) => normalise(expr).replace(/\{(\w+)\}/g, (all, k) => (typeof p[k] === "number" ? String(p[k]) : all));
export function diagnose(s, f, params, start, trades) {
  const p = { ...s.params, ...(params || {}) }, bars = f.close.length - start, out = [], dir = directionOf(s);
  const count = (expr) => evaluate(expr, f, p).slice(start).filter(Boolean).length;
  if (s.kind !== "builtin") {
    if (dir === "short" && !s.short_entry) out.push({ kind: "no_side", side: "short", text: "Trade is set to Short only, but this strategy has no short entry rule, so it can never trade." });
    if (dir === "long" && !s.long_entry) out.push({ kind: "no_side", side: "long", text: "Trade is set to Long only, but this strategy has no long entry rule, so it can never trade." });
    for (const [side, expr] of [["long", s.long_entry], ["short", s.short_entry]]) {
      if (!expr || dir === (side === "long" ? "short" : "long")) continue;
      if (count(expr)) continue;
      const pieces = splitAnd(normalise(expr));
      if (pieces.length > 1) {
        const counts = pieces.map((x) => ({ rule: shown(x, p), bars: count(x) }));
        const each = counts.map((c) => `${c.rule} on ${c.bars} bars`).join("; ");
        if (counts.every((c) => c.bars)) out.push({ kind: "contradiction", side, bars, parts: counts,
          text: `The ${side} entry was never true in these ${bars} bars. Each condition does happen on its own (${each}), but never on the same bar: the conditions contradict each other or are too strict together.` });
        else out.push({ kind: "never", side, bars, parts: counts,
          text: `The ${side} entry was never true in these ${bars} bars, because this never happened: ${counts.filter((c) => !c.bars).map((c) => c.rule).join(", ")}. (The rest: ${each}.)` });
      } else out.push({ kind: "never", side, bars, parts: [{ rule: shown(expr, p), bars: 0 }], text: `The ${side} entry (${shown(expr, p)}) was never true in these ${bars} bars.` });
    }
  }
  if (trades === 0 && !out.length) out.push({ kind: "no_trades", bars, text: `No trades in these ${bars} bars, so there is nothing to measure. Try a longer period, another market, or looser settings.` });
  else if (trades > 0 && trades < 5) out.push({ kind: "few_trades", bars, text: `Only ${trades} trade${trades !== 1 ? "s" : ""} in this test. That is too few to judge the strategy: try a longer period.` });
  return out;
}
// Index of the first bar inside the last `days` days (0 = all the history).
export function windowStart(f, days) {
  const t = f.time, n = t.length;
  if (!days || days <= 0 || !n) return 0;
  const cut = t[n - 1] - days * 86400;
  let i = 0;
  while (i < n && t[i] < cut) i++;
  return i;
}
export function validateStrategy(s) {
  const errs = [];
  if (s.kind !== "builtin") {
    for (const nm of ["long_entry", "long_exit", "short_entry", "short_exit"]) {
      if (s[nm]) { const msg = validate(s[nm], s.params || {}); if (msg) errs.push(`${nm}: ${msg}`); }
    }
    if (!s.long_entry && !s.short_entry) errs.push("A strategy needs at least a long entry or a short entry rule.");
  }
  return errs;
}

// ---------------------------------------------------------------- costs (backend/costs.py)
const SLIPPAGE = { equities: 0.0003, commodities: 0.0002, forex: 0.0001 };
export function costRate(assetClass, tf, side) {
  const slip = SLIPPAGE[assetClass] ?? 0.0002;
  if (assetClass === "equities") {
    const exch = 0.0000297, sebi = 0.000001;
    const [brokerage, stt, stamp] = tf === "1d" || tf === "1w" ? [0, 0.001, side === "buy" ? 0.00015 : 0] : [0.0003, side === "sell" ? 0.00025 : 0, side === "buy" ? 0.00003 : 0];
    return brokerage + stt + stamp + exch + sebi + 0.18 * (brokerage + exch + sebi) + slip;
  }
  if (assetClass === "commodities") {
    const brokerage = 0.0003, exch = 0.000021, sebi = 0.000001;
    return brokerage + exch + sebi + (side === "sell" ? 0.0001 : 0) + (side === "buy" ? 0.00002 : 0) + 0.18 * (brokerage + exch + sebi) + slip;
  }
  const brokerage = 0.0003, exch = 0.0000035, sebi = 0.000001;
  return brokerage + exch + sebi + (side === "buy" ? 0.000001 : 0) + 0.18 * (brokerage + exch + sebi) + slip;
}
export const roundTripBps = (ac, tf) => (costRate(ac, tf, "buy") + costRate(ac, tf, "sell")) * 1e4;

// ---------------------------------------------------------------- backtester (backend/backtest.py)
export function periodsPerYear(tf, assetClass) {
  if (tf === "1d") return 252;
  if (tf === "1w") return 52;
  const hours = { equities: 6.25, commodities: 23, forex: 24 }[assetClass];
  const step = { "1m": 60, "3m": 180, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400 }[tf];
  const perDay = (hours * 3600) / step;
  return 252 * (step > 3600 ? Math.ceil(perDay) : perDay);   // 4-hour bars restart each session
}
const r4 = (v) => (typeof v === "number" ? (Number.isFinite(v) ? Math.round(v * 1e4) / 1e4 : null) : v);

export function metrics(eq, trades, ppy, costsPaid = 0, turnover = 0) {
  if (eq.length < 2) return { bars: eq.length };
  const r = eq.slice(1).map((v, i) => v / eq[i] - 1).filter((x) => !Number.isNaN(x));
  const years = eq.length / ppy, first = eq[0], last = eq[eq.length - 1];
  const sd = std(r), neg = r.filter((x) => x < 0), dn = std(neg);
  let peak = -Infinity, dd = 0;
  for (const v of eq) { peak = Math.max(peak, v); dd = Math.min(dd, v / peak - 1); }
  const wins = trades.filter((t) => t.return_pct > 0);
  const out = {
    total_return_pct: (last / first - 1) * 100, cagr_pct: years > 0 && last > 0 ? (Math.pow(last / first, 1 / years) - 1) * 100 : NaN,
    sharpe: sd > 0 ? (mean(r) / sd) * Math.sqrt(ppy) : 0, sortino: dn > 0 ? (mean(r) / dn) * Math.sqrt(ppy) : 0,
    max_drawdown_pct: dd * 100, volatility_pct: sd * Math.sqrt(ppy) * 100, trades: trades.length,
    win_rate_pct: trades.length ? (wins.length / trades.length) * 100 : 0, avg_trade_pct: trades.length ? mean(trades.map((t) => t.return_pct)) : 0,
    cost_bps_of_turnover: turnover ? (costsPaid / turnover) * 1e4 : 0, costs_pct_of_capital: costsPaid * 100, bars: eq.length, years,
  };
  for (const k of Object.keys(out)) if (k !== "trades" && k !== "bars") out[k] = r4(out[k]);
  return out;
}

// Signals at bar close, fills at the next bar's open, intrabar ATR stop and take-profit, costs per side.
export function run(f, strategy, assetClass, tf, { params = null, start = 0, end = null, tgt = null } = {}) {
  const N = f.close.length;
  end = end == null ? N : end;
  tgt = tgt || target(strategy, f, params);
  const { open: o, high: h, low: l, close: c, time: t } = f, a = ind.atr(f, 14);
  const buyC = costRate(assetClass, tf, "buy"), sellC = costRate(assetClass, tf, "sell");
  let units = 0, cash = 1, entryPx = null, stop = null, tp = null, entryT = null, blocked = 0, costsPaid = 0, turnover = 0, i = 0;
  const cooldown = strategy.cooldown !== false;      // after a stop-out, wait for the signal to reset
  const curve = [], trades = [], s0 = Math.max(start, 1);
  const tradeTo = (targetUnits, px, ts, reason) => {
    const delta = targetUnits - units;
    if (Math.abs(delta) < 1e-12) return;
    const notional = Math.abs(delta) * px, fee = notional * (delta > 0 ? buyC : sellC);
    cash -= delta * px + fee; costsPaid += fee; turnover += notional;
    if (units !== 0 && (targetUnits === 0 || Math.sign(targetUnits) !== Math.sign(units))) {
      trades.push({ side: units > 0 ? "long" : "short", entry_time: entryT, exit_time: ts, entry: entryPx, exit: px,
        return_pct: (px / entryPx - 1) * (units > 0 ? 1 : -1) * 100, reason });
      entryPx = stop = tp = null;
    }
    if (targetUnits !== 0 && (units === 0 || Math.sign(targetUnits) !== Math.sign(units))) {
      entryPx = px; entryT = ts;
      if (strategy.stop_atr && !Number.isNaN(a[i - 1])) {
        const dist = strategy.stop_atr * a[i - 1];
        stop = targetUnits > 0 ? px - dist : px + dist;
        if (strategy.take_profit_r) tp = px + strategy.take_profit_r * dist * (targetUnits > 0 ? 1 : -1);
      }
    }
    units = targetUnits;
  };
  for (i = s0; i < end; i++) {
    const eqOpen = cash + units * o[i];
    let want = tgt[i - 1];
    if (blocked && Math.sign(want) !== blocked) blocked = 0;
    if (blocked) want = 0;
    const wantUnits = (want * Math.max(eqOpen, 0)) / o[i], curW = eqOpen > 0 ? (units * o[i]) / eqOpen : 0;
    if (Math.abs(want - curW) > 0.1 || (want === 0 && units !== 0) || Math.sign(want) !== Math.sign(curW)) tradeTo(wantUnits, o[i], t[i], "signal");
    if (units !== 0 && stop !== null) {
      if (units > 0 && l[i] <= stop) { tradeTo(0, Math.min(o[i], stop), t[i], "stop"); blocked = cooldown ? 1 : 0; }
      else if (units < 0 && h[i] >= stop) { tradeTo(0, Math.max(o[i], stop), t[i], "stop"); blocked = cooldown ? -1 : 0; }
    }
    if (units !== 0 && tp !== null) {
      if (units > 0 && h[i] >= tp) tradeTo(0, Math.max(o[i], tp), t[i], "target");
      else if (units < 0 && l[i] <= tp) tradeTo(0, Math.min(o[i], tp), t[i], "target");
    }
    curve.push([t[i], cash + units * c[i]]);
  }
  if (units !== 0 && end - 1 >= s0) {
    i = end - 1;
    tradeTo(0, c[end - 1], t[end - 1], "end");
    curve[curve.length - 1] = [t[end - 1], cash];
  }
  const m = metrics(curve.map((x) => x[1]), trades, periodsPerYear(tf, assetClass), costsPaid, turnover);
  const step = Math.max(1, Math.floor(curve.length / 400));
  return { metrics: m, equity: curve.filter((_, k) => k % step === 0).map(([time, v]) => ({ time, value: Math.round(v * 1e6) / 1e6 })), trades: trades.slice(-200) };
}

export function buyAndHold(f, assetClass, tf, start = 0, end = null) {
  return run(f, { stop_atr: null }, assetClass, tf, { start, end, tgt: new Array(f.close.length).fill(1) });
}
const split = (n, train = 0.6, valid = 0.2) => { const a = Math.floor(n * train), b = Math.floor(n * (train + valid)); return { train: [0, a], valid: [a, b], test: [b, n] }; };

// ---------------------------------------------------------------- tuner (backend/tuner.py)
function rng(seed) { let s = seed >>> 0; return () => { s = (s + 0x6d2b79f5) >>> 0; let x = Math.imul(s ^ (s >>> 15), 1 | s); x = (x + Math.imul(x ^ (x >>> 7), 61 | x)) ^ x; return ((x ^ (x >>> 14)) >>> 0) / 4294967296; }; }
function sample(space, rnd) {
  const out = {};
  for (const [k, [lo, hi, step]] of Object.entries(space)) {
    const n = Math.round((hi - lo) / step), v = lo + step * Math.floor(rnd() * (n + 1));
    out[k] = Number.isInteger(step) && Number.isInteger(lo) ? Math.round(v) : Math.round(v * 1e4) / 1e4;
  }
  return out;
}
const score = (m) => (!m || (m.trades || 0) < 3 ? -9 : m.sharpe || 0);

export function fitWindow(f, s, ac, tf, start, end, trials = 30, seed = 7) {
  const rnd = rng(seed);
  let best = [score(run(f, s, ac, tf, { start, end }).metrics), s.params];
  for (let k = 0; k < trials; k++) {
    const p = { ...s.params, ...sample(s.param_space || {}, rnd) }, sc = score(run(f, s, ac, tf, { params: p, start, end }).metrics);
    if (sc > best[0]) best = [sc, p];
  }
  return { best_params: best[1], train_sharpe: best[0] };
}

// Fit on the training window, choose on validation (preferring settings near the original), test once.
export function tune(f, s, ac, tf, trials = 40, seed = 7) {
  const sp = split(f.close.length), [tr0, tr1] = sp.train, [va0, va1] = sp.valid, [te0, te1] = sp.test, rnd = rng(seed);
  const cands = [{ ...s.params }];
  for (let k = 0; k < trials; k++) cands.push({ ...s.params, ...sample(s.param_space || {}, rnd) });
  const scored = cands.map((p) => { const tr = run(f, s, ac, tf, { params: p, start: tr0, end: tr1 }).metrics; return [score(tr), p, tr]; });
  scored.sort((x, y) => y[0] - x[0]);
  const val = scored.slice(0, 8).map(([sTr, p, tr]) => { const va = run(f, s, ac, tf, { params: p, start: va0, end: va1 }).metrics; return [score(va), sTr, p, tr, va]; });
  const bestV = Math.max(...val.map((v) => v[0]));
  const dist = (p) => Object.keys(s.param_space || {}).filter((k) => k in p).reduce((t, k) => t + Math.abs(p[k] - s.params[k]) / (Math.abs(s.params[k]) + 1e-9), 0);
  const chosen = val.filter((v) => v[0] >= bestV - 0.05).reduce((a, b) => (dist(b[2]) < dist(a[2]) ? b : a));
  const p = chosen[2], test = run(f, s, ac, tf, { params: p, start: te0, end: te1 });
  const windows = {};
  for (const [k, [a, b]] of Object.entries(sp)) windows[k] = [f.time[a], f.time[Math.max(b - 1, a)]];
  return { best_params: p, original_params: s.params, trials: cands.length, train: chosen[3], validation: chosen[4], test: test.metrics, test_equity: test.equity,
    test_with_original_params: run(f, s, ac, tf, { start: te0, end: te1 }).metrics, test_buy_and_hold: buyAndHold(f, ac, tf, te0, te1).metrics, windows };
}

export function walkForward(f, s, ac, tf, { trainBars = 250, testBars = 63, trials = 0 } = {}) {
  const N = f.close.length, pieces = [];
  let i = Math.max(trainBars, 200), params = s.params;
  while (i + 5 < N) {
    params = trials ? fitWindow(f, s, ac, tf, i - trainBars, i, trials).best_params : s.params;
    pieces.push(run(f, s, ac, tf, { params, start: i, end: Math.min(i + testBars, N) }));
    i += testBars;
  }
  if (!pieces.length) return { windows: 0 };
  const chained = [];
  let level = 1;
  for (const pc of pieces) {
    const base = pc.equity.length ? pc.equity[0].value : 1;
    for (const pt of pc.equity) chained.push({ time: pt.time, value: (level * pt.value) / base });
    if (chained.length) level = chained[chained.length - 1].value;
  }
  const step = Math.max(1, Math.floor(chained.length / 400));
  return { windows: pieces.length, metrics: metrics(chained.map((x) => x.value), pieces.flatMap((x) => x.trades), periodsPerYear(tf, ac)),
    equity: chained.filter((_, k) => k % step === 0), params };
}
