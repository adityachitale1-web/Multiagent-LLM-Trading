"""HTTP + WebSocket API and static frontend. Run with:  python run.py"""
from __future__ import annotations

import asyncio
import html
import logging
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import auth, backtest, chat, config, llm, strategy_ai, tracing, tuner
from .broker import ACCOUNTS, BROKER, BrokerError
from .costs import round_trip_bps
from .desk import BUS, DEFAULT_SETTINGS, DESKS, runner
from .feed import FEED, TIMEFRAMES
from .fundamentals import get_fundamentals
from .markets import ASSET_CLASSES, MARKETS, get
from .news import NEWS
from .store import STRATEGIES
from .kite import KITE, KiteError
from .upstox import UPSTOX, UpstoxError
from .strategies import READY_TEMPLATES, Strategy, new_rule_strategy

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(runner())
    asyncio.get_running_loop().run_in_executor(None, FEED.start_stream)
    yield
    task.cancel()


app = FastAPI(title="Navtark: multi-agent LLM trading desk (paper)", lifespan=lifespan)
FRONT = config.ROOT / "frontend"

# traceability, guardrails and execution controls: audit log, verified math, calendar, correlation,
# trade cards, journal, knowledge base (routes in controls.py)
from . import audit, controls, guardrails  # noqa: E402
app.include_router(controls.router)


def _err(e: Exception, code: int = 400):
    raise HTTPException(status_code=code, detail=str(e))


# ------------------------------------------------------------------ sign-in (backend/auth.py)
@app.middleware("http")
async def require_sign_in(request: Request, call_next):
    """Every /api call needs a signed-in user (request.state.user); some need an admin (auth.ADMIN_ONLY)."""
    path = request.url.path
    request.state.user = auth.user_of(request)
    if (path.startswith("/api/") or path.startswith("/kite/")) and not auth.is_public(path):
        user = request.state.user
        if not user:
            return JSONResponse({"detail": "Please sign in first.", "sign_in": True}, status_code=401)
        if user["role"] != "admin" and auth.needs_admin(request.method, path):
            return JSONResponse({"detail": "Only admins can do this. Ask Aditya, Geetanjali or Karan."}, status_code=403)
    return await call_next(request)


def _set_session(resp, request: Request, user: dict):
    resp.set_cookie(auth.COOKIE, auth.session_token(user), max_age=auth.SESSION_DAYS * 86400, httponly=True,
                    samesite="lax", secure=request.url.scheme == "https", path="/")
    return resp


@app.get("/api/auth/me")
def auth_me(request: Request):
    """Who is signed in (None if nobody), and which sign-in methods this app offers."""
    return {"user": request.state.user, "auth": auth.public_settings()}


class LoginIn(BaseModel):
    username: str
    password: str
    profile: str | None = None


@app.post("/api/auth/login")
def auth_login(b: LoginIn, request: Request):
    try:
        user = auth.admin_login(b.username, b.password, b.profile)
    except auth.AuthError as e:
        return JSONResponse({"detail": str(e)}, status_code=401)
    return _set_session(JSONResponse({"user": user}), request, user)


@app.post("/api/auth/logout")
def auth_logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE, path="/")
    return resp


class ProfileIn(BaseModel):
    profile: str


@app.post("/api/auth/profile")
def auth_profile(b: ProfileIn, request: Request):
    """Pick retail trader or institutional player (once; after that an admin changes it)."""
    user = request.state.user or _err(PermissionError("Please sign in first."), 401)
    try:
        user = {**user, "profile": auth.set_profile(user["id"], b.profile)}
    except auth.AuthError as e:
        _err(e)
    resp = JSONResponse({"user": user})
    return _set_session(resp, request, user) if auth.enabled() else resp


@app.get("/auth/google/start")
def google_start(profile: str = "", next: str = "/"):
    try:
        return RedirectResponse(auth.google_login_url(next, profile if profile in auth.PROFILES else None))
    except auth.AuthError as e:
        return RedirectResponse("/?" + urlencode({"login_error": str(e)}))


@app.get("/auth/google/callback")
async def google_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    if error or not code:
        return RedirectResponse("/?" + urlencode({"login_error": "Google sign-in was cancelled." if error == "access_denied"
                                                  else f"Google sign-in failed ({error or 'no code'})."}))
    try:
        user, nxt = await auth.google_finish(code, state)
    except auth.AuthError as e:
        return RedirectResponse("/?" + urlencode({"login_error": str(e)}))
    return _set_session(RedirectResponse(nxt or "/"), request, user)


@app.get("/api/admin/users")
def admin_users():
    """Everyone who has signed in (admins only)."""
    return {"users": auth.list_users(), "admins": auth.public_settings()["admins"],
            "admin_emails_set": len(auth.admin_emails())}


class AdminProfileIn(BaseModel):
    id: str
    profile: str


@app.post("/api/admin/users/profile")
def admin_set_profile(b: AdminProfileIn):
    try:
        auth.set_profile(b.id, b.profile, force=True)
    except auth.AuthError as e:
        _err(e)
    return {"users": auth.list_users()}


# ------------------------------------------------------------------ markets & data
@app.get("/api/markets")
def markets():
    return {"asset_classes": ASSET_CLASSES, "markets": [m.to_dict() for m in MARKETS], "timeframes": list(TIMEFRAMES)}


@app.get("/api/quote/{mid}")
async def quote(mid: str):
    try:
        return await asyncio.to_thread(FEED.quote, mid)
    except KeyError as e:
        _err(e, 404)


@app.get("/api/quotes")
async def quotes(ids: str = ""):
    async def one(mid):
        try:
            return await asyncio.to_thread(FEED.quote, mid)
        except Exception:
            return None
    res = await asyncio.gather(*(one(mid) for mid in (ids.split(",") if ids else [m.id for m in MARKETS])))
    return [r for r in res if r]


@app.get("/api/candles/{mid}")
async def candles(mid: str, tf: str = "1h", limit: int = 600):
    try:
        df, src = await asyncio.to_thread(FEED.candles, mid, tf)
    except (KeyError, ValueError) as e:
        _err(e)
    df = df.tail(limit)
    return {"source": src, "candles": df[["time", "open", "high", "low", "close", "volume"]].to_dict("records")}


@app.get("/api/news/{mid}")
async def news(mid: str):
    items, src = await asyncio.to_thread(NEWS.headlines, mid, 15)
    return {"source": src, "items": items}


@app.get("/api/fundamentals/{mid}")
async def fundamentals(mid: str):
    return await asyncio.to_thread(get_fundamentals, mid)


@app.get("/api/status")
def status():
    return {"data_source": config.DATA_SOURCE, "agent_brain": llm.AGENT_LLM.label, "cos_brain": llm.COS_LLM.label,
            "agent_error": llm.AGENT_LLM.last_error, "cos_error": llm.COS_LLM.last_error,
            "base_currency": config.BASE_CURRENCY, "paper_only": True,
            "live": FEED.live(), "provider": FEED.source_label(), "kite": KITE.status(), "upstox": UPSTOX.status(), "data_errors": dict(list(FEED.errors.items())[:10]),
            "chat": {"claude": chat.available(), "model": config.ANTHROPIC_MODEL}, "tracing": tracing.status()}


# ------------------------------------------------------------------ Kite login (data only)
@app.get("/api/kite/login")
def kite_login():
    try:
        return RedirectResponse(KITE.login_url())
    except KiteError as e:
        return HTMLResponse(f"<p>{html.escape(str(e))}</p><p><a href='/'>Back to the app</a></p>", status_code=400)


async def _kite_finish(request_token: str, status: str, state: str) -> str:
    """Complete a Kite login from what the redirect carried. Returns "" when it worked, else what went wrong."""
    if status and status != "success":
        return f"Kite reported '{status}'"
    if not request_token:
        return "no request token came back"
    if not KITE.check_state(state):
        return "the login did not start from this app; click Connect Kite again"
    try:
        await asyncio.to_thread(KITE.exchange_token, request_token)
    except Exception as e:
        return str(e)
    FEED.clear_cache()
    asyncio.get_running_loop().run_in_executor(None, FEED.start_stream)
    return ""


@app.get("/kite/callback")          # the redirect URL registered in the Kite developer console
@app.get("/api/kite/callback")
async def kite_callback(request_token: str = "", status: str = "", state: str = ""):
    error = await _kite_finish(request_token, status, state)
    if error:
        return HTMLResponse(f"<p>Kite login was cancelled or failed: {html.escape(error)}.</p><p><a href='/'>Back</a></p>", 400)
    return RedirectResponse("/#trade")


class KiteFinishIn(BaseModel):
    address: str


@app.post("/api/kite/finish")
async def kite_finish(body: KiteFinishIn):
    """Finish a Kite login from the address the browser ended on, pasted by the user. Needed when the
    redirect URL registered with Kite points somewhere this app is not running (the hosted Streamlit
    build with the redirect still set to this computer, or the other way round)."""
    q = parse_qs(urlsplit(body.address.strip()).query)
    one = lambda k: (q.get(k) or [""])[0]
    if not one("request_token"):
        raise HTTPException(400, "That address has no request_token in it. Copy the whole address from the tab Kite sent you to.")
    error = await _kite_finish(one("request_token"), one("status"), one("state"))
    if error:
        raise HTTPException(400, f"Kite login failed: {error}")
    return status()


@app.post("/api/kite/logout")
def kite_logout():
    KITE.logout()
    FEED.clear_cache()
    return status()


# ------------------------------------------------------------------ Upstox login (data only)
@app.get("/api/upstox/login")
def upstox_login():
    try:
        return RedirectResponse(UPSTOX.login_url())
    except UpstoxError as e:
        return HTMLResponse(f"<p>{html.escape(str(e))}</p><p><a href='/'>Back to the app</a></p>", status_code=400)


@app.get("/api/upstox/callback")
async def upstox_callback(code: str = "", error: str = "", state: str = ""):
    if not error and not UPSTOX.check_state(state):
        error = "the login did not start from this app; click Connect Upstox again"
    if error or not code:
        return HTMLResponse(f"<p>Upstox login was cancelled or failed: {html.escape(error or 'no code')}.</p><p><a href='/'>Back</a></p>", 400)
    try:
        await asyncio.to_thread(UPSTOX.exchange_code, code)
    except Exception as e:
        return HTMLResponse(f"<p>Could not finish the Upstox login: {html.escape(str(e))}</p><p><a href='/'>Back</a></p>", 400)
    FEED.clear_cache()
    asyncio.get_running_loop().run_in_executor(None, FEED.start_stream)
    return RedirectResponse("/#trade")


@app.post("/api/upstox/logout")
def upstox_logout():
    UPSTOX.logout()
    FEED.clear_cache()
    return status()


class Providers(BaseModel):
    agent: str | None = None
    cos: str | None = None


@app.post("/api/providers")
def providers(p: Providers):
    for v in (p.agent, p.cos):
        if v and v not in ("anthropic", "ollama", "offline"):
            _err(ValueError("provider must be anthropic, ollama or offline"))
    llm.set_providers(p.agent, p.cos)
    return status()


# ------------------------------------------------------------------ paper trading
@app.get("/api/account/{name}")
async def account(name: str):
    if name not in ACCOUNTS:
        _err(KeyError(name), 404)
    return await asyncio.to_thread(BROKER.snapshot, name)


class OrderIn(BaseModel):
    account: str = "manual"
    market: str
    side: str
    qty: float
    type: str = "market"
    price: float | None = None
    leverage: float = 1.0
    stop: float | None = None
    take_profit: float | None = None


@app.post("/api/orders")
async def place_order(o: OrderIn, request: Request):
    if o.account != "manual" and (request.state.user or {}).get("role") != "admin":
        _err(PermissionError("Only admins can place orders for the AI desks' accounts."), 403)
    try:
        get(o.market)
        if o.side not in ("buy", "sell"):
            raise BrokerError("side must be buy or sell")
        if o.type == "market":
            return await asyncio.to_thread(BROKER.market_order, o.account, o.market, o.side, o.qty, o.leverage,
                                           o.stop, o.take_profit, "you")
        if o.price is None:
            raise BrokerError("price is required for limit and stop orders")
        return await asyncio.to_thread(BROKER.place_pending, o.account, o.market, o.side, o.qty, o.type, o.price,
                                       o.leverage, o.stop, o.take_profit, "you")
    except (BrokerError, KeyError) as e:
        _err(e)


@app.delete("/api/orders/{account}/{oid}")
def cancel(account: str, oid: str):
    BROKER.cancel_order(account, oid)
    return {"ok": True}


@app.post("/api/positions/{account}/{pid}/close")
async def close_pos(account: str, pid: str):
    try:
        return await asyncio.to_thread(BROKER.close_position, account, pid)
    except BrokerError as e:
        _err(e)


@app.post("/api/account/{name}/close-all")
async def close_all(name: str):
    """Close every open position in a paper account at the current price."""
    if name not in ACCOUNTS:
        _err(KeyError(name), 404)

    def work():
        out = []
        for p in list(BROKER.snapshot(name)["positions"]):
            try:
                out.append(BROKER.close_position(name, p["id"], "manual"))
            except BrokerError:
                pass
        return {"closed": len(out), "pnl_inr": sum(x["pnl_inr"] for x in out)}
    return await asyncio.to_thread(work)


class TpSl(BaseModel):
    stop: float | None = None
    take_profit: float | None = None


@app.post("/api/positions/{account}/{pid}/tpsl")
def tpsl(account: str, pid: str, b: TpSl):
    try:
        BROKER.set_tp_sl(account, pid, b.stop, b.take_profit)
        return {"ok": True}
    except BrokerError as e:
        _err(e)


@app.post("/api/account/{name}/reset")
def reset(name: str):
    BROKER.reset(name)
    return {"ok": True}


# ------------------------------------------------------------------ desks
@app.get("/api/desk/{name}")
def desk(name: str):
    d = DESKS.get(name) or _err(KeyError(name), 404)
    return d.public()


@app.get("/api/desk/{name}/graph")
async def desk_graph(name: str):
    """The desk's LangGraph graph (Mermaid text) and the checkpoints of its latest cycle."""
    d = DESKS.get(name) or _err(KeyError(name), 404)
    return await d.flow()


@app.post("/api/desk/{name}/settings")
def desk_settings(name: str, body: dict):
    d = DESKS.get(name) or _err(KeyError(name), 404)
    clean = {k: v for k, v in body.items() if k in DEFAULT_SETTINGS}
    if "markets" in clean:
        for mid in clean["markets"]:
            get(mid)
        if not clean["markets"]:
            _err(ValueError("pick at least one market"))
    if "timeframe" in clean and clean["timeframe"] not in TIMEFRAMES:
        _err(ValueError("bad timeframe"))
    if "strategies" in clean:
        clean["strategies"] = [s for s in clean["strategies"] if STRATEGIES.get(s)]
    if "mode" in clean and clean["mode"] not in ("autonomous", "copilot"):
        _err(ValueError("mode must be autonomous or copilot"))
    if "guardrails" in clean:
        g = {k: v for k, v in (clean["guardrails"] or {}).items() if k in guardrails.DEFAULTS}
        for mid in g.get("allowed_markets") or []:
            get(mid)
        if g.get("event_action", "pause") not in ("pause", "widen", "off"):
            _err(ValueError("event_action must be pause, widen or off"))
        clean["guardrails"] = {**guardrails.settings_of(d.settings), **g}
    audit.record("settings", "you", {"before": {k: d.settings.get(k) for k in clean}, "after": clean}, desk=name)
    d.settings.update(clean)
    d.last_bar.clear()
    d.save()
    return d.public()


@app.post("/api/desk/{name}/{action}")
async def desk_action(name: str, action: str, market: str | None = None):
    d = DESKS.get(name) or _err(KeyError(name), 404)
    if action == "start":
        d.status, d.status_note = "running", "Watching for new bars"
        d.last_bar.clear()
        await d.check_new_bars()
    elif action == "pause":
        d.status, d.status_note = "paused", "Paused by you"
    elif action == "stop":
        d.status, d.status_note = "paused", "Stopped: all desk positions closed"
        for p in list(BROKER.snapshot(name)["positions"]):
            BROKER.close_position(name, p["id"], "desk stopped")
    elif action == "run":   # run one cycle now (a market, or every desk market)
        for mid in ([market] if market else d.settings["markets"]):
            d.enqueue(mid, "manual")
    else:
        _err(ValueError("action must be start, pause, stop or run"))
    d.emit({"type": "desk_status", "status": d.status, "note": d.status_note})
    return d.public()


# ------------------------------------------------------------------ strategies
@app.get("/api/strategies")
def strategies():
    return {"strategies": [s.to_dict() for s in STRATEGIES.all()], "templates": READY_TEMPLATES,
            "functions": strategy_ai.rules.FUNCTION_NAMES, "guide": strategy_ai.GUIDE}


class StratIn(BaseModel):
    name: str = "My strategy"
    spec: dict
    source: str = "rules"
    user_text: str = ""


@app.post("/api/strategies")
def create_strategy(b: StratIn):
    s = new_rule_strategy(b.name, b.spec, b.source, b.user_text)
    errs = s.validate()
    if errs:
        _err(ValueError("; ".join(errs)))
    return STRATEGIES.put(s).to_dict()


@app.put("/api/strategies/{sid}")
def update_strategy(sid: str, b: StratIn):
    old = STRATEGIES.get(sid) or _err(KeyError(sid), 404)
    if old.source == "default":
        _err(ValueError("Default strategies can't be edited; tune them or make a copy."))
    s = new_rule_strategy(b.name, b.spec, old.source, old.user_text)
    s.id = sid
    errs = s.validate()
    if errs:
        _err(ValueError("; ".join(errs)))
    return STRATEGIES.put(s).to_dict()


@app.delete("/api/strategies/{sid}")
def delete_strategy(sid: str):
    STRATEGIES.delete(sid)
    return {"ok": True}


class TextIn(BaseModel):
    text: str


@app.post("/api/strategies/from-text")
async def from_text(b: TextIn):
    spec = await strategy_ai.from_text(b.text)
    return spec


class BtIn(BaseModel):
    market: str = "GOLD"
    tf: str = "1d"
    tune: bool = False
    walk_forward: bool = False


@app.post("/api/strategies/{sid}/backtest")
async def run_backtest(sid: str, b: BtIn):
    s: Strategy = STRATEGIES.get(sid) or _err(KeyError(sid), 404)
    m = get(b.market)
    df, src = await asyncio.to_thread(FEED.candles, b.market, b.tf)
    df = df.iloc[:-1].reset_index(drop=True)

    def work():
        out = {"source": src, "market": b.market, "tf": b.tf, "bars": len(df),
               "round_trip_cost_bps": round_trip_bps(m.asset_class, b.tf)}
        full = backtest.run(df, s, m.asset_class, b.tf)
        out["full"] = full
        out["buy_and_hold"] = backtest.buy_and_hold(df, m.asset_class, b.tf)["metrics"]
        if b.tune and s.param_space:
            t = tuner.tune(df, s, m.asset_class, b.tf)
            out["tuning"] = t
            lb = s.last_backtest or {}
            lb.setdefault("tuned_params", {})[f"{b.market}|{b.tf}"] = t["best_params"]
            s.last_backtest = lb
        if b.walk_forward:
            out["walk_forward"] = backtest.walk_forward(
                df, s, m.asset_class, b.tf,
                tuner=(lambda d, st, ac, tf, a, z: tuner.fit_window(d, st, ac, tf, a, z, trials=10)) if s.param_space else None)
        lb = s.last_backtest or {}
        lb["summary"] = {"market": b.market, "tf": b.tf, **{k: full["metrics"].get(k) for k in ("sharpe", "total_return_pct", "max_drawdown_pct", "trades")}}
        s.last_backtest = lb
        STRATEGIES.save()
        return out
    return await asyncio.to_thread(work)


# ------------------------------------------------------------------ Ask Claude (chat panel)
class ChatIn(BaseModel):
    system: str = ""
    messages: list
    tools: list = []


@app.post("/api/chat")
async def chat_turn(b: ChatIn):
    """One Claude turn for the chat panel. The browser runs the tools through this same API."""
    try:
        return await chat.turn(b.system, b.messages, b.tools)
    except chat.ChatUnavailable as e:
        _err(e, 503)


# ------------------------------------------------------------------ live stream
@app.get("/api/events")
def events(since: int = 0):
    """The same events as /ws, for clients that poll (the Streamlit build)."""
    return BUS.since(since)


@app.get("/api/{provider}/login_url")
def login_url(provider: str):
    """Where to send the browser to log in to Kite or Upstox, for clients that cannot follow our redirect."""
    try:
        return {"url": {"kite": KITE, "upstox": UPSTOX}[provider].login_url()}
    except KeyError:
        _err(KeyError(f"Unknown data provider {provider!r}"), 404)
    except (KiteError, UpstoxError) as e:
        _err(e)


@app.websocket("/ws")
async def ws(sock: WebSocket):
    if not auth.user_of(sock):
        await sock.close(code=4401)
        return
    await sock.accept()
    q = BUS.subscribe()
    try:
        while True:
            ev = await q.get()
            await sock.send_json(ev)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        BUS.unsubscribe(q)


# ------------------------------------------------------------------ frontend
app.mount("/static", StaticFiles(directory=FRONT), name="static")


@app.get("/")
def index():
    return FileResponse(FRONT / "index.html")
