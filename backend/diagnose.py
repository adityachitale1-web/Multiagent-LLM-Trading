"""Plain warnings about a backtest: rules that can never be true together, a test with no trades,
too few trades or too little history to judge. Mirrored in preview/engine.js (diagnose)."""
from __future__ import annotations

import re

import pandas as pd

from . import rules
from .strategies import Strategy


def split_and(expr: str) -> list[str]:
    """The top-level `and` parts of a rule. A rule with a top-level `or` is returned whole."""
    parts, depth, last = [], 0, 0
    for m in re.finditer(r"[()]|\band\b|\bor\b", expr):
        tok = m.group(0)
        if tok == "(":
            depth += 1
        elif tok == ")":
            depth -= 1
        elif depth == 0:
            if tok == "or":
                return [expr.strip()]
            parts.append(expr[last:m.start()].strip())
            last = m.end()
    parts.append(expr[last:].strip())
    return [p for p in parts if p]


def _shown(expr: str, params: dict) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: f"{params.get(m.group(1), m.group(0)):g}"
                  if isinstance(params.get(m.group(1)), (int, float)) else m.group(0), rules.normalise(expr))


def diagnose(s: Strategy, df: pd.DataFrame, params: dict | None, start: int, trades: int) -> list[dict]:
    """Warnings for one backtest over bars [start, end of df)."""
    p = {**s.params, **(params or {})}
    bars = len(df) - start
    out: list[dict] = []
    if s.kind == "rules":
        if s.direction == "short" and not s.short_entry:
            out.append({"kind": "no_side", "side": "short", "text": "Trade is set to Short only, but this strategy has no short entry rule, so it can never trade."})
        if s.direction == "long" and not s.long_entry:
            out.append({"kind": "no_side", "side": "long", "text": "Trade is set to Long only, but this strategy has no long entry rule, so it can never trade."})
        for side, expr in (("long", s.long_entry), ("short", s.short_entry)):
            if not expr or s.direction == ("short" if side == "long" else "long"):
                continue
            if int(rules.evaluate(expr, df, p).to_numpy()[start:].sum()):
                continue
            pieces = split_and(rules.normalise(expr))
            if len(pieces) > 1:
                counts = [{"rule": _shown(x, p), "bars": int(rules.evaluate(x, df, p).to_numpy()[start:].sum())} for x in pieces]
                each = "; ".join(f"{c['rule']} on {c['bars']} bars" for c in counts)
                if all(c["bars"] for c in counts):
                    text = (f"The {side} entry was never true in these {bars} bars. Each condition does happen on its own ({each}), "
                            "but never on the same bar: the conditions contradict each other or are too strict together.")
                    out.append({"kind": "contradiction", "side": side, "bars": bars, "parts": counts, "text": text})
                else:
                    dead = ", ".join(c["rule"] for c in counts if not c["bars"])
                    text = f"The {side} entry was never true in these {bars} bars, because this never happened: {dead}. (The rest: {each}.)"
                    out.append({"kind": "never", "side": side, "bars": bars, "parts": counts, "text": text})
            else:
                out.append({"kind": "never", "side": side, "bars": bars, "parts": [{"rule": _shown(expr, p), "bars": 0}],
                            "text": f"The {side} entry ({_shown(expr, p)}) was never true in these {bars} bars."})
    if trades == 0 and not out:
        out.append({"kind": "no_trades", "bars": bars, "text": f"No trades in these {bars} bars, so there is nothing to measure. Try a longer period, another market, or looser settings."})
    elif 0 < trades < 5:
        out.append({"kind": "few_trades", "bars": bars, "text": f"Only {trades} trade{'s' if trades != 1 else ''} in this test. That is too few to judge the strategy: try a longer period."})
    return out
