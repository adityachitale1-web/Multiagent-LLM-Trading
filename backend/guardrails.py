"""The trader's guardrails for Autonomous and Co-pilot mode, checked before every new entry.

RISK (risk.py) keeps its own limits (risk per trade, daily loss limit, caps per instrument and sector,
drawdown brake). The guardrails here are the trader's own rules on top of those, set in Desk setup:

* allowed markets: the only tickers or pairs the desk may open (empty = every market on the desk)
* session filter: a time window in IST, weekdays only, outside which no new trade opens
* max trades per day: new entries the desk may open per IST calendar day
* max daily loss: the desk's daily loss limit in INR (also enforced by RISK)
* economic events: around a high-impact release (econ_calendar.py) either pause new entries or open
  them with a wider stop and half size, and widen the stops already in place

Exits are never blocked: a guardrail can stop the desk from opening risk, never from closing it.
Every check, passed or failed, is written to the audit log.
"""
from __future__ import annotations

import datetime as dt
import time
from dataclasses import dataclass, field

from . import audit
from .econ_calendar import CALENDAR, IST

DEFAULTS = {
    "allowed_markets": [],             # empty = all of the desk's markets
    "session_ist": None,               # e.g. {"start": "09:20", "end": "15:00"}; None = no session filter
    "max_trades_per_day": 10,
    "event_action": "pause",           # pause | widen | off
    "event_before_min": 30,
    "event_after_min": 30,
    "event_stop_widen": 1.5,           # stop distance multiplier around releases (widen mode, and open positions)
    "correlation_limit": 0.7,          # halve size when the trade repeats an open bet with |corr| above this (0 = off)
}


@dataclass
class GuardResult:
    allowed: bool
    checks: list = field(default_factory=list)     # [name, passed, detail]
    reason: str = ""
    stop_widen: float = 1.0
    size_mult: float = 1.0
    event: dict | None = None

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def settings_of(desk_settings: dict) -> dict:
    return {**DEFAULTS, **(desk_settings.get("guardrails") or {})}


def _hm(s: str) -> dt.time:
    h, m = str(s).split(":")
    return dt.time(int(h), int(m))


def trades_today(decisions, now: float) -> int:
    day = dt.datetime.fromtimestamp(now, IST).date()
    return sum(1 for d in decisions if (d.get("outcome") or {}).get("type") == "trade"
               and dt.datetime.fromtimestamp(d.get("time", 0), IST).date() == day)


def check_entry(desk_settings: dict, market_id: str, account: dict, decisions, now: float | None = None,
                actor: str = "RISK", direction: int = 0) -> GuardResult:
    """May the desk open a new position in this market now?"""
    now = now or time.time()
    g = settings_of(desk_settings)
    res = GuardResult(True)

    def check(name: str, ok: bool, detail: str):
        res.checks.append([name, bool(ok), detail])
        if not ok and res.allowed:
            res.allowed, res.reason = False, detail
        return ok

    allowed = g["allowed_markets"] or desk_settings.get("markets", [])
    check("Allowed markets", market_id in allowed,
          f"{market_id} is {'on' if market_id in allowed else 'not on'} the allowed list ({', '.join(allowed[:8])}{'…' if len(allowed) > 8 else ''})")
    sess = g.get("session_ist") or {}
    if sess.get("start") and sess.get("end"):
        t = dt.datetime.fromtimestamp(now, IST)
        inside = t.weekday() < 5 and _hm(sess["start"]) <= t.time() < _hm(sess["end"])
        check("Session filter", inside, f"{t:%a %H:%M} IST vs allowed {sess['start']}–{sess['end']} IST, Mon–Fri")
    n = trades_today(decisions, now)
    cap = int(g.get("max_trades_per_day") or 0)
    if cap:
        check("Max trades per day", n < cap, f"{n} new trades today, cap {cap}")
    limit = float(desk_settings.get("daily_loss_limit", 0) or 0)
    if limit:
        check("Max daily loss", account.get("today_pnl", 0) > -limit,
              f"today ₹{account.get('today_pnl', 0):,.0f} vs limit -₹{limit:,.0f}")
    if g.get("event_action", "pause") != "off":
        ev = CALENDAR.active(market_id, now, g.get("event_before_min"), g.get("event_after_min"))
        if ev:
            res.event = ev
            when = dt.datetime.fromtimestamp(ev["time"], IST)
            what = f"{ev['title']} ({ev['currency']}) at {when:%d %b %H:%M} IST"
            if g["event_action"] == "widen":
                res.stop_widen, res.size_mult = float(g.get("event_stop_widen", 1.5)), 0.5
                check("Economic calendar", True, f"{what}: stop widened {res.stop_widen:g}x, size halved")
            else:
                check("Economic calendar", False, f"Paused for {what}")
        else:
            check("Economic calendar", True, "no high-impact release in the window")
    lim = float(g.get("correlation_limit") or 0)
    if lim and direction and account.get("positions"):
        from .correlation import exposure_check
        hit = exposure_check(market_id, direction, account["positions"], threshold=lim)
        if hit:
            res.size_mult *= 0.5
            check("Correlated exposure", True, f"{hit['corr']:+.2f} correlation with the open {hit['held']} {hit['with']} "
                                               f"(60 daily bars): same bet twice, size halved")
        else:
            check("Correlated exposure", True, f"no open position with |correlation| ≥ {lim:g} in the same direction")
    audit.record("guardrail", actor, {"market": market_id, "allowed": res.allowed, "reason": res.reason,
                                      "checks": res.checks, "event": res.event})
    return res


def widen_for_events(desk_name: str, desk_settings: dict, account: dict, done: set, now: float | None = None) -> list[dict]:
    """Around a release, widen the stop of every open desk position in an affected market once per
    event. Returns what changed. Uses the verified math tool for the new stop."""
    from . import finmath
    from .broker import BROKER, BrokerError
    g = settings_of(desk_settings)
    if g.get("event_action", "pause") == "off":
        return []
    changed = []
    for p in account.get("positions", []):
        ev = CALENDAR.active(p["market"], now, g.get("event_before_min"), g.get("event_after_min"))
        if not ev or not p.get("stop"):
            continue
        key = f"{p['id']}|{ev['time']}|{ev['title']}"
        if key in done:
            continue
        done.add(key)
        new_stop = finmath.widen_stop(p["entry"], p["stop"], float(g.get("event_stop_widen", 1.5)))
        try:
            BROKER.set_tp_sl(desk_name, p["id"], new_stop, p.get("take_profit"))
        except BrokerError:
            continue
        changed.append({"market": p["market"], "position_id": p["id"], "old_stop": p["stop"], "new_stop": new_stop,
                        "event": ev["title"], "event_time": ev["time"]})
        audit.record("guardrail", "RISK", {"check": "Economic calendar", "action": "widened stop", **changed[-1]}, desk=desk_name)
    return changed
