// Small shared helpers: API calls, formatting, DOM, toasts, live socket.
// In the Claude preview (window.NAVTARK_PREVIEW) there is no server: preview/demo.js answers the
// same API in the browser from recorded demo data.
const PREVIEW = !!window.NAVTARK_PREVIEW;
const mock = PREVIEW ? await import("./demo.js") : null;
export const isPreview = PREVIEW;

export const api = async (path, opts = {}) => {
  if (PREVIEW) return mock.mockApi(path, opts.method || "GET", typeof opts.body === "string" ? JSON.parse(opts.body) : opts.body);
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
