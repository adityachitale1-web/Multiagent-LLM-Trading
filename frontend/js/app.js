import { api, $, $$, inr, onLive } from "./ui.js";
import { renderTrade } from "./trade.js";
import { renderDesk } from "./desk.js";
import { renderStrategies } from "./strategies.js";
import { renderResults } from "./results.js";
import { mountChat } from "./chat.js";

export const state = { markets: [], byId: {}, status: {} };

const routes = { trade: renderTrade, desk: renderDesk, strategies: renderStrategies, results: renderResults };
let cleanup = null;

async function route() {
  const [name = "trade", arg] = location.hash.replace(/^#\/?/, "").split("/").map((x) => x || undefined);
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
    drawDataChip(s);
    const chip = $("#chip-brain span");
    chip.textContent = s.agent_brain === s.cos_brain ? s.agent_brain : `Agents: ${s.agent_brain} · COS: ${s.cos_brain}`;
    const acct = await api("/api/account/manual");
    $("#top-balance").textContent = inr(acct.equity);
  } catch (e) { console.warn(e); }
}

// Data chip: live Upstox prices, or demo data with a way to connect.
function drawDataChip(s) {
  const chip = $("#chip-data"), up = s.upstox || {};
  const live = s.live;
  chip.classList.toggle("demo", !live);
  chip.style.cursor = live ? "default" : "pointer";
  chip.querySelector("span:last-child").textContent = live
    ? `LIVE · Upstox ${up.streaming ? "stream" : "polling"}`
    : s.preview ? "DEMO DATA · preview" : s.data_source === "demo" ? "DEMO DATA" : up.configured ? "DEMO DATA · Connect Upstox" : "DEMO DATA · add Upstox keys";
  chip.title = s.preview ? "Recorded demo prices. The app on your computer uses live Upstox data." : live ? `Logged in to Upstox until ${new Date(up.expires_at * 1000).toLocaleString()}` + (up.last_error ? `\nLast error: ${up.last_error}` : "")
    : up.configured ? "Click to log in to Upstox (needed once a day)" : "Put UPSTOX_API_KEY and UPSTOX_API_SECRET in .env, restart, then click here";
  chip.onclick = () => { if (!live && up.configured && s.data_source !== "demo") location.href = "/api/upstox/login"; };
}

(async function init() {
  const m = await api("/api/markets");
  state.markets = m.markets;
  state.timeframes = m.timeframes;
  m.markets.forEach((x) => (state.byId[x.id] = x));
  window.addEventListener("hashchange", route);
  mountChat();
  await refreshHeader();
  setInterval(refreshHeader, 15000);
  route();
})();
