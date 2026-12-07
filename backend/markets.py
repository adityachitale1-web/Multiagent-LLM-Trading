"""Instrument catalogue: NSE equities, commodities and forex (the project's scope)."""
from __future__ import annotations

from dataclasses import dataclass, asdict


@dataclass(frozen=True)
class Market:
    id: str            # app id, e.g. "RELIANCE"
    name: str
    asset_class: str   # equities | commodities | forex
    yahoo: str         # Yahoo Finance ticker
    currency: str      # quote currency (INR or USD)
    sector: str
    max_leverage: float
    lot: float = 1.0   # quantity step
    demo_price: float = 100.0  # seed for the offline demo feed
    decimals: int = 2
    tradable: bool = True
    about: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


_M = Market
MARKETS: list[Market] = [
    # ---- NSE equities (NIFTY 50 constituents + indices) ----
    _M("NIFTY50", "NIFTY 50 Index", "equities", "^NSEI", "INR", "Index", 1, 1, 24000, 2, True,
       "Benchmark index of 50 large Indian companies. Traded here as a paper index position."),
    _M("BANKNIFTY", "NIFTY Bank Index", "equities", "^NSEBANK", "INR", "Index", 1, 1, 52000, 2, True,
       "Index of the most liquid Indian bank stocks."),
    _M("RELIANCE", "Reliance Industries", "equities", "RELIANCE.NS", "INR", "Energy", 5, 1, 1400, 2, True,
       "Conglomerate: oil-to-chemicals, Jio telecom and retail."),
    _M("HDFCBANK", "HDFC Bank", "equities", "HDFCBANK.NS", "INR", "Financials", 5, 1, 1900, 2, True,
       "India's largest private-sector bank."),
    _M("ICICIBANK", "ICICI Bank", "equities", "ICICIBANK.NS", "INR", "Financials", 5, 1, 1350, 2, True,
       "Large private-sector bank."),
    _M("SBIN", "State Bank of India", "equities", "SBIN.NS", "INR", "Financials", 5, 1, 820, 2, True,
       "India's largest public-sector bank."),
    _M("INFY", "Infosys", "equities", "INFY.NS", "INR", "IT", 5, 1, 1550, 2, True,
       "IT services exporter; sensitive to USD/INR and US tech spending."),
    _M("TCS", "Tata Consultancy Services", "equities", "TCS.NS", "INR", "IT", 5, 1, 3300, 2, True,
       "India's largest IT services company."),
    _M("BHARTIARTL", "Bharti Airtel", "equities", "BHARTIARTL.NS", "INR", "Telecom", 5, 1, 1900, 2, True,
       "Telecom operator."),
    _M("ITC", "ITC", "equities", "ITC.NS", "INR", "Consumer", 5, 1, 410, 2, True,
       "Cigarettes, FMCG, hotels and agri-business."),
    _M("LT", "Larsen & Toubro", "equities", "LT.NS", "INR", "Industrials", 5, 1, 3700, 2, True,
       "Engineering and construction."),
    _M("HINDUNILVR", "Hindustan Unilever", "equities", "HINDUNILVR.NS", "INR", "Consumer", 5, 1, 2400, 2, True,
       "FMCG leader."),
    _M("MARUTI", "Maruti Suzuki", "equities", "MARUTI.NS", "INR", "Auto", 5, 1, 12500, 2, True,
       "India's largest carmaker."),
    _M("BAJFINANCE", "Bajaj Finance", "equities", "BAJFINANCE.NS", "INR", "Financials", 5, 1, 900, 2, True,
       "Consumer lender (NBFC)."),
    # ---- Commodities (global futures, USD) ----
    _M("XAUUSD", "Gold", "commodities", "GC=F", "USD", "Metals", 20, 0.01, 2650, 2, True,
       "Gold futures (COMEX), USD per troy ounce. Safe-haven and inflation hedge."),
    _M("XAGUSD", "Silver", "commodities", "SI=F", "USD", "Metals", 20, 0.1, 31, 3, True,
       "Silver futures, USD per troy ounce."),
    _M("USOIL", "WTI Crude Oil", "commodities", "CL=F", "USD", "Energy", 20, 0.1, 70, 2, True,
       "WTI crude oil futures, USD per barrel."),
    _M("UKOIL", "Brent Crude Oil", "commodities", "BZ=F", "USD", "Energy", 20, 0.1, 74, 2, True,
       "Brent crude oil futures, USD per barrel."),
    _M("NATGAS", "Natural Gas", "commodities", "NG=F", "USD", "Energy", 20, 1, 3.2, 3, True,
       "Henry Hub natural gas futures, USD per MMBtu."),
    _M("COPPER", "Copper", "commodities", "HG=F", "USD", "Metals", 20, 1, 4.2, 4, True,
       "COMEX copper futures, USD per pound. Proxy for global growth."),
    # ---- Forex ----
    _M("USDINR", "US Dollar / Indian Rupee", "forex", "USDINR=X", "INR", "FX", 20, 100, 84.5, 4, True,
       "Rupee per dollar. Moved by RBI policy, oil prices and foreign flows."),
    _M("EURUSD", "Euro / US Dollar", "forex", "EURUSD=X", "USD", "FX", 30, 100, 1.05, 5, True,
       "Most traded currency pair."),
    _M("GBPUSD", "British Pound / US Dollar", "forex", "GBPUSD=X", "USD", "FX", 30, 100, 1.27, 5, True, "Cable."),
    _M("USDJPY", "US Dollar / Japanese Yen", "forex", "USDJPY=X", "JPY", "FX", 30, 100, 150, 3, True,
       "Driven by the US-Japan rate gap."),
    _M("EURINR", "Euro / Indian Rupee", "forex", "EURINR=X", "INR", "FX", 20, 100, 89, 4, True, ""),
    _M("AUDUSD", "Australian Dollar / US Dollar", "forex", "AUDUSD=X", "USD", "FX", 30, 100, 0.65, 5, True,
       "Commodity-linked currency."),
]

BY_ID = {m.id: m for m in MARKETS}
ASSET_CLASSES = ["equities", "commodities", "forex"]


def get(market_id: str) -> Market:
    try:
        return BY_ID[market_id]
    except KeyError as e:
        raise KeyError(f"Unknown market {market_id!r}") from e
