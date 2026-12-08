// Transport for the Streamlit build (see streamlit_app.py).
//
// Inside Streamlit the page is a Streamlit component: an iframe whose only line to the Python side
// is Streamlit's own component channel. So API calls travel as batches through that channel:
//
//   page -> Streamlit:  setComponentValue({ seq, requests: [{ id, method, path, body }] })
//   Streamlit -> page:  a render with args.answer = { seq, done: [{ id, status, data }], pending: [ids] }
//
// One batch is in flight at a time. Calls that take long on the server (a backtest, a desk cycle, a
// Claude turn) come back as "pending" and are collected by a later batch, so they never hold up the
// price and status calls queued behind them. Live events are polled from /api/events.

const post = (type, data = {}) => window.parent.postMessage({ isStreamlitMessage: true, type, ...data }, "*");

const waiting = new Map();      // id -> { resolve, reject, timer }
let queue = [];                 // requests not sent yet
let seq = 0;                    // number of the batch in flight (0 = none sent yet)
let inFlight = false;
let lastAnswer = 0;
let nextId = 1;
let kick = null;
let ready = false;              // true after Streamlit's first render told us where its numbering stands
const page = Math.random().toString(36).slice(2, 8);     // ids are unique per page load

function sendBatch() {
  kick = null;
  if (inFlight) return;
  if (!queue.length && !waiting.size) return;
  inFlight = true;
  seq += 1;
  const requests = queue;
  queue = [];
  post("streamlit:setComponentValue", { value: { seq, requests }, dataType: "json" });
  // if Streamlit never answers this batch (a dropped rerun), free the line and try again
  const mine = seq;
  setTimeout(() => { if (inFlight && seq === mine) { inFlight = false; schedule(0); } }, 15000);
}

function schedule(ms) {
  if (ready && kick == null) kick = setTimeout(sendBatch, ms);
}

function onAnswer(answer) {
  if (!answer || answer.seq <= lastAnswer) return;       // the same args can be rendered more than once
  lastAnswer = answer.seq;
  for (const r of answer.done || []) {
    const w = waiting.get(r.id);
    if (!w) continue;
    waiting.delete(r.id);
    clearTimeout(w.timer);
    if (r.status >= 400) w.reject(new Error((r.data && r.data.detail) || `Request failed (${r.status})`));
    else w.resolve(r.data);
  }
  if (answer.seq >= seq) inFlight = false;
  if (queue.length) schedule(0);
  else if (waiting.size) schedule(250);                  // something is still running on the server: ask again
}

function fitHeight() {
  let h = 900;
  try { h = Math.max(560, window.parent.innerHeight - 2); } catch (e) { /* cross-origin parent: keep the default */ }
  post("streamlit:setFrameHeight", { height: h });
}

window.addEventListener("message", (e) => {
  if (e.data && e.data.type === "streamlit:render") {
    const answer = (e.data.args || {}).answer;
    if (!ready) {                                        // a reloaded page continues the session's numbering
      ready = true;
      seq = lastAnswer = (answer && answer.seq) || 0;
      schedule(0);
    } else onAnswer(answer);
    fitHeight();
  }
});
post("streamlit:componentReady", { apiVersion: 1 });
fitHeight();
try { window.parent.addEventListener("resize", fitHeight); } catch (e) { /* cross-origin parent */ }

export function call(path, method = "GET", body = undefined) {
  return new Promise((resolve, reject) => {
    const id = `${page}-${nextId++}`;
    const slow = /\/(chat|tune|walk-forward|backtest|run)\b/.test(path);
    const timer = setTimeout(() => {
      if (waiting.delete(id)) reject(new Error("The server took too long to answer"));
    }, slow ? 300000 : 60000);
    waiting.set(id, { resolve, reject, timer });
    queue.push({ id, method, path, body: body === undefined ? null : body });
    schedule(15);                                        // gather calls made in the same moment into one batch
  });
}

// Live events: poll instead of holding a socket open.
export function startLive(dispatch, api) {
  let since = 0;
  const tick = async () => {
    try {
      const r = await api(`/api/events?since=${since}`);
      since = r.seq;
      (r.events || []).forEach(dispatch);
    } catch (e) { /* the next poll tries again */ }
    setTimeout(tick, document.hidden ? 5000 : 1200);
  };
  tick();
}

// Open a page outside the Streamlit frame (the broker's login page). The frame may not navigate the
// top window, so this opens a new tab; the login comes back to the app's own address.
export function openTop(url) {
  window.open(url, "_blank", "noopener");
}
