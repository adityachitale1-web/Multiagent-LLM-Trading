"""Turn a strategy described in plain English into checked rules, then tune its settings.

With an LLM configured, the model writes the rules in the app's rule language (structured output)
and any rule that fails validation is sent back once with the error. Without an LLM, a keyword
parser covers the common building blocks (moving-average crosses, RSI levels, breakouts, Bollinger,
MACD, stochastic, ADX, VWAP, long-only, stop and target).
"""
from __future__ import annotations

import re

from . import llm, rules
from .markets import MARKETS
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
                spec.update(hints(text))
                return spec
    spec = parse_offline(text)
    spec["parsed_by"] = "keyword reader"
    return spec


def _num(pat: str, text: str, default):
    m = re.search(pat, text)
    return type(default)(float(m.group(1))) if m else default


MARKET_ALIASES = {"NIFTY50": ["nifty"], "BANKNIFTY": ["bank nifty"], "CRUDEOIL": ["crude"], "SBIN": ["sbi"], "BHARTIARTL": ["airtel"]}


def market_words(markets: list) -> list:
    """[(id, [words that name it])] from [{"id", "name"}]: the id, the name without its bracket or "index", and a few nicknames."""
    out = []
    for m in markets:
        name = re.sub(r"\s+index$", "", re.sub(r"\s*\(.*?\)", "", m["name"].lower())).strip()
        out.append((m["id"], [m["id"].lower()] + ([name] if len(name) > 3 and "/" not in name else []) + MARKET_ALIASES.get(m["id"], [])))
    return out


_MARKET_WORDS = market_words([{"id": m.id, "name": m.name} for m in MARKETS])
_TF_PATTERNS = [
    ("5m", r"\b5[- ]?(?:minute|min|m)s?\b[- ]?(?:candle|bar|chart|timeframe)"),
    ("15m", r"\b15[- ]?(?:minute|min|m)s?\b[- ]?(?:candle|bar|chart|timeframe)"),
    ("1h", r"\bhourly\b|\b(?:1|one)[- ]?(?:hour|hr|h)\b[- ]?(?:candle|bar|chart|timeframe)|\b60[- ]?(?:minute|min)s?\b[- ]?(?:candle|bar|chart|timeframe)"),
    ("1d", r"\bdaily\b[- ]?(?:candle|bar|chart|timeframe|close)|\b(?:1|one)[- ]?day\b[- ]?(?:candle|bar|chart|timeframe)|\bend of day\b"),
    ("1m", r"\b(?:1|one)[- ]?(?:minute|min|m)s?\b[- ]?(?:candle|bar|chart|timeframe)"),
    ("3m", r"\b(?:3|three)[- ]?(?:minute|min|m)s?\b[- ]?(?:candle|bar|chart|timeframe)"),
    ("4h", r"\b(?:4|four)[- ]?(?:hour|hr|h)s?\b[- ]?(?:candle|bar|chart|timeframe)"),
    ("1w", r"\bweekly\b[- ]?(?:candle|bar|chart|timeframe|close)|\b(?:1|one)[- ]?week\b[- ]?(?:candle|bar|chart|timeframe)"),
]


def hints(text: str, markets: list | None = None) -> dict:
    """What the text says beyond the rules: which market and timeframe it was written for, and things
    it asks for that a strategy does not control (so the app can say so instead of ignoring them)."""
    t = text.lower()
    words = market_words(markets) if markets is not None else _MARKET_WORDS
    market = ""
    named = re.search(r"\b(?:market|symbol|instrument|ticker)\s*[:=]\s*([a-z0-9&_-]+)", t)
    if named:
        market = next((mid for mid, ws in words if named.group(1) in ws), "")
    if not market:
        best = None
        for mid, ws in words:
            for w in ws:
                m = re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", t)
                if m and (best is None or m.start() < best[0]):
                    best = (m.start(), mid)
        market = best[1] if best else ""
    tf = next((k for k, pat in _TF_PATTERNS if re.search(pat, t)), "")
    not_used = []
    if re.search(r"risk[^.]*?\d+(?:\.\d+)?\s*%|\d+(?:\.\d+)?\s*%[^.]*?(?:risk|of (?:the |my )?(?:account|capital|equity))", t):
        not_used.append("risk per trade is a desk setting (AI Desk, Setup)")
    if re.search(r"(?:at most|max(?:imum)?|no more than|up to)\s*\d+\s*(?:open |simultaneous |concurrent )?(?:positions|trades)", t):
        not_used.append("the limit on open positions is a desk setting (AI Desk, Setup)")
    if re.search(r"before (?:the )?(?:market )?clos|square[- ]?off|flat (?:by|before|at) (?:the )?(?:close|end)|intraday only", t):
        not_used.append("closing everything before the market close is not supported yet")
    return {"market": market, "tf": tf, "not_used": not_used}


def _swap(e: str, a: str, b: str) -> str:
    return e.replace(a, "§").replace(b, a).replace("§", b)


def mirror(expr: str) -> str:
    """The short-side twin of a long rule."""
    e = _swap(expr, "cross_up", "cross_down")
    e = _swap(e, "highest(high", "lowest(low")
    e = _swap(e, "bb_lower", "bb_upper")
    e = _swap(e, "close > ", "close < ")
    e = _swap(e, "rsi({rsi_n}) < {rsi_lo}", "rsi({rsi_n}) > {rsi_hi}")
    e = _swap(e, "rsi({rsi_n}) > 50", "rsi({rsi_n}) < 50")
    e = _swap(e, "stoch_k(14) < {st}", "stoch_k(14) > 100 - {st}")
    e = _swap(e, "stoch_k(14) > 80", "stoch_k(14) < 20")
    return e


def parse_offline(text: str, markets: list | None = None) -> dict:
    t = text.lower()
    le, lx, params, space, notes = [], [], {}, {}, []
    extra = hints(text, markets)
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
    rsi_exit = None
    if "rsi" in t:
        n = _num(r"rsi\s*\(?\s*(\d+)", t, 14)
        lo = _num(r"rsi[^.]*?(?:below|under|<)\s*(\d+)", t, 30)
        hi = _num(r"rsi[^.]*?(?:above|over|>)\s*(\d+)", t, 70)
        params["rsi_n"] = n
        space["rsi_n"] = [2, 21, 1]
        if re.search(r"rsi[^.]*?(below|under|<|oversold)", t) or "oversold" in t:
            params.update(rsi_lo=lo, rsi_hi=hi)
            space.update(rsi_lo=[5, 45, 1], rsi_hi=[55, 95, 1])
            rsi_exit = "rsi({rsi_n}) > {rsi_hi}"
            le.append("rsi({rsi_n}) < {rsi_lo}"); lx.append(rsi_exit); notes.append("RSI oversold entry")
        else:
            le.append("rsi({rsi_n}) > 50"); notes.append("RSI above 50 filter")
    # breakout
    if ("breakout" in t or "break" in t or "new high" in t or "donchian" in t) and "bollinger" not in t:
        n = _num(r"(\d+)[- ]?(?:day|bar|period|candle)s?\s*(?:high|breakout|channel)", t, 20)
        params["bo"] = n; space["bo"] = [max(5, n // 2), n * 2, 1]
        le.append("close > highest(high, {bo})"); lx.append("close < lowest(low, {bo})"); notes.append(f"{n}-bar breakout")
    if "bollinger" in t:
        bb_n = _num(r"bollinger[^.]*?(\d+)[- ]?(?:period|bar|day|candle)", t, 20)
        bb_k = _num(r"(\d+(?:\.\d+)?)\s*(?:standard deviations?|std|sd|sigma)", t, 2.0)
        params.update(bb_n=bb_n, bb_k=bb_k); space.update(bb_n=[10, 40, 2], bb_k=[1.5, 3.0, 0.25])
        upper_break = re.search(r"(above|over|breaks?|breakout)[^.]*upper|upper[^.]*(breakout|break)", t)
        # buying below the lower band, or selling above the upper one, is mean reversion and not a breakout
        reversion = (re.search(r"(below|under|beneath)[^.]*lower", t) or re.search(r"(short|sell|fade)[^.]*upper", t)
                     or re.search(r"mean[- ]reversion|revert|fade", t))
        if upper_break and not reversion:                                                         # momentum: buy strength
            le.append("close > bb_upper({bb_n}, {bb_k})"); lx.append("close < bb_mid({bb_n})"); notes.append("Bollinger upper-band breakout")
        else:                                                                                     # mean reversion: buy the dip
            le.append("close < bb_lower({bb_n}, {bb_k})"); lx.append("close > bb_mid({bb_n})"); notes.append("Bollinger mean reversion")
    if "macd" in t:
        le.append("cross_up(macd(), macd_signal())"); lx.append("cross_down(macd(), macd_signal())"); notes.append("MACD cross")
    if "stoch" in t:
        params["st"] = 20; space["st"] = [5, 35, 1]
        le.append("stoch_k(14) < {st}"); lx.append("stoch_k(14) > 80"); notes.append("stochastic oversold")
    if "adx" in t:
        if re.search(r"adx[^.]*?(?:below|under|<|less than)\s*\d+", t):                           # a ranging market, not a trending one
            params["adx_max"] = _num(r"adx[^.]*?(?:below|under|<|less than)\s*(\d+)", t, 20); space["adx_max"] = [10, 30, 1]
            le.append("adx(14) < {adx_max}"); notes.append("ADX below %d (ranging market only)" % params["adx_max"])
        else:
            params["adx_min"] = _num(r"adx[^.]*?(?:above|over|>)\s*(\d+)", t, 25); space["adx_min"] = [15, 40, 1]
            le.append("adx(14) > {adx_min}"); notes.append("ADX trend filter")
    if "vwap" in t:
        le.append("close > vwap()"); lx.append("close < vwap()"); notes.append("VWAP side")
    # an RSI exit is only a default: drop it when the text gives another exit and does not ask for an RSI one
    if rsi_exit and len(lx) > 1 and not re.search(r"\b(?:exit|sell|cover|take profit)\b[^.]*rsi", t):
        lx.remove(rsi_exit)
    if "trend" in t and "pullback" in t and not le:
        tpl = next(x for x in READY_TEMPLATES if x["name"].startswith("Trend pullback"))
        return {**tpl, "type": tpl["name"], "description": text[:200], "allow_short": True, "stop_atr": 2.0, "take_profit_r": 2.0,
                "explanation": "Matched the trend-pullback template.", **extra}
    if not le:
        tpl = READY_TEMPLATES[0]
        return {**tpl, "type": tpl["name"], "name": "My strategy", "description": text[:200], "allow_short": True, "stop_atr": 2.0,
                "take_profit_r": None, "explanation": "I couldn't recognise specific rules with the keyword "
                                                      "reader, so I started from an EMA 9/21 crossover. Edit the "
                                                      "rules below.", **extra}
    long_only = bool(re.search(r"long[- ]only|no short|only long|only buy|never short", t))
    stop_pct = _num(r"\b(?:stop(?:[- ]loss)?|sl)\b[^.]*?(\d+(?:\.\d+)?)\s*%", t, 0.0)
    atr_pat = r"(\d+(?:\.\d+)?)\s*(?:x|×|\*|times)?\s*atr"
    stop_atr = _num(r"\b(?:stop(?:[- ]loss)?|sl)\b[^.]*?" + atr_pat, t, 0.0) or _num(atr_pat, t, 2.0)
    if stop_pct:
        stop_atr = max(0.5, round(stop_pct / 1.0, 1))   # ~1% ATR on liquid markets; refined by tuning
        notes.append(f"{stop_pct:g}% stop mapped to {stop_atr:g}x ATR")
    tp_r = (_num(r"1\s*:\s*(\d+(?:\.\d+)?)", t, 0.0) or _num(r"(\d+(?:\.\d+)?)\s*r\b", t, 0.0)
            or _num(r"target\s*(?:of\s*)?(\d+(?:\.\d+)?)\s*(?:x|times)", t, 0.0))
    long_entry = " and ".join(le)
    long_exit = " or ".join(lx)
    summary = "; ".join(notes) + (". Long only." if long_only else ". Shorts mirror the long rules.")
    left_out = (" Not part of the strategy: " + "; ".join(extra["not_used"]) + ".") if extra["not_used"] else ""
    spec = {"name": "My strategy: " + ", ".join(notes[:2])[:60], "type": "Read from your words", "description": summary,
            "long_entry": long_entry,
            "long_exit": long_exit, "short_entry": "" if long_only else " and ".join(mirror(x) for x in le),
            "short_exit": "" if long_only else " or ".join(mirror(x) for x in lx), "allow_short": not long_only,
            "direction": "long" if long_only else "both",
            "stop_atr": stop_atr, "take_profit_r": tp_r or None, "params": params, "param_space": space,
            "explanation": "Recognised: " + summary + left_out, **extra}
    return spec
