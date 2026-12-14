"""The built-in strategy library: labels for the Setup quiz and the session helpers ORB and the intraday rules use."""
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from backend import rules  # noqa: E402
from backend.strategies import FIT_KEYS, READY_TEMPLATES, SETTING_INFO, default_strategies  # noqa: E402


def two_days(bars_per_day=4):
    """Two days of 15-minute bars starting 09:15 IST (03:45 UTC)."""
    t0 = 1765000000 - 1765000000 % 86400 + 3 * 3600 + 45 * 60
    times = [t0 + d * 86400 + i * 900 for d in range(2) for i in range(bars_per_day)]
    high = [10, 12, 11, 13, 20, 22, 21, 25]
    low = [8, 9, 7, 10, 18, 19, 17, 20]
    return pd.DataFrame({"time": times, "open": low, "high": high, "low": low,
                         "close": [9, 11, 10, 12, 19, 21, 20, 24], "volume": 1.0})


def test_session_helpers():
    df = two_days()
    f = rules._functions(df)
    assert f["bar_of_day"]().tolist() == [0, 1, 2, 3] * 2
    orh = f["or_high"](2).tolist()
    assert np.isnan(orh[0]) and np.isnan(orh[1]) and orh[2:4] == [12, 12] and np.isnan(orh[4]) and orh[6:] == [22, 22]
    assert f["or_low"](2).tolist()[2] == 8
    pdh = f["prev_day_high"]().tolist()
    assert all(np.isnan(pdh[:4])) and pdh[4:] == [13] * 4
    assert f["prev_day_low"]().tolist()[4:] == [7] * 4 and f["prev_day_close"]().tolist()[4:] == [12] * 4
    assert f["ist_time"]().tolist()[:4] == [915, 930, 945, 1000]


def test_library_is_labelled_and_complete():
    lib = default_strategies()
    ids = [s.id for s in lib]
    assert len(lib) == 23 and len(set(ids)) == 23 and {"orb", "bb_reversion"} <= set(ids)
    for s in lib:
        assert set(s.fit) == set(FIT_KEYS), s.id
        assert s.fit["style"] in ("trend", "reversion", "breakout") and s.fit["risk"] in ("calm", "normal", "wild")
        assert set(s.fit["horizons"]) <= {"intraday", "swing", "position"} and s.fit["level"] in ("simple", "advanced")
        assert not s.fit["why"].endswith(".") and s.citation and not s.validate(), s.id
        assert set(s.params) <= set(SETTING_INFO), s.id
    assert all(t.get("fit") for t in READY_TEMPLATES)


def test_intraday_rules_do_not_trade_on_daily_bars():
    n = 400
    t = np.arange(n)
    c = 100 + np.cumsum(np.sin(t / 5))
    df = pd.DataFrame({"time": 1700000000 - 1700000000 % 86400 + t * 86400, "open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 1.0})
    for s in default_strategies():
        if s.fit["horizons"] == ["intraday"]:            # intraday-only rules
            assert (s.target(df) == 0).all(), s.id
