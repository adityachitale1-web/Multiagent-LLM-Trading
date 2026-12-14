"""API for traceability, guardrails and execution controls (mounted by main.py).

    GET  /api/audit                       newest audit entries (filters: kind, cycle, desk, actor)
    GET  /api/audit/verify                walk the hash chain and say whether the log is intact
    GET  /api/audit/stats                 counts by kind, model calls and their cost by route
    GET  /api/audit/cycle/{cycle}         every prompt, tool call, node state and fill of one decision
    GET  /api/audit/decision/{desk}/{id}  the same, found from a decision id
    GET  /api/math                        the verified math tools
    POST /api/math/{name}                 run one (logged as a tool call)
    GET  /api/calendar                    high-impact economic events and the windows the desks respect
    GET  /api/correlation/pairs           rolling correlations of the macro pairs
    GET  /api/correlation/matrix          correlation matrix for a set of markets
    GET  /api/correlation/{a}/{b}         one pair
    GET  /api/desk/{name}/votes           how every agent voted on the latest decisions vs the consensus
    GET  /api/desk/{name}/cards           Co-pilot trade cards
    POST /api/desk/{name}/cards/{id}/execute   one click: re-check, then send to the paper broker
    POST /api/desk/{name}/cards/{id}/dismiss
    GET  /api/journal                     reviewed closed trades (?account=)
    GET  /api/journal/weekly              weekly reviews
    GET  /api/routing                     which agent goes to which model, and why
"""
from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException

from . import audit, config, correlation, finmath, journal, llm
from .broker import BROKER
from .desk import DESKS
from .econ_calendar import CALENDAR

router = APIRouter()


def _desk(name: str):
    d = DESKS.get(name)
    if not d:
        raise HTTPException(404, f"no desk {name!r}")
    return d


# ------------------------------------------------------------------ audit
@router.get("/api/audit")
def audit_list(kind: str | None = None, cycle: str | None = None, desk: str | None = None, actor: str | None = None,
               limit: int = 200, before: int | None = None):
    return {"entries": audit.LOG.query(kind, cycle, desk, actor, max(1, min(limit, 2000)), before), "head": audit.LOG.head,
            "seq": audit.LOG.seq}


@router.get("/api/audit/verify")
def audit_verify():
    return audit.LOG.verify()


@router.get("/api/audit/stats")
def audit_stats():
    return audit.LOG.stats()


@router.get("/api/audit/cycle/{cycle}")
def audit_cycle(cycle: str):
    rows = audit.LOG.for_cycle(cycle)
    if not rows:
        raise HTTPException(404, "no audit entries for that cycle")
    return {"cycle": cycle, "entries": rows, "summary": _cycle_summary(rows)}


@router.get("/api/audit/decision/{name}/{decision_id}")
def audit_decision(name: str, decision_id: str):
    d = _desk(name)
    rec = next((r for r in d.decisions if r.get("id") == decision_id), None)
    if not rec or not rec.get("cycle"):
        raise HTTPException(404, "decision not found, or made before the audit log existed")
    return audit_cycle(rec["cycle"])


def _cycle_summary(rows: list[dict]) -> dict:
    llm_rows = [r for r in rows if r["kind"] == "llm_call"]
    return {"entries": len(rows), "nodes": [r["data"].get("node") for r in rows if r["kind"] == "node"],
            "llm_calls": len(llm_rows), "llm_cost_usd": round(sum(r["data"].get("cost_usd") or 0 for r in llm_rows), 6),
            "models": sorted({r["data"].get("model") for r in llm_rows if r["data"].get("model")}),
            "tool_calls": [r["data"].get("tool") for r in rows if r["kind"] == "tool_call"],
            "guardrails": sum(1 for r in rows if r["kind"] == "guardrail"),
            "broker": sum(1 for r in rows if r["kind"] == "broker"),
            "first_seq": rows[0]["seq"], "last_seq": rows[-1]["seq"]}


# ------------------------------------------------------------------ verified math
@router.get("/api/math")
def math_tools():
    return {"tools": finmath.catalogue(), "rule": "Language models never compute sizes, pip values, margins or "
            "stop prices; they call these functions, and every call is in the audit log."}


@router.post("/api/math/{name}")
def math_call(name: str, body: dict):
    try:
        return finmath.call(name, body)
    except KeyError:
        raise HTTPException(404, f"no verified tool {name!r}")
    except (TypeError, ValueError) as e:
        raise HTTPException(400, str(e))


# ------------------------------------------------------------------ calendar
@router.get("/api/calendar")
def calendar(days: int = 30, past_days: int = 2):
    now = time.time()
    CALENDAR.refresh()
    evs = CALENDAR.events(now - past_days * 86400, now + days * 86400)
    return {"events": [{**e, "active": e["time"] - e["before_min"] * 60 <= now <= e["time"] + e["after_min"] * 60} for e in evs],
            "status": CALENDAR.status(), "now": now}


# ------------------------------------------------------------------ correlation
@router.get("/api/correlation/pairs")
def corr_pairs(tf: str = "1d", window: int = 20):
    return correlation.macro_pairs(tf, max(5, min(window, 250)))


@router.get("/api/correlation/matrix")
def corr_matrix(markets: str = "", tf: str = "1d", window: int = 60):
    ids = [m for m in markets.split(",") if m] or sorted({m for d in DESKS.values() for m in d.settings["markets"]})
    return correlation.matrix(ids, tf, max(10, min(window, 500)))


@router.get("/api/correlation/{a}/{b}")
def corr_pair(a: str, b: str, tf: str = "1d", window: int = 20):
    try:
        return correlation.pair(a, b, tf, max(5, min(window, 250)))
    except KeyError as e:
        raise HTTPException(404, str(e))


# ------------------------------------------------------------------ votes and cards
@router.get("/api/desk/{name}/votes")
def desk_votes(name: str, limit: int = 20):
    d = _desk(name)
    return {"decisions": [{"id": r["id"], "market": r["market"], "time": r["time"], "action": r["action"],
                           "outcome": (r.get("outcome") or {}).get("type"), "votes": r.get("votes"),
                           "knowledge": r.get("knowledge", []), "citations": r.get("citations", [])}
                          for r in list(d.decisions)[::-1][:limit] if r.get("votes")]}


@router.get("/api/desk/{name}/cards")
def desk_cards(name: str):
    d = _desk(name)
    return {"mode": d.settings.get("mode", "autonomous"), "open": d.open_cards(), "closed": d.cards_closed(30)}


@router.post("/api/desk/{name}/cards/{cid}/execute")
def card_execute(name: str, cid: str):
    d = _desk(name)
    try:
        return d.execute_card(cid)
    except KeyError:
        raise HTTPException(404, "no such card")
    except ValueError as e:
        raise HTTPException(409, str(e))


@router.post("/api/desk/{name}/cards/{cid}/dismiss")
def card_dismiss(name: str, cid: str, body: dict | None = None):
    d = _desk(name)
    try:
        return d.dismiss_card(cid, reason=(body or {}).get("reason", ""))
    except KeyError:
        raise HTTPException(404, "no such card")


# ------------------------------------------------------------------ journal
@router.get("/api/journal")
def journal_list(account: str | None = None, limit: int = 100):
    journal.sync(BROKER.accounts, DESKS)
    return {"entries": journal.entries(account, limit)}


@router.get("/api/journal/weekly")
def journal_weekly(account: str | None = None):
    journal.sync(BROKER.accounts, DESKS)
    return {"weeks": journal.weekly(account)}


# ------------------------------------------------------------------ routing
@router.get("/api/routing")
def routing():
    agents = ["TECH", "NEWS", "FUND", "BULL", "BEAR", "COS"]
    rows = []
    for a in agents:
        client = llm.COS_LLM if a == "COS" else llm.AGENT_LLM
        tier, model = client.model_for(a)
        rows.append({"agent": a, "provider": client.provider, "tier": tier, "model": model,
                     "price_usd_per_mtok": config.MODEL_PRICES.get(model)})
    return {"routes": rows, "fast_model": config.ROUTE_FAST_MODEL, "deep_model": config.ANTHROPIC_MODEL,
            "deep_agents": sorted(config.ROUTE_DEEP_AGENTS),
            "why": "High-frequency monitoring and parsing (analysts, the debate) go to the fast, low-cost model; "
                   "final trade synthesis (COS) and macro synthesis go to the larger reasoning model.",
            "spend": audit.LOG.stats()}


# ------------------------------------------------------------------ knowledge base (RAG)
@router.get("/api/knowledge")
def kb_list():
    from .knowledge import KB
    return {**KB.summary(), "passages": [{k: v for k, v in p.items()} for p in KB.passages]}


@router.get("/api/knowledge/search")
def kb_search(q: str, k: int = 5, kind: str | None = None):
    from .knowledge import KB
    return {"query": q, "hits": KB.search(q, max(1, min(k, 20)), [kind] if kind else None)}


@router.post("/api/knowledge")
def kb_add(body: dict):
    from .knowledge import KB
    try:
        return KB.add(body.get("title", ""), body.get("text", ""), body.get("kind", "note"), body.get("source", ""))
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.delete("/api/knowledge/{pid}")
def kb_delete(pid: str):
    from .knowledge import KB
    if not KB.delete(pid):
        raise HTTPException(404, "only passages added in the app can be deleted here")
    return {"deleted": pid}
