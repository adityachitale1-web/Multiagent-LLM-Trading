"""Verified financial arithmetic. The only place the app computes sizes, stops, margins and pip values.

Rule: no language model ever produces a position size, pip value, margin requirement or stop-loss
price. The LLM agents return scores, confidence and words (their JSON schemas have no field for a
size or a price level, see agents.py, and `guard_llm_output` drops any such field if a model sends
one anyway). RISK then calls the functions below, which are plain Python with unit tests
(tests/test_finmath.py).

Every call is written to the audit log as a tool call: the function's name, its exact inputs, its
output and a fingerprint of its source code, so a reviewer can re-run any number the desk used and
see which version of the formula produced it. The same functions are open to the Ask Claude chat
and to anyone else through POST /api/math/{name}, so a model that needs a number has to ask for it.
"""
from __future__ import annotations

import functools
import hashlib
import inspect
import math

from . import audit

TOOLS: dict[str, dict] = {}


def verified(description: str, params: dict[str, str]):
    """Register a function as a verified math tool and log every call to the audit trail."""
    def wrap(fn):
        src = inspect.getsource(fn)
        fingerprint = hashlib.sha256(src.encode()).hexdigest()[:12]

        @functools.wraps(fn)
        def inner(*args, _log: bool = True, **kwargs):
            bound = inspect.signature(fn).bind(*args, **kwargs)
            bound.apply_defaults()
            out = fn(*bound.args, **bound.kwargs)
            if _log:
                audit.record("tool_call", "finmath", {"tool": fn.__name__, "inputs": dict(bound.arguments),
                                                      "output": out, "code": fingerprint})
            return out

        TOOLS[fn.__name__] = {"fn": inner, "description": description, "params": params, "code": fingerprint}
        inner.fingerprint = fingerprint
        return inner
    return wrap


def _pos(name: str, x: float) -> float:
    x = float(x)
    if not math.isfinite(x) or x <= 0:
        raise ValueError(f"{name} must be a positive number (got {x})")
    return x


def _dir(direction: int) -> int:
    if direction not in (1, -1):
        raise ValueError("direction must be +1 (long) or -1 (short)")
    return direction


# ---------------------------------------------------------------- price levels
@verified("Stop-loss price: entry minus (long) or plus (short) a multiple of ATR.",
          {"entry": "entry price", "direction": "+1 long, -1 short", "atr": "average true range, price units",
           "atr_multiple": "how many ATRs away the stop sits"})
def stop_price(entry: float, direction: int, atr: float, atr_multiple: float = 2.0) -> float:
    return _pos("entry", entry) - _dir(direction) * _pos("atr", atr) * _pos("atr_multiple", atr_multiple)


@verified("Take-profit price at a reward-to-risk multiple of the stop distance.",
          {"entry": "entry price", "stop": "stop-loss price", "reward_risk": "target distance / stop distance"})
def take_profit_price(entry: float, stop: float, reward_risk: float = 2.0) -> float:
    entry, stop = _pos("entry", entry), _pos("stop", stop)
    if entry == stop:
        raise ValueError("stop must differ from entry")
    return entry + (entry - stop) * _pos("reward_risk", reward_risk)


@verified("Widen a stop distance by a factor (used around high-impact economic releases).",
          {"entry": "entry price", "stop": "current stop", "factor": ">= 1, how much wider"})
def widen_stop(entry: float, stop: float, factor: float) -> float:
    if factor < 1:
        raise ValueError("factor must be at least 1")
    return _pos("entry", entry) + (_pos("stop", stop) - entry) * factor


# ---------------------------------------------------------------- money
@verified("Value in INR of one pip for a position (pip = 0.01 for JPY quotes, 0.0001 otherwise; tick for non-FX).",
          {"qty": "units", "quote_currency": "INR, USD or JPY", "fx_to_inr": "INR per one unit of the quote currency",
           "asset_class": "forex, commodities or equities", "decimals": "price decimals of the instrument"})
def pip_value(qty: float, quote_currency: str, fx_to_inr: float, asset_class: str = "forex", decimals: int = 4) -> float:
    if asset_class == "forex":
        pip = 0.01 if quote_currency == "JPY" else 0.0001
    else:
        pip = 10 ** -int(decimals) if decimals > 0 else 1.0
    return abs(float(qty)) * pip * _pos("fx_to_inr", fx_to_inr)


@verified("Notional value in INR.", {"qty": "units", "price": "price in quote currency", "fx_to_inr": "INR per quote unit"})
def notional_inr(qty: float, price: float, fx_to_inr: float) -> float:
    return abs(float(qty)) * _pos("price", price) * _pos("fx_to_inr", fx_to_inr)


@verified("Margin required in INR for a leveraged position.",
          {"qty": "units", "price": "price", "fx_to_inr": "INR per quote unit", "leverage": "x, at least 1"})
def margin_required(qty: float, price: float, fx_to_inr: float, leverage: float) -> float:
    return abs(float(qty)) * _pos("price", price) * _pos("fx_to_inr", fx_to_inr) / max(1.0, float(leverage))


@verified("Quantity that risks a given INR amount if the stop is hit, rounded down to the lot step.",
          {"risk_inr": "INR to lose at the stop", "entry": "entry price", "stop": "stop price",
           "fx_to_inr": "INR per quote unit", "lot": "quantity step"})
def position_size(risk_inr: float, entry: float, stop: float, fx_to_inr: float, lot: float = 1.0) -> float:
    dist = abs(_pos("entry", entry) - _pos("stop", stop))
    if dist == 0:
        raise ValueError("stop must differ from entry")
    qty = max(0.0, float(risk_inr)) / (dist * _pos("fx_to_inr", fx_to_inr))
    return round_lot(qty, lot, _log=False)


@verified("Largest quantity whose margin fits a cap in INR, rounded down to the lot step.",
          {"cap_inr": "INR of margin allowed", "price": "price", "fx_to_inr": "INR per quote unit",
           "leverage": "x", "lot": "quantity step"})
def qty_for_margin(cap_inr: float, price: float, fx_to_inr: float, leverage: float, lot: float = 1.0) -> float:
    qty = max(0.0, float(cap_inr)) * max(1.0, float(leverage)) / (_pos("price", price) * _pos("fx_to_inr", fx_to_inr))
    return round_lot(qty, lot, _log=False)


@verified("Round a quantity down to the instrument's lot step.", {"qty": "units", "lot": "step"})
def round_lot(qty: float, lot: float = 1.0) -> float:
    lot = _pos("lot", lot)
    n = math.floor(max(0.0, float(qty)) / lot + 1e-9)
    return round(n * lot, 8)


@verified("Profit or loss in INR of a closed or open position.",
          {"qty": "signed units (+ long, - short)", "entry": "entry price", "exit": "exit or mark price",
           "fx_to_inr": "INR per quote unit"})
def pnl_inr(qty: float, entry: float, exit: float, fx_to_inr: float) -> float:
    return float(qty) * (_pos("exit", exit) - _pos("entry", entry)) * _pos("fx_to_inr", fx_to_inr)


@verified("Risk in INR between entry and stop for a quantity.",
          {"qty": "units", "entry": "entry price", "stop": "stop price", "fx_to_inr": "INR per quote unit"})
def risk_at_stop(qty: float, entry: float, stop: float, fx_to_inr: float) -> float:
    return abs(float(qty)) * abs(_pos("entry", entry) - _pos("stop", stop)) * _pos("fx_to_inr", fx_to_inr)


# ---------------------------------------------------------------- LLM output guard
FORBIDDEN_KEYS = {"qty", "quantity", "size", "position_size", "lots", "lot_size", "stop", "stop_loss", "stop_price",
                  "take_profit", "target_price", "entry_price", "limit_price", "margin", "leverage", "pip_value",
                  "notional"}


def guard_llm_output(agent: str, out: dict | None) -> dict | None:
    """Drop any size, price-level or margin number an LLM put in its answer, and log that it tried.
    Only RISK (through the functions above) may set those."""
    if not isinstance(out, dict):
        return out
    bad = sorted(k for k in out if k.lower() in FORBIDDEN_KEYS)
    if bad:
        audit.record("guardrail", agent, {"check": "deterministic math", "passed": False,
                                          "detail": f"dropped LLM-proposed numbers: {', '.join(bad)}",
                                          "dropped": {k: out[k] for k in bad}})
        out = {k: v for k, v in out.items() if k not in bad}
    return out


def call(name: str, args: dict) -> dict:
    """Run a verified tool by name (for the chat and the API)."""
    t = TOOLS.get(name)
    if not t:
        raise KeyError(name)
    allowed = set(t["params"])
    return {"tool": name, "result": t["fn"](**{k: v for k, v in args.items() if k in allowed}), "code": t["code"]}


def catalogue() -> list[dict]:
    return [{"name": n, "description": t["description"], "params": t["params"], "code": t["code"]} for n, t in TOOLS.items()]
