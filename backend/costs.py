"""Trading cost model (fraction of traded notional, per side).

NSE equities follow the statutory charges in the proposal (§4.5): STT 0.1% on both sides for
delivery and 0.025% on intraday sells, stamp duty, exchange transaction charges, SEBI fees and GST,
with discount-broker brokerage (₹0 delivery; 0.03% capped at ₹20 intraday) plus slippage.
MCX commodity futures: commodities transaction tax 0.01% on sells, exchange and SEBI fees, stamp
duty on buys and 0.03% brokerage. NSE currency futures: no transaction tax, small exchange fees.
"""
from __future__ import annotations

SLIPPAGE = {"equities": 0.0003, "commodities": 0.0002, "forex": 0.0001}


def cost_rate(asset_class: str, tf: str, side: str) -> float:
    """side = 'buy' or 'sell'. Returns total cost incl. slippage as a fraction of notional."""
    slip = SLIPPAGE.get(asset_class, 0.0002)
    if asset_class == "equities":
        exch = 0.0000297
        sebi = 0.000001
        if tf in ("1d", "1w"):   # delivery
            brokerage = 0.0
            stt = 0.001
            stamp = 0.00015 if side == "buy" else 0.0
        else:            # intraday
            brokerage = 0.0003
            stt = 0.00025 if side == "sell" else 0.0
            stamp = 0.00003 if side == "buy" else 0.0
        gst = 0.18 * (brokerage + exch + sebi)
        return brokerage + stt + stamp + exch + sebi + gst + slip
    if asset_class == "commodities":        # MCX futures
        brokerage, exch, sebi = 0.0003, 0.000021, 0.000001
        ctt = 0.0001 if side == "sell" else 0.0
        stamp = 0.00002 if side == "buy" else 0.0
        return brokerage + exch + sebi + ctt + stamp + 0.18 * (brokerage + exch + sebi) + slip
    brokerage, exch, sebi = 0.0003, 0.0000035, 0.000001   # NSE currency futures
    stamp = 0.000001 if side == "buy" else 0.0
    return brokerage + exch + sebi + stamp + 0.18 * (brokerage + exch + sebi) + slip


def round_trip_bps(asset_class: str, tf: str) -> float:
    return (cost_rate(asset_class, tf, "buy") + cost_rate(asset_class, tf, "sell")) * 1e4
