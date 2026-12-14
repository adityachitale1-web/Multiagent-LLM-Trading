"""Paper broker: simulated fills on live prices, with the same cost model as the backtester.

Three separate paper accounts are kept so the live results can be compared like the proposal's
hypotheses: "hybrid" (LLM agents + algorithms), "algo" (algorithms only) and "manual" (orders the
user places on the market page). Everything is in INR; USD- and JPY-priced instruments are
converted at the live USD/INR rate. No real money is ever involved.
"""
from __future__ import annotations

import functools
import json
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field

from . import audit, config
from .costs import cost_rate
from .feed import FEED
from .markets import get, is_open

ACCOUNTS = ("hybrid", "algo", "manual")
_FILE = config.DATA_DIR / "accounts.json"


@dataclass
class Position:
    id: str
    market: str
    qty: float            # signed: + long, - short
    entry: float          # average entry, quote currency
    leverage: float
    margin_inr: float
    opened_at: int
    stop: float | None = None
    take_profit: float | None = None
    tag: str = ""         # who opened it (COS, QUANT, you)
    note: str = ""
    ref: str = ""         # the decision (or trade card) that opened it, for the journal and the audit trail
    thesis: dict = field(default_factory=dict)   # what the desk expected when it opened: score, stop, target, votes


@dataclass
class Order:
    id: str
    market: str
    side: str             # buy | sell
    qty: float
    type: str             # limit | stop
    price: float
    leverage: float
    stop: float | None
    take_profit: float | None
    created_at: int
    tag: str = ""


@dataclass
class Account:
    name: str
    cash: float = config.STARTING_CAPITAL
    positions: list = field(default_factory=list)
    orders: list = field(default_factory=list)
    history: list = field(default_factory=list)
    equity_curve: list = field(default_factory=list)
    day: str = ""
    day_start_equity: float = config.STARTING_CAPITAL
    peak_equity: float = config.STARTING_CAPITAL
    costs_paid: float = 0.0


class BrokerError(ValueError):
    pass


def _audited(action: str):
    """Write every broker request and its response (or rejection) to the audit log."""
    def wrap(fn):
        @functools.wraps(fn)
        def inner(self, name, *args, **kwargs):
            req = {"account": name, "args": list(args), "kwargs": kwargs}
            try:
                out = fn(self, name, *args, **kwargs)
            except BrokerError as e:
                audit.record("broker", "BROKER", {"action": action, "request": req, "rejected": str(e)}, desk=name)
                raise
            audit.record("broker", "BROKER", {"action": action, "request": req, "response": out}, desk=name)
            return out
        return inner
    return wrap


class PaperBroker:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.accounts: dict[str, Account] = {}
        self._load()

    # ---------------------------------------------------------------- persistence
    def _load(self) -> None:
        raw = {}
        if _FILE.exists():
            try:
                raw = json.loads(_FILE.read_text())
            except Exception:
                raw = {}
        for n in ACCOUNTS:
            d = raw.get(n)
            if d:
                a = Account(**{k: v for k, v in d.items() if k in Account.__dataclass_fields__})
                a.positions = [Position(**p) for p in a.positions]
                a.orders = [Order(**o) for o in a.orders]
            else:
                a = Account(name=n)
            self.accounts[n] = a

    def save(self) -> None:
        with self._lock:
            data = {}
            for n, a in self.accounts.items():
                d = asdict(a)
                data[n] = d
            _FILE.write_text(json.dumps(data))

    def reset(self, name: str) -> None:
        with self._lock:
            self.accounts[name] = Account(name=name)
            self.save()

    # ---------------------------------------------------------------- valuation
    def _px(self, market_id: str) -> float:
        return float(FEED.quote(market_id)["price"])

    def unrealized_inr(self, p: Position, px: float | None = None) -> float:
        m = get(p.market)
        px = self._px(p.market) if px is None else px
        return p.qty * (px - p.entry) * FEED.fx_to_inr(m.currency)

    def snapshot(self, name: str) -> dict:
        with self._lock:
            a = self.accounts[name]
            pos = []
            margin = upnl = 0.0
            for p in a.positions:
                m = get(p.market)
                px = self._px(p.market)
                u = self.unrealized_inr(p, px)
                margin += p.margin_inr
                upnl += u
                pos.append({**asdict(p), "price": px, "unrealized_inr": u, "name": m.name,
                            "asset_class": m.asset_class, "currency": m.currency,
                            "notional_inr": abs(p.qty) * px * FEED.fx_to_inr(m.currency),
                            "return_pct": (px / p.entry - 1) * 100 * (1 if p.qty > 0 else -1) * p.leverage})
            equity = a.cash + margin + upnl
            self._roll_day(a, equity)
            return {"name": name, "cash": a.cash, "margin": margin, "unrealized": upnl, "equity": equity,
                    "starting_capital": config.STARTING_CAPITAL,
                    "return_pct": (equity / config.STARTING_CAPITAL - 1) * 100,
                    "today_pnl": equity - a.day_start_equity, "drawdown_pct": (equity / a.peak_equity - 1) * 100,
                    "positions": pos, "orders": [asdict(o) for o in a.orders],
                    "history": a.history[-100:][::-1], "costs_paid": a.costs_paid,
                    "wins": sum(1 for h in a.history if h["pnl_inr"] > 0), "losses": sum(1 for h in a.history if h["pnl_inr"] <= 0),
                    "equity_curve": a.equity_curve[-500:]}

    def _roll_day(self, a: Account, equity: float) -> None:
        today = time.strftime("%Y-%m-%d", time.gmtime())
        if a.day != today:
            a.day, a.day_start_equity = today, equity
        a.peak_equity = max(a.peak_equity, equity)

    def record_equity(self) -> None:
        now = int(time.time())
        for n in ACCOUNTS:
            a = self.accounts[n]
            if a.equity_curve and now - a.equity_curve[-1]["time"] < 60:
                continue
            eq = self.snapshot(n)["equity"]
            a.equity_curve.append({"time": now, "value": round(eq, 2)})
            a.equity_curve = a.equity_curve[-3000:]
        self.save()

    # ---------------------------------------------------------------- trading
    @_audited("market_order")
    def market_order(self, name: str, market_id: str, side: str, qty: float, leverage: float = 1.0,
                     stop: float | None = None, take_profit: float | None = None, tag: str = "", note: str = "",
                     tf: str = "1h", price: float | None = None, net: bool | None = None, ref: str = "",
                     thesis: dict | None = None) -> dict:
        """Fill a paper market order.

        net=True (the desks): one position per market; an opposite order closes it first.
        net=False (your manual account, the default there): every order opens its own position,
        so you can hold several trades in the same market, long and short, and close each one
        separately, as on a hedging account.
        """
        m = get(market_id)
        if net is None:
            net = name != "manual"
        if qty <= 0:
            raise BrokerError("Quantity must be positive")
        if FEED.live() and not is_open(m):
            raise BrokerError(f"{m.name} is closed right now. Place a limit or stop order; it fills when trading resumes.")
        leverage = max(1.0, min(float(leverage), m.max_leverage))
        with self._lock:
            a = self.accounts[name]
            px = self._px(market_id) if price is None else price
            fx = FEED.fx_to_inr(m.currency)
            signed = qty if side == "buy" else -qty
            # net against an existing position in the same market first
            existing = next((p for p in a.positions if p.market == market_id), None) if net else None
            fills = []
            if existing and (existing.qty > 0) != (signed > 0):
                close_qty = min(abs(signed), abs(existing.qty))
                fills.append(self._close(a, existing, close_qty, px, "signal" if tag else "manual", tf))
                signed += close_qty if signed < 0 else -close_qty
            if abs(signed) > 1e-12:
                notional = abs(signed) * px * fx
                margin = notional / leverage
                fee = notional * cost_rate(m.asset_class, tf, "buy" if signed > 0 else "sell")
                if margin + fee > a.cash:
                    raise BrokerError(f"Not enough free paper cash: needs ₹{margin + fee:,.0f}, have ₹{a.cash:,.0f}")
                a.cash -= margin + fee
                a.costs_paid += fee
                if existing and (existing.qty > 0) == (signed > 0) and existing in a.positions:
                    tot = existing.qty + signed
                    existing.entry = (existing.entry * existing.qty + px * signed) / tot
                    existing.qty = tot
                    existing.margin_inr += margin
                    existing.stop = stop if stop is not None else existing.stop
                    existing.take_profit = take_profit if take_profit is not None else existing.take_profit
                    pos = existing
                else:
                    pos = Position(id=uuid.uuid4().hex[:8], market=market_id, qty=signed, entry=px, leverage=leverage,
                                   margin_inr=margin, opened_at=int(time.time()), stop=stop,
                                   take_profit=take_profit, tag=tag, note=note, ref=ref, thesis=thesis or {})
                    a.positions.append(pos)
                fills.append({"action": "open", "market": market_id, "qty": signed, "price": px, "fee_inr": fee,
                              "position_id": pos.id})
            self.save()
            return {"fills": fills, "price": px}

    def _close(self, a: Account, p: Position, qty: float, px: float, reason: str, tf: str = "1h") -> dict:
        m = get(p.market)
        fx = FEED.fx_to_inr(m.currency)
        frac = qty / abs(p.qty)
        signed = qty if p.qty > 0 else -qty
        pnl = signed * (px - p.entry) * fx
        fee = qty * px * fx * cost_rate(m.asset_class, tf, "sell" if p.qty > 0 else "buy")
        margin_back = p.margin_inr * frac
        a.cash += margin_back + pnl - fee
        a.costs_paid += fee
        a.history.append({"market": p.market, "side": "long" if p.qty > 0 else "short", "qty": qty, "entry": p.entry,
                          "exit": px, "opened_at": p.opened_at, "closed_at": int(time.time()), "pnl_inr": pnl - fee,
                          "return_pct": (px / p.entry - 1) * 100 * (1 if p.qty > 0 else -1) * p.leverage,
                          "reason": reason, "tag": p.tag, "position_id": p.id, "ref": p.ref, "note": p.note,
                          "thesis": p.thesis, "leverage": p.leverage, "stop": p.stop, "take_profit": p.take_profit})
        p.qty -= signed
        p.margin_inr -= margin_back
        if abs(p.qty) < 1e-12:
            a.positions.remove(p)
        return {"action": "close", "market": p.market, "qty": -signed, "price": px, "pnl_inr": pnl - fee, "reason": reason}

    @_audited("close_position")
    def close_position(self, name: str, position_id: str, reason: str = "manual") -> dict:
        with self._lock:
            a = self.accounts[name]
            p = next((x for x in a.positions if x.id == position_id), None)
            if not p:
                raise BrokerError("Position not found")
            out = self._close(a, p, abs(p.qty), self._px(p.market), reason)
            self.save()
            return out

    @_audited("close_market")
    def close_market(self, name: str, market_id: str, reason: str) -> dict | None:
        with self._lock:
            a = self.accounts[name]
            p = next((x for x in a.positions if x.market == market_id), None)
            if not p:
                return None
            out = self._close(a, p, abs(p.qty), self._px(market_id), reason)
            self.save()
            return out

    @_audited("place_pending")
    def place_pending(self, name: str, market_id: str, side: str, qty: float, type_: str, price: float,
                      leverage: float = 1.0, stop: float | None = None, take_profit: float | None = None,
                      tag: str = "") -> dict:
        if type_ not in ("limit", "stop"):
            raise BrokerError("type must be limit or stop")
        o = Order(id=uuid.uuid4().hex[:8], market=market_id, side=side, qty=qty, type=type_, price=price,
                  leverage=leverage, stop=stop, take_profit=take_profit, created_at=int(time.time()), tag=tag)
        with self._lock:
            self.accounts[name].orders.append(o)
            self.save()
        return asdict(o)

    def cancel_order(self, name: str, order_id: str) -> None:
        with self._lock:
            a = self.accounts[name]
            a.orders = [o for o in a.orders if o.id != order_id]
            self.save()

    @_audited("set_tp_sl")
    def set_tp_sl(self, name: str, position_id: str, stop: float | None, take_profit: float | None) -> None:
        with self._lock:
            p = next((x for x in self.accounts[name].positions if x.id == position_id), None)
            if not p:
                raise BrokerError("Position not found")
            p.stop, p.take_profit = stop, take_profit
            self.save()

    def check_triggers(self) -> list[dict]:
        """Run on every price poll: pending orders, stop-losses and take-profits."""
        events = []
        with self._lock:
            for n, a in self.accounts.items():
                for o in list(a.orders):
                    px = self._px(o.market)
                    hit = ((o.type == "limit" and ((o.side == "buy" and px <= o.price) or (o.side == "sell" and px >= o.price)))
                           or (o.type == "stop" and ((o.side == "buy" and px >= o.price) or (o.side == "sell" and px <= o.price))))
                    if hit:
                        a.orders.remove(o)
                        try:
                            r = self.market_order(n, o.market, o.side, o.qty, o.leverage, o.stop, o.take_profit, o.tag)
                            events.append({"account": n, "type": "order_filled", "order": o.id, **r})
                        except BrokerError as e:
                            events.append({"account": n, "type": "order_rejected", "order": o.id, "reason": str(e)})
                for p in list(a.positions):
                    px = self._px(p.market)
                    if p.stop is not None and ((p.qty > 0 and px <= p.stop) or (p.qty < 0 and px >= p.stop)):
                        events.append({"account": n, "type": "stop", **self._close(a, p, abs(p.qty), px, "stop")})
                    elif p.take_profit is not None and ((p.qty > 0 and px >= p.take_profit) or (p.qty < 0 and px <= p.take_profit)):
                        events.append({"account": n, "type": "take_profit", **self._close(a, p, abs(p.qty), px, "target")})
            if events:
                self.save()
        for ev in events:
            audit.record("broker", "BROKER", {"action": "trigger", "response": ev}, desk=ev.get("account"))
        return events


BROKER = PaperBroker()
