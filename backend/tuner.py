"""Parameter tuning: fit on the training window only, choose on validation, report test once.

A fixed number of random trials is used and reported, to limit backtest overfitting
(Bailey et al., 2014). Simpler settings win ties: among trials within 0.05 Sharpe of the best
validation score, the one closest to the strategy's original parameters is kept.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import backtest
from .strategies import Strategy


def _sample(space: dict, rng: np.random.Generator) -> dict:
    out = {}
    for k, (lo, hi, step) in space.items():
        n = int(round((hi - lo) / step))
        v = lo + step * int(rng.integers(0, n + 1))
        out[k] = int(v) if float(step).is_integer() and float(lo).is_integer() else round(float(v), 4)
    return out


def _score(m: dict) -> float:
    if not m or m.get("trades", 0) < 3:
        return -9.0
    return float(m.get("sharpe") or 0.0)


def fit_window(df: pd.DataFrame, strategy: Strategy, asset_class: str, tf: str,
               start: int, end: int, trials: int = 30, seed: int = 7) -> dict:
    rng = np.random.default_rng(seed)
    best = (_score(backtest.run(df, strategy, asset_class, tf, start=start, end=end)["metrics"]), strategy.params)
    for _ in range(trials):
        p = {**strategy.params, **_sample(strategy.param_space, rng)}
        s = _score(backtest.run(df, strategy, asset_class, tf, params=p, start=start, end=end)["metrics"])
        if s > best[0]:
            best = (s, p)
    return {"best_params": best[1], "train_sharpe": best[0]}


def tune(df: pd.DataFrame, strategy: Strategy, asset_class: str, tf: str, trials: int = 40, seed: int = 7) -> dict:
    sp = backtest.split(len(df))
    (tr0, tr1), (va0, va1), (te0, te1) = sp["train"], sp["valid"], sp["test"]
    rng = np.random.default_rng(seed)
    candidates = [dict(strategy.params)] + [{**strategy.params, **_sample(strategy.param_space, rng)}
                                            for _ in range(trials)]
    scored = []
    for p in candidates:
        tr = backtest.run(df, strategy, asset_class, tf, params=p, start=tr0, end=tr1)["metrics"]
        scored.append((_score(tr), p, tr))
    scored.sort(key=lambda x: -x[0])
    top = scored[:8]  # best on training data go forward to validation
    val = []
    for s_tr, p, tr in top:
        va = backtest.run(df, strategy, asset_class, tf, params=p, start=va0, end=va1)["metrics"]
        val.append((_score(va), s_tr, p, tr, va))
    best_v = max(v[0] for v in val)

    def distance(p):
        return sum(abs(float(p[k]) - float(strategy.params[k])) / (abs(float(strategy.params[k])) + 1e-9)
                   for k in strategy.param_space if k in p)
    near = [v for v in val if v[0] >= best_v - 0.05]
    chosen = min(near, key=lambda v: distance(v[2]))
    p = chosen[2]
    test = backtest.run(df, strategy, asset_class, tf, params=p, start=te0, end=te1)
    base_test = backtest.run(df, strategy, asset_class, tf, start=te0, end=te1)["metrics"]
    bh = backtest.buy_and_hold(df, asset_class, tf, start=te0, end=te1)["metrics"]
    return {
        "best_params": p, "original_params": strategy.params, "trials": len(candidates),
        "train": chosen[3], "validation": chosen[4], "test": test["metrics"], "test_equity": test["equity"],
        "test_with_original_params": base_test, "test_buy_and_hold": bh,
        "windows": {k: [int(df["time"].iloc[a]), int(df["time"].iloc[max(b - 1, a)])] for k, (a, b) in sp.items()},
    }
