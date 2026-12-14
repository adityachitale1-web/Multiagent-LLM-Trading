// Small shared helpers: API calls, formatting, DOM, toasts, live socket.
// In the Claude preview (window.NAVTARK_PREVIEW) there is no server: preview/demo.js answers the
// same API in the browser from recorded demo data.
// Inside Streamlit (window.NAVTARK_STREAMLIT) the page is a Streamlit component: streamlit.js carries
// the same API calls to the Python backend through Streamlit, since no other address is reachable.
const PREVIEW = !!window.NAVTARK_PREVIEW;
const STREAMLIT = !PREVIEW && !!window.NAVTARK_STREAMLIT;
const mock = PREVIEW ? await import("./demo.js") : null;
const bridge = STREAMLIT ? await import("./streamlit.js") : null;
export const isPreview = PREVIEW;
export const isStreamlit = STREAMLIT;

// Send the browser to a broker's login page (Kite or Upstox).
export const brokerLogin = async (provider) => {
  if (!STREAMLIT) { location.href = `/api/${provider}/login`; return; }
  const { url } = await api(`/api/${provider}/login_url`);
  bridge.openTop(url);          // the login opens in a new tab and comes back to the app's own address
  if (provider === "kite") kiteLoginHelp();
};

// Streamlit build: while the Kite login is open in another tab, wait for it here. If the redirect URL
// registered with Kite points at another address (for example this app on your own computer), the
// tab ends on a page that does not load; pasting that address here finishes the login.
function kiteLoginHelp() {
  const bg = h(`<div class="modal-bg"><div class="modal" style="width:min(560px,94vw)">
    <h3>Log in to Kite</h3>
    <p class="muted">Kite opened in a new tab. Log in there. When that tab comes back to this app, live prices switch on and this box closes by itself.</p>
    <p class="muted">If the tab ends on a page that does not load (its address starts with <b>http://127.0.0.1</b>), copy the whole address from that tab and paste it here.</p>
    <input id="kl-address" style="width:100%" placeholder="http://127.0.0.1:8000/kite/callback?request_token=..." autocomplete="off">
    <div class="foot"><button class="btn" id="kl-close">Close</button><button class="btn primary" id="kl-finish">Finish login</button></div>
  </div></div>`);
  document.body.appendChild(bg);
  const close = () => { clearInterval(timer); bg.remove(); };
  const done = () => { close(); toast("Logged in to Kite. Live prices are on."); dispatch({ type: "data_source" }); };
  const timer = setInterval(async () => { const s = await api("/api/status").catch(() => null); if (s?.kite?.connected) done(); }, 3000);
  $("#kl-close", bg).onclick = close;
  $("#kl-finish", bg).onclick = async () => {
    const address = $("#kl-address", bg).value.trim();
    if (!address) return toast("Paste the address from the Kite tab first", true);
    try { await api("/api/kite/finish", { method: "POST", body: { address } }); done(); } catch (e) { toast(e.message, true); }
  };
}

export const api = async (path, opts = {}) => {
  if (PREVIEW) return mock.mockApi(path, opts.method || "GET", typeof opts.body === "string" ? JSON.parse(opts.body) : opts.body);
  if (STREAMLIT) return bridge.call(path, opts.method || "GET", typeof opts.body === "string" ? JSON.parse(opts.body) : opts.body);
  const r = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body && typeof opts.body !== "string" ? JSON.stringify(opts.body) : opts.body,
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || r.statusText);
  return data;
};

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
export const h = (html) => { const t = document.createElement("template"); t.innerHTML = html.trim(); return t.content.firstElementChild; };
export const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

export const inr = (v, d = 0) => v == null || isNaN(v) ? "—" : "₹" + Number(v).toLocaleString("en-IN", { maximumFractionDigits: d, minimumFractionDigits: d });
export const num = (v, d = 2) => v == null || isNaN(v) ? "—" : Number(v).toLocaleString("en-IN", { maximumFractionDigits: d, minimumFractionDigits: d });
// timeframes: the API keeps "1d"/"1w"; charts show them the way traders write them
export const TF_SECONDS = { "1m": 60, "3m": 180, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400, "1w": 604800 };
export const tfLabel = (t) => ({ "1d": "1D", "1w": "1W" }[t] || t);
export const pct = (v, d = 2) => v == null || isNaN(v) ? "—" : (v >= 0 ? "+" : "") + Number(v).toFixed(d) + "%";
export const signed = (v, d = 2) => v == null || isNaN(v) ? "—" : (v >= 0 ? "+" : "") + Number(v).toFixed(d);
export const cls = (v) => (v > 0 ? "up" : v < 0 ? "down" : "");
export const ago = (ts) => { const s = Date.now() / 1000 - ts; return s < 90 ? `${Math.round(s)}s ago` : s < 5400 ? `${Math.round(s / 60)}m ago` : s < 172800 ? `${Math.round(s / 3600)}h ago` : `${Math.round(s / 86400)}d ago`; };
export const timeStr = (ts) => new Date(ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });

export function toast(msg, err = false) {
  const t = h(`<div class="toast ${err ? "err" : ""}">${esc(msg)}</div>`);
  document.body.appendChild(t);
  setTimeout(() => t.remove(), err ? 6000 : 3500);
}

const ICON_COLORS = { equities: "#6c7bff", commodities: "#f5b942", forex: "#22c79a" };
export const marketIcon = (m) => `<div class="micon" style="background:${ICON_COLORS[m.asset_class]}">${esc(m.id.slice(0, 3))}</div>`;

// ---- live event socket (one per page load), with listeners
const listeners = new Set();
export const onLive = (fn) => { listeners.add(fn); return () => listeners.delete(fn); };
export const latestQuotes = {};
const dispatch = (ev) => {
  if (ev.type === "ticks") ev.quotes.forEach((q) => (latestQuotes[q.id] = q));
  if (ev.type === "preview_note") toast(ev.text, !!ev.error);
  listeners.forEach((fn) => { try { fn(ev); } catch (err) { console.error(err); } });
};
if (PREVIEW) mock.startLive(dispatch);
else if (STREAMLIT) bridge.startLive(dispatch, api);
else (function connect() {
  const ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
  ws.onmessage = (e) => dispatch(JSON.parse(e.data));
  ws.onclose = () => setTimeout(connect, 2000);
})();

// ---- lightweight-charts helpers
export function makeChart(el, opts = {}) {
  if (!window.LightweightCharts) { // chart library could not load: keep the rest of the page working
    el.innerHTML = '<div class="empty">Charts could not load here.</div>';
    const series = new Proxy({}, { get: () => () => series });
    return new Proxy({}, { get: (t, k) => (k === "timeScale" ? () => ({ fitContent() {} }) : () => series) });
  }
  const chart = LightweightCharts.createChart(el, {
    layout: { background: { type: "solid", color: "transparent" }, textColor: "#8b90b8", fontSize: 11, attributionLogo: false },
    grid: { vertLines: { color: "#1c2040" }, horzLines: { color: "#1c2040" } },
    rightPriceScale: { borderColor: "#262b4d" },
    timeScale: { borderColor: "#262b4d", timeVisible: true, secondsVisible: false },
    crosshair: { mode: 1 },
    autoSize: true,
    ...opts,
  });
  return chart;
}
