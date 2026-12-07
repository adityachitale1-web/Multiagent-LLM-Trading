"""Market data feed.

Live prices come from Yahoo Finance through `yfinance` (free; NSE quotes can be delayed by a few
minutes). When Yahoo cannot be reached, or DATA_SOURCE=demo, a synthetic feed with realistic
volatility and trend regimes is used instead so the app always runs. Every response says which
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
from .markets import Market, get

log = logging.getLogger(__name__)

TIMEFRAMES = {"5m": 300, "15m": 900, "1h": 3600, "1d": 86400}
_YF_PERIOD = {"5m": "30d", "15m": "60d", "1h": "1y", "1d": "10y"}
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
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, str], tuple[float, pd.DataFrame, str]] = {}
        self._demo: dict[tuple[str, str], _DemoSeries] = {}
        self._yahoo_ok: bool | None = None if config.DATA_SOURCE == "auto" else (config.DATA_SOURCE == "yahoo")
        self._yahoo_fail_at = 0.0

    # -------------------------------------------------------------- public
    def candles(self, market_id: str, tf: str = "1h") -> tuple[pd.DataFrame, str]:
        """Return (bars, source). Bars have columns time (unix s, UTC), open, high, low, close, volume."""
        if tf not in TIMEFRAMES:
            raise ValueError(f"timeframe must be one of {list(TIMEFRAMES)}")
        m = get(market_id)
        key = (m.id, tf)
        with self._lock:
            hit = self._cache.get(key)
            if hit and time.time() - hit[0] < _TTL[tf]:
                return hit[1], hit[2]
        df, src = None, "demo"
        if self._use_yahoo():
            df = self._yahoo(m, tf)
            if df is not None and len(df) > 30:
                src = "yahoo"
            else:
                df = None
        if df is None:
            df = self._demo_bars(m, tf)
        with self._lock:
            self._cache[key] = (time.time(), df, src)
        return df, src

    def quote(self, market_id: str) -> dict:
        df, src = self.candles(market_id, "5m")
        d1, _ = self.candles(market_id, "1d")
        last = float(df["close"].iloc[-1])
        prev_close = float(d1["close"].iloc[-2]) if len(d1) > 1 else float(df["open"].iloc[0])
        day = df[df["time"] >= int(df["time"].iloc[-1]) - 86400]
        m = get(market_id)
        return {
            "id": m.id, "price": round(last, m.decimals + 1), "change": last - prev_close,
            "change_pct": (last / prev_close - 1) * 100 if prev_close else 0.0,
            "high_24h": float(day["high"].max()), "low_24h": float(day["low"].min()),
            "time": int(df["time"].iloc[-1]), "source": src,
        }

    def fx_to_inr(self, currency: str) -> float:
        if currency == "INR":
            return 1.0
        usdinr = self.quote("USDINR")["price"]
        if currency == "USD":
            return usdinr
        if currency == "JPY":
            return usdinr / self.quote("USDJPY")["price"]
        return usdinr

    # -------------------------------------------------------------- sources
    def _use_yahoo(self) -> bool:
        if self._yahoo_ok is False and config.DATA_SOURCE == "auto":
            # retry Yahoo every 5 minutes after a failure
            return time.time() - self._yahoo_fail_at > 300
        return self._yahoo_ok is not False

    def _yahoo(self, m: Market, tf: str) -> pd.DataFrame | None:
        try:
            import yfinance as yf

            h = yf.Ticker(m.yahoo).history(period=_YF_PERIOD[tf], interval=tf, auto_adjust=True)
            if h is None or h.empty:
                raise RuntimeError("empty response")
            h = h.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]].dropna(
                subset=["open", "high", "low", "close"])
            h = h[(h["high"] >= h["low"]) & (h["close"] > 0)]
            idx = pd.DatetimeIndex(h.index)
            idx = idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC")
            h.insert(0, "time", (idx.asi8 // 10**9).astype("int64"))
            h = h.drop_duplicates("time").reset_index(drop=True)
            self._yahoo_ok = True
            return h
        except Exception as e:  # network blocked, ticker missing, rate limited...
            log.warning("Yahoo failed for %s %s: %s", m.yahoo, tf, e)
            if config.DATA_SOURCE == "auto":
                self._yahoo_ok = False
                self._yahoo_fail_at = time.time()
            return None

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
