"""Point-in-time features, labels, time splits and metrics shared by the three models.

Every feature on bar t uses bars up to and including t only (the same rule as indicators.py), and the
label is the direction of the NEXT bar. The last bar has no label: it is the one the desk decides on.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from .. import indicators as ind

FEATURES = ["r1", "r3", "r5", "r10", "r20", "rsi14", "rsi2", "macd_h", "adx", "atr_pct", "d_sma20", "d_sma50",
            "d_sma200", "bb_pos", "stoch_k", "vol20", "vol_ratio", "volume_z", "range"]


def features(df: pd.DataFrame) -> pd.DataFrame:
    """Indicator features for the XGBoost model, one row per bar (NaN while an indicator warms up)."""
    c = df["close"]
    lr = np.log(c).diff()
    vol20 = lr.rolling(20, min_periods=10).std()
    sd = vol20.replace(0, np.nan)
    _, _, hist = ind.macd(c)
    bu, bm, bl = ind.bollinger(c)
    k, _ = ind.stoch(df)
    lv = np.log(df["volume"].clip(lower=1))
    sma200 = ind.sma(c, 200)
    out = pd.DataFrame({
        "r1": lr / sd,
        "r3": np.log(c / c.shift(3)) / sd,
        "r5": np.log(c / c.shift(5)) / sd,
        "r10": np.log(c / c.shift(10)) / sd,
        "r20": np.log(c / c.shift(20)) / sd,
        "rsi14": ind.rsi(c, 14) / 50 - 1,
        "rsi2": ind.rsi(c, 2) / 50 - 1,
        "macd_h": hist / c / sd,
        "adx": ind.adx(df) / 100,
        "atr_pct": ind.atr(df) / c / sd,
        "d_sma20": (c / ind.sma(c, 20) - 1) / sd,
        "d_sma50": (c / ind.sma(c, 50) - 1) / sd,
        "d_sma200": ((c / sma200 - 1) / sd).fillna(0.0),     # 0 until 200 bars exist
        "bb_pos": (c - bm) / (bu - bl).replace(0, np.nan),
        "stoch_k": k / 50 - 1,
        "vol20": vol20 * 100,
        "vol_ratio": lr.rolling(5, min_periods=3).std() / sd,
        "volume_z": (lv - lv.rolling(20, min_periods=10).mean()) / lv.rolling(20, min_periods=10).std().replace(0, np.nan),
        "range": (df["high"] - df["low"]) / c / sd,
    }, index=df.index)
    return out.replace([np.inf, -np.inf], np.nan).clip(-10, 10)


SEQ_FEATURES = ["r1", "range", "body", "rsi14", "volume_z"]


def sequence_inputs(df: pd.DataFrame) -> pd.DataFrame:
    """Per-bar inputs for the LSTM: what one bar looked like, scaled by recent volatility."""
    c, o = df["close"], df["open"]
    lr = np.log(c).diff()
    sd = lr.rolling(20, min_periods=10).std().replace(0, np.nan)
    lv = np.log(df["volume"].clip(lower=1))
    out = pd.DataFrame({
        "r1": lr / sd,
        "range": (df["high"] - df["low"]) / c / sd,
        "body": np.log(c / o) / sd,
        "rsi14": ind.rsi(c, 14) / 50 - 1,
        "volume_z": (lv - lv.rolling(20, min_periods=10).mean()) / lv.rolling(20, min_periods=10).std().replace(0, np.nan),
    }, index=df.index)
    return out.replace([np.inf, -np.inf], np.nan).clip(-6, 6)


def labels(df: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """(up, fwd): 1.0 if the next bar closes higher (NaN on the last bar), and the next bar's log return."""
    c = df["close"]
    fwd = np.log(c.shift(-1) / c)
    up = (fwd > 0).astype(float).where(fwd.notna())
    return up, fwd


# ---------------------------------------------------------------- time split
PROPOSAL = ("2022-01-01", "2024-01-01")       # train ..2021, validation 2022-23, test 2024+ (proposal §4)


def split(times: pd.Series, labelled: np.ndarray) -> dict:
    """Index arrays for train / validation / test, strictly in time order, never shuffled.
    Uses the proposal's calendar split when the history covers it, otherwise 60/20/20 by time."""
    idx = np.flatnonzero(labelled)
    t = pd.to_datetime(times.iloc[idx], unit="s", utc=True)
    a, b = (pd.Timestamp(x, tz="UTC") for x in PROPOSAL)
    if len(idx) and t.min() < pd.Timestamp("2019-01-01", tz="UTC") and t.max() >= pd.Timestamp("2024-06-01", tz="UTC"):
        tr, va, te = idx[(t < a).to_numpy()], idx[((t >= a) & (t < b)).to_numpy()], idx[(t >= b).to_numpy()]
        method = "proposal calendar split: train to 2021, validation 2022-23, test 2024 onward"
    else:
        n = len(idx)
        i1, i2 = int(n * 0.6), int(n * 0.8)
        tr, va, te = idx[:i1], idx[i1:i2], idx[i2:]
        method = "chronological 60/20/20 split (history too short for the proposal's 2015-21 / 2022-23 / 2024+ split)"
    return {"train": tr, "val": va, "test": te, "method": method}


def span(times: pd.Series, idx: np.ndarray) -> list[str]:
    if len(idx) == 0:
        return ["", ""]
    f = lambda x: pd.to_datetime(int(times.iloc[x]), unit="s", utc=True).strftime("%Y-%m-%d %H:%M")   # noqa: E731
    return [f(idx[0]), f(idx[-1])]


def bars_per_year(times: pd.Series) -> float:
    yrs = (float(times.iloc[-1]) - float(times.iloc[0])) / (365.25 * 86400)
    return len(times) / yrs if yrs > 0 else 252.0


# ---------------------------------------------------------------- metrics
def auc(y: np.ndarray, p: np.ndarray) -> float:
    """Area under the ROC curve (rank formula, ties averaged)."""
    y, p = np.asarray(y, float), np.asarray(p, float)
    pos, neg = (y == 1).sum(), (y == 0).sum()
    if pos == 0 or neg == 0:
        return float("nan")
    r = pd.Series(p).rank().to_numpy()
    return float((r[y == 1].sum() - pos * (pos + 1) / 2) / (pos * neg))


def classification(y: np.ndarray, p: np.ndarray, fwd: np.ndarray, per_year: float, cost: float = 0.0) -> dict:
    """Out-of-sample scores of an up-probability forecast, plus what trading its sign would have made."""
    y, p, fwd = (np.asarray(a, float) for a in (y, p, fwd))
    eps = 1e-7
    pos = np.sign(p - 0.5)
    turn = np.abs(np.diff(np.concatenate([[0.0], pos])))
    pnl = pos * fwd - cost * turn
    sd = pnl.std()
    return {"n": int(len(y)), "accuracy": round(float(((p > 0.5) == (y == 1)).mean()), 4),
            "auc": round(auc(y, p), 4),
            "log_loss": round(float(-np.mean(y * np.log(p + eps) + (1 - y) * np.log(1 - p + eps))), 4),
            "up_share": round(float(y.mean()), 4),
            "majority_accuracy": round(float(max(y.mean(), 1 - y.mean())), 4),
            "strategy_return_pct": round(float(np.expm1(pnl.sum()) * 100), 2),
            "buy_hold_return_pct": round(float(np.expm1(fwd.sum()) * 100), 2),
            "sharpe": round(float(pnl.mean() / sd * math.sqrt(per_year)), 2) if sd > 0 else 0.0}


# ---------------------------------------------------------------- replay of the rule-based agents
def tech_rules(df: pd.DataFrame) -> pd.Series:
    """TECH's offline rule score on every bar (vectorised copy of agents.technical's rules mode)."""
    c = df["close"]
    s = pd.Series(0.0, index=df.index)
    sma50, sma200 = ind.sma(c, 50), ind.sma(c, 200)
    d = (c / sma50 - 1) * 100
    s += (0.3 * np.tanh(d / 2)).where(sma50.notna() & (sma50 != 0), 0.0)
    s += pd.Series(np.where(c > sma200, 0.2, -0.2), index=df.index).where(sma200.notna() & (sma200 != 0), 0.0)
    _, _, h = ind.macd(c)
    hp = h.shift(1)
    s += 0.25 * np.sign(h) * np.where(h.abs() > hp.abs(), 1.0, 0.5)
    r = ind.rsi(c, 14)
    s += np.where(r > 70, -0.2, np.where(r < 30, 0.2, 0.15 * (r - 50) / 20))
    a = ind.adx(df).fillna(20).replace(0, 20)
    s *= 0.6 + 0.4 * np.minimum(1.0, a / 30)
    return s.clip(-1, 1).fillna(0.0)


def quant_rules(df: pd.DataFrame, strategy_ids: list[str]) -> pd.Series:
    """QUANT's rule-based score on every bar: the mean of the selected strategies' targets."""
    from ..store import STRATEGIES
    cols = []
    for sid in strategy_ids:
        st = STRATEGIES.get(sid)
        if st:
            cols.append(st.target(df).to_numpy())
    if not cols:
        return pd.Series(0.0, index=df.index)
    return pd.Series(np.clip(np.mean(cols, axis=0), -1, 1), index=df.index)


def prob_to_score(p: float) -> float:
    """Up-probability to a desk score in -1..+1: 50% is 0, 62.5% is +0.5, 75% or more is +1."""
    return float(np.clip((p - 0.5) * 4, -1, 1))
