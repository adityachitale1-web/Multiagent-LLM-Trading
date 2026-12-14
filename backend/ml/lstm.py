"""A small LSTM for TECH, written in NumPy (no deep-learning install needed).

It reads the last SEQ bars (return, range, candle body, RSI and volume, each scaled by recent
volatility) and outputs P(next bar closes higher). One LSTM layer with HIDDEN units, a logistic
output, binary cross-entropy, back-propagation through time and Adam. Trained on the train split,
the epoch with the lowest validation loss is kept, and the test split is scored once.
"""
from __future__ import annotations

import numpy as np

from . import data

SEQ, HIDDEN = 30, 16
EPOCHS, PATIENCE, BATCH, LR, L2 = 40, 6, 64, 0.005, 1e-4


def _sig(x):
    return 1.0 / (1.0 + np.exp(-np.clip(x, -30, 30)))


class LSTM:
    def __init__(self, n_in: int, hidden: int = HIDDEN, seed: int = 7):
        rng = np.random.default_rng(seed)
        H = hidden
        self.H = H
        s = 1.0 / np.sqrt(H)
        self.p = {"Wx": rng.uniform(-s, s, (n_in, 4 * H)), "Wh": rng.uniform(-s, s, (H, 4 * H)),
                  "b": np.zeros(4 * H), "Wy": rng.uniform(-s, s, (H, 1)), "by": np.zeros(1)}
        self.p["b"][H:2 * H] = 1.0            # forget-gate bias starts open

    # ------------------------------------------------------------ forward / backward
    def forward(self, X: np.ndarray, keep: bool = False):
        B, T, _ = X.shape
        H, p = self.H, self.p
        h, c = np.zeros((B, H)), np.zeros((B, H))
        cache = []
        for t in range(T):
            z = X[:, t] @ p["Wx"] + h @ p["Wh"] + p["b"]
            i, f, o, g = _sig(z[:, :H]), _sig(z[:, H:2 * H]), _sig(z[:, 2 * H:3 * H]), np.tanh(z[:, 3 * H:])
            c_new = f * c + i * g
            h_new = o * np.tanh(c_new)
            if keep:
                cache.append((X[:, t], h, c, i, f, o, g, c_new))
            h, c = h_new, c_new
        logit = (h @ p["Wy"] + p["by"])[:, 0]
        return _sig(logit), (cache, h)

    def loss_grad(self, X: np.ndarray, y: np.ndarray):
        prob, (cache, hT) = self.forward(X, keep=True)
        B, H, p = len(y), self.H, self.p
        eps = 1e-7
        loss = -np.mean(y * np.log(prob + eps) + (1 - y) * np.log(1 - prob + eps))
        loss += L2 * sum((p[k] ** 2).sum() for k in ("Wx", "Wh", "Wy"))
        g = {k: np.zeros_like(v) for k, v in p.items()}
        dlogit = ((prob - y) / B)[:, None]
        g["Wy"] = hT.T @ dlogit
        g["by"] = dlogit.sum(0)
        dh = dlogit @ p["Wy"].T
        dc = np.zeros((B, H))
        for x, h_prev, c_prev, i, f, o, gg, c in reversed(cache):
            tc = np.tanh(c)
            do = dh * tc
            dc = dc + dh * o * (1 - tc ** 2)
            di, dg, df = dc * gg, dc * i, dc * c_prev
            dz = np.concatenate([di * i * (1 - i), df * f * (1 - f), do * o * (1 - o), dg * (1 - gg ** 2)], axis=1)
            g["Wx"] += x.T @ dz
            g["Wh"] += h_prev.T @ dz
            g["b"] += dz.sum(0)
            dh = dz @ p["Wh"].T
            dc = dc * f
        for k in ("Wx", "Wh", "Wy"):
            g[k] += 2 * L2 * p[k]
        return loss, g

    def predict(self, X: np.ndarray) -> np.ndarray:
        return self.forward(X)[0]

    # ------------------------------------------------------------ training
    def fit(self, X, y, Xv, yv, epochs: int = EPOCHS, seed: int = 7, patience: int = PATIENCE) -> dict:
        rng = np.random.default_rng(seed)
        m = {k: np.zeros_like(v) for k, v in self.p.items()}
        v = {k: np.zeros_like(v) for k, v in self.p.items()}
        step, best, best_p, best_ep, hist, wait = 0, np.inf, None, 0, [], 0
        for ep in range(1, epochs + 1):
            order = rng.permutation(len(y))
            tl = []
            for s in range(0, len(y), BATCH):
                bi = order[s:s + BATCH]
                loss, g = self.loss_grad(X[bi], y[bi])
                tl.append(loss)
                step += 1
                for k in self.p:
                    gk = np.clip(g[k], -1, 1)
                    m[k] = 0.9 * m[k] + 0.1 * gk
                    v[k] = 0.999 * v[k] + 0.001 * gk ** 2
                    self.p[k] -= LR * (m[k] / (1 - 0.9 ** step)) / (np.sqrt(v[k] / (1 - 0.999 ** step)) + 1e-8)
            vl = float(self.loss_grad(Xv, yv)[0]) if len(yv) else float(np.mean(tl))
            hist.append({"epoch": ep, "train_loss": round(float(np.mean(tl)), 4), "val_loss": round(vl, 4)})
            if vl < best - 1e-5:
                best, best_ep, wait = vl, ep, 0
                best_p = {k: a.copy() for k, a in self.p.items()}
            else:
                wait += 1
                if wait >= patience:
                    break
        if best_p is not None:
            self.p = best_p
        return {"best_epoch": best_ep, "epochs_run": len(hist), "history": hist}


def windows(S: np.ndarray, idx: np.ndarray) -> np.ndarray:
    """Sequences ending at each bar in idx (bars idx-SEQ+1 .. idx)."""
    return np.stack([S[i - SEQ + 1:i + 1] for i in idx]) if len(idx) else np.zeros((0, SEQ, S.shape[1]))


def train(df, ctx: dict) -> dict:
    S = ctx["S"]
    y, fwd, sp = ctx["y"], ctx["fwd"], ctx["split"]
    okS = ctx["okS"]
    sel = lambda ix: ix[okS[ix]]                                      # noqa: E731
    tr, va, te = sel(sp["train"]), sel(sp["val"]), sel(sp["test"])
    mu, sd = S[tr].mean(0), S[tr].std(0) + 1e-9                         # scaling from the train split only
    Z = np.nan_to_num((S - mu) / sd)
    net = LSTM(S.shape[1])
    fit = net.fit(windows(Z, tr), y[tr], windows(Z, va), y[va])
    p_val, p_test = net.predict(windows(Z, va)), net.predict(windows(Z, te))
    # deployed model: same architecture refit on train + validation for the chosen number of epochs
    dep = LSTM(S.shape[1])
    allx = np.concatenate([tr, va])
    dep.fit(windows(Z, allx), y[allx], windows(Z, va[:0]), y[va[:0]], epochs=max(1, fit["best_epoch"]), patience=10 ** 6)
    cost = ctx["cost"]
    return {"params": dep.p, "mu": mu, "sd": sd, "oos_val": p_val, "oos_test": p_test,
            "card": {"model": f"LSTM, 1 layer x {HIDDEN} units, NumPy implementation", "used_by": "TECH",
                     "target": "next bar closes higher (binary)", "inputs": f"last {SEQ} bars of {', '.join(data.SEQ_FEATURES)}",
                     "training": f"BPTT with Adam (lr {LR}, batch {BATCH}), early stopping on validation loss",
                     "best_epoch": fit["best_epoch"], "epochs_run": fit["epochs_run"], "loss_curve": fit["history"],
                     "validation": data.classification(y[va], p_val, fwd[va], ctx["per_year"], cost),
                     "test": data.classification(y[te], p_test, fwd[te], ctx["per_year"], cost),
                     "deployed": f"refit on train + validation ({len(allx)} sequences) for {max(1, fit['best_epoch'])} epochs"}}


def from_state(state: dict) -> "tuple[LSTM, np.ndarray, np.ndarray]":
    net = LSTM(len(state["mu"]))
    net.p = {k: np.asarray(v) for k, v in state["params"].items()}
    return net, np.asarray(state["mu"]), np.asarray(state["sd"])
