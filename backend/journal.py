"""Automated post-trade journal.

Every closed trade on a paper account is reviewed once, as soon as it closes:

1. Thesis vs execution: the decision that opened it (score, conviction, planned entry, stop and target,
   each agent's vote) is set beside what happened (fill, exit, exit reason, holding time, P&L in INR
   and in R, the planned risk).
2. Mistake tags, each with the evidence that triggered it. The tags are deterministic rules, so the
   same trade always gets the same tags and a reviewer can check every one:
     overtrading       the desk opened more than its daily cap allows, or re-entered the same market
                       within two hours of a loss there (revenge trade)
     news_slippage     the trade opened or closed inside a high-impact release window, or filled more
                       than 10 bps away from the price the decision saw
     stop_slippage     the exit was worse than the planned stop by more than a quarter of the risk
     early_exit        closed by hand or a signal flip before reaching 1R while in profit
     low_conviction    opened with conviction under 0.30
     against_consensus COS traded against the majority of the agents' votes
     no_stop           opened without a stop-loss
   Good outcomes are tagged too (target_hit, followed_plan) so the review is not only about errors.
3. A weekly review per account: trades, win rate, P&L, profit factor, average R, the most frequent
   tags with what they cost, the best and worst trade, and a short written summary. The summary is
   written from these numbers by rules, not by a language model, so it cannot invent a figure.

Journal entries are saved to data/journal.json and written to the audit log.
"""
from __future__ import annotations

import datetime as dt
import json
import threading
from collections import Counter, defaultdict

from . import audit, config, finmath
from .econ_calendar import CALENDAR, IST
from .feed import FEED
from .markets import get

_FILE = config.DATA_DIR / "journal.json"
_lock = threading.Lock()


def _load() -> dict:
    try:
        return json.loads(_FILE.read_text()) if _FILE.exists() else {}
    except Exception:
        return {}


ENTRIES: dict[str, dict] = _load()       # key: account|position_id|closed_at


def _key(account: str, t: dict) -> str:
    return f"{account}|{t.get('position_id', t.get('market'))}|{t.get('closed_at')}|{t.get('qty')}"


def review(account: str, t: dict, history: list[dict], decisions: list[dict] | None = None, max_per_day: int = 10) -> dict:
    """Review one closed trade. `history` is the account's closed trades (for overtrading checks)."""
    m = get(t["market"])
    th = t.get("thesis") or {}
    fx = FEED.fx_to_inr(m.currency)
    side = 1 if t["side"] == "long" else -1
    stop = th.get("stop") or t.get("stop")
    planned_risk = finmath.risk_at_stop(t["qty"], t["entry"], stop, fx, _log=False) if stop else None
    r_mult = (t["pnl_inr"] / planned_risk) if planned_risk else None
    tags: list[dict] = []

    def tag(name: str, evidence: str, kind: str = "mistake"):
        tags.append({"tag": name, "kind": kind, "evidence": evidence})

    # --- overtrading and revenge trades
    day = dt.datetime.fromtimestamp(t["opened_at"], IST).date()
    same_day = [h for h in history if dt.datetime.fromtimestamp(h["opened_at"], IST).date() == day]
    if len(same_day) > max_per_day:
        tag("overtrading", f"{len(same_day)} trades opened on {day:%d %b}, cap {max_per_day}")
    prior_loss = [h for h in history if h["market"] == t["market"] and h["pnl_inr"] < 0
                  and 0 <= t["opened_at"] - h["closed_at"] <= 2 * 3600 and h is not t]
    if prior_loss:
        tag("overtrading", f"re-entered {m.id} {(t['opened_at'] - prior_loss[-1]['closed_at']) / 60:.0f} min after a "
                           f"₹{prior_loss[-1]['pnl_inr']:,.0f} loss there (revenge trade)")
    # --- news and fill slippage
    for when, label in ((t["opened_at"], "opened"), (t["closed_at"], "closed")):
        ev = CALENDAR.active(t["market"], when)
        if ev:
            tag("news_slippage", f"{label} inside the window of {ev['title']} "
                                 f"({dt.datetime.fromtimestamp(ev['time'], IST):%d %b %H:%M} IST)")
    if th.get("price"):
        slip = (t["entry"] / th["price"] - 1) * 1e4 * side
        if slip > 10:
            tag("news_slippage", f"filled {slip:.1f} bps worse than the {th['price']:,.{m.decimals}f} the decision saw")
    # --- the plan
    if not stop:
        tag("no_stop", "opened without a stop-loss")
    elif t["reason"] == "stop":
        overshoot = (stop - t["exit"]) * side
        if planned_risk and overshoot * t["qty"] * fx > 0.25 * planned_risk:
            tag("stop_slippage", f"exit {t['exit']:,.{m.decimals}f} vs stop {stop:,.{m.decimals}f}")
        else:
            tag("followed_plan", "stopped out at the planned level", "good")
    if t["reason"] == "target":
        tag("target_hit", "closed at the planned target", "good")
    if t["reason"] in ("manual", "signal", "signal flip", "desk stopped") and t["pnl_inr"] > 0 and r_mult is not None and r_mult < 1:
        tag("early_exit", f"closed ({t['reason']}) at {r_mult:.2f}R, before reaching 1R")
    if th.get("conviction") is not None and th["conviction"] < 0.30:
        tag("low_conviction", f"conviction {th['conviction']:.2f} at entry")
    votes = th.get("votes") or {}
    if votes.get("tally") and votes.get("final") in ("BUY", "SELL"):
        against = votes["tally"].get("SELL" if votes["final"] == "BUY" else "BUY", 0)
        if against > votes["tally"].get(votes["final"], 0):
            tag("against_consensus", f"{votes['final']} with {votes['tally']} agent votes")
    entry = {
        "id": _key(account, t), "account": account, "market": t["market"], "name": m.name, "side": t["side"],
        "qty": t["qty"], "opened_at": t["opened_at"], "closed_at": t["closed_at"],
        "held_min": round((t["closed_at"] - t["opened_at"]) / 60, 1), "pnl_inr": round(t["pnl_inr"], 2),
        "r_multiple": round(r_mult, 3) if r_mult is not None else None,
        "thesis": {"decision": th.get("decision") or t.get("ref"), "said": th.get("say") or t.get("note", ""),
                   "score": th.get("score"), "conviction": th.get("conviction"), "planned_entry": th.get("price"),
                   "planned_stop": stop, "planned_target": th.get("take_profit") or t.get("take_profit"),
                   "votes": votes.get("tally"), "card": th.get("card"), "approved_by": th.get("approved_by")},
        "execution": {"entry": t["entry"], "exit": t["exit"], "exit_reason": t["reason"], "leverage": t.get("leverage"),
                      "planned_risk_inr": round(planned_risk, 2) if planned_risk else None},
        "verdict": "win" if t["pnl_inr"] > 0 else "loss",
        "tags": tags,
    }
    return entry


def sync(accounts: dict, desks: dict | None = None) -> list[dict]:
    """Review every closed trade not yet in the journal. Returns the new entries."""
    new = []
    for name, a in accounts.items():
        hist = list(a.history)
        cap = int(((desks or {}).get(name).settings.get("guardrails") or {}).get("max_trades_per_day", 10)) if (desks or {}).get(name) else 10
        for t in hist:
            k = _key(name, t)
            if k in ENTRIES or "closed_at" not in t:
                continue
            try:
                e = review(name, t, hist, max_per_day=cap)
            except Exception as ex:      # a trade on a market that was removed, and the like
                e = {"id": k, "account": name, "market": t.get("market"), "error": str(ex), "closed_at": t.get("closed_at"),
                     "pnl_inr": t.get("pnl_inr", 0), "tags": []}
            ENTRIES[k] = e
            new.append(e)
            audit.record("journal", "JOURNAL", {"entry": e}, desk=name, cycle=None)
    if new:
        with _lock:
            _FILE.write_text(json.dumps(ENTRIES, default=str))
    return new


def entries(account: str | None = None, limit: int = 200) -> list[dict]:
    rows = [e for e in ENTRIES.values() if not account or e["account"] == account]
    return sorted(rows, key=lambda e: e.get("closed_at") or 0, reverse=True)[:limit]


def _week(ts: float) -> str:
    y, w, _ = dt.datetime.fromtimestamp(ts, IST).isocalendar()
    return f"{y}-W{w:02d}"


def weekly(account: str | None = None) -> list[dict]:
    """One review per ISO week (IST), newest first."""
    by = defaultdict(list)
    for e in entries(account, 100000):
        if "error" not in e:
            by[(e["account"], _week(e["closed_at"]))].append(e)
    out = []
    for (acct, week), rows in by.items():
        wins = [e for e in rows if e["pnl_inr"] > 0]
        gross_win = sum(e["pnl_inr"] for e in wins)
        gross_loss = -sum(e["pnl_inr"] for e in rows if e["pnl_inr"] < 0)
        rs = [e["r_multiple"] for e in rows if e.get("r_multiple") is not None]
        mistakes = Counter(t["tag"] for e in rows for t in e["tags"] if t["kind"] == "mistake")
        cost = {k: round(sum(e["pnl_inr"] for e in rows if any(t["tag"] == k for t in e["tags"])), 2) for k in mistakes}
        best = max(rows, key=lambda e: e["pnl_inr"])
        worst = min(rows, key=lambda e: e["pnl_inr"])
        pf = (gross_win / gross_loss) if gross_loss > 0 else None
        stats = {"account": acct, "week": week, "trades": len(rows), "wins": len(wins),
                 "win_rate_pct": round(100 * len(wins) / len(rows), 1), "pnl_inr": round(sum(e["pnl_inr"] for e in rows), 2),
                 "profit_factor": round(pf, 3) if pf is not None else None,
                 "avg_r": round(sum(rs) / len(rs), 3) if rs else None,
                 "mistakes": dict(mistakes.most_common()), "mistake_pnl_inr": cost,
                 "best": {"market": best["market"], "pnl_inr": best["pnl_inr"]},
                 "worst": {"market": worst["market"], "pnl_inr": worst["pnl_inr"]}}
        stats["summary"] = summary(stats)
        out.append(stats)
    return sorted(out, key=lambda s: (s["week"], s["account"]), reverse=True)


def _inr(x: float) -> str:
    return f"{'-' if x < 0 else ''}₹{abs(x):,.0f}"


def summary(s: dict) -> str:
    parts = [f"{s['trades']} trade{'s' if s['trades'] != 1 else ''}, {s['wins']} winner{'s' if s['wins'] != 1 else ''} "
             f"({s['win_rate_pct']:.0f}%), net {_inr(s['pnl_inr'])}."]
    if s["profit_factor"] is not None:
        parts.append(f"Profit factor {s['profit_factor']:.2f}" + (f", average {s['avg_r']:+.2f}R." if s["avg_r"] is not None else "."))
    if s["mistakes"]:
        top, n = next(iter(s["mistakes"].items()))
        parts.append(f"Most frequent mistake: {top.replace('_', ' ')} ({n}x, those trades netted {_inr(s['mistake_pnl_inr'][top])}).")
    else:
        parts.append("No mistake tags this week.")
    parts.append(f"Best {s['best']['market']} {_inr(s['best']['pnl_inr'])}; worst {s['worst']['market']} {_inr(s['worst']['pnl_inr'])}.")
    return " ".join(parts)
