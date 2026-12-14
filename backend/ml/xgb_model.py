"""XGBoost direction model for QUANT: P(next bar closes higher) from indicator features.

Training: gradient-boosted trees on the train split, the number of trees chosen by early stopping
on the validation split, then scored once on the test split. The test period is also re-scored
walk-forward (refit on everything before each block of bars, predict the block), the procedure the
deployed model follows. The deployed model is refit on all labelled bars with the chosen tree count.
"""
from __future__ import annotations

import numpy as np

from . import data

PARAMS = {"objective": "binary:logistic", "eval_metric": "logloss", "max_depth": 3, "eta": 0.05,
          "subsample": 0.8, "colsample_bytree": 0.8, "min_child_weight": 5, "lambda": 1.0, "seed": 7, "nthread": 2}
MAX_TREES, PATIENCE = 400, 30


def available() -> bool:
    try:
        import xgboost  # noqa: F401
        return True
    except Exception:
        return False


def _fit(X, y, rounds, Xv=None, yv=None):
    import xgboost as xgb
    d = xgb.DMatrix(X, label=y, feature_names=data.FEATURES)
    if Xv is None:
        return xgb.train(PARAMS, d, num_boost_round=rounds), rounds
    dv = xgb.DMatrix(Xv, label=yv, feature_names=data.FEATURES)
    b = xgb.train(PARAMS, d, num_boost_round=rounds, evals=[(dv, "val")], early_stopping_rounds=PATIENCE, verbose_eval=False)
    return b, int(b.best_iteration) + 1


def predict(booster, X: np.ndarray, rounds: int | None = None) -> np.ndarray:
    import xgboost as xgb
    d = xgb.DMatrix(np.atleast_2d(X), feature_names=data.FEATURES)
    return booster.predict(d, iteration_range=(0, rounds) if rounds else (0, 0))


def train(df, ctx: dict) -> dict:
    """ctx carries the shared feature matrix, labels and split (see registry.train)."""
    X, y, fwd, sp = ctx["X"], ctx["y"], ctx["fwd"], ctx["split"]
    tr, va, te = sp["train"], sp["val"], sp["test"]
    ok = ctx["ok"]
    tr, va, te = tr[ok[tr]], va[ok[va]], te[ok[te]]
    b, rounds = _fit(X[tr], y[tr], MAX_TREES, X[va], y[va])
    p_val, p_test = predict(b, X[va], rounds), predict(b, X[te], rounds)
    # walk-forward over the test period: refit on all bars before each block, predict the block
    block = 63 if ctx["tf"] == "1d" else 100
    wf = []
    for s in range(0, len(te), block):
        blk = te[s:s + block]
        past = np.flatnonzero(ok[:blk[0]] & ~np.isnan(y[:blk[0]]))
        wb, _ = _fit(X[past], y[past], rounds)
        wf.append(predict(wb, X[blk], rounds))
    p_wf = np.concatenate(wf) if wf else np.array([])
    allx = np.flatnonzero(ok & ~np.isnan(y))
    final, _ = _fit(X[allx], y[allx], rounds)
    imp = final.get_score(importance_type="gain")
    tot = sum(imp.values()) or 1.0
    top = sorted(((k, v / tot) for k, v in imp.items()), key=lambda kv: -kv[1])[:6]
    cost = ctx["cost"]
    return {
        "booster": bytes(final.save_raw("json")), "rounds": rounds,
        "oos_val": p_val, "oos_test": p_test,
        "card": {"model": "XGBoost gradient-boosted trees", "used_by": "QUANT", "target": "next bar closes higher (binary)",
                 "inputs": f"{len(data.FEATURES)} indicator features on the last closed bar", "features": data.FEATURES,
                 "params": {k: PARAMS[k] for k in ("max_depth", "eta", "subsample", "colsample_bytree", "min_child_weight")},
                 "trees": rounds, "early_stopping": f"on validation log loss, patience {PATIENCE}",
                 "top_features": [{"feature": k, "gain_share": round(v, 3)} for k, v in top],
                 "validation": data.classification(y[va], p_val, fwd[va], ctx["per_year"], cost),
                 "test": data.classification(y[te], p_test, fwd[te], ctx["per_year"], cost),
                 "walk_forward_test": {**data.classification(y[te], p_wf, fwd[te], ctx["per_year"], cost), "block_bars": block,
                                       "refits": len(wf)} if len(p_wf) else None,
                 "deployed": f"refit on all {len(allx)} labelled bars with {rounds} tree{'' if rounds == 1 else 's'}"},
    }


def load(raw: bytes):
    import xgboost as xgb
    b = xgb.Booster()
    b.load_model(bytearray(raw))
    return b
