"""Plumbing for the Streamlit build (streamlit_app.py). Nothing here imports Streamlit, so it can be tested alone.

Streamlit serves one page and exposes no other address, so the app's usual browser-to-API calls are
not possible there. Instead the frontend is loaded as a Streamlit component and its API calls travel
through Streamlit's component channel in batches (frontend/js/streamlit.js):

    page -> Streamlit:  {"seq": n, "requests": [{"id", "method", "path", "body"}, ...]}
    Streamlit -> page:  {"seq": n, "done": [{"id", "status", "data"}, ...], "pending": [ids]}

Each request is answered by calling the FastAPI app in this same process. Calls that take long (a
backtest, a desk cycle, a Claude turn) are reported as pending and collected by a later batch, so they
never hold up the price and status calls behind them.
"""
from __future__ import annotations

import shutil
import tempfile
from concurrent.futures import Executor, ThreadPoolExecutor, wait
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WAIT_SECONDS = 1.0            # how long one batch waits for slow calls before reporting them as pending
MAX_JOBS = 200                # per browser session
_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")


def start_backend():
    """Start the FastAPI app inside this process: (client, thread pool). Its startup runs once, so the
    desk loop and the data feed keep working in the background while the Streamlit app is awake."""
    from fastapi.testclient import TestClient

    from .main import app
    client = TestClient(app, raise_server_exceptions=False)
    client.__enter__()
    return client, ThreadPoolExecutor(max_workers=12, thread_name_prefix="navtark-api")


def build_ui_folder(out: Path | None = None) -> Path:
    """Copy the frontend into a self-contained folder a Streamlit component can be served from:
    relative paths instead of /static/, and a flag that switches the page to the Streamlit transport."""
    out = Path(out) if out else Path(tempfile.mkdtemp(prefix="navtark-ui-"))
    for sub in ("css", "js", "vendor"):
        shutil.copytree(ROOT / "frontend" / sub, out / sub, dirs_exist_ok=True)
    html = (ROOT / "frontend" / "index.html").read_text()
    marker = '<script src="/static/vendor/'
    if marker not in html:
        raise RuntimeError("frontend/index.html no longer has the vendor script tag the Streamlit build looks for")
    # Streamlit puts a component in an iframe with scrolling="no", so the window itself cannot scroll:
    # make the body the scroll box instead (mouse wheel, trackpad, touch and the keyboard all use it).
    scroll = ("<style>html { height: 100%; overflow: hidden; } "
              "body { height: 100%; overflow-y: auto; -webkit-overflow-scrolling: touch; }</style>\n  ")
    html = html.replace(marker, scroll + "<script>window.NAVTARK_STREAMLIT = true;</script>\n  " + marker, 1)
    (out / "index.html").write_text(html.replace("/static/", ""))
    return out


def call(client, req: dict, token: str | None = None) -> dict:
    """Answer one API call from the page by calling the backend in-process, as the signed-in user
    (`token` is that user's session token from backend.auth, sent as a Bearer header)."""
    rid, path, method = req.get("id"), str(req.get("path") or ""), str(req.get("method") or "GET").upper()
    if not path.startswith("/api/") or method not in _METHODS:
        return {"id": rid, "status": 400, "data": {"detail": "Not an app API call"}}
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        r = client.request(method, path, json=req.get("body") if method != "GET" else None, headers=headers,
                           follow_redirects=False)
        try:
            data = r.json()
        except Exception:
            data = {}
        return {"id": rid, "status": r.status_code, "data": data}
    except Exception as e:  # never let one call break the page
        return {"id": rid, "status": 500, "data": {"detail": f"{type(e).__name__}: {e}"}}


def new_session() -> dict:
    return {"seq": 0, "jobs": {}, "answer": {"seq": 0, "done": [], "pending": []}, "token": None, "logout": False}


def process(me: dict, batch, client, pool: Executor, wait_seconds: float = WAIT_SECONDS) -> dict:
    """Take the page's latest batch (if it is new), start its requests, wait briefly and return the
    answer to hand back. `me` is the per-browser-session state from new_session()."""
    if isinstance(batch, dict) and int(batch.get("seq") or 0) > me["seq"]:
        me["seq"] = int(batch["seq"])
        for req in batch.get("requests") or []:
            if isinstance(req, dict) and req.get("id") is not None and len(me["jobs"]) < MAX_JOBS:
                if req.get("path") == "/api/auth/logout":    # signing out is Streamlit's job (streamlit_app.py)
                    me["logout"] = True
                me["jobs"][req["id"]] = pool.submit(call, client, req, me.get("token"))
        if me["jobs"]:
            wait(list(me["jobs"].values()), timeout=wait_seconds)
        done = [f.result() for f in list(me["jobs"].values()) if f.done()]
        for r in done:
            me["jobs"].pop(r["id"], None)
        me["answer"] = {"seq": me["seq"], "done": done, "pending": list(me["jobs"])}
    return me["answer"]


def login_callback(client, query: dict) -> tuple[str, bool] | None:
    """A broker login lands on the app's own address with its token in the query string.
    Returns (broker name, worked) when the query holds one, else None."""
    if "request_token" in query:
        name, path = "Kite", "/kite/callback"
    elif "code" in query and "state" in query:
        name, path = "Upstox", "/api/upstox/callback"
    else:
        return None
    r = client.get(path, params=query, follow_redirects=False)
    return name, r.status_code < 400
