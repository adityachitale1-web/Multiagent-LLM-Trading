"""Fundamental inputs for the fundamental analyst.

Equities: valuation and quality ratios from Yahoo Finance (latest available filing data).
Commodities and forex have no earnings, so the analyst uses a long-horizon *value* signal
(price relative to its multi-year average, as in Asness, Moskowitz & Pedersen (2013),
"Value and Momentum Everywhere", Journal of Finance 68(3)) plus macro context.
"""
from __future__ import annotations

import hashlib
import logging
import time

import numpy as np

from . import config
from .feed import FEED
from .markets import get

log = logging.getLogger(__name__)
_cache: dict[str, tuple[float, dict]] = {}

_FIELDS = {
    "trailingPE": "pe", "forwardPE": "forward_pe", "priceToBook": "pb", "returnOnEquity": "roe",
    "profitMargins": "net_margin", "revenueGrowth": "revenue_growth", "earningsGrowth": "earnings_growth",
    "debtToEquity": "debt_to_equity", "dividendYield": "dividend_yield", "marketCap": "market_cap",
}
_SECTOR_PE = {"Financials": 17, "IT": 26, "Energy": 18, "Consumer": 45, "Telecom": 40, "Industrials": 30,
              "Auto": 26, "Index": 22}


def get_fundamentals(market_id: str) -> dict:
    m = get(market_id)
    hit = _cache.get(m.id)
    if hit and time.time() - hit[0] < 6 * 3600:
        return hit[1]
    d1, src = FEED.candles(m.id, "1d")
    c = d1["close"]
    win = min(len(c), 756)
    z = float((c.iloc[-1] - c.iloc[-win:].mean()) / (c.iloc[-win:].std() + 1e-12))
    out = {"value_z": z, "ret_1y": float(c.iloc[-1] / c.iloc[-min(len(c), 252)] - 1), "source": src}
    if m.asset_class == "equities" and m.sector != "Index":
        info = None
        if src == "yahoo" and config.DATA_SOURCE != "demo":
            try:
                import yfinance as yf
                raw = yf.Ticker(m.yahoo).info or {}
                info = {v: raw.get(k) for k, v in _FIELDS.items() if raw.get(k) is not None}
                out["source"] = "yahoo"
            except Exception as e:
                log.warning("fundamentals failed for %s: %s", m.id, e)
        if not info:
            # deterministic demo values around sector norms (clearly marked as demo)
            h = int(hashlib.md5(m.id.encode()).hexdigest()[:8], 16)
            rnd = np.random.default_rng(h)
            pe0 = _SECTOR_PE.get(m.sector, 25)
            info = {"pe": round(pe0 * rnd.uniform(0.7, 1.4), 1), "pb": round(rnd.uniform(1.5, 9), 2),
                    "roe": round(rnd.uniform(0.08, 0.3), 3), "net_margin": round(rnd.uniform(0.05, 0.25), 3),
                    "revenue_growth": round(rnd.uniform(-0.05, 0.2), 3), "earnings_growth": round(rnd.uniform(-0.1, 0.3), 3),
                    "debt_to_equity": round(rnd.uniform(5, 120), 1)}
            out["source"] = "demo"
        out.update(info)
        out["sector_pe"] = _SECTOR_PE.get(m.sector, 25)
    _cache[m.id] = (time.time(), out)
    return out
