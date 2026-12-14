"""Event-driven backtester.

* Signals are computed at bar close and filled at the NEXT bar's open (no look-ahead).
* Costs per side from costs.py; ATR stop-loss and optional take-profit are checked intrabar,
  with gap handling (a stop that gaps through fills at the open).
* Walk-forward splits and metrics follow the proposal (§3.1, §4.4).
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from . import indicators as ind
from .costs import cost_rate
from .strategies import Strategy


def periods_per_year(tf: str, asset_class: str) -> float:
    if tf == "1d":
        return 252.0
    if tf == "1w":
        return 52.0
    hours = {"equities": 6.25, "commodities": 23.0, "forex": 24.0}[asset_class]
    step = {"1m": 60, "3m": 180, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400}[tf]
    per_day = hours * 3600 / step
    if step > 3600:          # 4-hour bars restart each session, so a part bar still counts as one
        per_day = math.ceil(per_day)
    return 252.0 * per_day


def run(df: pd.DataFrame, strategy: Strategy, asset_class: str, tf: str,
        params: dict | None = None, start: int = 0, end: int | None = None,
        target: pd.Series | None = None) -> dict:
    """Backtest bars [start, end). Indicators are computed on the full history so the window
    starts warm, but trading only happens inside the window."""
    end = len(df) if end is None else end
    tgt = (strategy.target(df, params) if target is None else target).to_numpy()
    o, h, l, c = (df[k].to_numpy(dtype=float) for k in ("open", "high", "low", "close"))
    a = ind.atr(df, 14).to_numpy()
    t = df["time"].to_numpy()
    buy_c, sell_c = cost_rate(asset_class, tf, "buy"), cost_rate(asset_class, tf, "sell")

    equity = 1.0
    units = 0.0          # signed units held, per 1.0 starting equity
    cash = 1.0
    entry_px = stop = tp = None
    entry_t = None
    blocked_sign = 0     # after a stop, don't re-enter the same direction until the signal resets
    cooldown = getattr(strategy, "cooldown", True)
    curve, trades = [], []
    costs_paid = 0.0
    turnover = 0.0
    s0 = max(start, 1)

    def trade_to(target_units, px, ts, reason):
        nonlocal units, cash, entry_px, stop, tp, entry_t, costs_paid, turnover
        delta = target_units - units
        if abs(delta) < 1e-12:
            return
        notional = abs(delta) * px
        fee = notional * (buy_c if delta > 0 else sell_c)
        cash -= delta * px + fee
        costs_paid += fee
        turnover += notional
        # close record
        if units != 0 and (target_units == 0 or np.sign(target_units) != np.sign(units)):
            side = "long" if units > 0 else "short"
            ret = (px / entry_px - 1) * (1 if units > 0 else -1)
            trades.append({"side": side, "entry_time": int(entry_t), "exit_time": int(ts),
                           "entry": float(entry_px), "exit": float(px), "return_pct": float(ret * 100), "reason": reason})
            entry_px = stop = tp = None
        if target_units != 0 and (units == 0 or np.sign(target_units) != np.sign(units)):
            entry_px, entry_t = px, ts
            if strategy.stop_atr and not math.isnan(a[i - 1]):
                dist = strategy.stop_atr * a[i - 1]
                stop = px - dist if target_units > 0 else px + dist
                if strategy.take_profit_r:
                    tp = px + strategy.take_profit_r * dist * (1 if target_units > 0 else -1)
        units = target_units

    for i in range(s0, end):
        eq_open = cash + units * o[i]
        want = float(tgt[i - 1])
        if blocked_sign and (np.sign(want) != blocked_sign):
            blocked_sign = 0
        if blocked_sign:
            want = 0.0
        want_units = want * max(eq_open, 0) / o[i]
        cur_w = units * o[i] / eq_open if eq_open > 0 else 0
        # rebalance only when the target changes meaningfully (avoids churn from vol scaling)
        if abs(want - cur_w) > 0.1 or (want == 0 and units != 0) or (np.sign(want) != np.sign(cur_w)):
            trade_to(want_units, o[i], t[i], "signal")
        # intrabar stop / take-profit
        if units != 0 and stop is not None:
            if units > 0 and l[i] <= stop:
                trade_to(0.0, min(o[i], stop), t[i], "stop"); blocked_sign = 1 if cooldown else 0
            elif units < 0 and h[i] >= stop:
                trade_to(0.0, max(o[i], stop), t[i], "stop"); blocked_sign = -1 if cooldown else 0
        if units != 0 and tp is not None:
            if units > 0 and h[i] >= tp:
                trade_to(0.0, max(o[i], tp), t[i], "target")
            elif units < 0 and l[i] <= tp:
                trade_to(0.0, min(o[i], tp), t[i], "target")
        equity = cash + units * c[i]
        curve.append((int(t[i]), float(equity)))
    if units != 0 and end - 1 >= s0:
        i = end - 1
        trade_to(0.0, c[end - 1], t[end - 1], "end")
        curve[-1] = (int(t[end - 1]), float(cash))

    eq = pd.Series([e for _, e in curve], index=[ts for ts, _ in curve], dtype=float)
    m = metrics(eq, trades, periods_per_year(tf, asset_class), costs_paid, turnover)
    step = max(1, len(curve) // 400)
    return {"metrics": m, "equity": [{"time": ts, "value": round(v, 6)} for ts, v in curve[::step]],
            "trades": trades[-200:]}


def metrics(eq: pd.Series, trades: list, ppy: float, costs_paid: float = 0.0, turnover: float = 0.0) -> dict:
    if len(eq) < 2:
        return {"bars": len(eq)}
    r = eq.pct_change().dropna()
    years = len(eq) / ppy
    total = eq.iloc[-1] / eq.iloc[0] - 1
    cagr = (eq.iloc[-1] / eq.iloc[0]) ** (1 / years) - 1 if years > 0 and eq.iloc[-1] > 0 else float("nan")
    sd = r.std()
    sharpe = r.mean() / sd * math.sqrt(ppy) if sd > 0 else 0.0
    dn = r[r < 0].std()
    sortino = r.mean() / dn * math.sqrt(ppy) if dn and dn > 0 else 0.0
    dd = (eq / eq.cummax() - 1).min()
    wins = [t for t in trades if t["return_pct"] > 0]
    out = {
        "total_return_pct": total * 100, "cagr_pct": cagr * 100, "sharpe": sharpe, "sortino": sortino,
        "max_drawdown_pct": dd * 100, "volatility_pct": sd * math.sqrt(ppy) * 100,
        "trades": len(trades), "win_rate_pct": (len(wins) / len(trades) * 100) if trades else 0.0,
        "avg_trade_pct": float(np.mean([t["return_pct"] for t in trades])) if trades else 0.0,
        "cost_bps_of_turnover": (costs_paid / turnover * 1e4) if turnover else 0.0,
        "costs_pct_of_capital": costs_paid * 100, "bars": len(eq), "years": years,
    }
    clean = {}
    for k, v in out.items():
        if isinstance(v, (float, np.floating)):
            v = float(v)
            clean[k] = round(v, 4) if math.isfinite(v) else None
        else:
            clean[k] = int(v) if isinstance(v, (np.integer,)) else v
    return clean


def window_start(df: pd.DataFrame, days: float) -> int:
    """Index of the first bar inside the last `days` days of the history (0 = use all of it)."""
    if not days or days <= 0 or not len(df):
        return 0
    t = df["time"].to_numpy()
    return int(np.searchsorted(t, t[-1] - days * 86400, side="left"))


def buy_and_hold(df: pd.DataFrame, asset_class: str, tf: str, start: int = 0, end: int | None = None) -> dict:
    tgt = pd.Series(1.0, index=df.index)
    s = Strategy(id="bh", name="Buy and hold", description="", kind="rules", params={}, stop_atr=None)
    return run(df, s, asset_class, tf, start=start, end=end, target=tgt)


def split(n: int, train: float = 0.6, valid: float = 0.2) -> dict:
    a, b = int(n * train), int(n * (train + valid))
    return {"train": (0, a), "valid": (a, b), "test": (b, n)}


def walk_forward(df: pd.DataFrame, strategy: Strategy, asset_class: str, tf: str,
                 train_bars: int = 250, test_bars: int = 63, tuner=None) -> dict:
    """Rolling re-fit (if a tuner is given) on train_bars, then trade the next test_bars."""
    pieces, params_used = [], []
    i = max(train_bars, 200)
    while i + 5 < len(df):
        params = strategy.params
        if tuner is not None:
            params = tuner(df, strategy, asset_class, tf, i - train_bars, i)["best_params"]
        res = run(df, strategy, asset_class, tf, params=params, start=i, end=min(i + test_bars, len(df)))
        pieces.append(res)
        params_used.append(params)
        i += test_bars
    if not pieces:
        return {"windows": 0}
    # chain window equity curves
    chained, level = [], 1.0
    for p in pieces:
        base = p["equity"][0]["value"] if p["equity"] else 1.0
        for pt in p["equity"]:
            chained.append({"time": pt["time"], "value": level * pt["value"] / base})
        if chained:
            level = chained[-1]["value"]
    eq = pd.Series([x["value"] for x in chained], index=[x["time"] for x in chained])
    trades = [t for p in pieces for t in p["trades"]]
    return {"windows": len(pieces), "metrics": metrics(eq, trades, periods_per_year(tf, asset_class)),
            "equity": chained[:: max(1, len(chained) // 400)], "params": params_used[-1]}
