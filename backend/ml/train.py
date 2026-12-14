"""Train the desk's models ahead of time, so the first decision cycle does not wait for them.

    python -m backend.ml.train                      # the hybrid desk's markets and timeframe
    python -m backend.ml.train --tf 1d --markets GOLD RELIANCE

Uses whatever the feed serves: a broker's real history when you are logged in to Kite or Upstox
(daily bars go back about ten years, which allows the proposal's 2015-21 / 2022-23 / 2024+ split),
otherwise the synthetic demo prices. Prints each model's out-of-sample test scores.
"""
from __future__ import annotations

import argparse
import json

from ..desk import DESKS
from ..feed import FEED
from ..markets import get
from .registry import MODELS


def main(argv=None) -> None:
    st = DESKS["hybrid"].settings
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--markets", nargs="*", default=st["markets"])
    ap.add_argument("--tf", default=st["timeframe"])
    a = ap.parse_args(argv)
    FEED.load_saved_source()
    for mid in a.markets:
        m = get(mid)
        df_all, src = FEED.candles(m.id, a.tf)
        df = df_all.iloc[:-1].reset_index(drop=True)
        b = MODELS.get(m.id, a.tf, df, src, m.asset_class, list(st["strategies"]), force=True)
        if b is None:
            print(f"{m.id} {a.tf}: only {len(df)} bars, not enough to train")
            continue
        meta = b["meta"]
        print(f"\n{m.id} {a.tf}  source={src}  bars={meta['bars']}  {meta['split_method']}  ({meta['train_seconds']}s)")
        for k in ("xgb", "lstm"):
            t = (b["cards"].get(k) or {}).get("test")
            if t:
                print(f"  {k:5s} test: accuracy {t['accuracy']:.3f} (always-majority {t['majority_accuracy']:.3f}), "
                      f"AUC {t['auc']:.3f}, trading its sign {t['strategy_return_pct']:+.2f}% vs buy-and-hold {t['buy_hold_return_pct']:+.2f}%")
        rl = b["cards"].get("rl")
        if rl:
            print(f"  rl    weights {json.dumps(rl['weights'])}")
            print(f"        test: RL {rl['test']['rl']['return_pct']:+.2f}% vs fixed blend {rl['test']['fixed_equal_blend']['return_pct']:+.2f}%")
        if meta["errors"]:
            print("  errors:", meta["errors"])


if __name__ == "__main__":
    main()
