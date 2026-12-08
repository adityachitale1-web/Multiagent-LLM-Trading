"""Turn a strategy described in plain English into checked rules, then tune its settings.

With an LLM configured, the model writes the rules in the app's rule language (structured output)
and any rule that fails validation is sent back once with the error. Without an LLM, a keyword
parser covers the common building blocks (moving-average crosses, RSI levels, breakouts, Bollinger,
MACD, stochastic, ADX, VWAP, long-only, stop and target).
"""
from __future__ import annotations

import re

from . import llm, rules
from .strategies import READY_TEMPLATES

SPEC_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["name", "description", "long_entry", "long_exit", "short_entry", "short_exit", "allow_short",
                 "stop_atr", "take_profit_r", "params", "explanation"],
    "properties": {
        "name": {"type": "string"}, "description": {"type": "string"},
        "long_entry": {"type": "string"}, "long_exit": {"type": "string"},
        "short_entry": {"type": "string"}, "short_exit": {"type": "string"},
        "allow_short": {"type": "boolean"}, "stop_atr": {"type": "number"}, "take_profit_r": {"type": "number"},
        "params": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["name", "value", "low", "high", "step"],
            "properties": {"name": {"type": "string"}, "value": {"type": "number"}, "low": {"type": "number"},
                           "high": {"type": "number"}, "step": {"type": "number"}}}},
        "explanation": {"type": "string", "description": "How the user's words map to each rule, 1-3 sentences."},
    },
}

GUIDE = f"""Rule language (Python-like boolean expressions evaluated at each bar close):
series: open, high, low, close, volume
functions: {', '.join(rules.FUNCTION_NAMES)}
  sma(n[,src]) ema(n[,src]) rsi(n) atr(n) adx(n) macd() macd_signal() macd_hist() bb_upper(n,k) bb_mid(n) bb_lower(n,k)
  stoch_k(n) stoch_d(n) vwap() highest(src,n) lowest(src,n) (previous n bars, excluding current) roc(n) zscore(n)
  prev(x,k) cross_up(a,b) cross_down(a,b) abs(x)
operators: and or not, > < >= <=, + - * /
Tunable numbers are written as {{name}} placeholders and listed in params with a search range.
Example: long_entry = "cross_up(ema({{fast}}), ema({{slow}})) and rsi(14) > 50"
Leave short_entry/short_exit empty and allow_short false if the user only goes long.
stop_atr is the stop distance in ATR multiples (use 2 if unspecified; convert a % stop approximately).
take_profit_r is the target as a multiple of the stop distance (0 = none)."""


def _to_spec(out: dict) -> dict:
    params = {p["name"]: (int(p["value"]) if float(p["value"]).is_integer() else p["value"]) for p in out["params"]}
    space = {p["name"]: [p["low"], p["high"], p["step"] or 1] for p in out["params"]}
    return {"name": out["name"], "description": out["description"], "long_entry": out["long_entry"],
            "long_exit": out["long_exit"], "short_entry": out["short_entry"] if out["allow_short"] else "",
            "short_exit": out["short_exit"] if out["allow_short"] else "", "allow_short": out["allow_short"],
            "stop_atr": out["stop_atr"] or 2.0, "take_profit_r": out["take_profit_r"] or None,
            "params": params, "param_space": space, "explanation": out.get("explanation", "")}


def _errors(spec: dict) -> list[str]:
    errs = []
    for k in ("long_entry", "long_exit", "short_entry", "short_exit"):
        if spec.get(k):
            e = rules.validate(spec[k], spec["params"])
            if e:
                errs.append(f"{k}: {e}")
    if not spec.get("long_entry") and not spec.get("short_entry"):
        errs.append("needs an entry rule")
    return errs


async def from_text(text: str) -> dict:
    client = llm.COS_LLM if llm.COS_LLM.enabled else llm.AGENT_LLM
    if client.enabled:
        system = ("You convert a trader's plain-English strategy into rules for a backtester. Keep the trader's "
                  "intent exactly; choose sensible defaults only for what they did not say.\n" + GUIDE)
        out = await client.json(system, f"Strategy description:\n{text}", SPEC_SCHEMA, max_tokens=2500)
        if out:
            spec = _to_spec(out)
            errs = _errors(spec)
            if errs:
                out = await client.json(system, f"Strategy description:\n{text}\n\nYour previous rules failed "
                                                f"validation: {errs}. Fix them.", SPEC_SCHEMA, max_tokens=2500)
                spec = _to_spec(out) if out else spec
                errs = _errors(spec)
            if not errs:
                spec["parsed_by"] = client.label
                return spec
    spec = parse_offline(text)
    spec["parsed_by"] = "keyword parser (no LLM configured)"
    return spec


def _num(pat: str, text: str, default):
    m = re.search(pat, text)
    return type(default)(float(m.group(1))) if m else default


def parse_offline(text: str) -> dict:
    t = text.lower()
    le, lx, params, space, notes = [], [], {}, {}, []
    # moving average crossover
    mas = re.findall(r"(ema|sma|moving average)\s*\(?\s*(\d+)", t)
    if len(mas) < 2:
        mas = [(k, n) for n, k in re.findall(r"(\d+)[- ]?(?:day |period |bar )?(ema|sma|moving average)", t)]
    if ("cross" in t or "crossover" in t) and len(mas) >= 2:
        kind = "ema" if mas[0][0] == "ema" else "sma"
        a, b = sorted([int(mas[0][1]), int(mas[1][1])])
        params.update(fast=a, slow=b); space.update(fast=[max(2, a // 2), a * 2, 1], slow=[max(a + 1, b // 2), b * 2, 1])
        le.append(f"cross_up({kind}({{fast}}), {kind}({{slow}}))"); lx.append(f"cross_down({kind}({{fast}}), {kind}({{slow}}))")
        notes.append(f"{kind.upper()} {a}/{b} crossover")
    elif re.search(r"(above|over) (the )?(\d+)[- ]?(day |period |bar )?(ema|sma|moving average)", t):
        n = int(re.search(r"(above|over) (the )?(\d+)", t).group(3))
        params["trend"] = n; space["trend"] = [max(10, n // 2), n * 2, 5]
        le.append("close > sma({trend})"); lx.append("close < sma({trend})"); notes.append(f"price above SMA{n}")
    # RSI
    if "rsi" in t:
        n = _num(r"rsi\s*\(?\s*(\d+)", t, 14)
        lo = _num(r"rsi[^.]*?(?:below|under|<)\s*(\d+)", t, 30)
        hi = _num(r"rsi[^.]*?(?:above|over|>)\s*(\d+)", t, 70)
        params["rsi_n"] = n
        space["rsi_n"] = [2, 21, 1]
        if re.search(r"rsi[^.]*?(below|under|<|oversold)", t) or "oversold" in t:
            params.update(rsi_lo=lo, rsi_hi=hi)
            space.update(rsi_lo=[5, 45, 1], rsi_hi=[55, 95, 1])
            le.append("rsi({rsi_n}) < {rsi_lo}"); lx.append("rsi({rsi_n}) > {rsi_hi}"); notes.append("RSI oversold entry")
        else:
            le.append("rsi({rsi_n}) > 50"); notes.append("RSI above 50 filter")
    # breakout
    if ("breakout" in t or "break" in t or "new high" in t or "donchian" in t) and "bollinger" not in t:
        n = _num(r"(\d+)[- ]?(?:day|bar|period|candle)s?\s*(?:high|breakout|channel)", t, 20)
        params["bo"] = n; space["bo"] = [max(5, n // 2), n * 2, 1]
        le.append("close > highest(high, {bo})"); lx.append("close < lowest(low, {bo})"); notes.append(f"{n}-bar breakout")
    if "bollinger" in t:
        params.update(bb_n=20, bb_k=2.0); space.update(bb_n=[10, 40, 2], bb_k=[1.5, 3.0, 0.25])
        if re.search(r"(above|over|breaks?|breakout)[^.]*upper|upper[^.]*(breakout|break)", t):   # momentum: buy strength
            le.append("close > bb_upper({bb_n}, {bb_k})"); lx.append("close < bb_mid({bb_n})"); notes.append("Bollinger upper-band breakout")
        else:                                                                                     # mean reversion: buy the dip
            le.append("close < bb_lower({bb_n}, {bb_k})"); lx.append("close > bb_mid({bb_n})"); notes.append("Bollinger lower-band entry")
    if "macd" in t:
        le.append("cross_up(macd(), macd_signal())"); lx.append("cross_down(macd(), macd_signal())"); notes.append("MACD cross")
    if "stoch" in t:
        params["st"] = 20; space["st"] = [5, 35, 1]
        le.append("stoch_k(14) < {st}"); lx.append("stoch_k(14) > 80"); notes.append("stochastic oversold")
    if "adx" in t:
        params["adx_min"] = _num(r"adx[^.]*?(?:above|over|>)\s*(\d+)", t, 25); space["adx_min"] = [15, 40, 1]
        le.append("adx(14) > {adx_min}"); notes.append("ADX trend filter")
    if "vwap" in t:
        le.append("close > vwap()"); lx.append("close < vwap()"); notes.append("VWAP side")
    if "trend" in t and "pullback" in t and not le:
        tpl = next(x for x in READY_TEMPLATES if x["name"].startswith("Trend pullback"))
        return {**tpl, "description": text[:200], "allow_short": True, "stop_atr": 2.0, "take_profit_r": 2.0,
                "explanation": "Matched the trend-pullback template."}
    if not le:
        tpl = READY_TEMPLATES[0]
        return {**tpl, "name": "My strategy", "description": text[:200], "allow_short": True, "stop_atr": 2.0,
                "take_profit_r": None, "explanation": "I couldn't recognise specific rules with the keyword "
                                                      "reader, so I started from an EMA 9/21 crossover. Edit the "
                                                      "rules below."}
    long_only = bool(re.search(r"long[- ]only|no short|only long|only buy|never short", t))
    stop_pct = _num(r"(?:stop|sl)[^.]*?(\d+(?:\.\d+)?)\s*%", t, 0.0)
    stop_atr = _num(r"(\d+(?:\.\d+)?)\s*x?\s*atr", t, 2.0)
    if stop_pct:
        stop_atr = max(0.5, round(stop_pct / 1.0, 1))   # ~1% ATR on liquid markets; refined by tuning
        notes.append(f"{stop_pct:g}% stop mapped to {stop_atr:g}x ATR")
    tp_r = (_num(r"1\s*:\s*(\d+(?:\.\d+)?)", t, 0.0) or _num(r"(\d+(?:\.\d+)?)\s*r\b", t, 0.0)
            or _num(r"target\s*(?:of\s*)?(\d+(?:\.\d+)?)\s*(?:x|times)", t, 0.0))

    def mirror(expr: str) -> str:
        e = expr.replace("cross_up", "§").replace("cross_down", "cross_up").replace("§", "cross_down")
        e = e.replace("highest(high", "¤").replace("lowest(low", "highest(high").replace("¤", "lowest(low")
        e = e.replace("bb_lower", "bb_upper") if "bb_lower" in e else e.replace("bb_upper", "bb_lower")
        e = re.sub(r"close > ", "close < ", e) if "close >" in e else re.sub(r"close < ", "close > ", e)
        e = e.replace("rsi({rsi_n}) < {rsi_lo}", "rsi({rsi_n}) > {rsi_hi}").replace("rsi({rsi_n}) > 50", "rsi({rsi_n}) < 50")
        e = e.replace("stoch_k(14) < {st}", "stoch_k(14) > 100 - {st}")
        return e
    long_entry = " and ".join(le)
    long_exit = " or ".join(lx)
    spec = {"name": "My strategy: " + ", ".join(notes[:2])[:60], "description": text[:300], "long_entry": long_entry,
            "long_exit": long_exit, "short_entry": "" if long_only else " and ".join(mirror(x) for x in le),
            "short_exit": "" if long_only else " or ".join(mirror(x) for x in lx), "allow_short": not long_only,
            "stop_atr": stop_atr, "take_profit_r": tp_r or None, "params": params, "param_space": space,
            "explanation": "Recognised: " + "; ".join(notes) + (". Long only." if long_only else ". Shorts mirror the long rules.")}
    return spec
