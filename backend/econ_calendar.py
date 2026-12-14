"""Macro and economic calendar: high-impact releases the desks must respect.

Two sources, merged:
1. An automatic feed, fetched every few hours: the free weekly JSON calendar at
   ECON_CALENDAR_URL (by default the Forex Factory export, which lists every release with its country,
   time and impact). Only "High" impact rows are kept.
2. A built-in schedule of the official dates, so the guard still works offline or if the feed is down:
   FOMC decisions (federalreserve.gov), US CPI and Employment Situation / NFP (bls.gov), RBI MPC
   decisions (rbi.org.in) and India CPI (MoSPI, 12th of the month, 16:00 IST). Every row names its
   source, and the API says which rows came from the feed and which from the built-in list.

Each event says which markets it moves (by currency). Around an event (default 30 minutes before to
30 minutes after; 60 after a rate decision) the desk either pauses new entries in those markets or
opens them with a wider stop and half size, and widens the stops of positions it already holds there
(see guardrails.py). Every pause and every widened stop is written to the audit log.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import threading
import time
import urllib.request
from zoneinfo import ZoneInfo

from . import config
from .markets import MARKETS, get

log = logging.getLogger(__name__)
ET, IST, UTC = ZoneInfo("America/New_York"), ZoneInfo("Asia/Kolkata"), dt.timezone.utc
FEED_URL = os.getenv("ECON_CALENDAR_URL", "https://nfs.faireconomy.media/ff_calendar_thisweek.json")
REFRESH_S = 3 * 3600

# which of the app's markets a currency's releases move
_COMMODITIES = [m.id for m in MARKETS if m.asset_class == "commodities"]
_INDEX = ["NIFTY50", "BANKNIFTY"]


def affected(currency: str) -> list[str]:
    c = currency.upper()
    if c == "INR":                                             # RBI or India CPI moves everything listed in India
        return [m.id for m in MARKETS]
    fx = [m.id for m in MARKETS if m.asset_class == "forex" and c in m.id]
    if c == "USD":                                             # the dollar also moves gold, crude, metals and Indian indices
        return fx + _COMMODITIES + _INDEX
    return fx


def _et(y, mo, d, h, mi):
    return dt.datetime(y, mo, d, h, mi, tzinfo=ET).astimezone(UTC)


def _ist(y, mo, d, h, mi):
    return dt.datetime(y, mo, d, h, mi, tzinfo=IST).astimezone(UTC)


def _ev(when: dt.datetime, title: str, currency: str, kind: str, source: str, after_min: int = 30) -> dict:
    return {"time": int(when.timestamp()), "title": title, "currency": currency, "kind": kind, "impact": "high",
            "source": source, "before_min": 30, "after_min": after_min, "origin": "built-in"}


FED, BLS, RBI, MOSPI = ("federalreserve.gov FOMC calendar", "bls.gov release schedule", "rbi.org.in MPC schedule FY2026-27",
                        "MoSPI CPI release (12th of the month, 16:00 IST)")
BUILT_IN = [
    # FOMC statements, 2:00 PM ET on the second day
    *[_ev(_et(y, m, d, 14, 0), "FOMC rate decision", "USD", "central_bank", FED, 60) for y, m, d in
      [(2026, 12, 9), (2027, 1, 27), (2027, 3, 17), (2027, 4, 28), (2027, 6, 9)]],
    # US CPI, 8:30 AM ET
    *[_ev(_et(y, m, d, 8, 30), "US CPI", "USD", "inflation", BLS) for y, m, d in
      [(2026, 12, 10), (2027, 1, 13), (2027, 2, 11), (2027, 3, 10), (2027, 4, 13), (2027, 5, 12), (2027, 6, 10)]],
    # Employment Situation (non-farm payrolls), 8:30 AM ET
    *[_ev(_et(y, m, d, 8, 30), "US non-farm payrolls (NFP)", "USD", "jobs", BLS) for y, m, d in
      [(2026, 12, 4), (2027, 1, 8), (2027, 2, 5), (2027, 3, 5)]],
    # RBI MPC decisions, 10:00 AM IST on the last day
    *[_ev(_ist(y, m, d, 10, 0), "RBI MPC rate decision", "INR", "central_bank", RBI, 60) for y, m, d in
      [(2026, 12, 4), (2027, 2, 5)]],
    # India CPI
    *[_ev(_ist(y, m, 12, 16, 0), "India CPI", "INR", "inflation", MOSPI) for y, m in
      [(2026, 12), (2027, 1), (2027, 2), (2027, 3)]],
]

_TITLES = {"cpi": "inflation", "non-farm": "jobs", "nfp": "jobs", "federal funds": "central_bank", "fomc": "central_bank",
           "rate decision": "central_bank", "repo rate": "central_bank", "cash rate": "central_bank"}


def parse_feed(rows: list[dict]) -> list[dict]:
    """Forex Factory export rows -> events. Keeps High impact only."""
    out = []
    for r in rows or []:
        if str(r.get("impact", "")).lower() != "high":
            continue
        try:
            when = dt.datetime.fromisoformat(str(r["date"]).replace("Z", "+00:00")).astimezone(UTC)
        except Exception:
            continue
        title = str(r.get("title", "")).strip()
        kind = next((k for t, k in _TITLES.items() if t in title.lower()), "macro")
        out.append({"time": int(when.timestamp()), "title": title, "currency": str(r.get("country", "")).upper(),
                    "kind": kind, "impact": "high", "source": "economic calendar feed", "origin": "feed",
                    "before_min": 30, "after_min": 60 if kind == "central_bank" else 30,
                    "forecast": r.get("forecast") or None, "previous": r.get("previous") or None})
    return out


class EconCalendar:
    def __init__(self, fetch=None) -> None:
        self._fetch = fetch or self._http
        self._lock = threading.Lock()
        self.feed: list[dict] = []
        self.fetched_at = 0.0
        self.feed_error: str | None = None
        self.extra: list[dict] = []                 # events added by hand (tests, a trader's own dates)

    @staticmethod
    def _http(url: str) -> list[dict]:
        req = urllib.request.Request(url, headers={"User-Agent": "navtark-paper-trading/1.0"})
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.loads(r.read())

    def refresh(self, force: bool = False) -> None:
        if not force and time.time() - self.fetched_at < REFRESH_S:
            return
        if not force and (os.getenv("ECON_CALENDAR_FEED", "1") == "0" or config.DATA_SOURCE == "demo"):
            self.fetched_at = time.time()
            return
        try:
            rows = self._fetch(FEED_URL)
            with self._lock:
                self.feed, self.feed_error = parse_feed(rows), None
        except Exception as e:
            self.feed_error = f"{type(e).__name__}: {e}"
            log.info("economic calendar feed unavailable (%s); using the built-in schedule", e)
        self.fetched_at = time.time()

    def events(self, start: float | None = None, end: float | None = None) -> list[dict]:
        merged: dict[tuple, dict] = {}
        for e in BUILT_IN + self.feed + self.extra:
            key = (e["currency"], e["kind"], e["time"] // 1800)           # the feed wins over the built-in row
            if key not in merged or e.get("origin") != "built-in":
                merged[key] = {**e, "markets": affected(e["currency"])}
        evs = sorted(merged.values(), key=lambda e: e["time"])
        return [e for e in evs if (start is None or e["time"] + e["after_min"] * 60 >= start)
                and (end is None or e["time"] - e["before_min"] * 60 <= end)]

    def active(self, market_id: str, now: float | None = None, before_min: int | None = None,
               after_min: int | None = None) -> dict | None:
        """The high-impact event whose window covers `now` for this market, if any."""
        now = now or time.time()
        get(market_id)
        for e in self.events(now - 6 * 3600, now + 6 * 3600):
            b = (before_min if before_min is not None else e["before_min"]) * 60
            a = (after_min if after_min is not None else e["after_min"]) * 60
            if market_id in e["markets"] and e["time"] - b <= now <= e["time"] + a:
                return {**e, "window_start": e["time"] - b, "window_end": e["time"] + a}
        return None

    def status(self) -> dict:
        return {"feed_url": FEED_URL, "feed_events": len(self.feed), "feed_error": self.feed_error,
                "fetched_at": self.fetched_at or None, "built_in_events": len(BUILT_IN)}


CALENDAR = EconCalendar()
