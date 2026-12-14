"""Traceability, guardrails and execution controls: audit chain, verified math, guardrails and the
economic calendar, Co-pilot trade cards, votes, the journal, correlations and model routing.

Run:  DATA_SOURCE=demo python -m pytest -q tests/test_controls.py
"""
import asyncio
import json
import os
import tempfile
import time

os.environ.setdefault("DATA_SOURCE", "demo")
os.environ.setdefault("NAVTARK_DATA_DIR", tempfile.mkdtemp())

import pytest  # noqa: E402

from backend import audit, finmath, guardrails, llm  # noqa: E402
from backend.econ_calendar import CALENDAR, EconCalendar, parse_feed  # noqa: E402


class Stub(llm.LLM):
    """The real LLM wrapper (routing, audit, cache) with the Claude call replaced: always wants to buy,
    with a strong score so RISK approves, and tries to set a size and a stop it is not allowed to set."""

    def __init__(self):
        super().__init__("offline")
        self.provider = "anthropic"

    async def _anthropic(self, system, prompt, schema, max_tokens, model=None, tier="deep"):
        props = schema["properties"]
        usage = {"input_tokens": 1000, "output_tokens": 100, "model": model, "stop_reason": "end_turn"}
        if "action" in props:
            return {"action": "buy", "conviction": 0.9, "rationale": "stub", "say": "Buying.", "minority_report": "BEAR: risk",
                    "qty": 999, "stop": 1.0}, usage
        out = {"score": 0.9, "confidence": 0.9, "say": "stub view", "evidence": ["fact"]}
        if "claim" in props:
            out.update(claim="stub claim", changed=False, because="")
        return out, usage


@pytest.fixture
def desk(monkeypatch):
    from backend.broker import BROKER
    from backend.desk import DESKS
    monkeypatch.setattr(llm, "AGENT_LLM", Stub())
    monkeypatch.setattr(llm, "COS_LLM", Stub())
    d = DESKS["hybrid"]
    saved = json.loads(json.dumps(d.settings))
    d.settings.update(pace=0, entry_threshold=0.05, mode="autonomous",
                      guardrails={**guardrails.DEFAULTS, "event_action": "off", "correlation_limit": 0})
    BROKER.reset("hybrid")
    d.decisions.clear()
    yield d
    d.settings.clear()
    d.settings.update(saved)
    BROKER.reset("hybrid")


# ---------------------------------------------------------------- audit log
def test_audit_chain_detects_edits_and_deletions(tmp_path):
    log = audit.AuditLog(tmp_path / "a.jsonl")
    for i in range(5):
        log.write("node", "TEST", {"i": i}, cycle="c1", desk="hybrid")
    assert log.verify() == {"ok": True, "entries": 5, "head": log.head, "file": str(log.path)}
    # reopening continues the chain
    log2 = audit.AuditLog(tmp_path / "a.jsonl")
    log2.write("node", "TEST", {"i": 5})
    assert log2.verify()["ok"] and log2.seq == 6
    lines = log2.path.read_text().splitlines()
    # edit one value
    bad = json.loads(lines[2])
    bad["data"]["i"] = 99
    edited = lines[:2] + [json.dumps(bad)] + lines[3:]
    log2.path.write_text("\n".join(edited) + "\n")
    v = audit.AuditLog(tmp_path / "a.jsonl").verify()
    assert not v["ok"] and v["broken_at"] == 3 and "edited" in v["reason"]
    # delete one line
    log2.path.write_text("\n".join(lines[:2] + lines[3:]) + "\n")
    v = audit.AuditLog(tmp_path / "a.jsonl").verify()
    assert not v["ok"] and v["broken_at"] == 4 and "removed" in v["reason"]


# ---------------------------------------------------------------- verified math
def test_finmath_numbers():
    assert finmath.stop_price(100, 1, 2, 2) == 96
    assert finmath.stop_price(100, -1, 2, 2) == 104
    assert finmath.take_profit_price(100, 96, 2) == 108
    assert finmath.take_profit_price(100, 104, 2) == 92
    assert finmath.position_size(10_000, 100, 96, 1.0, 1) == 2500
    assert finmath.position_size(10_000, 100, 96, 1.0, 7) == 2499       # rounded down to the lot step
    assert finmath.margin_required(100, 50, 2.0, 5) == 2000
    assert finmath.qty_for_margin(2000, 50, 2.0, 5, 1) == 100
    assert finmath.pip_value(10_000, "USD", 90.0) == pytest.approx(90.0)
    assert finmath.pip_value(10_000, "JPY", 0.6) == pytest.approx(60.0)
    assert finmath.widen_stop(100, 96, 1.5) == 94
    assert finmath.pnl_inr(-10, 100, 90, 1.0) == 100
    with pytest.raises(ValueError):
        finmath.stop_price(100, 0, 2)
    with pytest.raises(ValueError):
        finmath.position_size(1000, 100, 100, 1)


def test_finmath_calls_are_audited():
    before = audit.LOG.seq
    finmath.stop_price(250, 1, 5, 2)
    e = audit.LOG.query(kind="tool_call", limit=1)[0]
    assert e["seq"] > before and e["data"]["tool"] == "stop_price"
    assert e["data"]["inputs"] == {"entry": 250, "direction": 1, "atr": 5, "atr_multiple": 2}
    assert e["data"]["output"] == 240 and e["data"]["code"] == finmath.stop_price.fingerprint


def test_llm_cannot_set_size_or_stop():
    out = finmath.guard_llm_output("COS", {"action": "buy", "qty": 5, "stop_loss": 1.0, "say": "x"})
    assert out == {"action": "buy", "say": "x"}
    e = audit.LOG.query(kind="guardrail", actor="COS", limit=1)[0]
    assert e["data"]["dropped"] == {"qty": 5, "stop_loss": 1.0}


# ---------------------------------------------------------------- routing
def test_routing_sends_cos_to_the_reasoning_model():
    assert llm.route("TECH") == ("fast", llm.config.ROUTE_FAST_MODEL)
    assert llm.route("BULL")[0] == "fast"
    assert llm.route("COS") == ("deep", llm.config.ANTHROPIC_MODEL)
    assert llm.cost_usd("claude-haiku-5-5", 1_000_000, 0) == pytest.approx(0.10)


# ---------------------------------------------------------------- guardrails and calendar
def test_guardrails_block_outside_rules():
    st = {"markets": ["GOLD", "RELIANCE"], "daily_loss_limit": 1000,
          "guardrails": {"allowed_markets": ["GOLD"], "session_ist": {"start": "09:15", "end": "15:30"},
                         "max_trades_per_day": 1, "event_action": "off"}}
    acct = {"today_pnl": 0, "positions": []}
    assert not guardrails.check_entry(st, "RELIANCE", acct, []).allowed
    mon_noon_ist = 1797229800          # Mon 14 Dec 2026 12:00 IST
    assert guardrails.check_entry(st, "GOLD", acct, [], now=mon_noon_ist).allowed
    r = guardrails.check_entry(st, "GOLD", acct, [], now=mon_noon_ist + 6 * 3600)     # 18:00 IST
    assert not r.allowed and "IST" in r.reason
    r = guardrails.check_entry(st, "GOLD", {"today_pnl": -5000, "positions": []}, [], now=mon_noon_ist)
    assert not r.allowed and "limit" in r.reason
    trades = [{"time": mon_noon_ist - 60, "outcome": {"type": "trade"}}]
    assert not guardrails.check_entry(st, "GOLD", acct, trades, now=mon_noon_ist).allowed


def test_calendar_pauses_or_widens_around_a_release():
    t = time.time() + 600
    CALENDAR.extra = [{"time": int(t), "title": "Test CPI", "currency": "USD", "kind": "inflation", "impact": "high",
                       "source": "test", "origin": "test", "before_min": 30, "after_min": 30}]
    try:
        st = {"markets": ["USDINR", "RELIANCE"], "daily_loss_limit": 0, "guardrails": {"event_action": "pause"}}
        acct = {"today_pnl": 0, "positions": []}
        r = guardrails.check_entry(st, "USDINR", acct, [])
        assert not r.allowed and "Test CPI" in r.reason
        assert guardrails.check_entry(st, "RELIANCE", acct, []).allowed       # a USD release does not move RELIANCE
        st["guardrails"]["event_action"] = "widen"
        r = guardrails.check_entry(st, "USDINR", acct, [])
        assert r.allowed and r.stop_widen == 1.5 and r.size_mult == 0.5
    finally:
        CALENDAR.extra = []


def test_calendar_feed_parsing_and_merge():
    rows = [{"title": "CPI m/m", "country": "USD", "date": "2027-01-13T08:30:00-05:00", "impact": "High", "forecast": "0.3%"},
            {"title": "Retail Sales", "country": "USD", "date": "2027-01-14T08:30:00-05:00", "impact": "Medium"}]
    evs = parse_feed(rows)
    assert len(evs) == 1 and evs[0]["kind"] == "inflation" and evs[0]["time"] == 1799847000
    cal = EconCalendar(fetch=lambda url: rows)
    cal.refresh(force=True)
    jan13 = [e for e in cal.events(1799840000, 1799850000) if e["kind"] == "inflation"]
    assert len(jan13) == 1 and jan13[0]["origin"] == "feed"         # the feed replaces the built-in row
    down = EconCalendar(fetch=lambda url: (_ for _ in ()).throw(OSError("offline")))
    down.refresh(force=True)
    assert down.feed_error and any(e["title"] == "FOMC rate decision" for e in down.events())


# ---------------------------------------------------------------- desk: audit trail, votes, co-pilot, journal
def test_autonomous_cycle_is_fully_traced(desk):
    rec = asyncio.run(desk.run_cycle("GOLD", "test"))
    assert rec["outcome"]["type"] == "trade", rec["outcome"]
    rows = audit.LOG.for_cycle(rec["cycle"])
    kinds = {r["kind"] for r in rows}
    assert {"cycle", "node", "llm_call", "tool_call", "guardrail", "broker"} <= kinds
    nodes = [r["data"]["node"] for r in rows if r["kind"] == "node"]
    assert nodes[0] == "frame" and nodes[-1] == "record" and "exec" in nodes
    calls = [r["data"] for r in rows if r["kind"] == "llm_call"]
    assert {c["tier"] for c in calls} == {"fast", "deep"}
    assert all(c["model"] == llm.config.ANTHROPIC_MODEL for c in calls if c["agent"] == "COS")
    assert any(c["model"] == llm.config.ROUTE_FAST_MODEL and c["agent"] == "TECH" for c in calls)
    assert {"stop_price", "position_size"} <= {r["data"]["tool"] for r in rows if r["kind"] == "tool_call"}
    assert any(r["kind"] == "guardrail" and r["actor"] == "COS" and "qty" in r["data"]["dropped"] for r in rows)
    assert audit.LOG.verify()["ok"]
    v = rec["votes"]
    assert v["final"] == "BUY" and v["tally"]["BUY"] == len(v["rows"]) and v["agreement"] == 1.0
    assert {r["agent"] for r in v["rows"]} == {"FUND", "TECH", "NEWS", "QUANT", "BULL", "BEAR"}


def test_copilot_card_then_one_click(desk):
    from backend.broker import BROKER
    from backend.journal import ENTRIES, sync
    desk.settings["mode"] = "copilot"
    rec = asyncio.run(desk.run_cycle("GOLD", "test"))
    assert rec["outcome"]["type"] == "card" and "copilot" in rec["path"]
    assert BROKER.snapshot("hybrid")["positions"] == []               # nothing sent before the click
    card = desk.open_cards()[0]
    assert card["stop"] and card["qty"] > 0 and card["thesis"]["votes"]["final"] == "BUY"
    out = desk.execute_card(card["id"])
    assert out["card"]["status"] == "executed"
    pos = BROKER.snapshot("hybrid")["positions"][0]
    assert pos["thesis"]["card"] == card["id"] and pos["ref"] == rec["id"]
    with pytest.raises(ValueError):
        desk.execute_card(card["id"])                                  # a card fills once
    assert any(r["data"].get("event") == "card_executed" for r in audit.LOG.for_cycle(rec["cycle"]))
    # close it and let the journal review it
    BROKER.close_position("hybrid", pos["id"], "manual")
    new = [e for e in sync(BROKER.accounts) if e["account"] == "hybrid"]
    assert new and new[0]["thesis"]["card"] == card["id"] and new[0]["thesis"]["planned_stop"] == card["stop"]
    assert new[0]["id"] in ENTRIES


def test_card_refused_when_guardrail_changes(desk):
    desk.settings["mode"] = "copilot"
    asyncio.run(desk.run_cycle("GOLD", "test"))
    card = desk.open_cards()[0]
    desk.settings["guardrails"] = {**desk.settings["guardrails"], "allowed_markets": ["RELIANCE"]}
    with pytest.raises(ValueError, match="allowed"):
        desk.execute_card(card["id"])
    assert desk.card(card["id"])["status"] == "pending"
    desk.dismiss_card(card["id"], reason="test")
    assert desk.card(card["id"])["status"] == "dismissed"


def test_journal_tags():
    from backend.journal import review, weekly  # noqa: F401
    t0 = 1797229800
    loss = {"market": "GOLD", "side": "long", "qty": 1, "entry": 100.0, "exit": 90.0, "opened_at": t0, "closed_at": t0 + 600,
            "pnl_inr": -10.0, "reason": "stop", "thesis": {"stop": 96.0, "price": 100.0, "conviction": 0.2}}
    again = {**loss, "opened_at": t0 + 1200, "closed_at": t0 + 1800, "exit": 101.0, "pnl_inr": 1.0, "reason": "manual",
             "thesis": {"stop": 96.0, "price": 99.0, "conviction": 0.8}}
    e1 = review("manual", loss, [loss, again])
    tags1 = {t["tag"] for t in e1["tags"]}
    assert {"stop_slippage", "low_conviction"} <= tags1 and e1["r_multiple"] == pytest.approx(-2.5)
    e2 = review("manual", again, [loss, again])
    tags2 = {t["tag"] for t in e2["tags"]}
    assert {"overtrading", "news_slippage", "early_exit"} <= tags2       # revenge re-entry, 101 bps worse fill, closed < 1R


# ---------------------------------------------------------------- correlation
def test_correlation_engine():
    from backend import correlation
    p = correlation.pair("GOLD", "SILVER", "1d", 20)
    assert p["bars"] > 100 and -1 <= p["latest"] <= 1 and len(p["series"]) > 50
    m = correlation.matrix(["GOLD", "SILVER", "USDINR"], "1d", 60)
    assert m["values"][0][0] == pytest.approx(1.0) and m["values"][0][1] == m["values"][1][0]
    pos = [{"market": "GOLD", "qty": 1}]
    hit = correlation.exposure_check("GOLD", 1, pos)
    assert hit is None                                                  # the same market is not "another" bet


# ---------------------------------------------------------------- API
def test_api():
    from fastapi.testclient import TestClient
    from backend.main import app
    c = TestClient(app)
    assert c.get("/api/audit/verify").json()["ok"]
    assert c.post("/api/math/stop_price", json={"entry": 100, "direction": 1, "atr": 2}).json()["result"] == 96
    assert c.post("/api/math/nope", json={}).status_code == 404
    assert c.get("/api/calendar?days=120").json()["events"]
    assert c.get("/api/routing").json()["routes"][-1]["agent"] == "COS"
    assert c.get("/api/correlation/pairs").json()["pairs"]
    assert c.post("/api/desk/hybrid/settings", json={"mode": "sideways"}).status_code == 400
    r = c.post("/api/desk/algo/settings", json={"guardrails": {"max_trades_per_day": 3}}).json()
    assert r["settings"]["guardrails"]["max_trades_per_day"] == 3 and "event_action" in r["settings"]["guardrails"]
    assert c.get("/api/audit?kind=settings&limit=1").json()["entries"][0]["data"]["after"]["guardrails"]


# ---------------------------------------------------------------- knowledge base
def test_knowledge_base_retrieval(tmp_path):
    from backend.knowledge import Knowledge, evidence_for
    from backend.markets import get
    kb = Knowledge(added=tmp_path / "added.json")
    assert kb.summary()["by_kind"]["playbook"] >= 5 and kb.summary()["by_kind"]["policy"] >= 3
    top = kb.search("RBI repo rate decision banks", 2)
    assert top and "RBI" in top[0]["title"]
    assert kb.search("FOMC press conference", 1)[0]["title"].startswith("FOMC")
    p = kb.add("Reliance Q2 results", "Reliance reported refining margins improved and retail grew; filing excerpt.", "filing", "https://example.org/r")
    assert kb.search("Reliance refining margins", 1)[0]["id"] == p["id"]
    assert kb.delete(p["id"]) and not kb.delete("nope")
    ev = evidence_for(get("USDINR"), [{"title": "US CPI"}])
    assert ev and all({"id", "source", "score"} <= set(e) for e in ev)


def test_decision_records_its_evidence(desk):
    rec = asyncio.run(desk.run_cycle("USDINR", "test"))
    assert rec["knowledge"] and all(k["source"] for k in rec["knowledge"])
    rows = audit.LOG.for_cycle(rec["cycle"])
    assert any(r["kind"] == "tool_call" and r["data"]["tool"] == "retrieve" for r in rows)
    cos_prompt = next(r["data"]["prompt"] for r in rows if r["kind"] == "llm_call" and r["data"]["agent"] == "COS")
    assert '"knowledge"' in cos_prompt


def test_new_card_supersedes_waiting_one(desk):
    desk.settings["mode"] = "copilot"
    asyncio.run(desk.run_cycle("GOLD", "test"))
    first = desk.open_cards()[0]["id"]
    asyncio.run(desk.run_cycle("GOLD", "test"))
    assert len([c for c in desk.open_cards() if c["market"] == "GOLD"]) == 1
    assert desk.card(first)["status"] == "superseded"
