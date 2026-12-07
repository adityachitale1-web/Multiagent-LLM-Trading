import { api, $, $$, inr, onLive } from "./ui.js";
import { renderTrade } from "./trade.js";
import { renderDesk } from "./desk.js";
import { renderStrategies } from "./strategies.js";
import { renderResults } from "./results.js";

export const state = { markets: [], byId: {}, status: {} };

const routes = { trade: renderTrade, desk: renderDesk, strategies: renderStrategies, results: renderResults };
let cleanup = null;

async function route() {
  const [, name = "trade", arg] = location.hash.split("/");
  $$(".nav a").forEach((a) => a.classList.toggle("active", a.dataset.r === name));
  if (cleanup) { try { cleanup(); } catch (e) { console.error(e); } cleanup = null; }
  const view = $("#view");
  view.innerHTML = "";
  cleanup = (await (routes[name] || renderTrade)(view, arg)) || null;
}

async function refreshHeader() {
  try {
    const s = await api("/api/status");
    state.status = s;
    const chip = $("#chip-brain span");
    chip.textContent = s.agent_brain === s.cos_brain ? s.agent_brain : `Agents: ${s.agent_brain} · COS: ${s.cos_brain}`;
    const acct = await api("/api/account/manual");
    $("#top-balance").textContent = inr(acct.equity);
  } catch (e) { console.warn(e); }
}

onLive((ev) => {
  if (ev.type === "ticks" && ev.quotes.length) {
    const demo = ev.quotes.some((q) => q.source === "demo");
    const chip = $("#chip-data");
    chip.classList.toggle("demo", demo);
    chip.querySelector("span:last-child").textContent = demo ? "DEMO DATA (Yahoo unreachable)" : "LIVE · Yahoo Finance";
  }
});

(async function init() {
  const m = await api("/api/markets");
  state.markets = m.markets;
  state.timeframes = m.timeframes;
  m.markets.forEach((x) => (state.byId[x.id] = x));
  window.addEventListener("hashchange", route);
  await refreshHeader();
  setInterval(refreshHeader, 15000);
  route();
})();
