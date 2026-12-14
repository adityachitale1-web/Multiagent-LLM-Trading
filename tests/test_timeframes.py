"""The eight chart timeframes: 1m, 3m, 5m, 15m, 1h, 4h, 1D and 1W."""
import datetime as dt
import os

os.environ.setdefault("DATA_SOURCE", "demo")

import pandas as pd  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend import backtest, costs  # noqa: E402
from backend import main as app_main  # noqa: E402
from backend.bars import resample  # noqa: E402
from backend.feed import TIMEFRAMES, Feed  # noqa: E402

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
ALL = ["1m", "3m", "5m", "15m", "1h", "4h", "1d", "1w"]


def _bars(times, px=100.0):
    rows = [{"time": int(t.timestamp()), "open": px + i, "high": px + i + 2, "low": px + i - 1, "close": px + i + 1, "volume": 10.0}
            for i, t in enumerate(times)]
    return pd.DataFrame(rows)


def test_app_offers_exactly_the_eight_timeframes():
    assert list(TIMEFRAMES) == ALL
    with TestClient(app_main.app) as c:
        assert c.get("/api/markets").json()["timeframes"] == ALL


def test_four_hour_bars_start_at_each_nse_session_open():
    hours = [dt.datetime(2026, 12, d, 9, 15, tzinfo=IST) + dt.timedelta(hours=h) for d in (10, 11) for h in range(7)]
    out = resample(_bars(hours), "4h")
    starts = [dt.datetime.fromtimestamp(t, IST).strftime("%d %H:%M") for t in out["time"]]
    assert starts == ["10 09:15", "10 13:15", "11 09:15", "11 13:15"]
    first = out.iloc[0]
    assert (first.open, first.close, first.high, first.low, first.volume) == (100, 104, 105, 99, 40)


def test_weekly_bars_run_monday_to_friday():
    days = [dt.datetime(2026, 12, 1, 9, 15, tzinfo=IST) + dt.timedelta(days=i) for i in range(14)]   # Tue 1 Dec to Mon 14 Dec
    days = [d for d in days if d.weekday() < 5]
    out = resample(_bars(days), "1w")
    starts = [dt.datetime.fromtimestamp(t, IST).strftime("%a %d") for t in out["time"]]
    assert starts == ["Tue 01", "Mon 07", "Mon 14"]                 # a part week keeps its first trading day


@pytest.mark.parametrize("tf", ALL)
def test_demo_data_has_history_and_agrees_with_the_live_price(tf):
    f = Feed(upstox=None, kite=None)
    df, src = f.candles("RELIANCE", tf)
    five, _ = f.candles("RELIANCE", "5m")
    assert src == "demo" and len(df) >= 200 and df["time"].is_monotonic_increasing
    gaps = df["time"].diff().iloc[1:]
    assert (gaps <= TIMEFRAMES[tf]).all() and (gaps == TIMEFRAMES[tf]).mean() > 0.95   # the first day/week can be a part bar
    assert df["close"].iloc[-1] == pytest.approx(five["close"].iloc[-1], rel=0.01)   # the forming bar ticks on each read
    if tf == "1w":
        assert all(dt.datetime.fromtimestamp(t, IST).weekday() == 0 for t in df["time"].iloc[1:])


@pytest.mark.parametrize("tf", ALL)
def test_backtests_and_costs_know_every_timeframe(tf):
    for ac in ("equities", "commodities", "forex"):
        assert backtest.periods_per_year(tf, ac) > 0 and costs.cost_rate(ac, tf, "buy") > 0
    assert backtest.periods_per_year("1w", "equities") == 52
    assert backtest.periods_per_year("4h", "equities") == 252 * 2      # NSE: 9:15-13:15 and 13:15-15:30
