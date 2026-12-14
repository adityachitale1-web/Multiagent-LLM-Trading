"""Record demo data from the real backend for the Claude preview page.

Runs the actual app code on the synthetic demo feed with the offline (rule-based) agents and
saves what the preview needs: markets, candles, quotes, news, fundamentals, one desk cycle per
market for each desk (the analysts' and debaters' words) and the strategy library. Backtests,
tuning and the desks' QUANT, COS, RISK and EXEC steps are computed in the browser by engine.js.

Usage:  python preview/record.py OUT/data.json
"""
import asyncio
import json
import os
import sys
import tempfile

os.environ["DATA_SOURCE"] = "demo"
os.environ["NAVTARK_SHARED_ENV"] = "0"          # recording the preview never sends traces
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["AGENT_PROVIDER"] = os.environ["COS_PROVIDER"] = "offline"
os.environ["NAVTARK_DATA_DIR"] = tempfile.mkdtemp()
os.environ["NAVTARK_MODELS"] = "off"          # the page's JS engine mirrors the rule-based desk; the models are recorded for Oversight (record_oversight.py)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend import strategy_ai  # noqa: E402
from backend.broker import BROKER  # noqa: E402
from backend.desk import BUS, DESKS  # noqa: E402
from backend.feed import FEED, TIMEFRAMES  # noqa: E402
from backend.fundamentals import get_fundamentals  # noqa: E402
from backend.main import status  # noqa: E402
from backend.markets import ASSET_CLASSES, MARKETS  # noqa: E402
from backend.news import NEWS  # noqa: E402
from backend.store import STRATEGIES  # noqa: E402
from backend.strategies import READY_TEMPLATES  # noqa: E402

LIMIT = {"1m": 600, "3m": 600, "5m": 600, "15m": 600, "1h": 900, "4h": 900, "1d": 1500, "1w": 520}     # bars kept per timeframe (page size)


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
            out["candles"][f"{m.id}|{tf}"] = [[int(r.time), round(r.open, nd), round(r.high, nd), round(r.low, nd), round(r.close, nd),
                                               int(r.volume)] for r in df.tail(LIMIT[tf]).itertuples()]
        out["quotes"][m.id] = FEED.quote(m.id)
        out["news"][m.id] = NEWS.headlines(m.id, 15)[0]
        out["fund"][m.id] = get_fundamentals(m.id)
    out["desks"] = asyncio.run(record_desks())
    from backend import graph as desk_graph
    out["graph"] = {name: {"engine": "LangGraph", "mermaid": desk_graph.mermaid(DESKS[name].graph),
                           "nodes": [n for n in DESKS[name].graph.get_graph().nodes if not n.startswith("__")]} for name in ("hybrid", "algo")}
    from backend.strategies import SETTING_INFO
    out["strategies"] = {"strategies": [s.to_dict() for s in STRATEGIES.all()], "templates": READY_TEMPLATES,
                         "setting_info": {k: {"label": v[0], "help": v[1]} for k, v in SETTING_INFO.items()},
                         "functions": strategy_ai.rules.FUNCTION_NAMES, "guide": strategy_ai.GUIDE}
    json.dump(out, open(out_path, "w"), default=float, separators=(",", ":"))
    print(f"{out_path}: {os.path.getsize(out_path) / 1e6:.2f} MB")


if __name__ == "__main__":
    main(sys.argv[1])
