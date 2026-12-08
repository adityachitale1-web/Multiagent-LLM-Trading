// Compares preview/engine.js with the Python results written by preview/verify.py.
import { readFileSync } from "node:fs";
import * as E from "./engine.js";
import { parseOffline } from "./words.js";

const data = JSON.parse(readFileSync(process.argv[2], "utf8"));
let fails = 0, checks = 0;
const close = (a, b, tol = 1e-6) => (a == null && b == null) || (typeof a === "number" && typeof b === "number" && Math.abs(a - b) <= tol * Math.max(1, Math.abs(a), Math.abs(b)));
const check = (label, ok, detail = "") => { checks++; if (!ok) { fails++; if (fails <= 40) console.log("FAIL", label, detail); } };
const sameMetrics = (label, js, py) => {
  for (const k of Object.keys(py || {})) check(`${label}.${k}`, close(js?.[k], py[k], 2e-3), `js=${js?.[k]} py=${py[k]}`);
};

check("function names", JSON.stringify(E.FUNCTION_NAMES) === JSON.stringify(data.functions), `${E.FUNCTION_NAMES} vs ${data.functions}`);
for (const { rule, error } of data.bad_rules) {
  const msg = E.validate(rule, {});
  check(`bad rule rejected: ${rule}`, !!msg === !!error, `js=${msg} py=${error}`);
}
for (const { text, spec } of data.descriptions) {       // the keyword reader, word for word
  const js = parseOffline(text, data.templates, data.markets);
  for (const k of ["name", "long_entry", "long_exit", "short_entry", "short_exit", "allow_short", "stop_atr", "take_profit_r", "explanation", "description", "type", "direction", "market", "tf", "not_used"])
    check(`keyword reader ${k}: ${text.slice(0, 40)}`, JSON.stringify(js[k] ?? null) === JSON.stringify(spec[k] ?? null), `js=${JSON.stringify(js[k])} py=${JSON.stringify(spec[k])}`);
  check(`keyword reader params: ${text.slice(0, 40)}`, JSON.stringify(js.params) === JSON.stringify(spec.params) && JSON.stringify(js.param_space) === JSON.stringify(spec.param_space), `js=${JSON.stringify(js.params)} py=${JSON.stringify(spec.params)}`);
}
for (const c of data.cases) {
  const f = c.frame, tag = `${c.market} ${c.tf}`;
  const snap = E.snapshot(f);
  for (const k of Object.keys(c.snapshot)) check(`${tag} snapshot.${k}`, close(snap[k], c.snapshot[k], 1e-6), `js=${snap[k]} py=${c.snapshot[k]}`);
  sameMetrics(`${tag} buy&hold`, E.buyAndHold(f, c.asset_class, c.tf).metrics, c.buy_hold);
  for (const s of c.strategies) {
    const st = s.strategy, name = `${tag} ${st.name}`;
    check(`${name} validates`, E.validateStrategy(st).length === 0, E.validateStrategy(st).join("; "));
    const tgt = E.target(st, f);
    let bad = -1;
    for (let i = 0; i < tgt.length; i++) if (!close(tgt[i], s.target[i], 1e-6)) { bad = i; break; }
    check(`${name} target`, bad < 0, `first difference at bar ${bad}: js=${tgt[bad]} py=${s.target[bad]}`);
    const res = E.run(f, st, c.asset_class, c.tf);
    sameMetrics(`${name} metrics`, res.metrics, s.metrics);
    check(`${name} trades`, res.trades.length === Math.min(s.trades, 200), `js=${res.trades.length} py=${s.trades}`);
    // warnings: same kinds, same bar counts per condition (the wording shows numbers a little differently: 2.0 and 2)
    const warn = E.diagnose(st, f, null, 0, res.metrics.trades), slim = (w) => JSON.stringify(w.map((x) => [x.kind, x.side ?? null, x.bars ?? null, (x.parts || []).map((q) => q.bars)]));
    check(`${name} warnings`, slim(warn) === slim(s.warnings), `js=${slim(warn)} py=${slim(s.warnings)}`);
    const w0 = E.windowStart(f, c.tf !== "1d" ? 5 : 365);
    check(`${name} recent window start`, w0 === s.recent.start, `js=${w0} py=${s.recent.start}`);
    const recent = E.run(f, st, c.asset_class, c.tf, { start: w0 });
    sameMetrics(`${name} recent window`, recent.metrics, s.recent.metrics);
    check(`${name} recent warnings`, JSON.stringify(E.diagnose(st, f, null, w0, recent.metrics.trades ?? 0).map((x) => x.kind)) === JSON.stringify(s.recent.warnings), `py=${s.recent.warnings}`);
    const n = f.close.length, a = Math.floor(n * 0.8);
    sameMetrics(`${name} test window`, E.run(f, st, c.asset_class, c.tf, { start: a, end: n }).metrics, s.test_metrics);
    const wf = E.walkForward(f, st, c.asset_class, c.tf);
    check(`${name} walk-forward windows`, wf.windows === s.wf.windows, `js=${wf.windows} py=${s.wf.windows}`);
    sameMetrics(`${name} walk-forward`, wf.metrics, s.wf.metrics);
  }
  // the tuner draws different random settings than numpy, so only check that it runs and is sane
  const t = E.tune(f, c.strategies[2].strategy, c.asset_class, c.tf, 10);
  check(`${tag} tune runs`, t.best_params && typeof t.test.sharpe === "number" && t.trials === 11);
}
console.log(fails ? `${fails} of ${checks} checks FAILED` : `all ${checks} checks passed: engine.js matches the Python backend`);
process.exit(fails ? 1 : 0);
