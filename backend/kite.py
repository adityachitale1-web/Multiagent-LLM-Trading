"""Zerodha Kite Connect market data: login, instrument lookup, historical candles and live prices.

Only Kite's *data* APIs are used (no order APIs), so no static IP is needed and nothing real is ever
traded. Docs: https://kite.trade/docs/connect/v3/  Market data needs the paid "Connect" plan on the
Kite developer console; the free "Personal" plan has no quotes, stream or candles.

Login: Kite access tokens come from a browser login and expire at 6 AM the next morning, so whoever
runs the app clicks "Connect Kite" once a day. The token is kept in data/kite_token.json on this
machine only.

Live prices: a WebSocket stream ("ltp" mode) pushes every trade when the `websocket-client` package
is installed; otherwise, or while the stream reconnects, the app polls the OHLC quote API every
couple of seconds (one request covers every market). The stream's binary packets are decoded below,
so the kiteconnect SDK is not needed.

The class has the same surface as upstox.Upstox (connected, resolve, candles, ltp, start_stream), so
feed.py can use either.
"""
from __future__ import annotations

import csv
import datetime as dt
import gzip
import hashlib
import io
import json
import logging
import re
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable

import pandas as pd

from . import config
from .bars import BUILT_FROM, resample
from .upstox import IST, _RateLimiter, parse_candles

log = logging.getLogger(__name__)

API = "https://api.kite.trade"
LOGIN = "https://kite.zerodha.com/connect/login"
WS = "wss://ws.kite.trade"

# app timeframe -> (Kite interval, days of history, max days per request). Kite has no 4-hour or
# weekly candles: those are built from 60-minute and daily bars (bars.py).
TF = {
    "1m": ("minute", 7, 55),
    "3m": ("3minute", 20, 95),
    "5m": ("5minute", 30, 90),
    "15m": ("15minute", 60, 180),
    "1h": ("60minute", 365, 380),
    "1d": ("day", 3650, 1900),
}
# our futures segments -> Kite exchange
_FUT_EXCHANGE = {"MCX_FO": "MCX", "NCD_FO": "CDS", "NSE_FO": "NFO"}
# stream prices are integers: paise for most segments, 1e-7 rupees for currency derivatives
_DIVISOR = {"CDS": 10_000_000.0, "BCD": 10_000.0}


class KiteError(RuntimeError):
    pass


class KiteAuthError(KiteError):
    pass


# ---------------------------------------------------------------------------- helpers
def token_expiry(issued: float) -> float:
    """Kite tokens stay valid until 06:00 IST the next morning."""
    t = dt.datetime.fromtimestamp(issued, IST)
    exp = t.replace(hour=6, minute=0, second=0, microsecond=0)
    if t >= exp:
        exp += dt.timedelta(days=1)
    return exp.timestamp()


def checksum(api_key: str, request_token: str, api_secret: str) -> str:
    return hashlib.sha256((api_key + request_token + api_secret).encode()).hexdigest()


def parse_instruments(raw: bytes) -> list[dict]:
    """The instrument dump is a CSV (sometimes gzipped): instrument_token, exchange_token, tradingsymbol,
    name, last_price, expiry, strike, tick_size, lot_size, instrument_type, segment, exchange."""
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return list(csv.DictReader(io.StringIO(raw.decode("utf-8", "replace"))))


def decode_ticks(buf: bytes) -> dict[int, int]:
    """One binary stream message -> {instrument_token: last price as the raw integer}.

    Layout: int16 packet count, then per packet an int16 length and the packet. Every packet (ltp,
    quote or full mode, index or tradable) starts with int32 token, int32 last price. A 1-byte
    message is a heartbeat."""
    out: dict[int, int] = {}
    if len(buf) < 4:
        return out
    n = struct.unpack_from(">H", buf, 0)[0]
    i = 2
    for _ in range(n):
        if i + 2 > len(buf):
            break
        size = struct.unpack_from(">H", buf, i)[0]
        i += 2
        if size >= 8 and i + 8 <= len(buf):
            token, price = struct.unpack_from(">ii", buf, i)
            out[token] = price
        i += size
    return out


# ---------------------------------------------------------------------------- client
class Kite:
    name = "kite"
    label = "Kite"

    def __init__(self, http: Callable[..., Any] | None = None) -> None:
        self.api_key = config.KITE_API_KEY
        self.api_secret = config.KITE_API_SECRET
        self.redirect_uri = config.KITE_REDIRECT_URI
        self.token_file = config.DATA_DIR / "kite_token.json"
        self.inst_dir = config.DATA_DIR / "instruments"
        self._http = http or self._urllib
        self._limit = _RateLimiter(per_sec=3, per_min=150, per_30=4000)   # Kite: 3/s for candles, 1/s for quotes
        self._lock = threading.Lock()
        self._token: dict = {}
        self._instruments: dict[str, list[dict]] = {}
        self._day = ""
        self._keys: dict[str, str | None] = {}          # market spec -> "EXCHANGE:TRADINGSYMBOL"
        self._meta: dict[str, dict] = {}                # key -> {"token", "exchange", "future"}
        self._hist: dict[tuple[str, str], tuple[str, pd.DataFrame]] = {}   # (key, tf) -> (day, bars before today)
        self._ltp: dict[str, dict] = {}                 # key -> {"price", "cp", "time"}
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
        return bool(self.api_key and (self.api_secret or config.KITE_ACCESS_TOKEN))

    @property
    def connected(self) -> bool:
        return bool(self.api_key and self._token.get("access_token")) and time.time() < self._token.get("expires_at", 0)

    def status(self) -> dict:
        return {"configured": self.configured, "connected": self.connected,
                "expires_at": self._token.get("expires_at") if self.connected else None,
                "user": self._token.get("user_name"), "streaming": self.streaming,
                "redirect_uri": self.redirect_uri, "last_error": self.last_error}

    def _load_token(self) -> None:
        if config.KITE_ACCESS_TOKEN:
            self._token = {"access_token": config.KITE_ACCESS_TOKEN, "expires_at": token_expiry(time.time())}
            return
        try:
            self._token = json.loads(self.token_file.read_text())
        except Exception:
            self._token = {}

    def login_url(self) -> str:
        if not (self.api_key and self.api_secret):
            raise KiteError("Add KITE_API_KEY and KITE_API_SECRET first (run: python connect_kite.py)")
        state = self._state = uuid.uuid4().hex   # comes back with the redirect (stops forged logins)
        q = urllib.parse.urlencode({"v": 3, "api_key": self.api_key,
                                    "redirect_params": urllib.parse.urlencode({"state": state})})
        return f"{LOGIN}?{q}"

    def check_state(self, state: str) -> bool:
        ok = bool(self._state) and state == self._state
        self._state = ""
        return ok

    def exchange_token(self, request_token: str) -> dict:
        """Swap the one-time request_token from the login redirect for the day's access token."""
        body = urllib.parse.urlencode({"api_key": self.api_key, "request_token": request_token,
                                       "checksum": checksum(self.api_key, request_token, self.api_secret)}).encode()
        data = self._http("POST", f"{API}/session/token", body=body,
                          headers={"Content-Type": "application/x-www-form-urlencoded", "X-Kite-Version": "3"})
        d = data.get("data") or {}
        tok = d.get("access_token")
        if not tok:
            raise KiteAuthError(f"Kite did not return a token: {str(data.get('message') or data)[:200]}")
        now = time.time()
        self._token = {"access_token": tok, "issued_at": now, "expires_at": token_expiry(now),
                       "user_name": d.get("user_name") or d.get("user_shortname") or d.get("user_id")}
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
            text = e.read().decode("utf-8", "replace")[:400]
            try:
                err = json.loads(text)
            except Exception:
                err = {}
            kind, msg = err.get("error_type", ""), err.get("message") or text
            if kind == "TokenException" or e.code == 401:
                raise KiteAuthError("Kite login expired or invalid. Click Connect Kite again.") from e
            if kind == "PermissionException":
                raise KiteError("Kite refused the data request: this app's plan has no market data. In the Kite "
                                f"developer console the app must be on the paid Connect plan. ({msg})") from e
            raise KiteError(f"Kite HTTP {e.code}: {msg}") from e
        return data if raw else json.loads(data)

    def _get(self, path: str, params: list[tuple[str, Any]] | dict | None = None, raw: bool = False):
        if not self.connected:
            raise KiteAuthError("Not connected to Kite")
        url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
        self._limit.wait()
        try:
            data = self._http("GET", url, raw=raw, headers={
                "X-Kite-Version": "3", "Authorization": f"token {self.api_key}:{self._token['access_token']}"})
        except KiteAuthError:
            self._token["expires_at"] = 0
            raise
        if raw:
            return data
        if data.get("status") not in (None, "success"):
            raise KiteError(str(data.get("message") or data)[:300])
        return data.get("data") or {}

    # ------------------------------------------------------------ instruments
    def instruments(self, exchange: str) -> list[dict]:
        """Instrument list for NSE, MCX or CDS (NSE currency derivatives), cached per day."""
        today = dt.datetime.now(IST).strftime("%Y-%m-%d")
        if self._day != today:
            self._instruments.clear()
            self._keys.clear()
            self._day = today
        if self._instruments.get(exchange):
            return self._instruments[exchange]
        self.inst_dir.mkdir(parents=True, exist_ok=True)
        f = self.inst_dir / f"kite-{exchange}-{today}.csv.gz"
        if not f.exists():
            raw = self._get(f"/instruments/{exchange}", raw=True)
            f.write_bytes(raw if raw[:2] == b"\x1f\x8b" else gzip.compress(raw))
            for old in self.inst_dir.glob(f"kite-{exchange}-*.csv.gz"):
                if old != f:
                    old.unlink(missing_ok=True)
        rows = parse_instruments(f.read_bytes())
        self._instruments[exchange] = rows
        return rows

    def resolve(self, spec: str) -> str:
        """Turn a market's spec into a Kite key, "EXCHANGE:TRADINGSYMBOL".

        EQ:RELIANCE            -> NSE:RELIANCE
        INDEX:Nifty 50         -> NSE:NIFTY 50
        FUT:MCX_FO:GOLD        -> MCX:GOLD26FEBFUT   (nearest GOLD future, rolled 2 days before expiry)
        FUT:NCD_FO:USDINR      -> CDS:USDINR26JANFUT (nearest USDINR future on NSE currency derivatives)
        """
        if spec in self._keys and self._day == dt.datetime.now(IST).strftime("%Y-%m-%d"):
            if self._keys[spec]:
                return self._keys[spec]  # type: ignore[return-value]
            raise KiteError(f"No Kite instrument found for {spec}")
        kind, _, rest = spec.partition(":")
        row, exchange, future = None, "NSE", False
        if kind == "INDEX":
            want = rest.upper()
            row = next((r for r in self.instruments("NSE") if r.get("segment") == "INDICES" and r.get("tradingsymbol") == want), None)
        elif kind == "EQ":
            row = next((r for r in self.instruments("NSE") if r.get("tradingsymbol") == rest and r.get("instrument_type") == "EQ"), None)
        elif kind == "FUT":
            seg, _, sym = rest.partition(":")
            exchange, future = _FUT_EXCHANGE.get(seg, seg), True
            cutoff = (dt.datetime.now(IST) + dt.timedelta(days=2)).strftime("%Y-%m-%d")
            contract = re.compile(rf"^{re.escape(sym)}\d{{2}}[A-Z]{{3}}FUT$")
            futs = [r for r in self.instruments(exchange) if r.get("instrument_type") == "FUT" and (r.get("expiry") or "") > cutoff
                    and (r.get("name") == sym or contract.match(r.get("tradingsymbol") or ""))]
            row = min(futs, key=lambda r: r["expiry"]) if futs else None
        key = None
        if row:
            key = f"{exchange}:{row['tradingsymbol']}"
            self._meta[key] = {"token": int(row["instrument_token"]), "exchange": exchange, "future": future}
        self._keys[spec] = key
        if not key:
            raise KiteError(f"No Kite instrument found for {spec}")
        return key

    # ------------------------------------------------------------ candles
    def _candles(self, key: str, interval: str, start: dt.date, end: dt.date, continuous: bool) -> pd.DataFrame:
        d = self._get(f"/instruments/historical/{self._meta[key]['token']}/{interval}",
                      {"from": f"{start.isoformat()} 00:00:00", "to": f"{end.isoformat()} 23:59:59",
                       "continuous": int(continuous), "oi": 0})
        return parse_candles(d.get("candles", []))

    def candles(self, key: str, tf: str) -> pd.DataFrame:
        if tf not in TF:                                   # 4h and 1w: built from finer bars
            return resample(self.candles(key, BUILT_FROM[tf]), tf)
        interval, days, chunk = TF[tf]
        meta = self._meta[key]
        # day bars of a commodity future come as one continuous series across expired contracts
        continuous = tf == "1d" and meta["future"] and meta["exchange"] in ("MCX", "NFO")
        today = dt.datetime.now(IST).date()
        day = today.isoformat()
        hit = self._hist.get((key, tf))
        if hit and hit[0] == day:
            hist = hit[1]
        else:
            parts, end, start = [], today - dt.timedelta(days=1), today - dt.timedelta(days=days)
            while end >= start:
                frm = max(start, end - dt.timedelta(days=chunk))
                parts.append(self._candles(key, interval, frm, end, continuous))
                end = frm - dt.timedelta(days=1)
            hist = pd.concat(parts, ignore_index=True) if parts else parse_candles([])
            hist = hist.drop_duplicates("time").sort_values("time").reset_index(drop=True)
            self._hist[(key, tf)] = (day, hist)
        today_bars = self._candles(key, interval, today, today, continuous)
        df = pd.concat([hist, today_bars], ignore_index=True)
        return df.drop_duplicates("time", keep="last").sort_values("time").reset_index(drop=True)

    # ------------------------------------------------------------ live prices
    def ltp(self, keys: list[str], max_age: float = 2.0) -> dict[str, dict]:
        """Latest price and previous close per key: from the stream when it runs, else one batched poll."""
        keys = [k for k in keys if k]
        if self.streaming and all(k in self._ltp for k in keys):
            return {k: self._ltp[k] for k in keys}
        if time.time() - self._ltp_at > max_age or any(k not in self._ltp for k in keys):
            got = {}
            for i in range(0, len(keys), 900):
                d = self._get("/quote/ohlc", [("i", k) for k in keys[i:i + 900]])
                for k, v in d.items():
                    if v.get("last_price") is not None:
                        got[k] = {"price": float(v["last_price"]), "cp": (v.get("ohlc") or {}).get("close") or None, "time": time.time()}
            with self._lock:
                self._ltp.update(got)
                self._ltp_at = time.time()
        return {k: self._ltp[k] for k in keys if k in self._ltp}

    def apply_ticks(self, ticks: dict[int, int]) -> None:
        """Fold decoded stream ticks into the price table (previous closes come from the quote poll)."""
        by_token = {m["token"]: (k, _DIVISOR.get(m["exchange"], 100.0)) for k, m in self._meta.items()}
        now = time.time()
        with self._lock:
            for token, raw in ticks.items():
                hit = by_token.get(token)
                if hit and raw > 0:
                    key, div = hit
                    self._ltp[key] = {"price": raw / div, "cp": self._ltp.get(key, {}).get("cp"), "time": now}

    def start_stream(self, keys: list[str]) -> bool:
        """Run Kite's WebSocket stream in a background thread (needs `websocket-client`)."""
        if self._stream is not None or not self.connected or not config.KITE_STREAM:
            return self._stream is not None
        try:
            import websocket  # type: ignore  (package: websocket-client)
        except ImportError:
            log.info("websocket-client not installed: polling Kite prices instead of streaming")
            return False
        tokens = [self._meta[k]["token"] for k in keys if k in self._meta]
        stop = threading.Event()
        self._stream = stop

        def on_open(ws):
            self.streaming = True
            ws.send(json.dumps({"a": "subscribe", "v": tokens}))
            ws.send(json.dumps({"a": "mode", "v": ["ltp", tokens]}))

        def on_message(ws, msg):
            if not isinstance(msg, (bytes, bytearray)):       # text frames are order updates and notices
                return
            try:
                self.apply_ticks(decode_ticks(bytes(msg)))
            except Exception as e:
                log.debug("undecodable Kite stream message: %s", e)

        def on_error(ws, e):
            self.last_error = f"stream: {e}".replace(self._token.get("access_token") or "\0", "***")

        def run():
            delay = 2
            while not stop.is_set() and self.connected:
                try:
                    q = urllib.parse.urlencode({"api_key": self.api_key, "access_token": self._token["access_token"]})
                    ws = websocket.WebSocketApp(f"{WS}?{q}", on_open=on_open, on_message=on_message, on_error=on_error)
                    self._ws = ws
                    ws.run_forever(ping_interval=20, ping_timeout=10)   # TLS certificates are verified
                    delay = 2
                except Exception as e:
                    self.last_error = f"stream: {e}"
                self.streaming = False
                stop.wait(delay)
                delay = min(delay * 2, 60)
            self._stream = None

        threading.Thread(target=run, name="kite-stream", daemon=True).start()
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


KITE = Kite()
