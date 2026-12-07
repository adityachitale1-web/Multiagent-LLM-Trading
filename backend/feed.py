"""Market data feed.

Live prices and candles come from Upstox (NSE, MCX and NSE currency futures; see upstox.py).
Until you log in to Upstox, or with DATA_SOURCE=demo, a synthetic feed with realistic volatility
and trend regimes is used instead so the app always runs. Every response says which
source it came from, so the UI can label demo data clearly.
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import config
from .markets import MARKETS, Market, get
from .upstox import UPSTOX, AuthError

log = logging.getLogger(__name__)

TIMEFRAMES = {"5m": 300, "15m": 900, "1h": 3600, "1d": 86400}
_TTL = {"5m": 20, "15m": 30, "1h": 60, "1d": 300}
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
        shock = self.rng.standard_t(4) / np.sqrt(2.0)  # fat tails
        return self.drift + self._sigma() * shock

    def _make_bar(self, ts: int, open_: float) -> dict:
        r = self._next_ret()
        close = open_ * np.exp(r)
        wick = abs(self.rng.normal(0, self._sigma() * 0.6))
        high = max(open_, close) * (1 + wick)
        low = min(open_, close) * (1 - abs(self.rng.normal(0, self._sigma() * 0.6)))
        vol = float(self.rng.lognormal(10, 0.5))
        return {"time": ts, "open": open_, "high": high, "low": low, "close": close, "volume": vol}

    def init(self, n: int = 1500) -> None:
        seed = int(hashlib.sha256(f"{self.market.id}|{self.tf}".encode()).hexdigest()[:8], 16)
        self.rng = np.random.default_rng(seed)
        step = TIMEFRAMES[self.tf]
        now = int(time.time()) // step * step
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
        now = int(time.time()) // step * step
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
    def __init__(self, upstox=UPSTOX) -> None:
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, str], tuple[float, pd.DataFrame, str]] = {}
        self._demo: dict[tuple[str, str], _DemoSeries] = {}
        self.up = upstox
        self.errors: dict[str, str] = {}      # market id -> last Upstox error

    # -------------------------------------------------------------- public
    def live(self) -> bool:
        """True when prices come from Upstox."""
        return config.DATA_SOURCE != "demo" and self.up.connected

    def source_label(self) -> str:
        return "upstox" if self.live() else "demo"

    def candles(self, market_id: str, tf: str = "1h") -> tuple[pd.DataFrame, str]:
        """Return (bars, source). Bars have columns time (unix s, UTC), open, high, low, close, volume."""
        if tf not in TIMEFRAMES:
            raise ValueError(f"timeframe must be one of {list(TIMEFRAMES)}")
        m = get(market_id)
        key = (m.id, tf)
        with self._lock:
            hit = self._cache.get(key)
            if hit and time.time() - hit[0] < _TTL[tf] and (hit[2] == "upstox") == self.live():
                return self._with_last_price(m, hit[1], hit[2]), hit[2]
        df, src = None, "demo"
        if self.live():
            df = self._upstox(m, tf)
            if df is not None:
                src = "upstox"
            elif config.DATA_SOURCE == "upstox":
                raise RuntimeError(f"Upstox data unavailable for {m.id}: {self.errors.get(m.id)}")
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
        if src == "upstox":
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
        """Start Upstox's WebSocket stream for every market we can resolve (no-op without the SDK)."""
        if not self.live():
            return
        keys = self._all_keys()
        if keys:
            self.up.start_stream(keys)

    # -------------------------------------------------------------- sources
    def _upstox(self, m: Market, tf: str) -> pd.DataFrame | None:
        try:
            df = self.up.candles(self.up.resolve(m.upstox), tf)
            if len(df) < 2:
                raise RuntimeError("no candles returned")
            self.errors.pop(m.id, None)
            return df
        except AuthError as e:
            self.up.last_error = str(e)
            self.errors[m.id] = str(e)
        except Exception as e:  # network, unknown instrument, rate limit...
            log.warning("Upstox failed for %s %s: %s", m.id, tf, e)
            self.errors[m.id] = str(e)
            self.up.last_error = f"{m.id}: {e}"
        return None

    def _all_keys(self) -> list[str]:
        keys = []
        for x in MARKETS:
            try:
                keys.append(self.up.resolve(x.upstox))
            except Exception as e:
                self.errors[x.id] = str(e)
        return keys

    def _last_price(self, m: Market) -> dict | None:
        """One batched LTP call covers every market (or the WebSocket stream, when it runs)."""
        try:
            key = self.up.resolve(m.upstox)
            return self.up.ltp(list(dict.fromkeys([key, *self._all_keys()]))).get(key)
        except Exception as e:
            self.errors[m.id] = str(e)
            return None

    def _with_last_price(self, m: Market, df: pd.DataFrame, src: str) -> pd.DataFrame:
        """Fold the latest traded price into the forming bar, so prices move between candle refreshes."""
        if src != "upstox" or df.empty:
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
