"""The strategy form: the words reader on a real mean-reversion description, warnings for rules that can
never be true together, the Trade switch, the safety switches, tests on a recent period, and saving."""
import os
import tempfile

os.environ.setdefault("DATA_SOURCE", "demo")
os.environ.setdefault("NAVTARK_DATA_DIR", tempfile.mkdtemp())

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend import backtest, diagnose, strategy_ai  # noqa: E402
from backend import main as app_main  # noqa: E402
from backend.feed import FEED  # noqa: E402
from backend.store import STRATEGIES  # noqa: E402
from backend.strategies import READY_TEMPLATES, SETTING_INFO, Strategy, default_strategies, new_rule_strategy, skip_wild_entries  # noqa: E402

# what a trader pasted when the backtest came back flat (8 Dec)
WORDS = ("Here is a different style from the last one. That was trend-following on gold, and this is mean reversion on a stock, "
         "so it exercises other parts of the desk. Bollinger mean reversion (test 2) Market: RELIANCE, 15-minute candles. Paper money "
         "only. Range filter: trade only when ADX(14) is below 20, so the market is not trending. Long entry: price closes below the "
         "lower Bollinger Band (20 periods, 2 standard deviations) and RSI(14) is below 30. Short entry: price closes above the upper "
         "Bollinger Band and RSI(14) is above 70. Take profit: the middle band, which is the 20-period average. Stop loss: 1 x ATR(14) "
         "beyond the entry candle's low for longs or high for shorts. Risk: 0.5% of the account per trade, at most 3 open positions, "
         "close everything 15 minutes before the market closes.")
# what the old reader made of it: an entry that can never be true
BROKEN = {"long_entry": "rsi({rsi_n}) < {rsi_lo} and close > bb_upper({bb_n}, {bb_k}) and adx(14) > {adx_min}",
          "long_exit": "rsi({rsi_n}) > {rsi_hi} or close < bb_mid({bb_n})", "allow_short": False,
          "params": {"rsi_n": 14, "rsi_lo": 30, "rsi_hi": 70, "bb_n": 20, "bb_k": 2.0, "adx_min": 25}}


@pytest.fixture()
def client():
    with TestClient(app_main.app, raise_server_exceptions=False) as c:
        before = set(STRATEGIES.items)
        yield c
        for sid in set(STRATEGIES.items) - before:
            STRATEGIES.delete(sid)


def bars(market="RELIANCE", tf="15m"):
    df, _ = FEED.candles(market, tf)
    return df.iloc[:-1].reset_index(drop=True)


def test_reader_understands_the_mean_reversion_text():
    spec = strategy_ai.parse_offline(WORDS)
    assert spec["long_entry"] == "rsi({rsi_n}) < {rsi_lo} and close < bb_lower({bb_n}, {bb_k}) and adx(14) < {adx_max}"
    assert spec["short_entry"] == "rsi({rsi_n}) > {rsi_hi} and close > bb_upper({bb_n}, {bb_k}) and adx(14) < {adx_max}"
    assert spec["long_exit"] == "close > bb_mid({bb_n})" and spec["short_exit"] == "close < bb_mid({bb_n})"      # the middle band
    assert spec["params"] == {"rsi_n": 14, "rsi_lo": 30, "rsi_hi": 70, "bb_n": 20, "bb_k": 2.0, "adx_max": 20}
    assert spec["stop_atr"] == 1.0 and spec["direction"] == "both"
    assert (spec["market"], spec["tf"]) == ("RELIANCE", "15m")                    # not the "gold" of the intro sentence
    assert len(spec["not_used"]) == 3 and "desk setting" in spec["explanation"]   # risk %, position limit, close before the bell
    assert "Here is a different style" not in spec["description"]                 # the summary, not the pasted text
    assert strategy_ai.parse_offline(WORDS.replace("1 x ATR", "1 × ATR"))["stop_atr"] == 1.0
    s = new_rule_strategy(spec["name"], spec, "words", WORDS)
    assert not s.validate()
    df = bars()
    res = backtest.run(df, s, "equities", "15m")
    assert res["metrics"]["trades"] > 0                                           # it trades now
    assert not [w for w in diagnose.diagnose(s, df, None, 0, res["metrics"]["trades"]) if w["kind"] in ("contradiction", "never")]


def test_short_side_twin_of_an_exit():
    assert strategy_ai.mirror("rsi({rsi_n}) > {rsi_hi}") == "rsi({rsi_n}) < {rsi_lo}"      # was left unflipped: shorts closed at once
    assert strategy_ai.mirror("close > bb_mid({bb_n}) or stoch_k(14) > 80") == "close < bb_mid({bb_n}) or stoch_k(14) < 20"
    assert strategy_ai.mirror("adx(14) < {adx_max}") == "adx(14) < {adx_max}"


def test_rules_that_never_fire_are_explained():
    df = bars("GOLD", "1d")
    s = new_rule_strategy("broken", BROKEN, "words")
    res = backtest.run(df, s, "commodities", "1d")
    assert res["metrics"]["trades"] == 0
    (w,) = diagnose.diagnose(s, df, None, 0, 0)
    assert w["kind"] == "contradiction" and w["side"] == "long" and len(w["parts"]) == 3 and all(p["bars"] > 0 for p in w["parts"])
    assert "rsi(14) < 30" in w["text"] and "{" not in w["text"] and "never on the same bar" in w["text"]
    dead = new_rule_strategy("dead", {"long_entry": "close > sma(20) and rsi(14) > 101", "params": {}}, "rules")
    (w,) = diagnose.diagnose(dead, df, None, 0, 0)
    assert w["kind"] == "never" and "rsi(14) > 101" in w["text"]
    one_sided = new_rule_strategy("x", {"long_entry": "close > sma(20)", "params": {}, "direction": "short"}, "rules")
    assert [w["kind"] for w in diagnose.diagnose(one_sided, df, None, 0, 0)] == ["no_side"]
    assert diagnose.split_and("a > 1 and (b < 2 or c > 3) and cross_up(ema(9), ema(21))") == ["a > 1", "(b < 2 or c > 3)", "cross_up(ema(9), ema(21))"]
    assert diagnose.split_and("a > 1 and b < 2 or c > 3") == ["a > 1 and b < 2 or c > 3"]


def test_trade_switch_and_safety_switches():
    df = bars("GOLD", "1h")
    tpl = next(t for t in READY_TEMPLATES if t["name"] == "Bollinger mean reversion")
    both = new_rule_strategy("b", {**tpl, "stop_atr": 1.0}, "ready")
    longs = new_rule_strategy("l", {**tpl, "direction": "long", "stop_atr": 1.0}, "ready")
    shorts = new_rule_strategy("s", {**tpl, "direction": "short", "stop_atr": 1.0}, "ready")
    tb, tl, ts = both.target(df), longs.target(df), shorts.target(df)
    assert tb.min() < 0 < tb.max() and tl.min() == 0 < tl.max() and ts.min() < 0 == ts.max()
    assert not longs.allow_short and shorts.allow_short
    assert Strategy.from_dict({**both.to_dict(), "direction": "", "allow_short": False}).direction == "long"    # saved before the switch existed
    for s in default_strategies():                                                                             # built-in sets obey it too
        s.direction = "short"
        assert s.target(df).max() <= 0
    # skip wild markets: a trade that would open on a wild bar is dropped whole, an open trade is left alone
    raw = np.array([0, 1, 1, 0, 1, 1, 1, 0, -1, -1, 0.0])
    wild = np.array([0, 0, 1, 0, 1, 0, 0, 0, 1, 0, 0], bool)
    assert skip_wild_entries(raw, wild).tolist() == [0, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0]
    guarded = new_rule_strategy("g", {**tpl, "vol_guard": True}, "ready")
    assert (guarded.target(df) != 0).sum() <= (tb != 0).sum()
    # wait after a stop: without it the same signal is taken again straight after a stop-out
    wait = backtest.run(df, both, "commodities", "1h")["metrics"]["trades"]
    both.cooldown = False
    assert backtest.run(df, both, "commodities", "1h")["metrics"]["trades"] >= wait


def test_form_api_tests_before_saving_and_on_a_recent_period(client):
    lib = client.get("/api/strategies").json()
    assert all(t.get("description") for t in lib["templates"])
    used = {k for t in lib["templates"] for k in t["params"]} | {k for s in default_strategies() for k in s.params}
    assert used <= set(SETTING_INFO) and used <= set(lib["setting_info"])         # every stepper has a label and an explanation
    spec = client.post("/api/strategies/from-text", json={"text": WORDS}).json()
    assert spec["market"] == "RELIANCE" and spec["tf"] == "15m" and spec["parsed_by"] == "keyword reader"
    n = len(STRATEGIES.items)
    r = client.post("/api/strategies/test", json={"name": "t", "spec": spec, "market": "RELIANCE", "tf": "15m", "days": 7}).json()
    assert r["full"]["metrics"]["trades"] > 0 and r["bars"] < 1499 and 6 <= r["days"] <= 7.1
    assert len(STRATEGIES.items) == n                                             # a test saves nothing
    r = client.post("/api/strategies/test", json={"spec": spec, "market": "RELIANCE", "tf": "15m", "days": 90}).json()
    assert [w["kind"] for w in r["warnings"]] == ["short_history"] and r["bars"] == 1499
    r = client.post("/api/strategies/test", json={"spec": BROKEN, "market": "GOLD", "tf": "1d", "days": 0}).json()
    assert r["full"]["metrics"]["trades"] == 0 and r["warnings"][0]["kind"] == "contradiction"
    bad = client.post("/api/strategies/test", json={"spec": {"long_entry": "close > nope(3)", "params": {}}, "market": "GOLD", "tf": "1d"})
    assert bad.status_code == 400 and "nope" in bad.json()["detail"]
    # a default strategy with a changed setting is a what-if: nothing is remembered on the default
    d = STRATEGIES.get("breakout")
    kept = d.last_backtest
    body = {"id": "breakout", "spec": {**d.to_dict(), "params": {"entry": 30, "exit": 10}}, "market": "GOLD", "tf": "1d"}
    assert client.post("/api/strategies/test", json=body).json()["full"]["metrics"]["trades"] > 0 and d.last_backtest == kept
    body["spec"]["params"] = dict(d.params)
    client.post("/api/strategies/test", json=body)
    assert d.last_backtest["summary"]["market"] == "GOLD"                         # unchanged: the result is remembered


def test_saving_twice_keeps_one_copy_and_desks_follow_deletes(client):
    spec = strategy_ai.parse_offline(WORDS)
    body = {"name": spec["name"], "spec": spec, "source": "words", "user_text": WORDS}
    a = client.post("/api/strategies", json=body).json()
    b = client.post("/api/strategies", json=body).json()
    assert a["id"] == b["id"] and b["already_saved"] and "already_saved" not in a
    assert (a["market"], a["tf"], a["type"], a["direction"]) == ("RELIANCE", "15m", "Read from your words", "both")
    changed = client.post("/api/strategies", json={**body, "spec": {**spec, "direction": "long"}}).json()
    assert changed["id"] != a["id"]                                               # different logic is a different strategy
    # renaming keeps the test results; changing a number clears them, so no stale tuned settings stay behind
    STRATEGIES.get(a["id"]).last_backtest = {"tuned_params": {"GOLD|1d": {"rsi_lo": 25}}}
    renamed = client.put(f"/api/strategies/{a['id']}", json={**body, "name": "Renamed"}).json()
    assert renamed["name"] == "Renamed" and renamed["last_backtest"]["tuned_params"] and renamed["user_text"] == WORDS
    assert client.delete(f"/api/strategies/{a['id']}/tuning").json()["last_backtest"] == {}
    edited = client.put(f"/api/strategies/{a['id']}", json={**body, "spec": {**spec, "params": {**spec["params"], "rsi_lo": 25}}}).json()
    assert edited["params"]["rsi_lo"] == 25 and edited["last_backtest"] is None
    # a copy of a built-in strategy stays built-in
    copy = client.post("/api/strategies", json={"name": "My breakout", "source": "copy", "spec": {**STRATEGIES.get("breakout").to_dict(), "params": {"entry": 30, "exit": 10}}}).json()
    assert copy["kind"] == "builtin" and copy["builtin"] == "breakout" and copy["id"].startswith("u_") and copy["params"]["entry"] == 30
    assert client.put("/api/strategies/breakout", json={"name": "x", "spec": {}}).status_code == 400
    # deleting a strategy takes it off the desks
    desk = app_main.DESKS["algo"]
    before = list(desk.settings["strategies"])
    try:
        client.post("/api/desk/algo/settings", json={"strategies": before + [copy["id"]]})
        assert copy["id"] in desk.settings["strategies"]
        client.delete(f"/api/strategies/{copy['id']}")
        assert desk.settings["strategies"] == before
    finally:
        client.post("/api/desk/algo/settings", json={"strategies": before})
