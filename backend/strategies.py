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
    fit: dict = field(default_factory=dict)  # "best for" labels the Setup quiz ranks by (see FIT_KEYS)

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
            fit=_fit("trend", ["position"], "normal", "advanced", True,
                     "Rides long trends in any market and shrinks the bet when prices swing hard", ["equities", "commodities", "forex"], "1d"),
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
            fit=_fit("reversion", ["swing"], "normal", "simple", True,
                     "Buys short, sharp dips in a rising market and sells into the bounce", ["equities"], "1d"),
        ),
        Strategy(
            id="breakout", name="Channel breakout (Donchian)", kind="builtin", builtin="breakout", type="Channel breakout (Donchian)",
            description="Enters when price breaks the highest high or lowest low of the last N bars; "
                        "exits on the shorter opposite channel.",
            params={"entry": 55, "exit": 20},
            param_space={"entry": [20, 100, 5], "exit": [10, 50, 5]},
            stop_atr=2.0,
            citation="Managed-futures trend rules; Hurst, Ooi & Pedersen (2017) JPM",
            fit=_fit("breakout", ["swing", "position"], "wild", "simple", True,
                     "Joins a big move when price breaks out of its recent range", ["commodities", "forex", "equities"], "1d"),
        ),
    ] + [_library_strategy(d) for d in LIBRARY]


FIT_KEYS = ("style", "horizons", "risk", "level", "evidence", "why", "markets", "tf")
ALL_MARKETS = ["equities", "commodities", "forex"]


def _fit(style: str, horizons: list[str], risk: str, level: str, evidence: bool, why: str,
         markets: list[str] | None = None, tf: str = "1d") -> dict:
    """Labels for the Setup quiz. style: trend | reversion | breakout; horizons: intraday | swing | position;
    risk: calm | normal | wild; level: simple | advanced; evidence: backed by peer-reviewed or published research."""
    return {"style": style, "horizons": horizons, "risk": risk, "level": level, "evidence": evidence, "why": why,
            "markets": markets or ALL_MARKETS, "tf": tf}


_TEST_MARKET = {"equities": "RELIANCE", "commodities": "GOLD", "forex": "USDINR"}


def _library_strategy(d: dict) -> Strategy:
    return Strategy(
        id=d["id"], name=d["name"], description=d["description"], kind="rules", type=d["name"],
        params=dict(d["params"]), param_space=dict(d.get("param_space", {})),
        long_entry=d.get("long_entry", ""), long_exit=d.get("long_exit", ""),
        short_entry=d.get("short_entry", ""), short_exit=d.get("short_exit", ""),
        direction=d.get("direction", "both"), stop_atr=d.get("stop_atr", 2.0), take_profit_r=d.get("take_profit_r"),
        citation=d.get("citation", ""), fit=d["fit"], tf=d["fit"]["tf"],
        market=d.get("market") or _TEST_MARKET[d["fit"]["markets"][0]],     # where the test on past data starts
    )


# Built-in rule strategies offered next to the three above. Each is written in the rule language, so the
# user can open it, read its exact rules, and save a copy to change. Intraday ones close by {flat_at} IST and
# never trade on daily bars (bar_of_day() is always 0 there).
LIBRARY: list[dict] = [
    # ---- trend
    {"id": "trend200", "name": "200-day trend filter", "direction": "long", "stop_atr": None,
     "description": "Holds while price is above its 200-day average and steps aside to cash below it.",
     "long_entry": "close > sma({trend})", "long_exit": "close < sma({trend})",
     "params": {"trend": 200}, "param_space": {"trend": [100, 300, 10]},
     "citation": "Faber (2007), A Quantitative Approach to Tactical Asset Allocation, Journal of Wealth Management 9(4)",
     "fit": _fit("trend", ["position"], "calm", "simple", True, "Stays invested in uptrends and sidesteps long bear markets")},
    {"id": "golden_cross", "name": "Golden cross (50/200)", "stop_atr": None,
     "description": "Long while the 50-day average is above the 200-day average, short while it is below.",
     "long_entry": "sma({fast}) > sma({slow})", "long_exit": "sma({fast}) < sma({slow})",
     "short_entry": "sma({fast}) < sma({slow})", "short_exit": "sma({fast}) > sma({slow})",
     "params": {"fast": 50, "slow": 200}, "param_space": {"fast": [20, 100, 5], "slow": [100, 300, 10]},
     "citation": "Brock, Lakonishok & LeBaron (1992), Journal of Finance 47(5)",
     "fit": _fit("trend", ["position"], "calm", "simple", True, "Follows the slow, well-known crossing of two moving averages")},
    {"id": "ema_cross", "name": "EMA crossover (9/21)", "stop_atr": 2.0,
     "description": "Goes with the trend when the fast EMA crosses the slow one.",
     "long_entry": "ema({fast}) > ema({slow})", "long_exit": "ema({fast}) < ema({slow})",
     "short_entry": "ema({fast}) < ema({slow})", "short_exit": "ema({fast}) > ema({slow})",
     "params": {"fast": 9, "slow": 21}, "param_space": {"fast": [5, 20, 1], "slow": [20, 60, 2]},
     "citation": "Practitioner rule; moving-average family tested by Brock, Lakonishok & LeBaron (1992)",
     "fit": _fit("trend", ["intraday", "swing"], "normal", "simple", False, "Catches short trends quickly with two fast averages", tf="1h")},
    {"id": "macd_trend", "name": "MACD trend", "stop_atr": 2.0,
     "description": "Trades MACD crossing its signal line, only in the direction of the long trend.",
     "long_entry": "cross_up(macd(), macd_signal()) and close > sma({trend})", "long_exit": "cross_down(macd(), macd_signal())",
     "short_entry": "cross_down(macd(), macd_signal()) and close < sma({trend})", "short_exit": "cross_up(macd(), macd_signal())",
     "params": {"trend": 100}, "param_space": {"trend": [50, 200, 10]},
     "citation": "Appel (1979); Chong & Ng (2008), Applied Economics Letters 15(14)",
     "fit": _fit("trend", ["swing"], "normal", "simple", True, "Uses MACD momentum turns but only with the bigger trend", tf="1h")},
    {"id": "adx_trend", "name": "ADX trend", "stop_atr": 2.5,
     "description": "Trades EMA crossovers only when ADX says the trend is strong.",
     "long_entry": "adx(14) > {adx_min} and ema({fast}) > ema({slow})", "long_exit": "ema({fast}) < ema({slow})",
     "short_entry": "adx(14) > {adx_min} and ema({fast}) < ema({slow})", "short_exit": "ema({fast}) > ema({slow})",
     "params": {"adx_min": 25, "fast": 20, "slow": 50}, "param_space": {"adx_min": [15, 35, 1], "fast": [10, 30, 1], "slow": [40, 100, 5]},
     "citation": "Wilder (1978), New Concepts in Technical Trading Systems",
     "fit": _fit("trend", ["swing"], "normal", "advanced", False, "Waits for a strong trend before following it, so it trades less in choppy markets", tf="1h")},
    {"id": "abs_mom", "name": "Absolute momentum (12 months)", "direction": "long", "stop_atr": None,
     "description": "Long while the past 12-month return is positive, in cash when it turns negative.",
     "long_entry": "roc({n}) > 0", "long_exit": "roc({n}) < 0",
     "params": {"n": 252}, "param_space": {"n": [120, 300, 10]},
     "citation": "Antonacci (2014), Dual Momentum Investing; Moskowitz, Ooi & Pedersen (2012) JFE",
     "fit": _fit("trend", ["position"], "calm", "simple", True, "Owns what has gone up over the past year and stands aside otherwise")},
    {"id": "high52", "name": "52-week-high momentum", "direction": "long", "stop_atr": 2.5,
     "description": "Buys when price trades within a few percent of its 52-week high and is above its 50-day average.",
     "long_entry": "close >= {near} / 100 * highest(high, {n}) and close > sma({trend})", "long_exit": "close < sma({trend})",
     "params": {"n": 250, "near": 95, "trend": 50}, "param_space": {"near": [85, 99, 1], "trend": [20, 100, 5]},
     "citation": "George & Hwang (2004), The 52-Week High and Momentum Investing, Journal of Finance 59(5)",
     "fit": _fit("trend", ["swing", "position"], "normal", "simple", True, "Buys leaders that are close to their yearly high", ["equities"])},
    {"id": "pullback", "name": "Trend pullback (Stochastic + ADX)", "stop_atr": 2.0,
     "description": "In a strong trend, enters on a pullback and rides the next leg.",
     "long_entry": "adx(14) > {adx_min} and close > ema(50) and stoch_k(14) < {os}", "long_exit": "stoch_k(14) > 80",
     "short_entry": "adx(14) > {adx_min} and close < ema(50) and stoch_k(14) > 100 - {os}", "short_exit": "stoch_k(14) < 20",
     "params": {"adx_min": 25, "os": 20}, "param_space": {"adx_min": [15, 35, 1], "os": [10, 30, 1]},
     "citation": "Practitioner rule built on Wilder (1978) ADX and Lane's stochastic",
     "fit": _fit("trend", ["swing"], "normal", "advanced", False, "Buys dips inside a strong trend instead of chasing highs", tf="1h")},
    # ---- mean reversion
    {"id": "bb_reversion", "name": "Bollinger mean reversion", "stop_atr": 2.0,
     "description": "Buys below the lower band, sells above the upper band, exits at the middle band.",
     "long_entry": "close < bb_lower({n}, {k})", "long_exit": "close > bb_mid({n})",
     "short_entry": "close > bb_upper({n}, {k})", "short_exit": "close < bb_mid({n})",
     "params": {"n": 20, "k": 2.0}, "param_space": {"n": [10, 40, 2], "k": [1.5, 3.0, 0.25]},
     "citation": "Bollinger (2001), Bollinger on Bollinger Bands",
     "fit": _fit("reversion", ["intraday", "swing"], "normal", "simple", False, "Bets that stretched prices snap back to their average", tf="1h")},
    {"id": "zscore", "name": "Z-score reversion", "stop_atr": 2.5,
     "description": "Buys when price is far below its average in standard deviations and exits back at the average.",
     "long_entry": "zscore({n}) < -{z}", "long_exit": "zscore({n}) > 0",
     "short_entry": "zscore({n}) > {z}", "short_exit": "zscore({n}) < 0",
     "params": {"n": 20, "z": 2.0}, "param_space": {"n": [10, 60, 2], "z": [1.0, 3.0, 0.25]},
     "citation": "Poterba & Summers (1988), Journal of Financial Economics 22(1); Avellaneda & Lee (2010), Quantitative Finance 10(7)",
     "fit": _fit("reversion", ["swing"], "normal", "advanced", True, "Trades statistically extreme moves back toward normal", tf="1h")},
    {"id": "ibs", "name": "IBS reversal", "direction": "long", "stop_atr": 3.0,
     "description": "Buys a bar that closes near its low while the market is in an uptrend, sells when one closes near its high.",
     "long_entry": "(close - low) / (high - low) < {ibs_lo} and close > sma({trend})", "long_exit": "(close - low) / (high - low) > {ibs_hi}",
     "params": {"ibs_lo": 0.2, "ibs_hi": 0.8, "trend": 200}, "param_space": {"ibs_lo": [0.05, 0.4, 0.05], "ibs_hi": [0.6, 0.95, 0.05]},
     "citation": "Pagonidis (2014), The IBS Effect: Mean Reversion in Equity ETFs (NAAIM)",
     "fit": _fit("reversion", ["swing"], "normal", "simple", False, "Buys weak closes in a healthy market and sells the next strong one", ["equities"])},
    {"id": "double7", "name": "Double 7s", "stop_atr": 3.0,
     "description": "Buys a 7-day closing low above the 200-day average and sells at a 7-day closing high; shorts mirror it.",
     "long_entry": "close > sma({trend}) and close <= lowest(close, {n})", "long_exit": "close >= highest(close, {n})",
     "short_entry": "close < sma({trend}) and close >= highest(close, {n})", "short_exit": "close <= lowest(close, {n})",
     "params": {"n": 7, "trend": 200}, "param_space": {"n": [3, 15, 1], "trend": [100, 250, 10]},
     "citation": "Connors & Alvarez (2009), Short Term Trading Strategies That Work",
     "fit": _fit("reversion", ["swing"], "normal", "simple", False, "Buys a short-term low in a long uptrend", ["equities"])},
    {"id": "rsi_classic", "name": "RSI 30/70", "stop_atr": 2.0,
     "description": "Buys when RSI turns up through 30 and sells when it turns down through 70; exits at 50.",
     "long_entry": "cross_up(rsi({rsi_n}), {rsi_lo})", "long_exit": "rsi({rsi_n}) > 50",
     "short_entry": "cross_down(rsi({rsi_n}), {rsi_hi})", "short_exit": "rsi({rsi_n}) < 50",
     "params": {"rsi_n": 14, "rsi_lo": 30, "rsi_hi": 70}, "param_space": {"rsi_n": [7, 21, 1], "rsi_lo": [15, 40, 1], "rsi_hi": [60, 85, 1]},
     "citation": "Wilder (1978); Chong & Ng (2008), Applied Economics Letters 15(14)",
     "fit": _fit("reversion", ["swing"], "normal", "simple", True, "The classic oversold and overbought RSI signal", tf="1h")},
    {"id": "vwap_rev", "name": "VWAP reversion (intraday)", "stop_atr": 1.5,
     "description": "Fades moves that stretch too far from the day's average price; flat before the close.",
     "long_entry": "close < vwap() - {k} * atr(14) and ist_time() < {last_entry} and bar_of_day() > 0", "long_exit": "close > vwap() or ist_time() >= {flat_at}",
     "short_entry": "close > vwap() + {k} * atr(14) and ist_time() < {last_entry} and bar_of_day() > 0", "short_exit": "close < vwap() or ist_time() >= {flat_at}",
     "params": {"k": 1.5, "last_entry": 1430, "flat_at": 1515}, "param_space": {"k": [0.5, 3.0, 0.25]},
     "citation": "Practitioner rule around the session VWAP benchmark (Berkowitz, Logue & Noser 1988)",
     "fit": _fit("reversion", ["intraday"], "normal", "advanced", False, "Fades intraday moves that run too far from the day's average price", ["equities"], "15m")},
    # ---- breakout and intraday
    {"id": "orb", "name": "Opening range breakout (ORB)", "stop_atr": 1.5,
     "description": "Trades the break of the first bars' high or low after the open, on the side of VWAP; flat before the close.",
     "long_entry": "close > or_high({or_bars}) and close > vwap() and ist_time() < {last_entry}", "long_exit": "close < or_low({or_bars}) or ist_time() >= {flat_at}",
     "short_entry": "close < or_low({or_bars}) and close < vwap() and ist_time() < {last_entry}", "short_exit": "close > or_high({or_bars}) or ist_time() >= {flat_at}",
     "params": {"or_bars": 1, "last_entry": 1430, "flat_at": 1515}, "param_space": {"or_bars": [1, 6, 1]}, "market": "NIFTY50",
     "citation": "Holmberg, Lönnbark & Lundström (2013), Finance Research Letters 10(1); Zarattini, Barbon & Aziz (2024), Can Day Trading Really Be Profitable? (SSRN)",
     "fit": _fit("breakout", ["intraday"], "wild", "simple", True, "Trades the first big move of the day after the opening range breaks", ["equities"], "15m")},
    {"id": "pdh_breakout", "name": "Previous-day high/low breakout (intraday)", "stop_atr": 1.5,
     "description": "Trades a break of yesterday's high or low during the day; flat before the close.",
     "long_entry": "close > prev_day_high() and ist_time() < {last_entry} and bar_of_day() > 0", "long_exit": "close < vwap() or ist_time() >= {flat_at}",
     "short_entry": "close < prev_day_low() and ist_time() < {last_entry} and bar_of_day() > 0", "short_exit": "close > vwap() or ist_time() >= {flat_at}",
     "params": {"last_entry": 1430, "flat_at": 1515},
     "citation": "Crabel (1990), Day Trading with Short Term Price Patterns and Opening Range Breakout",
     "fit": _fit("breakout", ["intraday"], "wild", "simple", False, "Joins the day's move once price clears yesterday's range", ["equities"], "15m")},
    {"id": "keltner", "name": "Keltner channel breakout", "stop_atr": 2.0,
     "description": "Enters when price closes more than k ATRs away from its average; exits back at the average.",
     "long_entry": "close > ema({n}) + {k} * atr({n})", "long_exit": "close < ema({n})",
     "short_entry": "close < ema({n}) - {k} * atr({n})", "short_exit": "close > ema({n})",
     "params": {"n": 20, "k": 2.0}, "param_space": {"n": [10, 50, 2], "k": [1.0, 3.0, 0.25]},
     "citation": "Keltner (1960), How to Make Money in Commodities",
     "fit": _fit("breakout", ["swing"], "wild", "simple", False, "Joins strong moves that push price well outside its normal range", ["commodities", "forex", "equities"], "1h")},
    {"id": "bb_breakout", "name": "Bollinger breakout", "stop_atr": 2.0,
     "description": "Enters when price closes outside the Bollinger bands and exits back at the middle band.",
     "long_entry": "close > bb_upper({n}, {k})", "long_exit": "close < bb_mid({n})",
     "short_entry": "close < bb_lower({n}, {k})", "short_exit": "close > bb_mid({n})",
     "params": {"n": 20, "k": 2.0}, "param_space": {"n": [10, 40, 2], "k": [1.5, 3.0, 0.25]},
     "citation": "Bollinger (2001), Bollinger on Bollinger Bands",
     "fit": _fit("breakout", ["swing"], "wild", "simple", False, "Treats a close outside the bands as the start of a move, not a reversal", tf="1h")},
    {"id": "nr7", "name": "NR7 breakout", "stop_atr": 1.5,
     "description": "After the quietest bar of the last seven, trades the break of that bar's high or low.",
     "long_entry": "prev(high - low) < prev(lowest(high - low, 6)) and close > prev(high)", "long_exit": "close < lowest(low, {exit})",
     "short_entry": "prev(high - low) < prev(lowest(high - low, 6)) and close < prev(low)", "short_exit": "close > highest(high, {exit})",
     "params": {"exit": 3}, "param_space": {"exit": [2, 10, 1]},
     "citation": "Crabel (1990), Day Trading with Short Term Price Patterns and Opening Range Breakout",
     "fit": _fit("breakout", ["swing"], "normal", "advanced", False, "Waits for a quiet spell, then trades the move that follows it")},
    {"id": "vol_breakout", "name": "Volume-confirmed breakout", "stop_atr": 2.0,
     "description": "A breakout of the last N bars that only counts when volume is well above normal.",
     "long_entry": "close > highest(high, {n}) and volume > {vol_x} * sma({n}, volume)", "long_exit": "close < lowest(low, {exit})",
     "short_entry": "close < lowest(low, {n}) and volume > {vol_x} * sma({n}, volume)", "short_exit": "close > highest(high, {exit})",
     "params": {"n": 20, "vol_x": 1.5, "exit": 10}, "param_space": {"n": [10, 60, 5], "vol_x": [1.0, 3.0, 0.25], "exit": [5, 30, 1]},
     "citation": "Gervais, Kaniel & Mingelgrin (2001), The High-Volume Return Premium, Journal of Finance 56(3)",
     "fit": _fit("breakout", ["swing"], "wild", "simple", True, "Only trusts a breakout when heavy volume backs it", ["equities", "commodities"])},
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

# the "best for" labels of each template, taken from the built-in it matches
_TEMPLATE_FIT = {"EMA crossover": "ema_cross", "MACD momentum": "macd_trend", "Bollinger mean reversion": "bb_reversion",
                 "Trend pullback (Stoch + ADX)": "pullback", "VWAP reversion (intraday)": "vwap_rev",
                 "Opening range breakout (intraday)": "orb"}
for _t in READY_TEMPLATES:
    _t["fit"] = dict(next(d["fit"] for d in LIBRARY if d["id"] == _TEMPLATE_FIT[_t["name"]]))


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
    "z": ("Z-score level", "How many standard deviations from the average price must be before a trade. Higher means fewer, more extreme trades."),
    "ibs_lo": ("Weak close level", "Buy when the bar closes in this bottom share of its range (0.2 = bottom 20%)."),
    "ibs_hi": ("Strong close level", "Sell when the bar closes in this top share of its range (0.8 = top 20%)."),
    "near": ("Within % of the high", "Buy when price is at least this percentage of its 52-week high (95 = within 5%)."),
    "vol_x": ("Volume multiple", "The breakout bar needs at least this many times the average volume."),
    "last_entry": ("Last entry time (IST)", "No new trades after this time of day, written as HHMM (1430 = 2:30 PM)."),
    "or_bars": ("Opening range bars", "How many bars after the open make up the opening range. On 15-minute bars, 1 = the first 15 minutes."),
    "flat_at": ("Close out at (IST)", "Every open trade is closed at this time of day, written as HHMM (1515 = 3:15 PM)."),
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
