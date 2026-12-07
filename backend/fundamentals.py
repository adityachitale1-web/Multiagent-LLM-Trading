"""Fundamental inputs for the fundamental analyst.

Equities: valuation and quality ratios. Upstox does not publish these, so the app reads them from
data/fundamentals.json if you provide it (e.g. exported from Screener.in or your terminal), keyed by
market id: {"RELIANCE": {"pe": 24.1, "roe": 0.09, "earnings_growth": 0.05, "debt_to_equity": 40}}.
Without that file, live mode uses the price-based value signal only and demo mode uses demo ratios.
Commodities and forex have no earnings, so the analyst uses a long-horizon *value* signal
(price relative to its multi-year average, as in Asness, Moskowitz & Pedersen (2013),
"Value and Momentum Everywhere", Journal of Finance 68(3)) plus macro context.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time

import numpy as np

from . import config
from .feed import FEED
from .markets import get

log = logging.getLogger(__name__)
_cache: dict[str, tuple[float, dict]] = {}

_FIELDS = {k: k for k in ("pe", "forward_pe", "pb", "roe", "net_margin", "revenue_growth", "earnings_growth",
                          "debt_to_equity", "dividend_yield", "market_cap")}
_SECTOR_PE = {"Financials": 17, "IT": 26, "Energy": 18, "Consumer": 45, "Telecom": 40, "Industrials": 30,
              "Auto": 26, "Index": 22}


def _user_fundamentals() -> dict:
    f = config.DATA_DIR / "fundamentals.json"
    try:
        raw = json.loads(f.read_text())
        return {k: {kk: vv for kk, vv in v.items() if kk in _FIELDS.values() and vv is not None} for k, v in raw.items()}
    except FileNotFoundError:
        return {}
    except Exception as e:
        log.warning("could not read %s: %s", f, e)
        return {}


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
        if src != "demo":
            info = _user_fundamentals().get(m.id)
            if info:
                out["source"] = "fundamentals.json"
        if not info and src != "demo":
            out["source"] = "price only (add data/fundamentals.json for ratios)"
        elif not info:
            # deterministic demo values around sector norms (clearly marked as demo)
            h = int(hashlib.md5(m.id.encode()).hexdigest()[:8], 16)
            rnd = np.random.default_rng(h)
            pe0 = _SECTOR_PE.get(m.sector, 25)
            info = {"pe": round(pe0 * rnd.uniform(0.7, 1.4), 1), "pb": round(rnd.uniform(1.5, 9), 2),
                    "roe": round(rnd.uniform(0.08, 0.3), 3), "net_margin": round(rnd.uniform(0.05, 0.25), 3),
                    "revenue_growth": round(rnd.uniform(-0.05, 0.2), 3), "earnings_growth": round(rnd.uniform(-0.1, 0.3), 3),
                    "debt_to_equity": round(rnd.uniform(5, 120), 1)}
            out["source"] = "demo"
        out.update(info or {})
        out["sector_pe"] = _SECTOR_PE.get(m.sector, 25)
    _cache[m.id] = (time.time(), out)
    return out
