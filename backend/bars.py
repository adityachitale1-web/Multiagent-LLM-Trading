"""Build coarser candles from finer ones, for timeframes a broker's candle API does not serve.

Kite has no 4-hour or weekly candles and Upstox has no weekly candles for the current week, so the
feed builds them here: 4-hour bars from 1-hour bars, weekly bars from daily bars. Indian sessions do
not start on a round hour (NSE opens 9:15 IST), so 4-hour bars are counted from each day's first bar,
the way trading terminals draw them: NSE gives 9:15-13:15 and 13:15-15:30, MCX gives 9:00-13:00,
13:00-17:00, 17:00-21:00 and 21:00 to the close. Weekly bars run Monday to Friday in IST. Each bar is
stamped with the time of its first bar, like every other candle in the app.
"""
from __future__ import annotations

import pandas as pd

IST_OFFSET = 5 * 3600 + 1800          # seconds east of UTC

# timeframe -> the finer timeframe it is built from
BUILT_FROM = {"4h": "1h", "1w": "1d"}


def _agg(df: pd.DataFrame, group: pd.Series) -> pd.DataFrame:
    out = df.groupby(group, sort=True).agg(time=("time", "first"), open=("open", "first"), high=("high", "max"),
                                          low=("low", "min"), close=("close", "last"), volume=("volume", "sum"))
    return out.reset_index(drop=True)


def resample(df: pd.DataFrame, tf: str) -> pd.DataFrame:
    """Turn 1-hour bars into session-anchored 4-hour bars, or daily bars into Monday-to-Friday weeks."""
    if df.empty:
        return df.copy()
    df = df.sort_values("time").reset_index(drop=True)
    local = df["time"].astype("int64") + IST_OFFSET           # seconds, IST wall clock
    day = local // 86400
    if tf == "4h":
        first = local.groupby(day).transform("min")           # each day's first bar
        group = day * 10 + (local - first) // (4 * 3600)
    elif tf == "1w":
        group = (day - 4) // 7                                 # 1970-01-05 (day 4) was a Monday
    else:
        raise ValueError(f"cannot build {tf} bars")
    return _agg(df, group)
