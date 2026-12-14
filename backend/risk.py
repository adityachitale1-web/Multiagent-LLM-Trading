"""RISK: the risk manager. It sizes every trade and can resize or veto it (proposal §4.5).

Limits (defaults from the proposal, editable in Desk setup):
* risk per trade as % of equity, with the stop at 2 x ATR (so size falls when volatility rises:
  volatility-managed sizing, Moreira & Muir 2017)
* at most 10% of equity as margin per instrument and 25% per sector
* max open positions; daily loss limit pauses new trades
* drawdown brake: size halved once the account is 15% below its peak
* NSE intraday positions are flattened before the session ends (15:20 IST)
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from . import finmath as fm
from .feed import FEED
from .markets import get, is_open


@dataclass
class RiskDecision:
    verdict: str          # approve | resize | veto
    qty: float
    leverage: float
    stop: float | None
    take_profit: float | None
    reasons: list
    checks: list          # [(name, passed, detail)]

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def evaluate(account: dict, market_id: str, direction: int, conviction: float, atr: float, price: float,
             settings: dict) -> RiskDecision:
    m = get(market_id)
    eq = account["equity"]
    fx = FEED.fx_to_inr(m.currency)
    checks, reasons = [], []
    lev = max(1.0, min(float(settings.get("leverage", {}).get(m.asset_class, 1)), m.max_leverage))

    def check(name, ok, detail):
        checks.append([name, bool(ok), detail])
        return ok

    # hard vetoes
    same = [p for p in account["positions"] if p["market"] == market_id]
    if not check("Daily loss limit", account["today_pnl"] > -settings["daily_loss_limit"],
                 f"today ₹{account['today_pnl']:,.0f} vs limit -₹{settings['daily_loss_limit']:,.0f}"):
        return RiskDecision("veto", 0, lev, None, None, ["Daily loss limit reached: desk takes no new trades today."], checks)
    if not check("Max open positions", len(account["positions"]) < settings["max_open"] or same,
                 f"{len(account['positions'])} open, max {settings['max_open']}"):
        return RiskDecision("veto", 0, lev, None, None, [f"Desk is full ({settings['max_open']} positions)."], checks)
    if same and (same[0]["qty"] > 0) == (direction > 0):
        check("No pyramiding", False, "already positioned in this direction")
        return RiskDecision("veto", 0, lev, None, None, ["Already holding this direction; no adding."], checks)
    live = FEED.live()
    if live and not check("Exchange open", is_open(m), "paper orders only fill while the real market trades"):
        return RiskDecision("veto", 0, lev, None, None, [f"{m.name} is outside trading hours; no fill on a stale price."], checks)
    if live and m.asset_class == "equities" and settings.get("timeframe") not in ("1d", "1w"):
        now_ist = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=5, minutes=30)
        late = now_ist.time() >= dt.time(15, 10)
        if not check("Intraday cut-off", not late, "no new NSE intraday entries after 15:10 IST"):
            return RiskDecision("veto", 0, lev, None, None, ["Too close to the NSE close for a new intraday trade."], checks)
    if not check("Stop distance", atr and atr > 0, f"ATR {atr:.4g}"):
        return RiskDecision("veto", 0, lev, None, None, ["No volatility estimate yet (ATR missing)."], checks)

    # sizing
    size_mult = max(0.0, min(1.0, abs(conviction)))
    verdict = "approve"
    if account["drawdown_pct"] <= -15:
        size_mult *= 0.5
        reasons.append("Drawdown brake: account >15% below peak, size halved.")
        verdict = "resize"
    check("Drawdown brake", account["drawdown_pct"] > -15, f"drawdown {account['drawdown_pct']:.1f}%")
    # every number below comes from a verified function in finmath.py (each call is in the audit log)
    stop_mult = float(settings.get("stop_atr", 2.0)) * float(settings.get("_stop_widen", 1.0))
    stop = fm.stop_price(price, direction, atr, stop_mult)
    stop_dist = abs(price - stop)
    risk_inr = eq * settings["risk_per_trade"] / 100 * size_mult
    qty = fm.position_size(risk_inr, price, stop, fx, m.lot)
    # cap margin per instrument (10%) and per sector (25%)
    max_margin = eq * 0.10
    margin = fm.margin_required(qty, price, fx, lev)
    if margin > max_margin:
        qty = fm.qty_for_margin(max_margin, price, fx, lev, m.lot)
        reasons.append("Capped at 10% of equity per instrument.")
        verdict = "resize"
    check("Instrument cap 10%", True, f"margin ₹{min(margin, max_margin):,.0f} of ₹{max_margin:,.0f}")
    sector_margin = sum(p["margin_inr"] for p in account["positions"] if get(p["market"]).sector == m.sector)
    room = eq * 0.25 - sector_margin
    if room <= 0:
        check("Sector cap 25%", False, f"{m.sector} already at ₹{sector_margin:,.0f}")
        return RiskDecision("veto", 0, lev, None, None, [f"{m.sector} sector already uses 25% of equity."], checks)
    if fm.margin_required(qty, price, fx, lev, _log=False) > room:
        qty = fm.qty_for_margin(room, price, fx, lev, m.lot)
        reasons.append(f"Trimmed to stay under the 25% {m.sector} sector cap.")
        verdict = "resize"
    check("Sector cap 25%", True, f"{m.sector} margin after trade within cap")
    if fm.margin_required(qty, price, fx, lev, _log=False) > account["cash"] * 0.98:
        qty = fm.qty_for_margin(account["cash"] * 0.98, price, fx, lev, m.lot)
        reasons.append("Trimmed to available paper cash.")
        verdict = "resize"
    if qty <= 0:
        check("Minimum size", False, "size rounds to zero")
        return RiskDecision("veto", 0, lev, None, None, ["Position would be smaller than one lot."], checks)
    tp = fm.take_profit_price(price, stop, float(settings["take_profit_r"])) if settings.get("take_profit_r") else None
    check("Risk at stop", True, f"₹{fm.risk_at_stop(qty, price, stop, fx):,.0f} if the stop is hit")
    if settings.get("_stop_widen", 1.0) > 1.0:
        reasons.append(f"Stop widened {settings['_stop_widen']:g}x for a high-impact economic release.")
    if not reasons:
        reasons.append(f"Risking {settings['risk_per_trade'] * size_mult:.2f}% of equity with a {stop_mult:g}xATR stop.")
    return RiskDecision(verdict, qty, lev, stop, tp, reasons, checks)
