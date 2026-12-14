"""Market data feed.

Live prices and candles come from a broker's data API: Zerodha Kite (kite.py) or Upstox (upstox.py),
both covering NSE, MCX and NSE currency futures. With DATA_SOURCE=auto the feed uses Kite when you are
logged in to it, otherwise Upstox when you are logged in to that. Until you log in to one, or with
DATA_SOURCE=demo, a synthetic feed with realistic volatility and trend regimes is used instead so the
app always runs. Every response says which source it came from ("kite", "upstox" or "demo"), so the
UI can label demo data clearly.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import config
from .bars import BUILT_FROM, resample
from .markets import MARKETS, Market, get, is_open
from .kite import KITE, KiteAuthError
from .upstox import UPSTOX, AuthError

log = logging.getLogger(__name__)

# bar size in seconds; the UI labels 1d and 1w as 1D and 1W
TIMEFRAMES = {"1m": 60, "3m": 180, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400, "1w": 604800}
_TTL = {"1m": 10, "3m": 15, "5m": 20, "15m": 30, "1h": 60, "4h": 120, "1d": 300, "1w": 600}
_DEMO_BARS = 1500                   # demo history per timeframe; 4h and 1W are built from the 1h and 1D series
_ANNUAL_VOL = {"equities": 0.22, "commodities": 0.28, "forex": 0.08}


# ---------------------------------------------------------------- demo feed
@dataclass
class _DemoSeries:
    market: Market
    tf: str
    bars: pd.DataFrame = field(default=None)  # type: ignore[assignment]
    rng: np.random.Generator = field(default=None)  # type: ignore[assignment]
    drift: float = 0.0
    regime_left: int = 0

    def _sigma(self) -> float:
        per_year = 252 if self.tf == "1d" else 252 * 24 * 3600 / TIMEFRAMES[self.tf]
        return _ANNUAL_VOL[self.market.asset_class] / np.sqrt(per_year)

    def _next_ret(self) -> float:
        if self.regime_left <= 0:
            # trend regimes: up, down or sideways for a random number of bars
            self.drift = self.rng.choice([-1.0, 0.0, 0.0, 1.0]) * self._sigma() * self.rng.uniform(0.05, 0.2)
            self.regime_left = int(self.rng.integers(40, 160))
        self.regime_left -= 1
        shock = float(np.clip(self.rng.standard_t(4) / np.sqrt(2.0), -8.0, 8.0))  # fat tails, no freak 30-sigma bars
        return self.drift + self._sigma() * shock

    def _make_bar(self, ts: int, open_: float) -> dict:
        r = self._next_ret()
        close = open_ * np.exp(r)
        wick = abs(self.rng.normal(0, self._sigma() * 0.6))
        high = max(open_, close) * (1 + wick)
        low = min(open_, close) * (1 - abs(self.rng.normal(0, self._sigma() * 0.6)))
        vol = float(self.rng.lognormal(10, 0.5))
        return {"time": ts, "open": open_, "high": high, "low": low, "close": close, "volume": vol}

    def _now_bar(self) -> int:
        step = TIMEFRAMES[self.tf]
        return int(time.time()) // step * step

    def init(self, n: int = _DEMO_BARS) -> None:
        seed = int(hashlib.sha256(f"{self.market.id}|{self.tf}".encode()).hexdigest()[:8], 16)
        self.rng = np.random.default_rng(seed)
        step = TIMEFRAMES[self.tf]
        now = self._now_bar()
        start = now - (n - 1) * step
        price = self.market.demo_price
        rows = []
        for i in range(n):
            bar = self._make_bar(start + i * step, price)
            rows.append(bar)
            price = bar["close"]
        self.bars = pd.DataFrame(rows)

    def update(self) -> pd.DataFrame:
        step = TIMEFRAMES[self.tf]
        now = self._now_bar()
        last_ts = int(self.bars["time"].iloc[-1])
        rows = []
        price = float(self.bars["close"].iloc[-1])
        ts = last_ts + step
        while ts <= now:
            bar = self._make_bar(ts, price)
            rows.append(bar)
            price = bar["close"]
            ts += step
        if rows:
            self.bars = pd.concat([self.bars, pd.DataFrame(rows)], ignore_index=True).tail(3000).reset_index(drop=True)
        # the forming bar ticks a little on every poll
        i = self.bars.index[-1]
        c = float(self.bars.at[i, "close"]) * np.exp(self.rng.normal(0, self._sigma() * 0.15))
        self.bars.at[i, "close"] = c
        self.bars.at[i, "high"] = max(float(self.bars.at[i, "high"]), c)
        self.bars.at[i, "low"] = min(float(self.bars.at[i, "low"]), c)
        return self.bars.copy()


class Feed:
    def __init__(self, upstox=UPSTOX, kite=KITE) -> None:
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, str], tuple[float, pd.DataFrame, str]] = {}
        self._demo: dict[tuple[str, str], _DemoSeries] = {}
        self.providers = [p for p in (kite, upstox) if p is not None]      # in order of preference
        self.errors: dict[str, str] = {}      # market id -> last data error
        self.mode_file = config.DATA_DIR / "data_source.json"

    # -------------------------------------------------------------- live / demo switch
    def load_saved_source(self) -> None:
        """Use the data source an admin chose in the app last time (kept across restarts).
        DATA_SOURCE=demo in the environment (tests, offline development) always wins."""
        if config.DATA_SOURCE == "demo":
            return
        try:
            src = json.loads(self.mode_file.read_text()).get("source")
        except Exception:
            return
        if src in config.DATA_SOURCES:
            config.DATA_SOURCE = src

    def set_source(self, source: str) -> None:
        """Switch between live prices (Upstox, Kite, or whichever is logged in) and demo prices."""
        source = (source or "").lower()
        if source not in config.DATA_SOURCES:
            raise ValueError(f"data source must be one of {list(config.DATA_SOURCES)}")
        before = self.up
        config.DATA_SOURCE = source
        try:
            self.mode_file.write_text(json.dumps({"source": source, "at": time.time()}))
        except OSError as e:
            log.warning("could not save the data source: %s", e)
        if before is not None and before is not self.up:
            try:
                before.stop_stream()
            except Exception:
                pass
        self.clear_cache()

    def sessions(self) -> dict:
        """Whether each exchange session is trading right now (IST, Monday to Friday, holidays not modelled)."""
        out = {}
        for ac, label, hours in (("equities", "NSE stocks and indices", "9:15 AM to 3:30 PM IST"),
                                 ("forex", "NSE currency futures", "9:00 AM to 5:00 PM IST"),
                                 ("commodities", "MCX commodities", "9:00 AM to 11:30 PM IST (11:55 PM in winter)")):
            m = next((x for x in MARKETS if x.asset_class == ac), None)
            if m is not None:
                out[ac] = {"label": label, "hours": hours, "open": is_open(m)}
        return out

    # -------------------------------------------------------------- public
    @property
    def up(self):
        """The live data provider in use right now (Kite or Upstox), or None on demo data."""
        if config.DATA_SOURCE == "demo":
            return None
        for p in self.providers:
            if config.DATA_SOURCE in ("auto", p.name) and p.connected:
                return p
        return None

    def live(self) -> bool:
        """True when prices come from a broker's data API."""
        return self.up is not None

    def source_label(self) -> str:
        p = self.up
        return p.name if p else "demo"

    def candles(self, market_id: str, tf: str = "1h") -> tuple[pd.DataFrame, str]:
        """Return (bars, source). Bars have columns time (unix s, UTC), open, high, low, close, volume."""
        if tf not in TIMEFRAMES:
            raise ValueError(f"timeframe must be one of {list(TIMEFRAMES)}")
        m = get(market_id)
        key = (m.id, tf)
        with self._lock:
            hit = self._cache.get(key)
            if hit and time.time() - hit[0] < _TTL[tf] and hit[2] == self.source_label():
                return self._with_last_price(m, hit[1], hit[2]), hit[2]
        df, src = None, "demo"
        p = self.up
        if p is not None:
            df = self._live_bars(p, m, tf)
            if df is not None:
                src = p.name
            # otherwise this one market shows demo prices, labelled "demo", and the reason is in self.errors
        if df is None:
            df = self._demo_bars(m, tf)
        with self._lock:
            self._cache[key] = (time.time(), df, src)
        return self._with_last_price(m, df, src), src

    def quote(self, market_id: str) -> dict:
        m = get(market_id)
        df, src = self.candles(market_id, "5m")
        d1, _ = self.candles(market_id, "1d")
        last = float(df["close"].iloc[-1])
        prev_close = float(d1["close"].iloc[-2]) if len(d1) > 1 else float(df["open"].iloc[0])
        if src != "demo":
            lp = self._last_price(m)
            if lp and lp.get("cp"):
                prev_close = float(lp["cp"])
        day = df[df["time"] >= int(df["time"].iloc[-1]) - 86400]
        return {
            "id": m.id, "price": round(last, m.decimals + 1), "change": last - prev_close,
            "change_pct": (last / prev_close - 1) * 100 if prev_close else 0.0,
            "high_24h": float(day["high"].max()), "low_24h": float(day["low"].min()),
            "time": int(df["time"].iloc[-1]), "source": src,
        }

    def fx_to_inr(self, currency: str) -> float:
        if currency == "INR":
            return 1.0
        if currency == "JPY":                      # JPYINR is quoted per 100 yen
            return self.quote("JPYINR")["price"] / 100
        return self.quote("USDINR")["price"]       # USD

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()
        self.errors.clear()

    def start_stream(self) -> None:
        """Start the provider's WebSocket stream for every market we can resolve (no-op without websocket-client)."""
        p = self.up
        if p is None:
            return
        keys = self._all_keys(p)
        if keys:
            p.start_stream(keys)

    # -------------------------------------------------------------- sources
    def _live_bars(self, p, m: Market, tf: str) -> pd.DataFrame | None:
        # m.upstox is the market's lookup spec (EQ:..., INDEX:..., FUT:...); both providers read it
        try:
            df = p.candles(p.resolve(m.upstox), tf)
            if len(df) < 2:
                raise RuntimeError("no candles returned")
            self.errors.pop(m.id, None)
            return df
        except (AuthError, KiteAuthError) as e:
            p.last_error = str(e)
            self.errors[m.id] = str(e)
        except Exception as e:  # network, unknown instrument, rate limit, plan without data...
            log.warning("%s failed for %s %s: %s", p.label, m.id, tf, e)
            self.errors[m.id] = str(e)
            p.last_error = f"{m.id}: {e}"
        return None

    def _all_keys(self, p) -> list[str]:
        keys = []
        for x in MARKETS:
            try:
                keys.append(p.resolve(x.upstox))
            except Exception as e:
                self.errors[x.id] = str(e)
        return keys

    def _last_price(self, m: Market) -> dict | None:
        """One batched quote call covers every market (or the WebSocket stream, when it runs)."""
        p = self.up
        if p is None:
            return None
        try:
            key = p.resolve(m.upstox)
            return p.ltp(list(dict.fromkeys([key, *self._all_keys(p)]))).get(key)
        except Exception as e:
            self.errors[m.id] = str(e)
            return None

    def _with_last_price(self, m: Market, df: pd.DataFrame, src: str) -> pd.DataFrame:
        """Fold the latest traded price into the forming bar, so prices move between candle refreshes."""
        if src == "demo" or df.empty:
            return df
        lp = self._last_price(m)
        if not lp:
            return df
        df = df.copy()
        i = df.index[-1]
        p = float(lp["price"])
        df.at[i, "close"] = p
        df.at[i, "high"] = max(float(df.at[i, "high"]), p)
        df.at[i, "low"] = min(float(df.at[i, "low"]), p)
        return df

    def _demo_bars(self, m: Market, tf: str) -> pd.DataFrame:
        if tf in BUILT_FROM:
            # 4h and 1W demo bars are built from the 1h and 1D demo series, the same way as for Kite
            return resample(self._demo_bars(m, BUILT_FROM[tf]), tf)
        key = (m.id, tf)
        s = self._demo.get(key)
        if s is None:
            s = _DemoSeries(m, tf)
            s.init()
            self._demo[key] = s
        df = s.update()
        if tf != "5m":
            # keep every timeframe consistent with the 5-minute "live" price
            base = self._demo_bars(m, "5m")
            ratio = float(base["close"].iloc[-1]) / float(df["close"].iloc[-1])
            df[["open", "high", "low", "close"]] *= ratio
        return df


FEED = Feed()
