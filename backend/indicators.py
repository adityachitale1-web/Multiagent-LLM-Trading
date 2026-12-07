"""Technical indicators. Every function only uses data up to and including the current bar,
so values never look ahead (checked by tests/test_lookahead.py)."""
from __future__ import annotations

import numpy as np
import pandas as pd


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(int(n), min_periods=int(n)).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=int(n), adjust=False, min_periods=int(n)).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    rs = up / dn.replace(0, np.nan)
    out = 100 - 100 / (1 + rs)
    return out.where(dn != 0, 100.0).where(up.notna())


def true_range(df: pd.DataFrame) -> pd.Series:
    pc = df["close"].shift(1)
    return pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return true_range(df).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9):
    line = ema(close, fast) - ema(close, slow)
    sig = line.ewm(span=signal, adjust=False, min_periods=signal).mean()
    return line, sig, line - sig


def bollinger(close: pd.Series, n: int = 20, k: float = 2.0):
    mid = sma(close, n)
    sd = close.rolling(int(n), min_periods=int(n)).std()
    return mid + k * sd, mid, mid - k * sd


def adx(df: pd.DataFrame, n: int = 14) -> pd.Series:
    up = df["high"].diff()
    dn = -df["low"].diff()
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = atr(df, n)
    plus_di = 100 * pd.Series(plus_dm, index=df.index).ewm(alpha=1 / n, adjust=False, min_periods=n).mean() / tr
    minus_di = 100 * pd.Series(minus_dm, index=df.index).ewm(alpha=1 / n, adjust=False, min_periods=n).mean() / tr
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    return dx.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def stoch(df: pd.DataFrame, n: int = 14, d: int = 3):
    lo = df["low"].rolling(n, min_periods=n).min()
    hi = df["high"].rolling(n, min_periods=n).max()
    k = 100 * (df["close"] - lo) / (hi - lo).replace(0, np.nan)
    return k, k.rolling(d, min_periods=d).mean()


def vwap(df: pd.DataFrame) -> pd.Series:
    """Session VWAP (resets each UTC day)."""
    day = pd.to_datetime(df["time"], unit="s").dt.date
    tp = (df["high"] + df["low"] + df["close"]) / 3
    pv = (tp * df["volume"]).groupby(day).cumsum()
    v = df["volume"].groupby(day).cumsum().replace(0, np.nan)
    return pv / v


def realized_vol(close: pd.Series, n: int = 20) -> pd.Series:
    return np.log(close).diff().rolling(n, min_periods=max(5, n // 2)).std()


def snapshot(df: pd.DataFrame) -> dict:
    """Latest indicator values, used by the technical analyst and the UI."""
    c = df["close"]
    m_line, m_sig, m_hist = macd(c)
    bu, bm, bl = bollinger(c)
    a = atr(df)
    out = {
        "close": float(c.iloc[-1]),
        "rsi14": float(rsi(c, 14).iloc[-1]),
        "rsi2": float(rsi(c, 2).iloc[-1]),
        "sma20": float(sma(c, 20).iloc[-1]),
        "sma50": float(sma(c, 50).iloc[-1]),
        "sma200": float(sma(c, 200).iloc[-1]) if len(c) >= 200 else float("nan"),
        "ema9": float(ema(c, 9).iloc[-1]),
        "ema21": float(ema(c, 21).iloc[-1]),
        "macd": float(m_line.iloc[-1]),
        "macd_signal": float(m_sig.iloc[-1]),
        "macd_hist": float(m_hist.iloc[-1]),
        "macd_hist_prev": float(m_hist.iloc[-2]),
        "bb_upper": float(bu.iloc[-1]),
        "bb_mid": float(bm.iloc[-1]),
        "bb_lower": float(bl.iloc[-1]),
        "atr14": float(a.iloc[-1]),
        "atr_pct": float(a.iloc[-1] / c.iloc[-1] * 100),
        "adx14": float(adx(df).iloc[-1]),
        "ret_20": float(c.iloc[-1] / c.iloc[-21] - 1) if len(c) > 21 else 0.0,
        "ret_60": float(c.iloc[-1] / c.iloc[-61] - 1) if len(c) > 61 else 0.0,
        "high_55": float(df["high"].iloc[-56:-1].max()),
        "low_55": float(df["low"].iloc[-56:-1].min()),
        "vwap": float(vwap(df).iloc[-1]),
    }
    return {k: (None if isinstance(v, float) and not np.isfinite(v) else v) for k, v in out.items()}
