"""Record demo data from the real backend for the Claude preview page.

Runs the actual app code on the synthetic demo feed with the offline (rule-based) agents and
saves what the preview needs: markets, candles, quotes, news, fundamentals, one desk cycle per
market for each desk, the strategy library and backtests of the default strategies.

Usage:  python preview/record.py OUT/data.json
"""
import asyncio
import json
import os
import sys
import tempfile

os.environ["DATA_SOURCE"] = "demo"
os.environ["AGENT_PROVIDER"] = os.environ["COS_PROVIDER"] = "offline"
os.environ["NAVTARK_DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend import backtest, strategy_ai, tuner  # noqa: E402
from backend.broker import BROKER  # noqa: E402
from backend.costs import round_trip_bps  # noqa: E402
from backend.desk import BUS, DESKS  # noqa: E402
from backend.feed import FEED, TIMEFRAMES  # noqa: E402
from backend.fundamentals import get_fundamentals  # noqa: E402
from backend.main import status  # noqa: E402
from backend.markets import ASSET_CLASSES, MARKETS  # noqa: E402
from backend.news import NEWS  # noqa: E402
from backend.store import STRATEGIES  # noqa: E402
from backend.strategies import READY_TEMPLATES  # noqa: E402

EXAMPLES = ["Buy when the 9 EMA crosses above the 21 EMA and RSI is above 50. Long only. 2% stop, target 1:2.",
            "Trend pullback: ADX above 25 and stochastic oversold, both directions.",
            "Buy a 20 day breakout, exit when price breaks the 10 day low."]
LIMIT = {"5m": 300, "15m": 300, "1h": 700, "1d": 1500}


def thin(points, n=120):
    step = max(1, len(points) // n)
    return points[::step]


async def record_desks():
    q = BUS.subscribe()
    res = {}
    for name in ("hybrid", "algo"):
        d = DESKS[name]
        d.settings["pace"] = 0
        init = json.loads(json.dumps(d.public(), default=float))
        cycles = []
        for m in MARKETS:
            while not q.empty():
                q.get_nowait()
            BROKER.reset(name)                       # every market is recorded on an empty account
            await d.run_cycle(m.id, "manual")
            evs = []
            while not q.empty():
                ev = q.get_nowait()
                if ev.get("desk") == name and ev["type"] != "account":
                    evs.append(ev)
            cycles.append({"market": m.id, "events": evs})
        init["settings"]["pace"] = 1.0
        init.update(decisions=[], transcript=[], cycles=0, busy_market=None)
        for a in init["agents"]:
            a.update(state="idle", value="", detail="")
        res[name] = {"init": init, "cycles": cycles}
    return res


def main(out_path):
    out = {"markets": {"asset_classes": ASSET_CLASSES, "markets": [m.to_dict() for m in MARKETS], "timeframes": list(TIMEFRAMES)},
           "status": status(), "candles": {}, "news": {}, "fund": {}, "quotes": {}}
    for m in MARKETS:
        for tf in TIMEFRAMES:
            df, _ = FEED.candles(m.id, tf)
            nd = m.decimals + 1
            out["candles"][f"{m.id}|{tf}"] = [[int(r.time), round(r.open, nd), round(r.high, nd), round(r.low, nd), round(r.close, nd)]
                                              for r in df.tail(LIMIT[tf]).itertuples()]
        out["quotes"][m.id] = FEED.quote(m.id)
        out["news"][m.id] = NEWS.headlines(m.id, 15)[0]
        out["fund"][m.id] = get_fundamentals(m.id)
    out["desks"] = asyncio.run(record_desks())
    out["strategies"] = {"strategies": [s.to_dict() for s in STRATEGIES.all()], "templates": READY_TEMPLATES,
                         "functions": strategy_ai.rules.FUNCTION_NAMES, "guide": strategy_ai.GUIDE}
    out["examples"] = {t: strategy_ai.parse_offline(t) for t in EXAMPLES}
    bts = {}
    for s in STRATEGIES.all():
        for m in MARKETS:
            df, src = FEED.candles(m.id, "1d")
            df = df.iloc[:-1].reset_index(drop=True)
            r = {"source": src, "market": m.id, "tf": "1d", "bars": len(df), "round_trip_cost_bps": round_trip_bps(m.asset_class, "1d")}
            full = backtest.run(df, s, m.asset_class, "1d")
            r["full"] = {"metrics": full["metrics"], "equity": thin(full["equity"]), "trades": []}
            r["buy_and_hold"] = backtest.buy_and_hold(df, m.asset_class, "1d")["metrics"]
            t = tuner.tune(df, s, m.asset_class, "1d", trials=25)
            t["test_equity"] = []
            r["tuning"] = t
            wf = backtest.walk_forward(df, s, m.asset_class, "1d",
                                       tuner=lambda d, st, ac, tf, a, z: tuner.fit_window(d, st, ac, tf, a, z, trials=6))
            if wf.get("equity"):
                wf["equity"] = thin(wf["equity"])
            r["walk_forward"] = wf
            bts[f"{s.id}|{m.id}"] = r
    out["backtests"] = bts
    json.dump(out, open(out_path, "w"), default=float, separators=(",", ":"))
    print(f"{out_path}: {os.path.getsize(out_path) / 1e6:.2f} MB")


if __name__ == "__main__":
    main(sys.argv[1])
