import { api, $, $$, inr, onLive, toast, brokerLogin } from "./ui.js";
import { renderTrade } from "./trade.js";
import { renderDesk } from "./desk.js";
import { renderStrategies } from "./strategies.js";
import { renderResults } from "./results.js";
import { mountChat } from "./chat.js";
import { renderSignIn, renderChooseProfile, mountUserMenu, renderAdmin } from "./auth.js";
import { renderSetup } from "./setup.js";
import { loadProfile, onProfile, profile, info as profileInfo, kind as profileKind } from "./profile.js";

// state.user: the signed-in user {id, name, email, role: "admin"|"trader", provider, profile: "retail"|"institutional"|null}.
// It is also sent as the "navtark:user" window event once known (backend/auth.py has the details).
export const state = { markets: [], byId: {}, status: {}, user: null };
export const isAdmin = () => state.user?.role === "admin";

const routes = { setup: renderSetup, trade: renderTrade, desk: renderDesk, strategies: renderStrategies, results: renderResults,
  admin: (view) => (isAdmin() ? renderAdmin(view) : renderTrade(view)) };
let cleanup = null;

// Oversight: traceability, guardrails and execution controls (loaded when first opened)
routes.oversight = (view, arg) => import("./oversight.js").then((m) => m.renderOversight(view, arg));

async function route() {
  // no page named: a user who has not taken the goals quiz starts on Setup, others on their profile's home page
  const quizDone = Object.keys(profile().profile?.answers || {}).length > 0;
  const [name = profileKind() && quizDone ? profileInfo().home : "setup", arg] = location.hash.replace(/^#\/?/, "").split("/").map((x) => x || undefined);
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

// Data chip: live prices from Kite or Upstox, or demo data with a way to connect.
const PROVIDERS = { kite: "Kite", upstox: "Upstox" };
function drawDataChip(s) {
  const chip = $("#chip-data"), live = s.live;
  const cur = s[s.provider] || {};                                   // the provider prices come from now
  // when not live: the one to log in to (Kite first, then Upstox)
  const next = ["kite", "upstox"].find((k) => s[k] && s[k].configured && (s.data_source === "auto" || s.data_source === k));
  const onDemo = Object.keys(s.data_errors || {}).length;
  chip.classList.toggle("demo", !live);
  chip.style.cursor = live || !next ? "default" : "pointer";
  chip.querySelector("span:last-child").textContent = live
    ? `LIVE · ${PROVIDERS[s.provider] || s.provider} ${cur.streaming ? "stream" : "polling"}` + (onDemo ? ` · ${onDemo} on demo` : "")
    : s.preview ? "DEMO DATA · preview" : s.data_source === "demo" ? "DEMO DATA" : next ? `DEMO DATA · Connect ${PROVIDERS[next]}` : "DEMO DATA · add Kite keys";
  const err = (x) => (x && x.last_error ? `\nLast error: ${x.last_error}` : "");
  chip.title = s.preview ? "Recorded demo prices. The app on your computer uses live Kite or Upstox data."
    : live ? `Logged in to ${PROVIDERS[s.provider]} until ${new Date(cur.expires_at * 1000).toLocaleString()}` + err(cur)
      + (onDemo ? `\nNo live data for: ${Object.keys(s.data_errors).join(", ")}` : "")
    : next ? `Click to log in to ${PROVIDERS[next]} (needed once a day)` + err(s[next])
    : "Run python connect_kite.py (or put KITE_API_KEY and KITE_API_SECRET in .env), restart, then click here";
  if (!live && next && !isAdmin()) { chip.style.cursor = "default"; chip.title = "Live prices are connected by an admin (Aditya, Geetanjali or Karan)."; }
  chip.onclick = () => { if (!live && next && s.data_source !== "demo" && isAdmin()) brokerLogin(next).catch((e) => toast(e.message, true)); };
}

async function signIn() {
  const me = await api("/api/auth/me");
  const error = new URLSearchParams(location.search).get("login_error") || "";
  if (error) history.replaceState(null, "", location.pathname + location.hash);
  if (me.auth.enabled && !me.user) { renderSignIn(me.auth, error); return null; }
  if (me.auth.enabled && !me.user.profile) { renderChooseProfile(me.user); return null; }
  state.user = me.user;
  mountUserMenu(me.user, me.auth.enabled);
  window.dispatchEvent(new CustomEvent("navtark:user", { detail: me.user }));
  return me.user;
}

// Profile chip: retail or institutional, with a link to the Setup tab.
function drawProfileChip() {
  const chip = $("#chip-profile"), x = profileInfo();
  chip.hidden = false;
  chip.textContent = x ? `${x.icon} ${x.short}` : "⚙️ Set up your profile";
  chip.style.borderColor = x ? x.color : "";
}

(async function init() {
  if (!(await signIn())) return;
  const m = await api("/api/markets");
  state.markets = m.markets;
  state.timeframes = m.timeframes;
  m.markets.forEach((x) => (state.byId[x.id] = x));
  window.addEventListener("hashchange", route);
  mountChat();
  onProfile(drawProfileChip);
  await loadProfile();
  // signing in (or out) can change the profile, and what each page shows depends on it
  window.addEventListener("navtark:user", () => loadProfile().then(route));
  await refreshHeader();
  setInterval(refreshHeader, 15000);
  onLive((ev) => { if (ev.type === "data_source") refreshHeader(); });   // a broker login just finished
  route();
})();
