"""Reinforcement learning for COS: how much weight to give each signal.

COS's old blend put a fixed 50% on the algorithmic engine and spread the rest by formula. The RL
agent learns that split instead, for the four signals that exist on every past bar (so they can be
replayed without look-ahead):

    QUANT_RULES  QUANT's rule-based strategies      XGB   the XGBoost direction model
    TECH_RULES   TECH's indicator rules             LSTM  the LSTM forecast

Policy: blend x = sum_i w_i * s_i with w = softmax(z); the agent then picks short / flat / long with
probabilities softmax([-beta*x, b, +beta*x]). Reward per bar = position x next-bar return (in units
of recent volatility) minus trading costs when the position changes. Trained with REINFORCE
(policy gradient, discounted return-to-go, mean baseline, Adam) on the VALIDATION period, where the
XGBoost and LSTM forecasts are out of sample, and scored once on the TEST period against the fixed
equal-weight blend. The learned weights are what COS uses; position sizing, stops and the entry and
exit thresholds stay in RISK's verified math.
"""
from __future__ import annotations

import numpy as np

INPUTS = ["QUANT_RULES", "XGB", "TECH_RULES", "LSTM"]
EPOCHS, LR, GAMMA, PRIOR = 300, 0.05, 0.9, 0.02


def _softmax(z):
    e = np.exp(z - z.max(axis=-1, keepdims=True))
    return e / e.sum(axis=-1, keepdims=True)


def weights(z) -> np.ndarray:
    return _softmax(np.asarray(z, float))


def act_probs(x, beta, b):
    x = np.asarray(x, float)
    L = np.stack([-beta * x, np.full_like(x, b), beta * x], axis=-1)
    return _softmax(L)


def episode(S, u, kappa, theta, rng):
    """One sampled pass through the training bars; returns the policy-gradient estimate and mean reward."""
    z, beta, b = theta["z"], theta["beta"], theta["b"]
    w = weights(z)
    x = S @ w
    P = act_probs(x, beta, b)
    n = len(x)
    a = np.array([rng.choice(3, p=P[t]) for t in range(n)]) - 1           # -1, 0, +1
    prev = np.concatenate([[0], a[:-1]])
    r = a * u - kappa * np.abs(a - prev)
    G = np.zeros(n)
    acc = 0.0
    for t in range(n - 1, -1, -1):
        acc = r[t] + GAMMA * acc
        G[t] = acc
    A = (G - G.mean()) / (G.std() + 1e-9)                                  # baseline + scale
    onehot = np.eye(3)[a + 1]
    gl = onehot - P                                                        # d log pi / d logits
    dx = beta * (gl[:, 2] - gl[:, 0])
    dbeta = x * (gl[:, 2] - gl[:, 0])
    db = gl[:, 1]
    dz = (dx[:, None] * w[None, :] * (S - x[:, None]))                     # d x / d z_j = w_j (s_j - x)
    grad = {"z": (A[:, None] * dz).mean(0), "beta": float((A * dbeta).mean()), "b": float((A * db).mean())}
    grad["z"] -= PRIOR * np.asarray(z)                                     # gentle pull towards equal weights
    return grad, float(r.mean())


def policy_pnl(S, fwd, cost, w, beta, b, mask=None) -> dict:
    """Deterministic policy (most likely action) on a period: returns, Sharpe-like ratio, hit rate."""
    x = S @ w
    P = act_probs(x, beta, b)
    a = P.argmax(1) - 1
    if mask is not None:
        a = a * mask
    prev = np.concatenate([[0], a[:-1]])
    pnl = a * fwd - cost * np.abs(a - prev)
    traded = a != 0
    return {"pnl": pnl, "actions": a, "x": x,
            "summary": {"bars": int(len(a)), "long_share": round(float((a > 0).mean()), 3), "short_share": round(float((a < 0).mean()), 3),
                        "hit_rate": round(float((np.sign(fwd[traded]) == a[traded]).mean()), 3) if traded.any() else None,
                        "return_pct": round(float(np.expm1(pnl.sum()) * 100), 2)}}


def sharpe(pnl, per_year):
    sd = pnl.std()
    return round(float(pnl.mean() / sd * np.sqrt(per_year)), 2) if sd > 0 else 0.0


def train(ctx: dict) -> dict:
    """ctx: S_val/S_test (bars x 4 signals), fwd_val/fwd_test (next-bar log returns), vol_val (recent vol),
    cost (per unit position change, as a return), per_year, available (which inputs are switched on)."""
    rng = np.random.default_rng(7)
    on = np.array([ctx["available"].get(k, True) for k in INPUTS], float)
    S, fwd, vol = ctx["S_val"] * on, ctx["fwd_val"], ctx["vol_val"]
    u = fwd / vol
    kappa = ctx["cost"] / vol
    theta = {"z": np.where(on > 0, 0.0, -20.0), "beta": 3.0, "b": 0.0}
    m = {"z": np.zeros(4), "beta": 0.0, "b": 0.0}
    v = {"z": np.zeros(4), "beta": 0.0, "b": 0.0}
    curve = []
    for ep in range(1, EPOCHS + 1):
        g, mr = episode(S, u, kappa, theta, rng)
        g["z"] = g["z"] * on
        for k in theta:
            m[k] = 0.9 * m[k] + 0.1 * g[k]
            v[k] = 0.999 * v[k] + 0.001 * np.square(g[k])
            theta[k] = theta[k] + LR * (m[k] / (1 - 0.9 ** ep)) / (np.sqrt(v[k] / (1 - 0.999 ** ep)) + 1e-8)   # ascent
        theta["beta"] = float(np.clip(theta["beta"], 0.5, 20))
        if ep % 10 == 0:
            curve.append({"epoch": ep, "mean_reward": round(mr, 4)})
    w = weights(theta["z"])
    eq = on / on.sum()
    St, ft = ctx["S_test"] * on, ctx["fwd_test"]
    learned_v = policy_pnl(S, fwd, ctx["cost"], w, theta["beta"], theta["b"])
    learned_t = policy_pnl(St, ft, ctx["cost"], w, theta["beta"], theta["b"])
    # the fixed blend it replaces: equal weights, trade when |blend| passes the desk's 0.20 entry threshold
    fixed = lambda SS, ff: _threshold_pnl(SS @ eq, ff, ctx["cost"], 0.20)   # noqa: E731
    fv, ft_ = fixed(S, fwd), fixed(St, ft)
    py = ctx["per_year"]
    return {"theta": {"z": theta["z"].tolist(), "beta": theta["beta"], "b": theta["b"]},
            "weights": {k: round(float(x), 4) for k, x in zip(INPUTS, w)},
            "card": {"model": "Policy-gradient (REINFORCE) agent", "used_by": "COS",
                     "learns": "weights on QUANT_RULES, XGB, TECH_RULES and LSTM inside COS's blend",
                     "state": "the four signals on the last closed bar", "actions": "short, flat or long",
                     "reward": "position x next-bar return in units of recent volatility, minus costs on each change",
                     "training": f"{EPOCHS} episodes over the validation period (base models are out of sample there), "
                                 f"discount {GAMMA}, Adam lr {LR}",
                     "weights": {k: round(float(x), 4) for k, x in zip(INPUTS, w)},
                     "beta": round(theta["beta"], 3), "flat_bias": round(theta["b"], 3), "reward_curve": curve,
                     "switched_off": [k for k, o in zip(INPUTS, on) if not o],
                     "validation": {"rl": {**learned_v["summary"], "sharpe": sharpe(learned_v["pnl"], py)},
                                    "fixed_equal_blend": {**fv["summary"], "sharpe": sharpe(fv["pnl"], py)}},
                     "test": {"rl": {**learned_t["summary"], "sharpe": sharpe(learned_t["pnl"], py)},
                              "fixed_equal_blend": {**ft_["summary"], "sharpe": sharpe(ft_["pnl"], py)},
                              "buy_hold_return_pct": round(float(np.expm1(ft.sum()) * 100), 2)}}}


def _threshold_pnl(x, fwd, cost, thr):
    a = np.where(x > thr, 1, np.where(x < -thr, -1, 0))
    prev = np.concatenate([[0], a[:-1]])
    pnl = a * fwd - cost * np.abs(a - prev)
    traded = a != 0
    return {"pnl": pnl, "summary": {"bars": int(len(a)), "long_share": round(float((a > 0).mean()), 3),
                                    "short_share": round(float((a < 0).mean()), 3),
                                    "hit_rate": round(float((np.sign(fwd[traded]) == a[traded]).mean()), 3) if traded.any() else None,
                                    "return_pct": round(float(np.expm1(pnl.sum()) * 100), 2)}}
