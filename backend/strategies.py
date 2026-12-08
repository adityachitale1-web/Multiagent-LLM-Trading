"""Trading strategies.

Each strategy turns a price history into a *target position* in [-1, +1] at every bar close
(-1 = fully short, 0 = flat, +1 = fully long). Orders are filled at the NEXT bar's open by the
backtester and the paper desk, so a signal never uses the price it trades at.

Default strategies (chosen for the strength of their published evidence across equities,
commodities and currencies):

1. Time-series momentum (trend following)
   Moskowitz, Ooi & Pedersen (2012), "Time series momentum", Journal of Financial Economics 104(2);
   Hurst, Ooi & Pedersen (2017), "A Century of Evidence on Trend-Following Investing",
   Journal of Portfolio Management 44(1). Positive in every decade since 1880 across 67 markets.
   Rule: average the sign of past returns over short, medium and long lookbacks, then scale the
   position to a volatility target.

2. Short-term reversal with a trend filter
   Lehmann (1990), "Fads, martingales and market efficiency", QJE 105(1); Lo & MacKinlay (1990),
   "When are contrarian profits due to stock market overreaction?", RFS 3(2); practical rule from
   Connors & Alvarez (2009). Rule: buy sharp pullbacks (RSI(2) very low) only while price is
   above its long moving average, exit on a bounce; mirror for shorts.

3. Channel breakout (Donchian / "Turtle" trend following)
   The classic rule set used by managed-futures funds; a faster, event-driven member of the same
   trend family documented by Hurst et al. Rule: enter when price closes beyond the highest high
   (lowest low) of the previous N bars, exit on the shorter opposite channel, 2x ATR stop.

All three are combined with volatility-managed sizing in the risk manager
(Moreira & Muir (2017), "Volatility-Managed Portfolios", Journal of Finance 72(4)).
"""
from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import indicators as ind
from . import rules


@dataclass
class Strategy:
    id: str
    name: str
    description: str
    kind: str                     # "builtin" | "rules"
    params: dict
    param_space: dict = field(default_factory=dict)   # name -> [low, high, step]
    builtin: str | None = None
    long_entry: str = ""
    long_exit: str = ""
    short_entry: str = ""
    short_exit: str = ""
    allow_short: bool = True
    stop_atr: float | None = 2.0
    take_profit_r: float | None = None
    source: str = "default"       # default | words | rules | ready | copy
    citation: str = ""
    user_text: str = ""
    last_backtest: dict | None = None
    direction: str = ""           # both | long | short ("" = from allow_short, for strategies saved before this existed)
    type: str = ""                # the template it was started from, shown as its type
    market: str = ""              # the market and timeframe it was written for (the test starts there)
    tf: str = ""
    vol_guard: bool = False       # safety: skip trades that would open while the market is unusually wild
    cooldown: bool = True         # safety: after a stop-out wait for the signal to reset (used by the backtester)

    def __post_init__(self) -> None:
        if self.direction not in ("both", "long", "short"):
            self.direction = "both" if self.allow_short else "long"
        self.allow_short = self.direction != "long"

    def to_dict(self) -> dict:
        return copy.deepcopy(self.__dict__)

    @staticmethod
    def from_dict(d: dict) -> "Strategy":
        known = {k: v for k, v in d.items() if k in Strategy.__dataclass_fields__}
        return Strategy(**known)

    # ------------------------------------------------------------ signals
    def target(self, df: pd.DataFrame, params: dict | None = None) -> pd.Series:
        p = {**self.params, **(params or {})}
        if self.kind == "builtin":
            out = BUILTINS[self.builtin](df, p)
        else:
            out = _rule_target(self, df, p)
        if self.direction == "long":
            out = out.clip(lower=0)
        elif self.direction == "short":
            out = out.clip(upper=0)
        out = out.fillna(0.0).clip(-1, 1)
        if self.vol_guard:
            out = pd.Series(skip_wild_entries(out.to_numpy(), wild_bars(df)), index=df.index)
        return out

    def validate(self) -> list[str]:
        errs = []
        if self.kind == "rules":
            for nm in ("long_entry", "long_exit", "short_entry", "short_exit"):
                e = getattr(self, nm)
                if e:
                    msg = rules.validate(e, self.params)
                    if msg:
                        errs.append(f"{nm}: {msg}")
            if not self.long_entry and not self.short_entry:
                errs.append("A strategy needs at least a long entry or a short entry rule.")
        return errs


def wild_bars(df: pd.DataFrame) -> np.ndarray:
    """True where the bar range (ATR 14) is more than twice its own median over the last 100 bars."""
    a = ind.atr(df, 14)
    usual = a.rolling(100, min_periods=20).median()
    return (a > 2 * usual).fillna(False).to_numpy()


def skip_wild_entries(raw: np.ndarray, wild: np.ndarray) -> np.ndarray:
    """Drop every trade that would have opened on a wild bar; trades already open are left alone."""
    out = np.zeros(len(raw))
    skipping, prev = False, 0.0
    for i in range(len(raw)):
        sg = float(np.sign(raw[i]))
        if sg != prev:
            skipping = bool(sg != 0 and wild[i])
        out[i] = 0.0 if skipping else raw[i]
        prev = sg
    return out


def _rule_target(s: Strategy, df: pd.DataFrame, p: dict) -> pd.Series:
    none = np.zeros(len(df), bool)
    le = rules.evaluate(s.long_entry, df, p).to_numpy() if s.long_entry and s.direction != "short" else none
    lx = rules.evaluate(s.long_exit, df, p).to_numpy() if s.long_exit else np.zeros(len(df), bool)
    se = rules.evaluate(s.short_entry, df, p).to_numpy() if s.short_entry and s.direction != "long" else none
    sx = rules.evaluate(s.short_exit, df, p).to_numpy() if s.short_exit else np.zeros(len(df), bool)
    pos = np.zeros(len(df))
    cur = 0.0
    for i in range(len(df)):
        if cur > 0 and (lx[i] or se[i]):
            cur = 0.0
        elif cur < 0 and (sx[i] or le[i]):
            cur = 0.0
        if cur == 0:
            if le[i]:
                cur = 1.0
            elif se[i]:
                cur = -1.0
        pos[i] = cur
    return pd.Series(pos, index=df.index)


# ------------------------------------------------------------------ builtins
def _tsmom(df: pd.DataFrame, p: dict) -> pd.Series:
    c = df["close"]
    looks = [int(p["look_short"]), int(p["look_mid"]), int(p["look_long"])]
    sig = sum(np.sign(c / c.shift(n) - 1) for n in looks) / len(looks)
    # volatility scaling: smaller position when the market is wild
    vol = ind.realized_vol(c, int(p["vol_window"]))
    target_vol = vol.rolling(250, min_periods=20).median()
    scale = (target_vol / vol).clip(upper=1.0)
    return (sig * scale).where(c.shift(max(looks)).notna(), 0.0)


def _reversal(df: pd.DataFrame, p: dict) -> pd.Series:
    s = Strategy(
        id="_", name="_", description="", kind="rules", params=p,
        long_entry="close > sma({trend}) and rsi({rsi_len}) < {entry_low}",
        long_exit="close > sma({exit_ma})",
        short_entry="close < sma({trend}) and rsi({rsi_len}) > 100 - {entry_low}",
        short_exit="close < sma({exit_ma})",
    )
    return _rule_target(s, df, p)


def _breakout(df: pd.DataFrame, p: dict) -> pd.Series:
    s = Strategy(
        id="_", name="_", description="", kind="rules", params=p,
        long_entry="close > highest(high, {entry})",
        long_exit="close < lowest(low, {exit})",
        short_entry="close < lowest(low, {entry})",
        short_exit="close > highest(high, {exit})",
    )
    return _rule_target(s, df, p)


BUILTINS = {"tsmom": _tsmom, "reversal": _reversal, "breakout": _breakout}


def default_strategies() -> list[Strategy]:
    return [
        Strategy(
            id="tsmom", name="Time-series momentum", kind="builtin", builtin="tsmom", type="Time-series momentum",
            description="Trend following: goes with the sign of past returns over three lookbacks, "
                        "sized down when volatility is high.",
            params={"look_short": 21, "look_mid": 63, "look_long": 126, "vol_window": 20},
            param_space={"look_short": [5, 40, 1], "look_mid": [40, 120, 5], "look_long": [100, 260, 10],
                         "vol_window": [10, 60, 5]},
            stop_atr=None,
            citation="Moskowitz, Ooi & Pedersen (2012) JFE; Hurst, Ooi & Pedersen (2017) JPM",
        ),
        Strategy(
            id="reversal", name="Short-term reversal (RSI-2)", kind="builtin", builtin="reversal", type="Short-term reversal (RSI-2)",
            description="Buys sharp pullbacks inside an uptrend and sells sharp rallies inside a downtrend; "
                        "exits on the bounce.",
            params={"trend": 200, "rsi_len": 2, "entry_low": 10, "exit_ma": 5},
            param_space={"trend": [100, 250, 10], "rsi_len": [2, 5, 1], "entry_low": [3, 25, 1],
                         "exit_ma": [3, 15, 1]},
            stop_atr=3.0,
            citation="Lehmann (1990) QJE; Lo & MacKinlay (1990) RFS; Connors & Alvarez (2009)",
        ),
        Strategy(
            id="breakout", name="Channel breakout (Donchian)", kind="builtin", builtin="breakout", type="Channel breakout (Donchian)",
            description="Enters when price breaks the highest high or lowest low of the last N bars; "
                        "exits on the shorter opposite channel.",
            params={"entry": 55, "exit": 20},
            param_space={"entry": [20, 100, 5], "exit": [10, 50, 5]},
            stop_atr=2.0,
            citation="Managed-futures trend rules; Hurst, Ooi & Pedersen (2017) JPM",
        ),
    ]


# "Start from a ready strategy" templates for the strategy builder
READY_TEMPLATES = [
    {"name": "EMA crossover", "description": "Fast EMA crosses the slow one: follow the trend",
     "long_entry": "cross_up(ema({fast}), ema({slow}))",
     "long_exit": "cross_down(ema({fast}), ema({slow}))", "short_entry": "cross_down(ema({fast}), ema({slow}))",
     "short_exit": "cross_up(ema({fast}), ema({slow}))", "params": {"fast": 9, "slow": 21},
     "param_space": {"fast": [5, 20, 1], "slow": [20, 60, 2]}},
    {"name": "MACD momentum", "description": "MACD crosses its signal line on the side of the long trend",
     "long_entry": "cross_up(macd(), macd_signal()) and close > sma({trend})",
     "long_exit": "cross_down(macd(), macd_signal())", "short_entry": "cross_down(macd(), macd_signal()) and close < sma({trend})",
     "short_exit": "cross_up(macd(), macd_signal())", "params": {"trend": 100}, "param_space": {"trend": [50, 200, 10]}},
    {"name": "Bollinger mean reversion", "description": "Buy below the lower band, sell above the upper band, exit at the middle",
     "long_entry": "close < bb_lower({n}, {k})", "long_exit": "close > bb_mid({n})",
     "short_entry": "close > bb_upper({n}, {k})", "short_exit": "close < bb_mid({n})",
     "params": {"n": 20, "k": 2.0}, "param_space": {"n": [10, 40, 2], "k": [1.5, 3.0, 0.25]}},
    {"name": "Trend pullback (Stoch + ADX)", "description": "In a strong trend, enter on a pullback and ride the next leg",
     "long_entry": "adx(14) > {adx_min} and close > ema(50) and stoch_k(14) < {os}",
     "long_exit": "stoch_k(14) > 80", "short_entry": "adx(14) > {adx_min} and close < ema(50) and stoch_k(14) > 100 - {os}",
     "short_exit": "stoch_k(14) < 20", "params": {"adx_min": 25, "os": 20}, "param_space": {"adx_min": [15, 35, 1], "os": [10, 30, 1]}},
    {"name": "VWAP reversion (intraday)", "description": "Fade moves that stretch too far from the day's average price",
     "long_entry": "close < vwap() - {k} * atr(14)", "long_exit": "close > vwap()",
     "short_entry": "close > vwap() + {k} * atr(14)", "short_exit": "close < vwap()", "params": {"k": 1.5},
     "param_space": {"k": [0.5, 3.0, 0.25]}},
    {"name": "Opening range breakout (intraday)", "description": "Trade the break of the recent range on the side of VWAP",
     "long_entry": "close > highest(high, {n}) and close > vwap()",
     "long_exit": "close < vwap()", "short_entry": "close < lowest(low, {n}) and close < vwap()", "short_exit": "close > vwap()",
     "params": {"n": 6}, "param_space": {"n": [3, 12, 1]}},
]


# Plain-English labels for settings, shown next to the steppers in the strategy form.
# name -> (label, one-line explanation). Unknown names fall back to the name itself.
SETTING_INFO = {
    "fast": ("Fast average", "Bars in the quick average. Shorter reacts faster but gives more false signals."),
    "slow": ("Slow average", "Bars in the slow average. Must be longer than the fast one."),
    "trend": ("Trend average", "Bars in the long average that decides whether the market is in an uptrend or a downtrend."),
    "n": ("Lookback", "How many bars the rule looks back over."),
    "k": ("Band width", "How far from the average price must stretch, in standard deviations or ATRs. Wider means fewer, more extreme trades."),
    "bb_n": ("Bollinger length", "Bars in the Bollinger average."),
    "bb_k": ("Bollinger width", "Band distance in standard deviations. Wider bands mean fewer, more extreme trades."),
    "rsi_n": ("RSI length", "Bars in the RSI. Shorter swings more."),
    "rsi_lo": ("RSI oversold level", "Longs need RSI below this."),
    "rsi_hi": ("RSI overbought level", "Shorts need RSI above this."),
    "adx_min": ("ADX at least", "Trade only when the trend strength (ADX) is above this."),
    "adx_max": ("ADX at most", "Trade only when the trend strength (ADX) is below this, so the market is ranging."),
    "os": ("Stochastic oversold level", "Longs wait for the stochastic to fall below this; shorts mirror it."),
    "st": ("Stochastic oversold level", "Longs wait for the stochastic to fall below this; shorts mirror it."),
    "bo": ("Breakout lookback", "Enter when price closes beyond the highest high or lowest low of this many bars."),
    "entry": ("Entry channel", "Enter when price closes beyond the highest high or lowest low of this many bars."),
    "exit": ("Exit channel", "Exit when price closes beyond the opposite channel of this many bars. Shorter exits sooner."),
    "look_short": ("Short lookback", "Bars in the shortest of the three return windows."),
    "look_mid": ("Middle lookback", "Bars in the middle return window."),
    "look_long": ("Long lookback", "Bars in the longest return window."),
    "vol_window": ("Volatility window", "Bars used to measure how wild the market is; the position shrinks when it is wild."),
    "rsi_len": ("RSI length", "Bars in the RSI. 2 is the classic short-term reversal setting."),
    "entry_low": ("RSI entry level", "Longs need RSI below this in an uptrend; shorts mirror it in a downtrend."),
    "exit_ma": ("Exit average", "Exit when price closes back across this short average."),
}

_LOGIC = ("kind", "builtin", "long_entry", "long_exit", "short_entry", "short_exit", "params", "direction",
          "stop_atr", "take_profit_r", "vol_guard", "cooldown")


def same_logic(a: Strategy, b: Strategy) -> bool:
    """True when two strategies trade identically (names and descriptions aside)."""
    return all(getattr(a, k) == getattr(b, k) for k in _LOGIC)


def new_rule_strategy(name: str, spec: dict, source: str, user_text: str = "") -> Strategy:
    direction = spec.get("direction") or ("both" if spec.get("allow_short", True) else "long")
    builtin = spec.get("builtin") if spec.get("builtin") in BUILTINS else None
    return Strategy(
        id="u_" + uuid.uuid4().hex[:8], name=name or "My strategy", kind="builtin" if builtin else "rules", builtin=builtin,
        description=spec.get("description", ""), params=dict(spec.get("params", {})),
        param_space=dict(spec.get("param_space", {})),
        long_entry=spec.get("long_entry", ""), long_exit=spec.get("long_exit", ""),
        short_entry=spec.get("short_entry", ""), short_exit=spec.get("short_exit", ""),
        direction=direction,
        stop_atr=spec.get("stop_atr", 2.0), take_profit_r=spec.get("take_profit_r"),
        source=source, user_text=user_text, citation=spec.get("citation", "") if builtin else "",
        type=str(spec.get("type", ""))[:80], market=str(spec.get("market", ""))[:20], tf=str(spec.get("tf", ""))[:4],
        vol_guard=bool(spec.get("vol_guard", False)), cooldown=bool(spec.get("cooldown", True)),
    )
