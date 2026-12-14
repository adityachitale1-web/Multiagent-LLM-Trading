"""The trained models: XGBoost in QUANT, the LSTM in TECH and the RL weights in COS (backend/ml).

Run:  DATA_SOURCE=demo python -m pytest -q tests/test_models.py
"""
import asyncio
import os
import tempfile

os.environ.setdefault("DATA_SOURCE", "demo")
os.environ.setdefault("NAVTARK_DATA_DIR", tempfile.mkdtemp())

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend import agents, audit, indicators  # noqa: E402
from backend.broker import BROKER  # noqa: E402
from backend.desk import DESKS  # noqa: E402
from backend.feed import FEED  # noqa: E402
from backend.main import app  # noqa: E402
from backend.ml import data, lstm, registry, rl, xgb_model  # noqa: E402

client = TestClient(app)
STRATS = ["tsmom", "reversal", "breakout"]


@pytest.fixture(scope="module")
def gold():
    df, src = FEED.candles("GOLD", "1h")
    df = df.iloc[:-1].reset_index(drop=True)
    return df, src, registry.MODELS.get("GOLD", "1h", df, src, "commodities", STRATS)


def test_features_never_look_ahead():
    df, _ = FEED.candles("RELIANCE", "1h")
    full = data.features(df)
    for k in (300, 700, len(df) - 5):
        part = data.features(df.iloc[:k])
        pd.testing.assert_frame_equal(part, full.iloc[:k])
    seq_full = data.sequence_inputs(df)
    pd.testing.assert_frame_equal(data.sequence_inputs(df.iloc[:500]), seq_full.iloc[:500])


def test_tech_replay_matches_the_live_rules():
    df, _ = FEED.candles("HDFCBANK", "1h")
    replay = data.tech_rules(df)
    for k in (250, 600, len(df)):
        live = agents.technical_rules(indicators.snapshot(df.iloc[:k]))
        assert replay.iloc[k - 1] == pytest.approx(live.score, abs=1e-9)


def test_lstm_gradients_match_finite_differences():
    rng = np.random.default_rng(0)
    net = lstm.LSTM(3, hidden=4, seed=1)
    X, y = rng.normal(size=(5, 6, 3)), (rng.random(5) > 0.5).astype(float)
    _, g = net.loss_grad(X, y)
    for k in ("Wx", "Wh", "b", "Wy", "by"):
        idx = tuple(rng.integers(0, s) for s in net.p[k].shape)
        old = net.p[k][idx]
        net.p[k][idx] = old + 1e-5
        up = net.loss_grad(X, y)[0]
        net.p[k][idx] = old - 1e-5
        dn = net.loss_grad(X, y)[0]
        net.p[k][idx] = old
        assert g[k][idx] == pytest.approx((up - dn) / 2e-5, rel=1e-4, abs=1e-8), k


def test_lstm_learns_a_learnable_pattern():
    """Sanity check that training works: the label is the sign of the last input, which the net must find."""
    rng = np.random.default_rng(3)
    X = rng.normal(size=(600, 8, 2))
    y = (X[:, -1, 0] > 0).astype(float)
    net = lstm.LSTM(2, hidden=8)
    net.fit(X[:400], y[:400], X[400:500], y[400:500], epochs=30)
    assert ((net.predict(X[500:]) > 0.5) == (y[500:] == 1)).mean() > 0.9


def test_rl_finds_the_signal_that_predicts():
    """Policy gradient: when only the third signal predicts next-bar returns, it should get the largest weight."""
    rng = np.random.default_rng(5)
    n = 600
    S = rng.uniform(-1, 1, size=(n, 4))
    fwd = 0.01 * S[:, 2] + 0.004 * rng.normal(size=n)
    ctx = {"S_val": S[:400], "fwd_val": fwd[:400], "vol_val": np.full(400, 0.01), "S_test": S[400:], "fwd_test": fwd[400:],
           "cost": 0.0001, "per_year": 252, "available": {}}
    r = rl.train(ctx)
    w = r["weights"]
    assert max(w, key=w.get) == "TECH_RULES"
    assert r["card"]["test"]["rl"]["return_pct"] > 0


def test_training_on_demo_history(gold):
    df, src, b = gold
    meta = b["meta"]
    assert meta["source"] == "demo" and "SYNTHETIC" in meta["data_note"]
    assert not meta["errors"]
    sp = meta["splits"]
    assert sp["train"]["span"][1] < sp["val"]["span"][0] <= sp["val"]["span"][1] < sp["test"]["span"][0]   # strictly in time order
    for k in ("xgb", "lstm"):
        t = b["cards"][k]["test"]
        assert t["n"] > 100 and 0 <= t["accuracy"] <= 1 and 0 <= t["auc"] <= 1
    assert b["cards"]["xgb"]["walk_forward_test"]["refits"] >= 2
    w = b["cards"]["rl"]["weights"]
    assert set(w) == set(rl.INPUTS) and sum(w.values()) == pytest.approx(1, abs=1e-3)
    for fn in (registry.xgb_signal, registry.lstm_signal):
        sig = fn(b, df)
        assert 0 < sig["p_up"] < 1 and -1 <= sig["score"] <= 1 and sig["bar_time"] == int(df["time"].iloc[-1])


def test_saved_models_reload_and_give_the_same_signal(gold):
    df, src, b = gold
    again = registry.Registry()._load("GOLD", "1h")
    assert again is not None
    assert registry.xgb_signal(again, df)["p_up"] == pytest.approx(registry.xgb_signal(b, df)["p_up"])
    assert registry.lstm_signal(again, df)["p_up"] == pytest.approx(registry.lstm_signal(b, df)["p_up"])


def test_desk_uses_the_models_and_logs_every_call(gold):
    d = DESKS["hybrid"]
    old = dict(d.settings["models"])
    d.settings["models"] = {"xgb": True, "lstm": True, "rl": True}
    d.settings["pace"] = 0
    BROKER.reset("hybrid")
    try:
        rec = asyncio.run(d.run_cycle("GOLD", "test"))
    finally:
        d.settings["models"] = old
    xgb_row = next(r for r in rec["strategies"] if r.get("model") == "xgb")
    assert rec["quant"]["model"]["xgb"]["p_up"] == xgb_row["signal"]["p_up"]
    assert "XGBoost" in rec["quant"]["say"]
    tech = next(a for a in rec["analysts"] if a["agent"] == "TECH")
    assert "lstm" in tech["model"] and "LSTM forecast" in tech["say"]
    logged = audit.LOG.for_cycle(rec["cycle"])
    models = {(e.get("data") or {}).get("model") for e in logged if e.get("kind") == "model"}
    assert {"xgb", "lstm", "rl"} <= models
    assert rec["votes"] and tech["model"]["lstm"]["source"] == "demo"


def test_cos_blend_with_learned_weights():
    q = agents.View("QUANT", 0.4, 0.6, "", model={"rules_score": 0.2, "xgb": {"score": 0.8}})
    tech = agents.View("TECH", 0.1, 0.5, "", model={"rules_score": -0.5, "lstm": {"score": 0.5}})
    fund = agents.View("FUND", 0.3, 0.5, "")
    w = {"QUANT_RULES": 0.1, "XGB": 0.4, "TECH_RULES": 0.1, "LSTM": 0.4}
    r = agents.learned_blend([fund, tech], q, {"score": 0.2}, {"llm": 0.5}, w)
    algo = 0.1 * 0.2 + 0.4 * 0.8 + 0.1 * -0.5 + 0.4 * 0.5
    assert r["algo_side"] == pytest.approx(algo, abs=1e-4)
    assert r["blend"] == pytest.approx(0.5 * (0.6 * 0.2 + 0.4 * 0.3) + 0.5 * algo, abs=1e-4)
    # with XGBoost and the LSTM switched off, their weight is shared between the rule signals
    q.model, tech.model = {}, {}
    r2 = agents.learned_blend([fund, tech], q, {"score": 0.2}, {"llm": 0.5}, w)
    assert r2["weights"]["XGB"] == 0 and r2["weights"]["QUANT_RULES"] == pytest.approx(0.5)


def test_models_off_by_default_in_tests_and_switchable():
    assert DESKS["algo"].settings["models"] == {"xgb": False, "lstm": False, "rl": False}
    r = client.post("/api/desk/algo/settings", json={"models": {"xgb": True}})
    assert r.status_code == 200 and r.json()["settings"]["models"]["xgb"] is True
    client.post("/api/desk/algo/settings", json={"models": {"xgb": False}})
    cards = client.get("/api/models").json()
    assert any(c["market"] == "GOLD" for c in cards["models"])


def test_xgboost_is_installed():
    assert xgb_model.available()
