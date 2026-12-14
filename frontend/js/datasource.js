// Live / Demo data control in the top bar, and the Market data panel behind it.
// Live = prices, candles and the desks' inputs come from a broker's data API (Upstox by default, or
// Kite); Demo = the synthetic feed. Only admins switch it or log in to a broker (backend/auth.py).
// Nothing here can place a real order: the brokers are used for market data only.
import { api, $, $$, h, esc, toast, brokerLogin, isPreview } from "./ui.js";

const NAMES = { upstox: "Upstox", kite: "Kite" };
const LIVE_PICK = "navtark_live_source";         // which broker "Live" means on this browser (default Upstox)
let ctx = { status: {}, isAdmin: () => false, refresh: async () => {} };

// the broker "Live" uses: the one picked in the panel, else the one with keys on this server (Upstox first)
const liveSource = () => localStorage.getItem(LIVE_PICK)
  || ["upstox", "kite"].find((k) => ctx.status[k]?.configured) || "upstox";
const modeOf = (s) => (s.data_source === "demo" ? "demo" : "live");
// the broker that "Live" is waiting for: the chosen one, or for "auto" the first with keys
const wanted = (s) => (s.data_source === "auto" ? ["upstox", "kite"].find((k) => s[k]?.configured) || "upstox" : s.data_source);

export function mountDataControl(opts) {
  ctx = { ...ctx, ...opts };
  $$("#datasw button").forEach((b) => (b.onclick = () => switchMode(b.dataset.m)));
  $("#chip-data").onclick = openDataPanel;
}

export function drawDataControl(s) {
  ctx.status = s;
  const mode = modeOf(s), live = s.live, cur = s[s.provider] || {};
  $$("#datasw button").forEach((b) => b.classList.toggle("on", b.dataset.m === mode));
  $("#datasw").classList.toggle("is-live", mode === "live");
  const chip = $("#chip-data"), onDemo = Object.keys(s.data_errors || {}).length;
  const nseShut = s.sessions?.equities && !s.sessions.equities.open;
  chip.classList.toggle("demo", !live);
  chip.classList.toggle("waiting", mode === "live" && !live);
  chip.querySelector("span:last-child").textContent =
    s.preview ? "Demo data · preview"
    : live ? `${NAMES[s.provider] || s.provider} · ${cur.streaming ? "streaming" : "polling"}` + (onDemo ? ` · ${onDemo} on demo` : "") + (nseShut ? " · NSE closed" : "")
    : mode === "live" ? `Connect ${NAMES[wanted(s)] || "a broker"}`
    : "Demo data";
  chip.title = "Market data: click for the data source, broker login and exchange hours";
}

async function setSource(source) {
  const s = await api("/api/data/source", { method: "POST", body: { source } });
  await ctx.refresh();
  return s;
}

async function switchMode(mode) {
  const s = ctx.status;
  // the preview page has no server and cannot reach a broker: say so instead of seeming to do nothing
  if (isPreview && mode === "live") return openDataPanel();
  if (mode === modeOf(s)) { if (mode === "live" && !s.live) openDataPanel(); return; }
  if (!ctx.isAdmin()) return toast("Only an admin (Aditya, Geetanjali or Karan) switches between live and demo prices.", true);
  try {
    const now = await setSource(mode === "demo" ? "demo" : liveSource());
    if (mode === "live" && !now.live) openDataPanel();          // not logged in yet: show how
    else toast(mode === "demo" ? "Switched to demo prices." : `Live prices from ${NAMES[now.provider]}.`);
  } catch (e) { toast(e.message, true); }
}

const fmtTime = (t) => (t ? new Date(t * 1000).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" }) : "");

function brokerCard(k, s, admin) {
  const b = s[k] || {}, using = s.live && s.provider === k;
  const state = !b.configured ? `<span class="pill">no keys on this server</span>`
    : b.connected ? `<span class="pill buy">logged in${b.user ? ` as ${esc(b.user)}` : ""} until ${esc(fmtTime(b.expires_at))}</span>`
    : `<span class="pill">keys found · not logged in today</span>`;
  const btn = !admin || isPreview ? ""
    : !b.configured ? ""
    : b.connected ? `<button class="btn small" data-out="${k}">Log out</button>`
    : `<button class="btn small primary" data-login="${k}">Connect ${NAMES[k]}</button>`;
  return `<div class="ds-card ${using ? "using" : ""}">
    <div class="ds-row"><b>${NAMES[k]}${k === "upstox" ? ' <span class="badge">default for Live</span>' : ""}</b>${using ? `<span class="pill buy">prices come from here${b.streaming ? " · live stream" : " · polling every 2 s"}</span>` : ""}<span class="spacer"></span>${btn}</div>
    <div class="ds-row">${state}</div>
    ${b.configured ? `<div class="muted ds-small">Redirect URL registered with ${NAMES[k]} must be exactly <span class="mono">${esc(b.redirect_uri || "")}</span></div>` : ""}
    ${b.last_error ? `<div class="notice bad ds-small">Last ${NAMES[k]} error: ${esc(b.last_error)}</div>` : ""}
  </div>`;
}

const SETUP_UPSTOX = `<details class="ds-help"><summary>How to set up Upstox (once)</summary><ol>
  <li>Open <a href="https://account.upstox.com/developer/apps" target="_blank" rel="noopener">Upstox developer apps</a>, log in, and create a new app (or open your existing one).</li>
  <li>Set its <b>Redirect URL</b> to <span class="mono">http://127.0.0.1:8000/api/upstox/callback</span> exactly.</li>
  <li>In the project folder run <span class="mono">python connect_upstox.py</span> and paste the API key and the API secret when asked (typing is hidden; they go only into your own <span class="mono">.env</span>, which git ignores).</li>
  <li>Restart the app (<span class="mono">python run.py</span>), open <span class="mono">http://127.0.0.1:8000</span>, press <b>Live</b>, then <b>Connect Upstox</b> and log in. Repeat the login once a day: Upstox tokens end around 3:30 AM IST.</li>
</ol></details>`;

export function openDataPanel() {
  const bg = h(`<div class="modal-bg"><div class="modal ds-modal"></div></div>`);
  document.body.appendChild(bg);
  const close = () => bg.remove();
  bg.onclick = (e) => { if (e.target === bg) close(); };

  const draw = () => {
    const s = ctx.status, admin = ctx.isAdmin(), mode = modeOf(s), pick = s.data_source === "demo" ? liveSource() : s.data_source;
    const errs = Object.entries(s.data_errors || {});
    const sess = Object.values(s.sessions || {});
    $(".modal", bg).innerHTML = `
      <h3>Market data</h3>
      <p class="muted">Paper money only. ${NAMES.upstox} and ${NAMES.kite} are used for prices and candles; no order is ever sent to a broker.</p>
      ${isPreview ? `<div class="notice bad"><b>Live prices cannot run in this preview.</b> It is a page inside Claude with no server, so it cannot reach Upstox or Kite and always shows recorded demo prices. To go live, run the app on your computer:
        <ol style="margin:6px 0 0;padding-left:18px"><li>In a terminal, open the project folder and run <span class="mono">python run.py</span>.</li>
        <li>Open <span class="mono">http://127.0.0.1:8000</span> and sign in as an admin.</li>
        <li>Press <b>Live</b>, choose the broker whose keys are in your <span class="mono">.env</span>, press <b>Connect</b> and log in (once a day).</li></ol></div>` : ""}
      <div class="ds-row" style="margin:12px 0 6px">
        <div class="seg">${["live", "demo"].map((m) => `<button class="${mode === m ? "on" : ""}" data-mode="${m}" ${admin ? "" : "disabled"}>${m === "live" ? "● Live prices" : "Demo prices"}</button>`).join("")}</div>
        <span class="spacer"></span>
        <label class="muted ds-small">Live from
          <select id="ds-src" ${admin ? "" : "disabled"}>
            ${[["upstox", "Upstox"], ["kite", "Kite"], ["auto", "whichever is logged in"]].map(([v, l]) => `<option value="${v}" ${pick === v ? "selected" : ""}>${l}</option>`).join("")}
          </select></label>
      </div>
      <div class="ds-now ${s.live ? "live" : ""}">${s.live
        ? `Now: <b>live ${NAMES[s.provider]} prices</b>. Charts, quotes, the AI desks and backtests all use them.`
        : mode === "live" ? `Now: <b>demo prices</b>, waiting for the ${NAMES[wanted(s)] || "broker"} login. Everything switches to live prices as soon as you log in.`
        : `Now: <b>demo prices</b> (synthetic, clearly not real). Press Live prices to use ${NAMES[liveSource()]}.`}</div>
      ${admin ? "" : `<div class="notice">Only an admin (Aditya, Geetanjali or Karan) switches the data source or logs in to a broker.</div>`}
      ${brokerCard("upstox", s, admin)}
      ${s.upstox?.configured || isPreview ? "" : SETUP_UPSTOX}
      ${brokerCard("kite", s, admin)}
      ${sess.length ? `<h4 style="margin:14px 0 4px">Exchange hours (Mon to Fri)</h4>
        ${sess.map((x) => `<div class="ds-row ds-small"><span class="dot ${x.open ? "" : "off"}"></span><b>${esc(x.label)}</b><span class="muted">${esc(x.hours)}</span><span class="spacer"></span>${x.open ? '<span class="up">open now</span>' : '<span class="muted">closed now</span>'}</div>`).join("")}
        <p class="muted ds-small">While an exchange is closed, live mode shows its last traded prices and real candles up to the close; prices do not move and paper orders on it wait for the next session. Exchange holidays are not modelled.</p>` : ""}
      ${s.live && errs.length ? `<div class="notice ds-small">On demo prices because ${NAMES[s.provider]} could not price them: ${errs.map(([m, e]) => `<b>${esc(m)}</b> (${esc(e).slice(0, 120)})`).join("; ")}</div>` : ""}
      <div class="foot"><button class="btn" id="ds-close">Close</button></div>`;

    $("#ds-close", bg).onclick = close;
    $$("[data-mode]", bg).forEach((b) => (b.onclick = async () => { await switchMode(b.dataset.mode); draw(); }));
    $("#ds-src", bg).onchange = async (e) => {
      localStorage.setItem(LIVE_PICK, e.target.value);
      if (modeOf(ctx.status) === "live") { try { await setSource(e.target.value); } catch (err) { toast(err.message, true); } }
      draw();
    };
    $$("[data-login]", bg).forEach((b) => (b.onclick = async () => {
      const k = b.dataset.login;
      try {
        if (ctx.status.data_source !== k && ctx.status.data_source !== "auto") { localStorage.setItem(LIVE_PICK, k); await setSource(k); }
        await brokerLogin(k);
      } catch (e) { toast(e.message, true); }
    }));
    $$("[data-out]", bg).forEach((b) => (b.onclick = async () => {
      try { await api(`/api/${b.dataset.out}/logout`, { method: "POST" }); await ctx.refresh(); draw(); } catch (e) { toast(e.message, true); }
    }));
  };
  draw();
}
