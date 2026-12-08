"""Check that preview/engine.js (the JavaScript copy of the algorithmic core used by the Claude
preview page) gives the same answers as the Python backend on the same bars.

    DATA_SOURCE=demo python preview/verify.py

Writes the Python results to a temp file and runs preview/verify.mjs with node to compare.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("DATA_SOURCE", "demo")
os.environ["NAVTARK_SHARED_ENV"] = "0"          # the parity check never sends traces
os.environ["LANGSMITH_TRACING"] = "false"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend import backtest, indicators, rules, strategy_ai  # noqa: E402
from backend.feed import FEED  # noqa: E402
from backend.markets import BY_ID  # noqa: E402
from backend.strategies import READY_TEMPLATES, default_strategies, new_rule_strategy  # noqa: E402

EXTRA_RULES = [
    {"long_entry": "close crosses above sma(20)", "long_exit": "close crosses below sma(20)", "params": {}},
    {"long_entry": "rsi(n=14) < {lo} and not (close < sma(50, src=close))", "long_exit": "rsi(14) > 60 or roc(5) > 3",
     "short_entry": "zscore(20) > 2 and adx(14) > 20", "short_exit": "zscore(20) < 0", "params": {"lo": 35}},
    {"long_entry": "prev(close, 2) < prev(close) < close and volume > sma(20, volume)", "long_exit": "close < ema(9) - 0.5 * atr(14)",
     "params": {}, "allow_short": False, "take_profit_r": 2.0},
    {"long_entry": "macd_hist() > 0 and stoch_k(14) > stoch_d(14) and abs(close - bb_mid(20)) < 2 * atr(14)",
     "long_exit": "macd_hist() < 0", "short_entry": "macd_hist() < 0 and close < bb_lower(20, 2.5)", "short_exit": "macd_hist() > 0", "params": {}},
]
DESCRIPTIONS = [
    "Buy when the 9 EMA crosses above the 21 EMA and RSI is above 50. Long only. 2% stop, target 1:2.",
    "Trend pullback: ADX above 25 and stochastic oversold, both directions.",
    "Buy a 20 day breakout, exit when price breaks the 10 day low.",
    "Go long when price closes above the upper Bollinger band with ADX above 20. Long only, stop 1.5 ATR.",
    "Buy when RSI(7) is below 25 and price is above the 200 day moving average, sell when RSI goes above 60. Stop 3%.",
    "MACD cross with price above VWAP, target of 3 times the stop",
    "Fade moves outside the Bollinger bands",
    "I like to buy strong things and sell weak things",
]
BAD_RULES = ["close >", "foo(3) > 1", "close > sma()", "import os", "close > {missing}", "volumee > 3", "sma(20, n=3) > 1"]


def main() -> int:
    cases = []
    strategies = default_strategies()
    strategies += [new_rule_strategy(t["name"], {**t, "stop_atr": 2.0}, "ready") for t in READY_TEMPLATES]
    strategies += [new_rule_strategy(f"extra {i}", {"stop_atr": 2.0, **t}, "rules") for i, t in enumerate(EXTRA_RULES)]
    for market_id, tf in (("GOLD", "1d"), ("RELIANCE", "15m"), ("USDINR", "1h")):
        m = BY_ID[market_id]
        df, _ = FEED.candles(market_id, tf)
        df = df.reset_index(drop=True)
        frame = {k: [float(x) for x in df[k]] for k in ("open", "high", "low", "close", "volume")}
        frame["time"] = [int(x) for x in df["time"]]
        snap = indicators.snapshot(df)
        out = []
        for s in strategies:
            tgt = [float(x) for x in s.target(df)]
            res = backtest.run(df, s, m.asset_class, tf)
            sp = backtest.split(len(df))
            test = backtest.run(df, s, m.asset_class, tf, start=sp["test"][0], end=sp["test"][1])
            wf = backtest.walk_forward(df, s, m.asset_class, tf)
            out.append({"strategy": s.to_dict(), "target": tgt, "metrics": res["metrics"], "trades": len(res["trades"]),
                        "test_metrics": test["metrics"], "wf": {"windows": wf.get("windows"), "metrics": wf.get("metrics")}})
        cases.append({"market": market_id, "tf": tf, "asset_class": m.asset_class, "frame": frame, "snapshot": snap,
                      "buy_hold": backtest.buy_and_hold(df, m.asset_class, tf)["metrics"], "strategies": out})
    payload = {"cases": cases, "bad_rules": [{"rule": r, "error": rules.validate(r, {})} for r in BAD_RULES],
               "functions": rules.FUNCTION_NAMES, "templates": READY_TEMPLATES,
               "descriptions": [{"text": t, "spec": strategy_ai.parse_offline(t)} for t in DESCRIPTIONS]}
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(payload, f)
    try:
        return subprocess.call(["node", str(ROOT / "preview" / "verify.mjs"), f.name])
    finally:
        os.unlink(f.name)


if __name__ == "__main__":
    sys.exit(main())
