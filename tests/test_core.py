"""Core tests: look-ahead, rule safety, costs, backtester and one offline desk cycle.

Run:  DATA_SOURCE=demo python -m pytest -q
"""
import asyncio
import os
import tempfile

os.environ.setdefault("DATA_SOURCE", "demo")
os.environ.setdefault("NAVTARK_DATA_DIR", tempfile.mkdtemp())

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pytest  # noqa: E402

from backend import backtest, indicators, rules  # noqa: E402
from backend.costs import cost_rate, round_trip_bps  # noqa: E402
from backend.feed import FEED  # noqa: E402
from backend.strategies import READY_TEMPLATES, default_strategies, new_rule_strategy  # noqa: E402


@pytest.fixture(scope="module")
def df():
    d, _ = FEED.candles("GOLD", "1d")
    return d.iloc[:-1].reset_index(drop=True)


def all_strategies():
    out = default_strategies()
    out += [new_rule_strategy(t["name"], t, "ready") for t in READY_TEMPLATES]
    return out


# ---------------------------------------------------------------- look-ahead (proposal §4.5)
@pytest.mark.parametrize("strategy", all_strategies(), ids=lambda s: s.name)
def test_no_lookahead(df, strategy):
    """Recompute every strategy on data cut at random bars: the signal at the cut must not change."""
    full = strategy.target(df)
    rng = np.random.default_rng(0)
    for cut in rng.integers(300, len(df) - 1, size=8):
        part = strategy.target(df.iloc[: cut + 1].reset_index(drop=True))
        assert part.iloc[-1] == pytest.approx(full.iloc[cut], abs=1e-9), f"look-ahead at bar {cut}"


def test_indicators_no_lookahead(df):
    cut = 700
    a = indicators.snapshot(df.iloc[: cut + 1].reset_index(drop=True))
    full_rsi = indicators.rsi(df["close"], 14).iloc[cut]
    assert a["rsi14"] == pytest.approx(full_rsi)


# ---------------------------------------------------------------- rule language
def test_rules_evaluate(df):
    s = rules.evaluate("cross_up(ema(9), ema(21)) and rsi(14) > 50", df)
    assert s.dtype == bool and len(s) == len(df)
    assert rules.evaluate("ema(9) crosses above ema(21)", df).equals(rules.evaluate("cross_up(ema(9), ema(21))", df))


@pytest.mark.parametrize("bad", ["__import__('os').system('ls')", "open('x')", "close.__class__", "lambda: 1", "foo(3) > 1"])
def test_rules_reject_unsafe(bad):
    assert rules.validate(bad) is not None


def test_rules_params(df):
    out = rules.evaluate("rsi({n}) < {lo}", df, {"n": 2, "lo": 10})
    assert out.any()
    with pytest.raises(rules.RuleError):
        rules.evaluate("rsi({missing}) < 10", df, {})


# ---------------------------------------------------------------- costs & backtest
def test_nse_costs():
    # delivery: STT 0.1% each side dominates
    assert cost_rate("equities", "1d", "buy") > 0.001
    # intraday sells pay 0.025% STT, buys don't
    assert cost_rate("equities", "5m", "sell") > cost_rate("equities", "5m", "buy")
    assert round_trip_bps("forex", "1h") < round_trip_bps("equities", "1d")


def test_next_bar_fill():
    """A signal at bar t must trade at the open of bar t+1."""
    n = 50
    t = np.arange(n)
    d = pd.DataFrame({"time": t * 86400, "open": 100.0 + t, "high": 101.0 + t, "low": 99.0 + t, "close": 100.5 + t, "volume": 1.0})
    tgt = pd.Series(0.0, index=d.index)
    tgt.iloc[10:] = 1.0
    s = new_rule_strategy("x", {"long_entry": "close > 0"}, "rules")
    s.stop_atr = None
    res = backtest.run(d, s, "forex", "1d", target=tgt)
    first = res["trades"][0]
    assert first["entry"] == pytest.approx(d["open"].iloc[11])


def test_costs_reduce_returns(df):
    s = default_strategies()[2]
    res = backtest.run(df, s, "equities", "1d")
    assert res["metrics"]["costs_pct_of_capital"] > 0


# ---------------------------------------------------------------- desk (offline agents)
def test_offline_hybrid_cycle():
    from backend.desk import DESKS
    d = DESKS["hybrid"]
    d.settings["pace"] = 0
    rec = asyncio.run(d.run_cycle("RELIANCE", "test"))
    assert rec is not None
    assert rec["action"] in ("buy", "sell", "hold")
    assert rec["debate"]["rounds"] >= 1
    assert 0 <= rec["debate"]["delta"] <= 2
    assert rec["outcome"]["type"] in ("trade", "no_trade", "veto", "hold")


def test_strategy_from_words():
    from backend.strategy_ai import parse_offline
    spec = parse_offline("Buy when the 9 EMA crosses above the 21 EMA and RSI is above 50. Long only. Target 1:2")
    assert "cross_up(ema({fast}), ema({slow}))" in spec["long_entry"]
    assert spec["params"]["fast"] == 9 and spec["params"]["slow"] == 21
    assert spec["allow_short"] is False and spec["take_profit_r"] == 2.0


def test_llm_path_with_stub(monkeypatch):
    """The LLM code path (Claude / Ollama) with a stub model: schemas in, structured views out."""
    from backend import llm
    from backend.desk import DESKS

    class Stub:
        enabled = True
        label = "stub"
        last_error = None

        async def json(self, system, prompt, schema, max_tokens=1500, agent=None):
            props = schema["properties"]
            if "action" in props:
                return {"action": "buy", "conviction": 0.6, "rationale": "stub", "say": "Buying.", "minority_report": "BEAR: risk"}
            out = {"score": 0.4, "confidence": 0.7, "say": "stub view", "evidence": ["fact"]}
            if "claim" in props:
                out.update(claim="stub claim", changed=False, because="")
            return out

    monkeypatch.setattr(llm, "AGENT_LLM", Stub())
    monkeypatch.setattr(llm, "COS_LLM", Stub())
    d = DESKS["hybrid"]
    d.settings["pace"] = 0
    rec = asyncio.run(d.run_cycle("GOLD", "test"))
    assert rec["action"] == "buy"
    assert all(a["brain"] == "stub" for a in rec["analysts"])
    assert rec["debate"]["delta"] == pytest.approx(0.0)
