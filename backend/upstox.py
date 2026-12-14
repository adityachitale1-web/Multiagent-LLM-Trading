"""Upstox market data: login, instrument lookup, historical/intraday candles and live prices.

Only Upstox's *data* APIs are used (no order APIs), so no static IP is needed and nothing real is
ever traded. Docs: https://upstox.com/developer/api-documentation

Login: Upstox access tokens are issued through an OAuth login and expire every day (around 03:30
IST), so whoever runs the app clicks "Connect Upstox" once a day. The token is kept in
data/upstox_token.json on this machine only.

Live prices: a WebSocket stream (Market Data Feed V3, "ltpc" mode) pushes every trade when the
`websocket-client` package is installed; otherwise, or while the stream reconnects, the app polls
the LTP quote API every couple of seconds (one request covers up to 500 instruments). The stream's
protobuf messages are decoded by a small reader below, so no SDK or protobuf package is needed.
"""
from __future__ import annotations

import datetime as dt
import gzip
import json
import logging
import threading
import struct
import time
import urllib.error
import uuid
import urllib.parse
import urllib.request
from collections import deque
from typing import Any, Callable

import pandas as pd

from . import config
from .bars import BUILT_FROM, resample

log = logging.getLogger(__name__)

API = "https://api.upstox.com"
ASSETS = "https://assets.upstox.com/market-quote/instruments/exchange"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

# app timeframe -> (unit, interval, days of history, max days per request). Upstox v3 serves any
# minute or hour size natively (1-15 minute bars: one month per request; hours: one quarter).
# Weekly bars are built from daily bars (bars.py) so the current, unfinished week is included.
TF = {
    "1m": ("minutes", 1, 7, 28),
    "3m": ("minutes", 3, 20, 28),
    "5m": ("minutes", 5, 30, 28),
    "15m": ("minutes", 15, 60, 28),
    "1h": ("hours", 1, 365, 88),
    "4h": ("hours", 4, 730, 88),
    "1d": ("days", 1, 3650, 3600),
}


class UpstoxError(RuntimeError):
    pass


class AuthError(UpstoxError):
    pass


# ---------------------------------------------------------------------------- helpers
def parse_candles(rows: list[list]) -> pd.DataFrame:
    """Upstox candles are [iso_time(+05:30), open, high, low, close, volume, oi], newest first."""
    if not rows:
        return pd.DataFrame(columns=["time", "open", "high", "low", "close", "volume"])
    df = pd.DataFrame([r[:6] for r in rows], columns=["ts", "open", "high", "low", "close", "volume"])
    ts = pd.to_datetime(df.pop("ts"), utc=True)
    df.insert(0, "time", ((ts - pd.Timestamp(0, tz="UTC")) // pd.Timedelta(seconds=1)).astype("int64"))
    df[["open", "high", "low", "close", "volume"]] = df[["open", "high", "low", "close", "volume"]].astype(float)
    df = df[(df["high"] >= df["low"]) & (df["close"] > 0)]
    return df.drop_duplicates("time").sort_values("time").reset_index(drop=True)


# ---------------------------------------------------------------------------- stream decoding
def _pb_fields(buf: bytes) -> list[tuple[int, int, Any]]:
    """Minimal protobuf wire reader: [(field number, wire type, value)]."""
    out, i, n = [], 0, len(buf)
    while i < n:
        key, i = _varint(buf, i)
        f, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _varint(buf, i)
        elif wt == 1:
            v, i = buf[i:i + 8], i + 8
        elif wt == 2:
            ln, i = _varint(buf, i)
            v, i = buf[i:i + ln], i + ln
        elif wt == 5:
            v, i = buf[i:i + 4], i + 4
        else:
            raise ValueError(f"unsupported wire type {wt}")
        out.append((f, wt, v))
    return out


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    shift = res = 0
    while True:
        b = buf[i]
        i += 1
        res |= (b & 0x7F) << shift
        if not b & 0x80:
            return res, i
        shift += 7


def _ltpc(buf: bytes) -> tuple[float | None, float | None]:
    ltp = cp = None
    for f, wt, v in _pb_fields(buf):
        if f == 1 and wt == 1:
            ltp = struct.unpack("<d", v)[0]
        elif f == 4 and wt == 1:
            cp = struct.unpack("<d", v)[0]
    return ltp, cp


def decode_feed(buf: bytes) -> dict[str, tuple[float, float | None]]:
    """FeedResponse (MarketDataFeedV3.proto) -> {instrument key: (ltp, previous close)}.
    Feed.ltpc = 1; Feed.fullFeed = 2 {marketFF = 1 | indexFF = 2, each with ltpc = 1};
    Feed.firstLevelWithGreeks = 3 {ltpc = 1}; LTPC {ltp = 1 double, cp = 4 double}."""
    out = {}
    for f, wt, entry in _pb_fields(buf):
        if f != 2 or wt != 2:            # feeds map entries
            continue
        key, feed = None, b""
        for ef, _, ev in _pb_fields(entry):
            if ef == 1:
                key = ev.decode()
            elif ef == 2:
                feed = ev
        ltp = cp = None
        for ff, fwt, fv in _pb_fields(feed):
            if fwt != 2:
                continue
            if ff == 1:
                ltp, cp = _ltpc(fv)
            elif ff in (2, 3):
                inner = fv
                if ff == 2:   # FullFeed union -> market or index feed
                    inner = next((x for _, _, x in _pb_fields(fv)), b"")
                for lf, lwt, lv in _pb_fields(inner):
                    if lf == 1 and lwt == 2:
                        ltp, cp = _ltpc(lv)
        if key and ltp is not None:
            out[key] = (ltp, cp or None)
    return out


def token_expiry(issued: float) -> float:
    """Upstox tokens stay valid until 03:30 IST the next morning."""
    t = dt.datetime.fromtimestamp(issued, IST)
    exp = t.replace(hour=3, minute=30, second=0, microsecond=0)
    if t >= exp:
        exp += dt.timedelta(days=1)
    return exp.timestamp()


class _RateLimiter:
    """Stay well inside Upstox's limits (50/s, 500/min, 2000/30 min)."""

    def __init__(self, per_sec: int = 10, per_min: int = 400, per_30: int = 1800):
        self.lim = [(1, per_sec), (60, per_min), (1800, per_30)]
        self.hist: deque = deque()
        self.lock = threading.Lock()

    def wait(self) -> None:
        while True:
            with self.lock:
                now = time.time()
                while self.hist and now - self.hist[0] > 1800:
                    self.hist.popleft()
                delay = 0.0
                for win, n in self.lim:
                    recent = [t for t in self.hist if now - t < win]
                    if len(recent) >= n:
                        delay = max(delay, win - (now - recent[0]) + 0.01)
                if delay <= 0:
                    self.hist.append(now)
                    return
            time.sleep(min(delay, 5))


# ---------------------------------------------------------------------------- client
class Upstox:
    name = "upstox"
    label = "Upstox"

    def __init__(self, http: Callable[..., Any] | None = None) -> None:
        self.api_key = config.UPSTOX_API_KEY
        self.api_secret = config.UPSTOX_API_SECRET
        self.redirect_uri = config.UPSTOX_REDIRECT_URI
        self.token_file = config.DATA_DIR / "upstox_token.json"
        self.inst_dir = config.DATA_DIR / "instruments"
        self._http = http or self._urllib
        self._limit = _RateLimiter()
        self._lock = threading.Lock()
        self._token: dict = {}
        self._instruments: dict[str, list[dict]] = {}
        self._keys: dict[str, str | None] = {}
        self._hist: dict[tuple[str, str], tuple[str, pd.DataFrame]] = {}   # (key, tf) -> (day, bars before today)
        self._ltp: dict[str, dict] = {}       # key -> {"price", "cp", "time"}
        self._ltp_at = 0.0
        self._stream: threading.Event | None = None
        self._ws = None
        self._state = ""
        self.streaming = False
        self.last_error: str | None = None
        self._load_token()

    # ------------------------------------------------------------ auth
    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.api_secret) or bool(config.UPSTOX_ACCESS_TOKEN)

    @property
    def connected(self) -> bool:
        return bool(self._token.get("access_token")) and time.time() < self._token.get("expires_at", 0)

    def status(self) -> dict:
        return {"configured": self.configured, "connected": self.connected,
                "expires_at": self._token.get("expires_at") if self.connected else None,
                "user": self._token.get("user_name"), "streaming": self.streaming,
                "redirect_uri": self.redirect_uri, "last_error": self.last_error}

    def _load_token(self) -> None:
        if config.UPSTOX_ACCESS_TOKEN:
            self._token = {"access_token": config.UPSTOX_ACCESS_TOKEN, "expires_at": token_expiry(time.time())}
            return
        try:
            self._token = json.loads(self.token_file.read_text())
        except Exception:
            self._token = {}

    def login_url(self) -> str:
        if not self.api_key:
            raise UpstoxError("Add UPSTOX_API_KEY and UPSTOX_API_SECRET to .env first")
        state = self._state = uuid.uuid4().hex   # checked on the way back (stops forged logins)
        q = urllib.parse.urlencode({"response_type": "code", "client_id": self.api_key,
                                    "redirect_uri": self.redirect_uri, "state": state})
        return f"{API}/v2/login/authorization/dialog?{q}"

    def check_state(self, state: str) -> bool:
        ok = bool(self._state) and state == self._state
        self._state = ""
        return ok

    def exchange_code(self, code: str) -> dict:
        body = urllib.parse.urlencode({"code": code, "client_id": self.api_key, "client_secret": self.api_secret,
                                       "redirect_uri": self.redirect_uri, "grant_type": "authorization_code"}).encode()
        data = self._http("POST", f"{API}/v2/login/authorization/token", body=body,
                          headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
        tok = data.get("access_token") or (data.get("data") or {}).get("access_token")
        if not tok:
            raise AuthError(f"Upstox did not return a token: {str(data)[:200]}")
        now = time.time()
        self._token = {"access_token": tok, "issued_at": now, "expires_at": token_expiry(now),
                       "user_name": data.get("user_name") or data.get("user_id")}
        self.token_file.write_text(json.dumps(self._token))
        try:
            self.token_file.chmod(0o600)
        except OSError:
            pass
        self.last_error = None
        self.stop_stream()
        return self.status()

    def logout(self) -> None:
        self.stop_stream()
        self._token = {}
        self.token_file.unlink(missing_ok=True)

    # ------------------------------------------------------------ http
    @staticmethod
    def _urllib(method: str, url: str, body: bytes | None = None, headers: dict | None = None, raw: bool = False):
        req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                data = r.read()
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            if e.code == 401:
                raise AuthError("Upstox login expired or invalid. Click Connect Upstox again.") from e
            raise UpstoxError(f"Upstox HTTP {e.code}: {detail}") from e
        return data if raw else json.loads(data)

    def _get(self, path: str, params: dict | None = None) -> dict:
        if not self.connected:
            raise AuthError("Not connected to Upstox")
        url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
        self._limit.wait()
        try:
            data = self._http("GET", url, headers={"Accept": "application/json",
                                                   "Authorization": f"Bearer {self._token['access_token']}"})
        except AuthError:
            self._token["expires_at"] = 0
            raise
        if data.get("status") not in (None, "success"):
            raise UpstoxError(str(data.get("errors") or data)[:300])
        return data.get("data") or {}

    # ------------------------------------------------------------ instruments
    def instruments(self, exchange: str) -> list[dict]:
        """Instrument master for NSE (equities, indices, currency futures) or MCX, cached per day."""
        today = dt.datetime.now(IST).strftime("%Y-%m-%d")
        if exchange in self._instruments and self._instruments[exchange] and self._instruments.get("_day") == today:
            return self._instruments[exchange]
        self.inst_dir.mkdir(parents=True, exist_ok=True)
        f = self.inst_dir / f"{exchange}-{today}.json.gz"
        if not f.exists():
            raw = self._http("GET", f"{ASSETS}/{exchange}.json.gz", raw=True)
            f.write_bytes(raw)
            for old in self.inst_dir.glob(f"{exchange}-*.json.gz"):
                if old != f:
                    old.unlink(missing_ok=True)
        rows = json.loads(gzip.decompress(f.read_bytes()))
        self._instruments[exchange] = rows
        self._instruments["_day"] = today  # type: ignore[assignment]
        self._keys.clear()
        return rows

    def resolve(self, spec: str) -> str:
        """Turn a market's upstox spec into an instrument key.

        EQ:RELIANCE            -> NSE_EQ|<ISIN>
        INDEX:Nifty 50         -> NSE_INDEX|Nifty 50
        FUT:MCX_FO:GOLD        -> nearest GOLD future on MCX (rolled 2 days before expiry)
        FUT:NCD_FO:USDINR      -> nearest USDINR future on NSE currency derivatives
        """
        if spec in self._keys:
            if self._keys[spec]:
                return self._keys[spec]  # type: ignore[return-value]
            raise UpstoxError(f"No Upstox instrument found for {spec}")
        kind, _, rest = spec.partition(":")
        key = None
        if kind == "INDEX":
            key = f"NSE_INDEX|{rest}"
        elif kind == "EQ":
            for r in self.instruments("NSE"):
                if r.get("segment") == "NSE_EQ" and r.get("trading_symbol") == rest and r.get("instrument_type") in ("EQ", None):
                    key = r["instrument_key"]
                    break
        elif kind == "FUT":
            seg, _, sym = rest.partition(":")
            rows = self.instruments("MCX" if seg.startswith("MCX") else "NSE")
            cutoff = (time.time() + 2 * 86400) * 1000
            futs = [r for r in rows if r.get("segment") == seg and r.get("instrument_type") == "FUT"
                    and (r.get("underlying_symbol") == sym or r.get("name") == sym) and (r.get("expiry") or 0) > cutoff]
            if futs:
                key = min(futs, key=lambda r: r["expiry"])["instrument_key"]
        self._keys[spec] = key
        if not key:
            raise UpstoxError(f"No Upstox instrument found for {spec}")
        return key

    # ------------------------------------------------------------ candles
    def candles(self, key: str, tf: str) -> pd.DataFrame:
        if tf not in TF:                                   # weekly: built from daily bars
            return resample(self.candles(key, BUILT_FROM[tf]), tf)
        unit, n, days, chunk = TF[tf]
        enc = urllib.parse.quote(key, safe="")
        today = dt.datetime.now(IST).date()
        day = today.isoformat()
        hit = self._hist.get((key, tf))
        if hit and hit[0] == day:
            hist = hit[1]
        else:
            parts, end, start = [], today - dt.timedelta(days=1), today - dt.timedelta(days=days)
            while end >= start:
                frm = max(start, end - dt.timedelta(days=chunk))
                d = self._get(f"/v3/historical-candle/{enc}/{unit}/{n}/{end.isoformat()}/{frm.isoformat()}")
                parts.append(parse_candles(d.get("candles", [])))
                end = frm - dt.timedelta(days=1)
            hist = pd.concat(parts, ignore_index=True) if parts else parse_candles([])
            hist = hist.drop_duplicates("time").sort_values("time").reset_index(drop=True)
            self._hist[(key, tf)] = (day, hist)
        today_bars = parse_candles(self._get(f"/v3/historical-candle/intraday/{enc}/{unit}/{n}").get("candles", []))
        df = pd.concat([hist, today_bars], ignore_index=True)
        return df.drop_duplicates("time", keep="last").sort_values("time").reset_index(drop=True)

    # ------------------------------------------------------------ live prices
    def ltp(self, keys: list[str], max_age: float = 2.0) -> dict[str, dict]:
        """Latest price per instrument key: from the stream when it runs, else one batched poll."""
        keys = [k for k in keys if k]
        if self.streaming and all(k in self._ltp for k in keys):
            return {k: self._ltp[k] for k in keys}
        if time.time() - self._ltp_at > max_age or any(k not in self._ltp for k in keys):
            got = {}
            for i in range(0, len(keys), 450):
                d = self._get("/v3/market-quote/ltp", {"instrument_key": ",".join(keys[i:i + 450])})
                for v in d.values():
                    k = v.get("instrument_token")
                    if k and v.get("last_price") is not None:
                        got[k] = {"price": float(v["last_price"]), "cp": v.get("cp"), "time": time.time()}
            with self._lock:
                self._ltp.update(got)
                self._ltp_at = time.time()
        return {k: self._ltp[k] for k in keys if k in self._ltp}

    def start_stream(self, keys: list[str]) -> bool:
        """Run the Market Data Feed V3 WebSocket in a background thread (needs `websocket-client`)."""
        if self._stream is not None or not self.connected or not config.UPSTOX_STREAM:
            return self._stream is not None
        try:
            import websocket  # type: ignore  (package: websocket-client)
        except ImportError:
            log.info("websocket-client not installed: polling Upstox prices instead of streaming")
            return False
        stop = threading.Event()
        self._stream = stop

        def on_open(ws):
            self.streaming = True
            req = {"guid": uuid.uuid4().hex, "method": "sub", "data": {"mode": "ltpc", "instrumentKeys": keys}}
            ws.send(json.dumps(req).encode(), opcode=websocket.ABNF.OPCODE_BINARY)

        def on_message(ws, msg):
            if not isinstance(msg, (bytes, bytearray)):
                return
            try:
                ticks = decode_feed(bytes(msg))
            except Exception as e:
                log.debug("undecodable feed message: %s", e)
                return
            now = time.time()
            with self._lock:
                for k, (px, cp) in ticks.items():
                    old = self._ltp.get(k, {})
                    self._ltp[k] = {"price": px, "cp": cp or old.get("cp"), "time": now}

        def on_error(ws, e):
            self.last_error = f"stream: {e}"

        def run():
            delay = 2
            while not stop.is_set() and self.connected:
                try:
                    url = self._get("/v3/feed/market-data-feed/authorize")["authorized_redirect_uri"]
                    ws = websocket.WebSocketApp(url, on_open=on_open, on_message=on_message, on_error=on_error)
                    self._ws = ws
                    ws.run_forever(ping_interval=20, ping_timeout=10)   # TLS certificates are verified
                    delay = 2
                except Exception as e:
                    self.last_error = f"stream: {e}"
                self.streaming = False
                stop.wait(delay)
                delay = min(delay * 2, 60)
            self._stream = None

        threading.Thread(target=run, name="upstox-stream", daemon=True).start()
        return True

    def stop_stream(self) -> None:
        if self._stream is not None:
            self._stream.set()
            try:
                self._ws.close()
            except Exception:
                pass
        self._stream = None
        self.streaming = False


UPSTOX = Upstox()
