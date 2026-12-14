"""Trains, stores and serves the desk's models, one set per market and timeframe.

A set is trained the first time a desk needs it (or ahead of time with `python -m backend.ml.train`),
saved under data/models/, and retrained when it is older than RETRAIN_HOURS or the data source
changed (demo history vs a broker's real history). Every training run and every model call is written
to the audit log by the caller. Nothing here sizes a trade: the models return probabilities, scores and
weights only.
"""
from __future__ import annotations

import logging
import os
import pickle
import threading
import time

import numpy as np
import pandas as pd

from .. import audit, config, costs
from . import data, lstm, rl, xgb_model

log = logging.getLogger(__name__)

MODEL_DIR = config.DATA_DIR / "models"
RETRAIN_HOURS = {"5m": 6, "15m": 6, "1h": 12, "1d": 24}
MIN_BARS = 400
KINDS = ("xgb", "lstm", "rl")
VERSION = 1


def default_on() -> bool:
    """NAVTARK_MODELS=off starts desks with the three models switched off (the tests do this)."""
    return os.getenv("NAVTARK_MODELS", "on").lower() not in ("off", "0", "false", "no")


class Registry:
    def __init__(self) -> None:
        self._mem: dict[tuple[str, str], dict] = {}
        self._locks: dict[tuple[str, str], threading.Lock] = {}
        self._glock = threading.Lock()

    # ------------------------------------------------------------ storage
    def _path(self, market: str, tf: str):
        return MODEL_DIR / f"{market}_{tf}.pkl"

    def _load(self, market: str, tf: str) -> dict | None:
        p = self._path(market, tf)
        if not p.exists():
            return None
        try:
            with open(p, "rb") as f:
                b = pickle.load(f)
            return b if b.get("version") == VERSION else None
        except Exception as e:      # a damaged file is simply retrained
            log.warning("model file %s unreadable: %s", p, e)
            return None

    def _save(self, b: dict) -> None:
        MODEL_DIR.mkdir(parents=True, exist_ok=True)
        with open(self._path(b["market"], b["tf"]), "wb") as f:
            pickle.dump(b, f)

    def fresh(self, b: dict | None, source: str, tf: str) -> bool:
        return bool(b) and b["meta"]["source"] == source and time.time() - b["meta"]["trained_at"] < RETRAIN_HOURS.get(tf, 12) * 3600

    def get(self, market: str, tf: str, df: pd.DataFrame, source: str, asset_class: str,
            strategies: list[str], force: bool = False) -> dict | None:
        """The model set for this market and timeframe, training it first if needed. None if the
        history is too short to train on."""
        key = (market, tf)
        with self._glock:
            lock = self._locks.setdefault(key, threading.Lock())
        with lock:
            b = self._mem.get(key) or self._load(market, tf)
            if not force and self.fresh(b, source, tf):
                self._mem[key] = b
                return b
            if len(df) < MIN_BARS:
                return None
            b = train(market, tf, df, source, asset_class, strategies)
            self._mem[key] = b
            try:
                self._save(b)
            except Exception as e:  # pragma: no cover
                log.warning("could not save models: %s", e)
            return b

    def cached(self, market: str, tf: str) -> dict | None:
        return self._mem.get((market, tf)) or self._load(market, tf)

    def cards(self) -> list[dict]:
        out = []
        seen = set()
        for (m, tf), b in list(self._mem.items()):
            seen.add((m, tf))
            out.append(public(b))
        if MODEL_DIR.exists():
            for p in sorted(MODEL_DIR.glob("*.pkl")):
                m, tf = p.stem.rsplit("_", 1)
                if (m, tf) not in seen:
                    b = self._load(m, tf)
                    if b:
                        out.append(public(b))
        return out


def public(b: dict) -> dict:
    return {"market": b["market"], "tf": b["tf"], "meta": b["meta"], "cards": b["cards"]}


# ------------------------------------------------------------------ training
def train(market: str, tf: str, df: pd.DataFrame, source: str, asset_class: str, strategies: list[str]) -> dict:
    t0 = time.time()
    df = df.reset_index(drop=True)
    X = data.features(df)
    S = data.sequence_inputs(df)
    y, fwd = data.labels(df)
    lab = y.notna().to_numpy()
    sp = data.split(df["time"], lab)
    ok = ~X.drop(columns=["d_sma200"]).isna().any(axis=1).to_numpy()
    okS = (~S.isna().any(axis=1)).rolling(lstm.SEQ, min_periods=lstm.SEQ).sum().fillna(0).to_numpy() >= lstm.SEQ
    cost = costs.round_trip_bps(asset_class, tf) / 2 / 1e4          # one side, per unit of position change
    ctx = {"X": X.to_numpy(float), "S": S.to_numpy(float), "y": y.to_numpy(float), "fwd": fwd.to_numpy(float),
           "split": sp, "ok": ok, "okS": okS, "tf": tf, "per_year": data.bars_per_year(df["time"]), "cost": cost}
    meta = {"market": market, "tf": tf, "source": source, "trained_at": time.time(), "bars": int(len(df)),
            "history": data.span(df["time"], np.arange(len(df))), "split_method": sp["method"],
            "splits": {k: {"bars": int(len(sp[k])), "span": data.span(df["time"], sp[k])} for k in ("train", "val", "test")},
            "cost_per_side_bps": round(cost * 1e4, 2),
            "data_note": ("SYNTHETIC demo prices (random walk with trend regimes): metrics show the pipeline works, "
                          "not that the model has an edge" if source == "demo" else
                          f"real {source} history for {market}")}
    out = {"version": VERSION, "market": market, "tf": tf, "meta": meta, "cards": {}, "state": {}}
    errors = {}
    oos = {}
    if xgb_model.available():
        try:
            r = xgb_model.train(df, ctx)
            out["state"]["xgb"] = {"booster": r["booster"], "rounds": r["rounds"]}
            out["cards"]["xgb"] = r["card"]
            oos["xgb"] = r
        except Exception as e:
            errors["xgb"] = f"{type(e).__name__}: {e}"
    else:
        errors["xgb"] = "xgboost is not installed (pip install xgboost)"
    try:
        r = lstm.train(df, ctx)
        out["state"]["lstm"] = {"params": r["params"], "mu": r["mu"], "sd": r["sd"]}
        out["cards"]["lstm"] = r["card"]
        oos["lstm"] = r
    except Exception as e:
        errors["lstm"] = f"{type(e).__name__}: {e}"
    try:
        r = _train_rl(df, ctx, oos, strategies)
        out["state"]["rl"] = {"theta": r["theta"], "weights": r["weights"]}
        out["cards"]["rl"] = r["card"]
    except Exception as e:
        log.exception("rl training failed")
        errors["rl"] = f"{type(e).__name__}: {e}"
    meta["errors"] = errors
    meta["train_seconds"] = round(time.time() - t0, 2)
    audit.record("model_train", "ML", {"market": market, "tf": tf, "source": source, "bars": len(df),
                                       "split": sp["method"], "seconds": meta["train_seconds"], "errors": errors,
                                       "test": {k: (c.get("test") if k != "rl" else c["test"]) for k, c in out["cards"].items()},
                                       "rl_weights": (out["state"].get("rl") or {}).get("weights")})
    return out


def _train_rl(df, ctx, oos, strategies):
    sp = ctx["split"]
    q = data.quant_rules(df, strategies).to_numpy()
    t = data.tech_rules(df).to_numpy()
    vol = pd.Series(ctx["fwd"]).shift(1).rolling(20, min_periods=10).std().bfill().to_numpy() + 1e-9

    def block(part: str):
        idx = sp[part]
        cols = [q[idx], np.zeros(len(idx)), t[idx], np.zeros(len(idx))]
        for j, k, okk in ((1, "xgb", ctx["ok"]), (3, "lstm", ctx["okS"])):
            if k in oos:
                good = idx[okk[idx]]
                p = np.full(len(idx), 0.5)
                p[np.isin(idx, good)] = oos[k]["oos_val" if part == "val" else "oos_test"]
                cols[j] = np.clip((p - 0.5) * 4, -1, 1)
        return np.stack(cols, axis=1), ctx["fwd"][idx], vol[idx]

    Sv, fv, vv = block("val")
    St, ft, _ = block("test")
    return rl.train({"S_val": Sv, "fwd_val": fv, "vol_val": vv, "S_test": St, "fwd_test": ft, "cost": ctx["cost"],
                     "per_year": ctx["per_year"], "available": {"XGB": "xgb" in oos, "LSTM": "lstm" in oos}})


# ------------------------------------------------------------------ inference on the latest closed bar
def xgb_signal(b: dict, df: pd.DataFrame) -> dict | None:
    st = (b or {}).get("state", {}).get("xgb")
    if not st:
        return None
    x = data.features(df).iloc[[-1]].to_numpy(float)
    booster = st.get("_obj") or xgb_model.load(st["booster"])
    st["_obj"] = booster
    p = float(xgb_model.predict(booster, x, st["rounds"])[0])
    return _signal(b, "xgb", p, df)


def lstm_signal(b: dict, df: pd.DataFrame) -> dict | None:
    st = (b or {}).get("state", {}).get("lstm")
    if not st or len(df) < lstm.SEQ + 20:
        return None
    net, mu, sd = lstm.from_state(st)
    S = data.sequence_inputs(df).to_numpy(float)[-lstm.SEQ:]
    Z = np.nan_to_num((S - mu) / sd)[None]
    p = float(net.predict(Z)[0])
    return _signal(b, "lstm", p, df)


def rl_weights(b: dict) -> dict | None:
    st = (b or {}).get("state", {}).get("rl")
    return dict(st["weights"]) if st else None


def _signal(b, kind, p, df) -> dict:
    card = b["cards"][kind]
    return {"model": kind, "p_up": round(p, 4), "score": round(data.prob_to_score(p), 4),
            "bar_time": int(df["time"].iloc[-1]), "trained_until": b["meta"]["history"][1], "source": b["meta"]["source"],
            "test_accuracy": card["test"]["accuracy"], "test_auc": card["test"]["auc"], "test_n": card["test"]["n"]}


MODELS = Registry()
