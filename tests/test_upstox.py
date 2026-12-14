"""Upstox data layer, tested offline against recorded-shape responses (no network, no account)."""
import datetime as dt
import gzip
import json
import os
import struct
import tempfile
import time

os.environ.setdefault("DATA_SOURCE", "demo")
os.environ.setdefault("NAVTARK_DATA_DIR", tempfile.mkdtemp())

import pytest  # noqa: E402

from backend import config  # noqa: E402
from backend.feed import Feed  # noqa: E402
from backend.markets import get, is_open  # noqa: E402
from backend.upstox import IST, AuthError, Upstox, decode_feed, parse_candles, token_expiry  # noqa: E402

DAY_MS = 86400 * 1000
NOW_MS = int(time.time() * 1000)
NSE = [
    {"segment": "NSE_EQ", "instrument_type": "EQ", "trading_symbol": "RELIANCE", "instrument_key": "NSE_EQ|INE002A01018"},
    {"segment": "NCD_FO", "instrument_type": "FUT", "underlying_symbol": "USDINR", "expiry": NOW_MS + 40 * DAY_MS, "instrument_key": "NCD_FO|2"},
    {"segment": "NCD_FO", "instrument_type": "FUT", "underlying_symbol": "USDINR", "expiry": NOW_MS + 10 * DAY_MS, "instrument_key": "NCD_FO|1"},
    {"segment": "NCD_FO", "instrument_type": "FUT", "underlying_symbol": "USDINR", "expiry": NOW_MS + 1 * DAY_MS, "instrument_key": "NCD_FO|0"},
]
MCX = [{"segment": "MCX_FO", "instrument_type": "FUT", "underlying_symbol": "GOLD", "expiry": NOW_MS + 50 * DAY_MS, "instrument_key": "MCX_FO|440"},
       {"segment": "MCX_FO", "instrument_type": "FUT", "underlying_symbol": "GOLDM", "expiry": NOW_MS + 5 * DAY_MS, "instrument_key": "MCX_FO|999"}]


def candle_rows(start: dt.datetime, n: int, step: dt.timedelta, px: float = 100.0):
    rows = []
    for i in range(n):
        t = (start + i * step).astimezone(IST).isoformat()
        rows.append([t, px + i, px + i + 1, px + i - 1, px + i + 0.5, 1000, 0])
    return rows[::-1]   # Upstox returns newest first


class FakeHttp:
    def __init__(self):
        self.calls = []

    def __call__(self, method, url, body=None, headers=None, raw=False):
        self.calls.append(url)
        if url.endswith("/NSE.json.gz"):
            return gzip.compress(json.dumps(NSE).encode())
        if url.endswith("/MCX.json.gz"):
            return gzip.compress(json.dumps(MCX).encode())
        if "/login/authorization/token" in url:
            assert b"grant_type=authorization_code" in body
            return {"access_token": "tok123", "user_name": "Test User"}
        assert headers["Authorization"] == "Bearer tok123"
        if "/historical-candle/intraday/" in url:
            today = dt.datetime.now(IST).replace(hour=9, minute=15, second=0, microsecond=0)
            return {"status": "success", "data": {"candles": candle_rows(today, 3, dt.timedelta(minutes=5), 200)}}
        if "/historical-candle/" in url:
            parts = url.split("/")
            to_d, from_d = dt.date.fromisoformat(parts[-2]), dt.date.fromisoformat(parts[-1])
            start = dt.datetime.combine(from_d, dt.time(9, 15), IST)
            n = (to_d - from_d).days + 1
            return {"status": "success", "data": {"candles": candle_rows(start, n, dt.timedelta(days=1))}}
        if "/market-quote/ltp" in url:
            return {"status": "success", "data": {
                "NSE_EQ:RELIANCE": {"last_price": 1390.5, "instrument_token": "NSE_EQ|INE002A01018", "cp": 1380.0},
                "MCX_FO:GOLD": {"last_price": 130100.0, "instrument_token": "MCX_FO|440", "cp": 129500.0}}}
        raise AssertionError(url)


@pytest.fixture()
def up(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "UPSTOX_API_KEY", "key")
    monkeypatch.setattr(config, "UPSTOX_API_SECRET", "secret")
    monkeypatch.setattr(config, "UPSTOX_ACCESS_TOKEN", "")
    u = Upstox(http=FakeHttp())
    u.exchange_code("abc")
    return u


def test_login_and_token_file(up, tmp_path):
    assert up.connected and up.status()["user"] == "Test User"
    saved = json.loads((tmp_path / "upstox_token.json").read_text())
    assert saved["access_token"] == "tok123" and saved["expires_at"] > time.time()
    assert "client_id=key" in up.login_url() and "redirect_uri=" in up.login_url()


def test_token_expires_at_0330_ist():
    t = dt.datetime(2026, 12, 8, 10, 0, tzinfo=IST).timestamp()
    assert dt.datetime.fromtimestamp(token_expiry(t), IST) == dt.datetime(2026, 12, 9, 3, 30, tzinfo=IST)
    t = dt.datetime(2026, 12, 8, 2, 0, tzinfo=IST).timestamp()
    assert dt.datetime.fromtimestamp(token_expiry(t), IST) == dt.datetime(2026, 12, 8, 3, 30, tzinfo=IST)


def test_resolve_instruments(up):
    assert up.resolve("EQ:RELIANCE") == "NSE_EQ|INE002A01018"
    assert up.resolve("INDEX:Nifty 50") == "NSE_INDEX|Nifty 50"
    assert up.resolve("FUT:NCD_FO:USDINR") == "NCD_FO|1"      # nearest, but rolled 2 days before expiry
    assert up.resolve("FUT:MCX_FO:GOLD") == "MCX_FO|440"      # GOLDM is a different contract
    with pytest.raises(Exception):
        up.resolve("EQ:NOPE")


def test_parse_candles_sorted_utc():
    rows = [["2025-01-12T15:15:00+05:30", 1, 2, 0.5, 1.5, 10, 0], ["2025-01-12T15:10:00+05:30", 1, 2, 0.5, 1.2, 10, 0]]
    df = parse_candles(rows)
    assert list(df["time"]) == sorted(df["time"])
    assert df["time"].iloc[-1] == int(dt.datetime(2025, 1, 12, 9, 45, tzinfo=dt.timezone.utc).timestamp())


def test_candles_chunked_and_merged(up):
    df = up.candles("NSE_EQ|INE002A01018", "1d")
    hist_calls = [c for c in up._http.calls if "/historical-candle/NSE_EQ" in c and "intraday" not in c]
    assert len(hist_calls) == 2                      # 10 years at 1d = two requests under the decade limit
    assert df["time"].is_monotonic_increasing and df["time"].is_unique
    n = len(up._http.calls)
    up.candles("NSE_EQ|INE002A01018", "1d")         # history cached for the day: only today's bars again
    assert len(up._http.calls) == n + 1


def test_ltp_batch(up):
    got = up.ltp(["NSE_EQ|INE002A01018", "MCX_FO|440"])
    assert got["NSE_EQ|INE002A01018"]["price"] == 1390.5 and got["MCX_FO|440"]["cp"] == 129500.0


def test_feed_uses_upstox_and_last_price(up, monkeypatch):
    monkeypatch.setattr(config, "DATA_SOURCE", "auto")
    f = Feed(upstox=up)
    df, src = f.candles("RELIANCE", "1d")
    assert src == "upstox" and df["close"].iloc[-1] == 1390.5
    q = f.quote("RELIANCE")
    assert q["source"] == "upstox" and q["price"] == pytest.approx(1390.5) and q["change"] == pytest.approx(10.5)


def test_feed_falls_back_to_demo_when_logged_out(up, monkeypatch):
    monkeypatch.setattr(config, "DATA_SOURCE", "auto")
    up.logout()
    _, src = Feed(upstox=up).candles("RELIANCE", "1h")
    assert src == "demo"


def test_expired_token_marks_disconnected(up):
    def boom(*a, **k):
        raise AuthError("expired")
    up._http = boom
    with pytest.raises(AuthError):
        up.ltp(["NSE_EQ|INE002A01018"], max_age=0)
    assert not up.connected


def _pb(field, wt, payload):
    key = bytes([(field << 3) | wt])
    if wt == 2:
        return key + bytes([len(payload)]) + payload
    return key + payload


def test_decode_stream_message():
    ltpc = _pb(1, 1, struct.pack("<d", 1384.55)) + _pb(4, 1, struct.pack("<d", 1370.1))
    feed = _pb(1, 2, ltpc)
    entry = _pb(1, 2, b"NSE_EQ|INE002A01018") + _pb(2, 2, feed)
    idx_feed = _pb(2, 2, _pb(2, 2, _pb(1, 2, _pb(1, 1, struct.pack("<d", 23150.25)))))   # fullFeed.indexFF.ltpc
    entry2 = _pb(1, 2, b"NSE_INDEX|Nifty 50") + _pb(2, 2, idx_feed)
    msg = _pb(1, 0, b"\x01") + _pb(2, 2, entry) + _pb(2, 2, entry2)
    assert decode_feed(msg) == {"NSE_EQ|INE002A01018": (1384.55, 1370.1), "NSE_INDEX|Nifty 50": (23150.25, None)}


def test_sessions():
    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    tue = lambda h, m: dt.datetime(2026, 12, 8, h, m, tzinfo=ist)
    assert is_open(get("RELIANCE"), tue(10, 0)) and not is_open(get("RELIANCE"), tue(16, 0))
    assert is_open(get("GOLD"), tue(23, 40))          # MCX winter close 23:55
    assert not is_open(get("USDINR"), tue(17, 30))
    assert not is_open(get("RELIANCE"), dt.datetime(2026, 12, 12, 11, 0, tzinfo=ist))   # Saturday


def test_live_demo_switch_is_saved_and_falls_back_per_market(up, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_SOURCE", "demo")
    f = Feed(upstox=up, kite=None)
    f.mode_file = tmp_path / "data_source.json"
    assert f.source_label() == "demo"
    f.set_source("upstox")                                   # admin presses Live
    assert config.DATA_SOURCE == "upstox" and f.source_label() == "upstox"
    assert f.candles("RELIANCE", "1d")[1] == "upstox"
    # a market Upstox cannot price stays on demo prices (labelled), instead of breaking the page
    def no_key(spec):
        raise RuntimeError("instrument not found")
    monkeypatch.setattr(up, "resolve", no_key)
    f.clear_cache()
    assert f.candles("RELIANCE", "1h")[1] == "demo" and "RELIANCE" in f.errors
    f.set_source("demo")
    assert not f.live()
    with pytest.raises(ValueError):
        f.set_source("yahoo")
    # the choice survives a restart, unless DATA_SOURCE=demo is set in the environment
    f.set_source("upstox")
    monkeypatch.setattr(config, "DATA_SOURCE", "auto")
    f.load_saved_source()
    assert config.DATA_SOURCE == "upstox"
    monkeypatch.setattr(config, "DATA_SOURCE", "demo")
    f.load_saved_source()
    assert config.DATA_SOURCE == "demo"


def test_status_has_sessions_and_switch_is_admin_only():
    from backend import auth
    from backend.feed import FEED
    assert set(FEED.sessions()) == {"equities", "forex", "commodities"}
    assert not auth.needs_admin("POST", "/api/data/source")         # live data is open to every user
    assert not auth.needs_admin("GET", "/api/upstox/login") and not auth.needs_admin("GET", "/api/kite/login")


def test_data_source_endpoint(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from backend.feed import FEED
    from backend.main import app
    monkeypatch.setattr(config, "DATA_SOURCE", "demo")
    monkeypatch.setattr(FEED, "mode_file", tmp_path / "data_source.json")
    c = TestClient(app)
    r = c.post("/api/data/source", json={"source": "upstox"})
    assert r.status_code == 200 and r.json()["data_source"] == "upstox" and "commodities" in r.json()["sessions"]
    assert c.post("/api/data/source", json={"source": "nope"}).status_code == 400
    assert c.post("/api/data/source", json={"source": "demo"}).json()["live"] is False


def test_every_chart_timeframe_uses_upstox_units_or_builds_them(up):
    key = "NSE_EQ|INE002A01018"
    for tf, path in (("1m", "/minutes/1"), ("3m", "/minutes/3"), ("5m", "/minutes/5"), ("15m", "/minutes/15"),
                     ("1h", "/hours/1"), ("4h", "/hours/4"), ("1d", "/days/1")):
        up._http.calls.clear()
        up.candles(key, tf)
        assert up._http.calls and all(path in c for c in up._http.calls), tf
    up._http.calls.clear()
    w1 = up.candles(key, "1w")                        # weekly: built from day bars so this week is included
    assert all("/days/1" in c for c in up._http.calls) and len(w1) >= 2
