"""Zerodha Kite data layer, tested offline against documented-shape responses (no network, no account)."""
import datetime as dt
import gzip
import hashlib
import json
import os
import struct
import tempfile
import time
import urllib.parse

os.environ.setdefault("DATA_SOURCE", "demo")
os.environ.setdefault("NAVTARK_DATA_DIR", tempfile.mkdtemp())

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend import config  # noqa: E402
from backend import main as app_main  # noqa: E402
from backend.feed import Feed  # noqa: E402
from backend.kite import IST, Kite, KiteAuthError, KiteError, checksum, decode_ticks, parse_instruments, token_expiry  # noqa: E402
from backend.markets import MARKETS  # noqa: E402

TODAY = dt.datetime.now(IST).date()
HEAD = "instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,tick_size,lot_size,instrument_type,segment,exchange\n"


def _d(days: int) -> str:
    return (TODAY + dt.timedelta(days=days)).isoformat()


NSE = HEAD + "\n".join([
    "738561,2885,RELIANCE,RELIANCE INDUSTRIES,0,,0,0.05,1,EQ,NSE,NSE",
    "256265,1001,NIFTY 50,NIFTY 50,0,,0,0,0,EQ,INDICES,NSE",
    "260105,1016,NIFTY BANK,NIFTY BANK,0,,0,0,0,EQ,INDICES,NSE",
    "999001,3902,RELIANCE-BE,RELIANCE INDUSTRIES,0,,0,0.05,1,BE,NSE,NSE",
]) + "\n"
MCX = HEAD + "\n".join([
    f"58424839,228222,GOLD27FEBFUT,GOLD,0,{_d(50)},0,1,1,FUT,MCX-FUT,MCX",
    f"58424840,228223,GOLDM27JANFUT,GOLDM,0,{_d(5)},0,1,1,FUT,MCX-FUT,MCX",
    f"58424841,228224,GOLD27APRFUT,GOLD,0,{_d(110)},0,1,1,FUT,MCX-FUT,MCX",
]) + "\n"
CDS = HEAD + "\n".join([
    f"412675,1612,USDINR27JANFUT,USDINR,0,{_d(40)},0,0.0025,1,FUT,CDS-FUT,CDS",
    f"412676,1613,USDINR26DECFUT,USDINR,0,{_d(10)},0,0.0025,1,FUT,CDS-FUT,CDS",
    f"412677,1614,USDINR26DEC1FUT,USDINR,0,{_d(1)},0,0.0025,1,FUT,CDS-FUT,CDS",
]) + "\n"


def candle_rows(start: dt.datetime, n: int, step: dt.timedelta, px: float = 100.0):
    rows = []
    for i in range(n):
        t = (start + i * step).astimezone(IST).strftime("%Y-%m-%dT%H:%M:%S%z")     # Kite style: ...+0530
        rows.append([t, px + i, px + i + 1, px + i - 1, px + i + 0.5, 1000])
    return rows                                                                    # oldest first


class FakeHttp:
    def __init__(self):
        self.calls = []

    def __call__(self, method, url, body=None, headers=None, raw=False):
        self.calls.append(url)
        if url.endswith("/session/token"):
            form = dict(urllib.parse.parse_qsl(body.decode()))
            assert form["checksum"] == hashlib.sha256(b"key" + form["request_token"].encode() + b"secret").hexdigest()
            assert headers["X-Kite-Version"] == "3"
            return {"status": "success", "data": {"access_token": "tok123", "user_name": "Test User", "user_id": "AB1234"}}
        assert headers["Authorization"] == "token key:tok123" and headers["X-Kite-Version"] == "3"
        if "/instruments/historical/" in url:
            path, _, query = url.partition("?")
            q = dict(urllib.parse.parse_qsl(query))
            frm, to = dt.date.fromisoformat(q["from"][:10]), dt.date.fromisoformat(q["to"][:10])
            if frm == to == TODAY:
                start = dt.datetime.combine(TODAY, dt.time(9, 15), IST)
                return {"status": "success", "data": {"candles": candle_rows(start, 3, dt.timedelta(minutes=5), 200)}}
            start = dt.datetime.combine(frm, dt.time(9, 15), IST)
            return {"status": "success", "data": {"candles": candle_rows(start, (to - frm).days + 1, dt.timedelta(days=1))}}
        if url.endswith("/instruments/NSE"):
            return gzip.compress(NSE.encode())
        if url.endswith("/instruments/MCX"):
            return MCX.encode()                      # plain CSV is accepted too
        if url.endswith("/instruments/CDS"):
            return gzip.compress(CDS.encode())
        if "/quote/ohlc" in url:
            asked = [v for k, v in urllib.parse.parse_qsl(url.partition("?")[2]) if k == "i"]
            book = {"NSE:RELIANCE": {"instrument_token": 738561, "last_price": 1390.5, "ohlc": {"open": 1385, "high": 1395, "low": 1380, "close": 1380.0}},
                    "MCX:GOLD27FEBFUT": {"instrument_token": 58424839, "last_price": 130100.0, "ohlc": {"close": 129500.0}}}
            return {"status": "success", "data": {k: v for k, v in book.items() if k in asked}}
        raise AssertionError(url)


@pytest.fixture()
def kite(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "KITE_API_KEY", "key")
    monkeypatch.setattr(config, "KITE_API_SECRET", "secret")
    monkeypatch.setattr(config, "KITE_ACCESS_TOKEN", "")
    k = Kite(http=FakeHttp())
    k.exchange_token("req123")
    return k


def test_login_checksum_and_token_file(kite, tmp_path):
    assert kite.connected and kite.status()["user"] == "Test User"
    saved = json.loads((tmp_path / "kite_token.json").read_text())
    assert saved["access_token"] == "tok123" and saved["expires_at"] > time.time()
    assert "secret" not in json.dumps(saved) and "secret" not in json.dumps(kite.status())
    url = kite.login_url()
    assert url.startswith("https://kite.zerodha.com/connect/login?") and "api_key=key" in url and "v=3" in url
    state = dict(urllib.parse.parse_qsl(dict(urllib.parse.parse_qsl(url.partition("?")[2]))["redirect_params"]))["state"]
    assert not kite.check_state("forged") and not kite.check_state(state)      # a wrong answer uses the state up
    state = dict(urllib.parse.parse_qsl(dict(urllib.parse.parse_qsl(kite.login_url().partition("?")[2]))["redirect_params"]))["state"]
    assert kite.check_state(state)
    assert checksum("a", "b", "c") == hashlib.sha256(b"abc").hexdigest()


def test_token_expires_at_6am_ist():
    t = dt.datetime(2026, 12, 8, 10, 0, tzinfo=IST).timestamp()
    assert dt.datetime.fromtimestamp(token_expiry(t), IST) == dt.datetime(2026, 12, 9, 6, 0, tzinfo=IST)
    t = dt.datetime(2026, 12, 8, 5, 0, tzinfo=IST).timestamp()
    assert dt.datetime.fromtimestamp(token_expiry(t), IST) == dt.datetime(2026, 12, 8, 6, 0, tzinfo=IST)


def test_resolve_instruments(kite):
    assert kite.resolve("EQ:RELIANCE") == "NSE:RELIANCE"
    assert kite.resolve("INDEX:Nifty 50") == "NSE:NIFTY 50" and kite.resolve("INDEX:Nifty Bank") == "NSE:NIFTY BANK"
    assert kite.resolve("FUT:MCX_FO:GOLD") == "MCX:GOLD27FEBFUT"            # nearest GOLD; GOLDM is a different contract
    assert kite.resolve("FUT:NCD_FO:USDINR") == "CDS:USDINR26DECFUT"         # nearest, but rolled 2 days before expiry
    assert kite._meta["CDS:USDINR26DECFUT"] == {"token": 412676, "exchange": "CDS", "future": True}
    with pytest.raises(KiteError):
        kite.resolve("EQ:NOPE")
    assert len(parse_instruments(MCX.encode())) == 3


def test_every_market_spec_is_understood(kite):
    # each market's lookup spec has a kind the Kite resolver handles (the instruments themselves are stubbed)
    assert {m.upstox.split(":")[0] for m in MARKETS} <= {"EQ", "INDEX", "FUT"}
    assert {m.upstox.split(":")[1] for m in MARKETS if m.upstox.startswith("FUT")} <= {"MCX_FO", "NCD_FO"}


def test_candles_chunked_merged_and_cached(kite):
    key = kite.resolve("EQ:RELIANCE")
    df = kite.candles(key, "1d")
    hist = [c for c in kite._http.calls if "/instruments/historical/738561/day" in c]
    assert len(hist) == 3                            # ten years of day bars = two requests, plus today's
    assert all("continuous=0" in c for c in hist)
    assert df["time"].is_monotonic_increasing and df["time"].is_unique
    assert df["time"].iloc[0] % 86400 == (9 * 60 + 15 - 330) * 60                 # 09:15 IST stored as UTC seconds
    n = len(kite._http.calls)
    kite.candles(key, "1d")                          # history cached for the day: only today's bars again
    assert len(kite._http.calls) == n + 1
    gold = kite.resolve("FUT:MCX_FO:GOLD")
    kite.candles(gold, "1d")
    kite.candles(gold, "1h")
    calls = [c for c in kite._http.calls if "/58424839/" in c]
    assert all("continuous=1" in c for c in calls if "/day" in c)                 # commodity day bars: continuous series
    assert all("continuous=0" in c for c in calls if "/60minute" in c)


def test_quotes_give_price_and_previous_close(kite):
    keys = [kite.resolve("EQ:RELIANCE"), kite.resolve("FUT:MCX_FO:GOLD")]
    got = kite.ltp(keys)
    assert got["NSE:RELIANCE"]["price"] == 1390.5 and got["NSE:RELIANCE"]["cp"] == 1380.0
    assert got["MCX:GOLD27FEBFUT"]["cp"] == 129500.0
    assert "i=NSE%3ARELIANCE&i=MCX%3AGOLD27FEBFUT" in kite._http.calls[-1]


def test_stream_packets(kite):
    rel, usd = kite.resolve("EQ:RELIANCE"), kite.resolve("FUT:NCD_FO:USDINR")
    kite.ltp([rel])                                                              # previous close comes from the quote poll
    ltp_packet = struct.pack(">ii", 738561, 139215)                              # 1392.15 in paise
    quote_packet = struct.pack(">ii", 412676, 891250000) + b"\x00" * 36          # 89.1250, currency scale, quote mode
    msg = struct.pack(">H", 2) + struct.pack(">H", len(ltp_packet)) + ltp_packet + struct.pack(">H", len(quote_packet)) + quote_packet
    ticks = decode_ticks(msg)
    assert ticks == {738561: 139215, 412676: 891250000}
    assert decode_ticks(b"\x00") == {}                                           # heartbeat
    kite.apply_ticks(ticks)
    assert kite._ltp[rel]["price"] == pytest.approx(1392.15) and kite._ltp[rel]["cp"] == 1380.0
    assert kite._ltp[usd]["price"] == pytest.approx(89.125)


def test_feed_prefers_kite_and_labels_the_source(kite, monkeypatch):
    monkeypatch.setattr(config, "DATA_SOURCE", "auto")

    class OtherBroker:                                # a second, also connected provider
        name, label, connected, last_error = "upstox", "Upstox", True, None

    f = Feed(upstox=OtherBroker(), kite=kite)
    assert f.source_label() == "kite"
    df, src = f.candles("RELIANCE", "1d")
    assert src == "kite" and df["close"].iloc[-1] == 1390.5                      # last traded price folded into the bar
    q = f.quote("RELIANCE")
    assert q["source"] == "kite" and q["price"] == pytest.approx(1390.5) and q["change"] == pytest.approx(10.5)
    monkeypatch.setattr(config, "DATA_SOURCE", "upstox")
    assert f.source_label() == "upstox"
    monkeypatch.setattr(config, "DATA_SOURCE", "demo")
    assert f.source_label() == "demo" and not f.live()


def test_feed_falls_back_to_demo_when_logged_out(kite, monkeypatch):
    monkeypatch.setattr(config, "DATA_SOURCE", "auto")
    kite.logout()
    f = Feed(upstox=None, kite=kite)
    assert not f.live() and f.candles("RELIANCE", "1h")[1] == "demo"


def test_expired_token_and_plan_without_data(kite, monkeypatch):
    monkeypatch.setattr(config, "DATA_SOURCE", "auto")
    key = kite.resolve("EQ:RELIANCE")

    def no_data(*a, **k):
        raise KiteError("Kite refused the data request: this app's plan has no market data.")
    kite._http = no_data
    f = Feed(upstox=None, kite=kite)
    _, src = f.candles("RELIANCE", "1h")
    assert src == "demo" and "plan" in f.errors["RELIANCE"]                      # app keeps running, and says why

    def expired(*a, **k):
        raise KiteAuthError("expired")
    kite._http = expired
    with pytest.raises(KiteAuthError):
        kite.ltp([key], max_age=0)
    assert not kite.connected


def test_login_routes(kite, monkeypatch):
    monkeypatch.setattr(app_main, "KITE", kite)
    monkeypatch.setattr(app_main.FEED, "start_stream", lambda: None)
    with TestClient(app_main.app) as c:
        r = c.get("/api/kite/login", follow_redirects=False)
        assert r.status_code in (302, 307) and r.headers["location"].startswith("https://kite.zerodha.com/connect/login")
        state = dict(urllib.parse.parse_qsl(dict(urllib.parse.parse_qsl(r.headers["location"].partition("?")[2]))["redirect_params"]))["state"]
        bad = c.get("/kite/callback", params={"request_token": "req123", "status": "success", "state": "forged"}, follow_redirects=False)
        assert bad.status_code == 400
        c.get("/api/kite/login", follow_redirects=False)
        state = kite._state
        ok = c.get("/kite/callback", params={"request_token": "req123", "action": "login", "status": "success", "state": state}, follow_redirects=False)
        assert ok.status_code in (302, 307) and ok.headers["location"] == "/#trade"
        st = c.get("/api/status").json()
        assert st["kite"]["connected"] is True and "secret" not in json.dumps(st) and "tok123" not in json.dumps(st)
        assert c.get("/api/kite/callback", params={"status": "cancelled"}, follow_redirects=False).status_code == 400


def test_every_chart_timeframe_uses_kite_intervals_or_builds_them(kite):
    key = kite.resolve("EQ:RELIANCE")
    for tf, interval in (("1m", "minute"), ("3m", "3minute"), ("5m", "5minute"), ("15m", "15minute"), ("1h", "60minute"), ("1d", "day")):
        kite._http.calls.clear()
        kite.candles(key, tf)
        assert kite._http.calls and all(f"/738561/{interval}?" in c for c in kite._http.calls), tf
    kite._http.calls.clear()
    h4 = kite.candles(key, "4h")                      # Kite has no 4-hour candles: built from 60-minute bars
    assert all("/738561/60minute?" in c for c in kite._http.calls) and len(h4) >= 2
    kite._http.calls.clear()
    d1 = kite.candles(key, "1d")
    w1 = kite.candles(key, "1w")                      # ...and no weekly candles: built from day bars
    assert all("/738561/day?" in c for c in kite._http.calls)
    assert 2 <= len(w1) < len(d1) and w1["time"].is_monotonic_increasing
    assert w1["high"].max() == d1["high"].max() and w1["close"].iloc[-1] == d1["close"].iloc[-1]
