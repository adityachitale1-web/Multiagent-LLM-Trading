"""A small, safe rule language for user strategies.

Examples
    cross_up(ema(9), ema(21)) and rsi(14) > 50
    close > highest(high, 55) or close < sma(200)
    rsi(2) < {entry} and close > sma({trend})        # {name} = tunable parameter

Expressions are parsed with Python's `ast` and only whitelisted names, functions and operators
are allowed, so user text can never run arbitrary code.
"""
from __future__ import annotations

import ast
import re
from typing import Any, Callable

import numpy as np
import pandas as pd

from . import indicators as ind

SERIES = ("open", "high", "low", "close", "volume")


class RuleError(ValueError):
    pass


def _as_series(x: Any, index) -> pd.Series:
    if isinstance(x, pd.Series):
        return x
    return pd.Series(float(x), index=index)


def _functions(df: pd.DataFrame) -> dict[str, Callable]:
    c = df["close"]

    def src_or(x, default):
        return default if x is None else _as_series(x, df.index)

    return {
        "sma": lambda n, src=None: ind.sma(src_or(src, c), int(n)),
        "ema": lambda n, src=None: ind.ema(src_or(src, c), int(n)),
        "rsi": lambda n=14, src=None: ind.rsi(src_or(src, c), int(n)),
        "atr": lambda n=14: ind.atr(df, int(n)),
        "adx": lambda n=14: ind.adx(df, int(n)),
        "macd": lambda f=12, s=26, g=9: ind.macd(c, int(f), int(s), int(g))[0],
        "macd_signal": lambda f=12, s=26, g=9: ind.macd(c, int(f), int(s), int(g))[1],
        "macd_hist": lambda f=12, s=26, g=9: ind.macd(c, int(f), int(s), int(g))[2],
        "bb_upper": lambda n=20, k=2: ind.bollinger(c, int(n), float(k))[0],
        "bb_mid": lambda n=20, k=2: ind.bollinger(c, int(n), float(k))[1],
        "bb_lower": lambda n=20, k=2: ind.bollinger(c, int(n), float(k))[2],
        "stoch_k": lambda n=14, d=3: ind.stoch(df, int(n), int(d))[0],
        "stoch_d": lambda n=14, d=3: ind.stoch(df, int(n), int(d))[1],
        "vwap": lambda: ind.vwap(df),
        # highest/lowest of the PREVIOUS n bars (excludes the current bar, so a breakout can trigger)
        "highest": lambda src, n: _as_series(src, df.index).rolling(int(n), min_periods=int(n)).max().shift(1),
        "lowest": lambda src, n: _as_series(src, df.index).rolling(int(n), min_periods=int(n)).min().shift(1),
        "roc": lambda n, src=None: src_or(src, c).pct_change(int(n)) * 100,
        "zscore": lambda n, src=None: (src_or(src, c) - ind.sma(src_or(src, c), int(n)))
        / src_or(src, c).rolling(int(n)).std(),
        "prev": lambda x, k=1: _as_series(x, df.index).shift(int(k)),
        "cross_up": lambda a, b: (_as_series(a, df.index) > _as_series(b, df.index))
        & (_as_series(a, df.index).shift(1) <= _as_series(b, df.index).shift(1)),
        "cross_down": lambda a, b: (_as_series(a, df.index) < _as_series(b, df.index))
        & (_as_series(a, df.index).shift(1) >= _as_series(b, df.index).shift(1)),
        "abs": lambda x: _as_series(x, df.index).abs(),
        # session helpers (a session is one UTC day, which holds the whole NSE and MCX trading day)
        "bar_of_day": lambda: _bar_of_day(df),
        "or_high": lambda n: _opening_range(df, int(n), "high"),
        "or_low": lambda n: _opening_range(df, int(n), "low"),
        "prev_day_high": lambda: _prev_day(df, "high"),
        "prev_day_low": lambda: _prev_day(df, "low"),
        "prev_day_close": lambda: _prev_day(df, "close"),
        "ist_time": lambda: _ist_time(df),
    }


def _day(df: pd.DataFrame) -> pd.Series:
    return (df["time"].astype("int64") // 86400).rename(None)


def _bar_of_day(df: pd.DataFrame) -> pd.Series:
    """0 for the first bar of each day, 1 for the next, and so on."""
    return df.groupby(_day(df)).cumcount().astype(float)


def _opening_range(df: pd.DataFrame, n: int, col: str) -> pd.Series:
    """High (or low) of the first n bars of the day, known only once those n bars have closed."""
    day, k = _day(df), _bar_of_day(df)
    first = df[col].where(k < n)
    rng = first.groupby(day).transform("max" if col == "high" else "min")
    return rng.where(k >= n)


def _prev_day(df: pd.DataFrame, col: str) -> pd.Series:
    """The previous day's high, low or close, on every bar of the current day."""
    day = _day(df)
    agg = {"high": "max", "low": "min", "close": "last"}[col]
    per_day = df[col].groupby(day).agg(agg)
    return day.map(per_day.shift(1)).astype(float)


def _ist_time(df: pd.DataFrame) -> pd.Series:
    """Bar start time in India (UTC+5:30) as HHMM, e.g. 915 or 1500."""
    m = ((df["time"].astype("int64") + 19800) % 86400) // 60
    return (m // 60 * 100 + m % 60).astype(float)


FUNCTION_NAMES = sorted(_functions(pd.DataFrame({k: [1.0] for k in ("time",) + SERIES})).keys())

_CMP = {ast.Gt: np.greater, ast.Lt: np.less, ast.GtE: np.greater_equal, ast.LtE: np.less_equal,
        ast.Eq: np.equal, ast.NotEq: np.not_equal}
_BIN = {ast.Add: np.add, ast.Sub: np.subtract, ast.Mult: np.multiply, ast.Div: np.divide}


def normalise(expr: str) -> str:
    """Accept a few natural spellings: 'A crosses above B', 'AND', 'OR'."""
    e = expr.strip()
    e = re.sub(r"\bAND\b", "and", e)
    e = re.sub(r"\bOR\b", "or", e)
    e = re.sub(r"\bNOT\b", "not", e)
    m = re.fullmatch(r"(.+?)\s+cross(?:es)?[ _]above\s+(.+)", e)
    if m and " and " not in e and " or " not in e:
        e = f"cross_up({m.group(1)}, {m.group(2)})"
    m = re.fullmatch(r"(.+?)\s+cross(?:es)?[ _]below\s+(.+)", e)
    if m and " and " not in e and " or " not in e:
        e = f"cross_down({m.group(1)}, {m.group(2)})"
    return e


def substitute(expr: str, params: dict) -> str:
    def rep(m):
        k = m.group(1)
        if k not in params:
            raise RuleError(f"Unknown parameter {{{k}}}")
        return repr(params[k])
    return re.sub(r"\{(\w+)\}", rep, expr)


def evaluate(expr: str, df: pd.DataFrame, params: dict | None = None) -> pd.Series:
    """Evaluate a rule to a boolean Series aligned with df."""
    if not expr or not expr.strip():
        return pd.Series(False, index=df.index)
    text = substitute(normalise(expr), params or {})
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as e:
        raise RuleError(f"Could not read rule: {expr!r} ({e.msg})") from e
    funcs = _functions(df)

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.BoolOp):
            vals = [_as_series(ev(v), df.index).fillna(False).astype(bool) for v in node.values]
            out = vals[0]
            for v in vals[1:]:
                out = (out & v) if isinstance(node.op, ast.And) else (out | v)
            return out
        if isinstance(node, ast.UnaryOp):
            v = ev(node.operand)
            if isinstance(node.op, ast.Not):
                return ~_as_series(v, df.index).fillna(False).astype(bool)
            if isinstance(node.op, ast.USub):
                return -v
            raise RuleError("Unsupported operator")
        if isinstance(node, ast.Compare):
            left = ev(node.left)
            out = None
            for op, comp in zip(node.ops, node.comparators):
                right = ev(comp)
                if type(op) not in _CMP:
                    raise RuleError("Unsupported comparison")
                r = _CMP[type(op)](_as_series(left, df.index), _as_series(right, df.index)).fillna(False)
                out = r if out is None else (out & r)
                left = right
            return out
        if isinstance(node, ast.BinOp):
            if type(node.op) not in _BIN:
                raise RuleError("Only + - * / are allowed")
            return _BIN[type(node.op)](ev(node.left), ev(node.right))
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in funcs:
                name = getattr(node.func, "id", "?")
                raise RuleError(f"Unknown function {name!r}. Available: {', '.join(FUNCTION_NAMES)}")
            args = [ev(a) for a in node.args]
            kwargs = {k.arg: ev(k.value) for k in node.keywords}
            return funcs[node.func.id](*args, **kwargs)
        if isinstance(node, ast.Name):
            if node.id in SERIES:
                return df[node.id]
            if node.id in ("True", "False"):
                return node.id == "True"
            raise RuleError(f"Unknown name {node.id!r}. Use open, high, low, close, volume or a function.")
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, bool)):
            return node.value
        raise RuleError(f"Not allowed in a rule: {ast.dump(node)[:40]}")

    res = ev(tree)
    if not isinstance(res, pd.Series):
        res = pd.Series(bool(res), index=df.index)
    return res.fillna(False).astype(bool)


def validate(expr: str, params: dict | None = None) -> str | None:
    """Return an error message, or None if the rule is valid."""
    n = 300
    t = np.arange(n, dtype=float)
    df = pd.DataFrame({"time": (t * 3600).astype(int), "open": 100 + np.sin(t / 7), "high": 101 + np.sin(t / 7),
                       "low": 99 + np.sin(t / 7), "close": 100 + np.sin(t / 7 + 0.3), "volume": 1000.0})
    try:
        evaluate(expr, df, params)
        return None
    except RuleError as e:
        return str(e)
    except Exception as e:  # wrong arg count etc.
        return f"Could not evaluate rule {expr!r}: {e}"
