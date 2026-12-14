"""Cross-asset correlation engine.

Rolling Pearson correlations of log returns between the app's markets, on the same candles the desks
trade (Kite or Upstox, demo otherwise). Three uses:

* a matrix of the latest correlations over a window, for any set of markets
* rolling correlation series for named macro pairs (oil vs energy equities, the rupee vs Nifty,
  gold vs the dollar and so on), with the window's mean and range so a break in a usual relationship
  stands out
* a check before every new entry: if the new trade is highly correlated with something the desk already
  holds in the same effective direction, RISK halves its size (guardrails.py), so one bet cannot
  enter twice under two names

Returns are aligned on bar time (inner join), so markets with different sessions are compared only on
bars where both traded. Everything is computed in pandas and is deterministic.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from .feed import FEED
from .markets import get

# macro pairs the app can price from Indian exchanges; why each one matters is shown in the UI
PAIRS = [
    ("CRUDEOIL", "RELIANCE", "Oil vs the largest energy stock"),
    ("CRUDEOIL", "USDINR", "Oil vs the rupee (India imports most of its oil)"),
    ("USDINR", "NIFTY50", "Rupee vs Indian equities (foreign flows)"),
    ("GOLD", "USDINR", "Gold in rupees vs the dollar"),
    ("GOLD", "SILVER", "Gold vs silver"),
    ("USDJPY", "GOLD", "Dollar-yen vs gold (real-yield proxy)"),
    ("HDFCBANK", "BANKNIFTY", "Largest bank vs the bank index"),
    ("EURUSD", "GOLD", "Euro-dollar vs gold (dollar strength)"),
]
NOT_AVAILABLE = ("US 10Y Treasury yields and other bond yields are not sold by Kite or Upstox, so pairs such as "
                 "USDJPY vs US 10Y cannot be computed from the app's feed; USDJPY vs GOLD is shown as a real-yield proxy.")


def returns(market_id: str, tf: str = "1d") -> pd.Series:
    df, _ = FEED.candles(market_id, tf)
    df = df.iloc[:-1]                                             # closed bars only
    r = np.log(df["close"].astype(float)).diff()
    return pd.Series(r.values, index=df["time"].astype(int).values, name=market_id).dropna()


def _aligned(a: str, b: str, tf: str) -> pd.DataFrame:
    return pd.concat([returns(a, tf), returns(b, tf)], axis=1, join="inner").dropna()


def _f(x) -> float | None:
    x = float(x)
    return round(x, 4) if math.isfinite(x) else None


def pair(a: str, b: str, tf: str = "1d", window: int = 20) -> dict:
    get(a), get(b)
    df = _aligned(a, b, tf)
    roll = df[a].rolling(window).corr(df[b]).dropna()
    full = df[a].corr(df[b]) if len(df) > 2 else float("nan")
    last = roll.iloc[-1] if len(roll) else float("nan")
    out = {"a": a, "b": b, "tf": tf, "window": window, "bars": len(df), "latest": _f(last), "full_period": _f(full),
           "mean": _f(roll.mean()) if len(roll) else None, "min": _f(roll.min()) if len(roll) else None,
           "max": _f(roll.max()) if len(roll) else None,
           "series": [{"time": int(t), "value": _f(v)} for t, v in roll.tail(250).items()]}
    if len(roll) > 5 and roll.std() > 0:
        out["z"] = _f((last - roll.mean()) / roll.std())          # how unusual the latest reading is
        out["break"] = abs(out["z"] or 0) >= 2
    return out


def matrix(markets: list[str], tf: str = "1d", window: int = 60) -> dict:
    cols = []
    for mid in markets:
        try:
            cols.append(returns(mid, tf).tail(window * 3))
        except Exception:
            continue
    if not cols:
        return {"markets": [], "values": []}
    df = pd.concat(cols, axis=1, join="outer").sort_index()
    df = df.tail(window)
    c = df.corr(min_periods=max(5, window // 3))
    ids = list(c.columns)
    return {"markets": ids, "tf": tf, "window": window, "bars": len(df),
            "values": [[_f(c.loc[i, j]) for j in ids] for i in ids]}


def macro_pairs(tf: str = "1d", window: int = 20) -> dict:
    rows = []
    for a, b, why in PAIRS:
        try:
            rows.append({**pair(a, b, tf, window), "why": why})
        except Exception as e:
            rows.append({"a": a, "b": b, "why": why, "error": str(e)})
    return {"pairs": rows, "note": NOT_AVAILABLE}


def exposure_check(market_id: str, direction: int, positions: list[dict], tf: str = "1d", window: int = 60,
                   threshold: float = 0.7) -> dict | None:
    """The open position this trade would double up on, if any: |corr| >= threshold with the same
    effective direction (a short in a negatively correlated market counts as the same bet)."""
    worst = None
    for p in positions:
        if p["market"] == market_id:
            continue
        try:
            df = _aligned(market_id, p["market"], tf).tail(window)
            if len(df) < 10:
                continue
            c = float(df[market_id].corr(df[p["market"]]))
        except Exception:
            continue
        held = 1 if p["qty"] > 0 else -1
        same_bet = c * direction * held                     # > 0: the two positions win and lose together
        if abs(c) >= threshold and same_bet > 0 and (worst is None or abs(c) > abs(worst["corr"])):
            worst = {"with": p["market"], "corr": round(c, 3), "held": "long" if held > 0 else "short"}
    return worst
