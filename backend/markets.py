"""Instrument catalogue: NSE equities and indices, MCX commodity futures and NSE currency futures.

Every market is listed on an Indian exchange and priced through Kite or Upstox. `upstox` is the
lookup spec both data providers read to find the instrument: EQ:<NSE symbol>, INDEX:<NSE index name>, or FUT:<segment>:<underlying> for the
nearest futures contract (rolled two days before expiry).
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, asdict


@dataclass(frozen=True)
class Market:
    id: str            # app id, e.g. "RELIANCE"
    name: str
    asset_class: str   # equities | commodities | forex
    upstox: str        # lookup spec for Kite and Upstox (see module docstring)
    currency: str      # quote currency (INR, USD or JPY)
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
    _M("NIFTY50", "NIFTY 50 Index", "equities", "INDEX:Nifty 50", "INR", "Index", 1, 1, 24000, 2, True,
       "Benchmark index of 50 large Indian companies. Traded here as a paper index position."),
    _M("BANKNIFTY", "NIFTY Bank Index", "equities", "INDEX:Nifty Bank", "INR", "Index", 1, 1, 52000, 2, True,
       "Index of the most liquid Indian bank stocks."),
    _M("RELIANCE", "Reliance Industries", "equities", "EQ:RELIANCE", "INR", "Energy", 5, 1, 1400, 2, True,
       "Conglomerate: oil-to-chemicals, Jio telecom and retail."),
    _M("HDFCBANK", "HDFC Bank", "equities", "EQ:HDFCBANK", "INR", "Financials", 5, 1, 1900, 2, True,
       "India's largest private-sector bank."),
    _M("ICICIBANK", "ICICI Bank", "equities", "EQ:ICICIBANK", "INR", "Financials", 5, 1, 1350, 2, True,
       "Large private-sector bank."),
    _M("SBIN", "State Bank of India", "equities", "EQ:SBIN", "INR", "Financials", 5, 1, 820, 2, True,
       "India's largest public-sector bank."),
    _M("INFY", "Infosys", "equities", "EQ:INFY", "INR", "IT", 5, 1, 1550, 2, True,
       "IT services exporter; sensitive to USD/INR and US tech spending."),
    _M("TCS", "Tata Consultancy Services", "equities", "EQ:TCS", "INR", "IT", 5, 1, 3300, 2, True,
       "India's largest IT services company."),
    _M("BHARTIARTL", "Bharti Airtel", "equities", "EQ:BHARTIARTL", "INR", "Telecom", 5, 1, 1900, 2, True,
       "Telecom operator."),
    _M("ITC", "ITC", "equities", "EQ:ITC", "INR", "Consumer", 5, 1, 410, 2, True,
       "Cigarettes, FMCG, hotels and agri-business."),
    _M("LT", "Larsen & Toubro", "equities", "EQ:LT", "INR", "Industrials", 5, 1, 3700, 2, True,
       "Engineering and construction."),
    _M("HINDUNILVR", "Hindustan Unilever", "equities", "EQ:HINDUNILVR", "INR", "Consumer", 5, 1, 2400, 2, True,
       "FMCG leader."),
    _M("MARUTI", "Maruti Suzuki", "equities", "EQ:MARUTI", "INR", "Auto", 5, 1, 12500, 2, True,
       "India's largest carmaker."),
    _M("BAJFINANCE", "Bajaj Finance", "equities", "EQ:BAJFINANCE", "INR", "Financials", 5, 1, 900, 2, True,
       "Consumer lender (NBFC)."),
    # ---- Commodities: MCX futures, quoted in rupees ----
    _M("GOLD", "Gold (MCX)", "commodities", "FUT:MCX_FO:GOLD", "INR", "Metals", 8, 1, 130000, 0, True,
       "MCX gold futures, ₹ per 10 g, nearest contract. Tracks global gold and USD/INR."),
    _M("SILVER", "Silver (MCX)", "commodities", "FUT:MCX_FO:SILVER", "INR", "Metals", 8, 1, 160000, 0, True,
       "MCX silver futures, ₹ per kg, nearest contract."),
    _M("CRUDEOIL", "Crude Oil (MCX)", "commodities", "FUT:MCX_FO:CRUDEOIL", "INR", "Energy", 8, 1, 5500, 0, True,
       "MCX crude oil futures, ₹ per barrel, nearest contract. Follows WTI and USD/INR."),
    _M("NATURALGAS", "Natural Gas (MCX)", "commodities", "FUT:MCX_FO:NATURALGAS", "INR", "Energy", 8, 1, 350, 1, True,
       "MCX natural gas futures, ₹ per mmBtu, nearest contract. Follows Henry Hub."),
    _M("COPPER", "Copper (MCX)", "commodities", "FUT:MCX_FO:COPPER", "INR", "Metals", 8, 1, 1000, 2, True,
       "MCX copper futures, ₹ per kg, nearest contract. Proxy for global growth."),
    # ---- Forex: NSE currency futures ----
    _M("USDINR", "US Dollar / Rupee (NSE)", "forex", "FUT:NCD_FO:USDINR", "INR", "FX", 25, 1, 89, 4, True,
       "NSE USD/INR futures, ₹ per dollar. Moved by RBI policy, oil prices and foreign flows."),
    _M("EURINR", "Euro / Rupee (NSE)", "forex", "FUT:NCD_FO:EURINR", "INR", "FX", 25, 1, 103, 4, True,
       "NSE EUR/INR futures, ₹ per euro."),
    _M("GBPINR", "Pound / Rupee (NSE)", "forex", "FUT:NCD_FO:GBPINR", "INR", "FX", 25, 1, 118, 4, True,
       "NSE GBP/INR futures, ₹ per pound."),
    _M("JPYINR", "Yen / Rupee (NSE)", "forex", "FUT:NCD_FO:JPYINR", "INR", "FX", 25, 1, 58, 4, True,
       "NSE JPY/INR futures, ₹ per 100 yen."),
    _M("EURUSD", "Euro / US Dollar (NSE)", "forex", "FUT:NCD_FO:EURUSD", "USD", "FX", 25, 1, 1.16, 5, True,
       "NSE cross-currency futures on EUR/USD. Thinner trading than the rupee pairs."),
    _M("GBPUSD", "Pound / US Dollar (NSE)", "forex", "FUT:NCD_FO:GBPUSD", "USD", "FX", 25, 1, 1.33, 5, True,
       "NSE cross-currency futures on GBP/USD."),
    _M("USDJPY", "US Dollar / Yen (NSE)", "forex", "FUT:NCD_FO:USDJPY", "JPY", "FX", 25, 1, 155, 3, True,
       "NSE cross-currency futures on USD/JPY, driven by the US-Japan rate gap."),
]

BY_ID = {m.id: m for m in MARKETS}
ASSET_CLASSES = ["equities", "commodities", "forex"]


def get(market_id: str) -> Market:
    try:
        return BY_ID[market_id]
    except KeyError as e:
        raise KeyError(f"Unknown market {market_id!r}") from e


# Trading sessions in IST, Monday to Friday (exchange holidays are not modelled).
# MCX's evening session closes at 23:30 while the US is on daylight time and 23:55 otherwise.
_SESSIONS = {"equities": ((9, 15), (15, 30)), "forex": ((9, 0), (17, 0)), "commodities": ((9, 0), (23, 30))}


def is_open(m: Market, now_utc: dt.datetime | None = None) -> bool:
    now = (now_utc or dt.datetime.now(dt.timezone.utc)).astimezone(dt.timezone(dt.timedelta(hours=5, minutes=30)))
    if now.weekday() >= 5:
        return False
    (h0, m0), (h1, m1) = _SESSIONS[m.asset_class]
    if m.asset_class == "commodities" and (now.month in (11, 12, 1, 2) or (now.month == 3 and now.day < 10)):
        h1, m1 = 23, 55
    return dt.time(h0, m0) <= now.time() < dt.time(h1, m1)
