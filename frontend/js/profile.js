// Who is using the dashboard: a retail trader or an institutional player, and what that unlocks.
// The kind is picked at sign-up and kept on the account; with sign-in off it is picked on the Setup tab.
// GET /api/profile answers with the account's kind when there is one (locked: true), so this file
// does not need to know how sign-in works. The goals-quiz answers and the plan are saved with it.
import { api } from "./ui.js";

// To add a third kind: add it here and to KINDS in backend/profile.py.
export const PROFILES = {
  retail: {
    label: "Retail trader", short: "Retail", icon: "🧑‍💻", color: "#22c79a", home: "trade",
    blurb: "You trade your own money. Navtark gives you clear buy, sell or hold signals with the reasons in plain English, and keeps the risk settings simple.",
    features: ["signals", "words"],
    limits: { leverage: { equities: 1, commodities: 3, forex: 5 }, markets: 6, max_open: 4 },
  },
  institutional: {
    label: "Institutional player", short: "Institutional", icon: "🏦", color: "#6c7bff", home: "desk",
    blurb: "You run money for a fund, a firm or clients. You get both desks, portfolio-level risk limits, the decision graph as an audit trail, and strategy tuning with walk-forward tests.",
    features: ["signals", "words", "algo_desk", "decision_graph", "portfolio_limits", "tuning", "all_markets"],
    limits: null,
  },
};

// What each feature is, for the Setup tab's comparison table.
export const FEATURES = [
  ["signals", "Hybrid desk signals", "COS's buy, sell or hold call on every bar, with each agent's reasons"],
  ["words", "Strategies in your own words", "Describe a strategy, Claude writes the rules, test it on past data"],
  ["algo_desk", "Algorithmic desk", "A second desk that trades the algorithms alone, to compare against the hybrid desk"],
  ["portfolio_limits", "Portfolio risk limits", "Daily loss limit, max open positions and leverage per asset class"],
  ["decision_graph", "Decision graph (audit trail)", "The LangGraph route every decision took, agent by agent"],
  ["tuning", "Strategy tuning and walk-forward", "Let the AI fit a strategy's settings and check them out of sample"],
  ["all_markets", "Every market on one desk", "Retail desks watch up to 6 markets"],
];

let cur = { kind: null, locked: false, profile: null, user: "local" };
const subs = new Set();

export const profile = () => cur;
export const kind = () => cur.kind;
export const info = () => PROFILES[cur.kind] || null;
// Before a kind is chosen everything stays on, so the app behaves as it always did.
export const can = (feature) => !cur.kind || PROFILES[cur.kind].features.includes(feature);
export const onProfile = (fn) => { subs.add(fn); return () => subs.delete(fn); };
const changed = () => subs.forEach((fn) => { try { fn(cur); } catch (e) { console.error(e); } });

export async function loadProfile() {
  try { cur = await api("/api/profile"); } catch (e) { console.warn("profile", e); }
  changed();
  return cur;
}

export async function saveProfile(rec) {
  cur = await api("/api/profile", { method: "PUT", body: rec });
  changed();
  return cur;
}
