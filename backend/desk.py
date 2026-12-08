"""The trading desk: runs the agents for each market on every closed bar and streams what they
say to the UI.

Hybrid desk (per bar, per market)
  1. FUND, TECH, NEWS analyse point-in-time data; QUANT runs the strategy set.
  2. BULL and BEAR write independent openings, then cross-examine each other.
  3. After each cross-examination COS runs the commutator check from the Agentic Debate
     Orchestration lecture: from the same state, branch A runs one more round then synthesises
     (P then Q); branch B synthesises an interim consensus, shows it, then runs one more round
     (Q then P). delta = |A - B|. Small delta: the order no longer matters, so consolidate.
     Large delta: expand (another round), up to a cap; at the cap the answer is marked unsettled
     and sized down. Evidence share separates genuine convergence from conformity.
  4. COS blends debate, analysts and algorithms (weights theta) into one score and a call.
  5. RISK sizes the trade or vetoes it. 6. EXEC fills it in TWAP slices on the paper account.

Algorithmic desk: QUANT -> COS (algorithms only) -> RISK -> EXEC, no LLM agents.

The procedure above is a LangGraph state graph, built in graph.py. This module owns what surrounds
it: the desk's settings and saved decisions, the speech bubbles and status lights streamed to the
UI, the queue of markets to decide on, and the loop that watches for new bars.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque


from . import agents, config, graph, tracing
from .broker import BROKER
from .feed import FEED
from .graph import json_safe as _json_safe
from .markets import BY_ID, get

log = logging.getLogger(__name__)
KEEP_CYCLES = 30

DEFAULT_SETTINGS = {
    "markets": ["RELIANCE", "HDFCBANK", "GOLD", "CRUDEOIL", "USDINR", "NIFTY50"],
    "timeframe": "1h",
    "strategies": ["tsmom", "reversal", "breakout"],
    "risk_per_trade": 1.0,           # % of equity at risk per trade
    "max_open": 4,
    "daily_loss_limit": 20000.0,     # INR
    "leverage": {"equities": 1, "commodities": 5, "forex": 10},
    "stop_atr": 2.0,
    "take_profit_r": 2.0,
    "entry_threshold": 0.20,         # |blended score| needed to open
    "exit_threshold": 0.10,          # opposite score that closes an open position
    "weights": {"llm": 0.5, "algo": 0.5},
    "delta_threshold": 0.03,
    "max_rounds": 3,
    "twap_slices": 3,
    "pace": 1.0,                     # speech-bubble pacing (0 = instant)
}


class Bus:
    """Live events for the UI. WebSocket clients subscribe; clients that cannot hold a socket open
    (the Streamlit build) poll `since` with the number of the last event they saw."""

    def __init__(self) -> None:
        self.subs: set[asyncio.Queue] = set()
        self.seq = 0
        self.recent: deque = deque(maxlen=400)       # (number, event)

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        self.subs.add(q)
        return q

    def unsubscribe(self, q) -> None:
        self.subs.discard(q)

    def since(self, n: int) -> dict:
        """Events after number n. A first call (n <= 0) or one that fell too far behind just gets the
        current number. Of several price updates only the newest is kept."""
        if n <= 0 or (self.recent and n < self.recent[0][0] - 1):
            return {"seq": self.seq, "events": []}
        evs = [e for i, e in list(self.recent) if i > n]
        last_ticks = max((i for i, e in enumerate(evs) if e.get("type") == "ticks"), default=-1)
        return {"seq": self.seq, "events": [e for i, e in enumerate(evs) if e.get("type") != "ticks" or i == last_ticks]}

    def publish(self, ev: dict) -> None:
        self.seq += 1
        self.recent.append((self.seq, ev))
        for q in list(self.subs):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                pass


BUS = Bus()


class Desk:
    def __init__(self, name: str):
        self.name = name                 # "hybrid" or "algo"
        self.file = config.DATA_DIR / f"desk_{name}.json"
        saved = {}
        if self.file.exists():
            try:
                saved = json.loads(self.file.read_text())
            except Exception:
                saved = {}
        self.settings = {**DEFAULT_SETTINGS, **saved.get("settings", {})}
        known = [m for m in self.settings.get("markets", []) if m in BY_ID]   # markets can change between versions
        self.settings["markets"] = known or list(DEFAULT_SETTINGS["markets"])
        self.status = "paused"
        self.status_note = "Press Start to run the desk"
        self.last_bar: dict[str, int] = {}
        self.decisions: deque = deque(saved.get("decisions", []), maxlen=100)
        self.transcript: deque = deque(maxlen=400)
        self.agent_state: dict[str, dict] = {a["id"]: {"state": "idle", "value": "", "detail": ""} for a in agents.ROSTER}
        self.queue: asyncio.Queue | None = None
        self.busy_market: str | None = None
        self.cycles = saved.get("cycles", 0)
        self._work: dict[str, dict] = {}        # bars and other heavy objects of the cycle in progress
        self.threads: list[str] = []            # checkpoint ids of the latest cycles
        self.graph = graph.build(self)          # the decision cycle as a LangGraph state graph

    # ------------------------------------------------------------------ state
    def save(self) -> None:
        self.file.write_text(json.dumps(_json_safe({"settings": self.settings, "decisions": list(self.decisions)[-50:],
                                                    "cycles": self.cycles})))

    def public(self) -> dict:
        return {"name": self.name, "status": self.status, "status_note": self.status_note, "settings": self.settings,
                "agents": [{**a, **self.agent_state[a["id"]], "active": self.name == "hybrid" or a["id"] in ("QUANT", "COS", "RISK", "EXEC")}
                           for a in agents.ROSTER],
                "decisions": list(self.decisions)[-30:][::-1], "transcript": list(self.transcript)[-80:],
                "busy_market": self.busy_market, "cycles": self.cycles,
                "brains": {"agents": agents._brain(False), "cos": agents._brain(True)}}

    def emit(self, ev: dict) -> None:
        ev = _json_safe({"desk": self.name, "ts": time.time(), **ev})
        if ev["type"] == "speech":
            self.transcript.append(ev)
        BUS.publish(ev)

    def state(self, agent: str, state: str, value: str = "", detail: str = "") -> None:
        self.agent_state[agent] = {"state": state, "value": value, "detail": detail}
        self.emit({"type": "agent_state", "agent": agent, "state": state, "value": value, "detail": detail})

    async def say(self, agent: str, text: str, to: str | None = None, kind: str = "talk", market: str | None = None) -> None:
        self.emit({"type": "speech", "agent": agent, "to": to, "text": text, "kind": kind, "market": market or self.busy_market})
        pace = float(self.settings.get("pace", 1.0))
        if pace > 0:
            await asyncio.sleep(pace * min(4.5, max(1.4, len(text) / 28)))

    # ------------------------------------------------------------------ cycle
    async def run_cycle(self, market_id: str, trigger: str = "bar") -> dict | None:
        """One decision on one market: run the desk's LangGraph graph (see graph.py) from frame to record."""
        m = get(market_id)
        self.busy_market = market_id
        self.emit({"type": "cycle_start", "market": market_id, "trigger": trigger})
        thread = f"{self.name}-{market_id}-{time.time_ns()}"
        try:
            out = await self.graph.ainvoke({"market": market_id, "tf": self.settings["timeframe"], "trigger": trigger},
                                           tracing.run_config(self.name, "Hybrid desk" if self.name == "hybrid" else "Algorithmic desk",
                                                              market_id, self.settings["timeframe"], trigger, thread))
            self.threads.append(thread)
            while len(self.threads) > KEEP_CYCLES:          # checkpoints are kept for the latest cycles only
                self.graph.checkpointer.delete_thread(self.threads.pop(0))
            return out.get("record")
        except Exception as e:
            log.exception("cycle failed")
            await self.say("COS", f"Cycle on {m.name} failed: {e}", kind="error")
            return None
        finally:
            self.busy_market = None
            self._work.pop(market_id, None)
            for a in self.agent_state:
                if self.agent_state[a]["state"] == "working":
                    self.state(a, "idle")
            self.emit({"type": "cycle_end", "market": market_id})
            self.emit({"type": "account", "account": await asyncio.to_thread(BROKER.snapshot, self.name)})

    async def flow(self) -> dict:
        """The desk's graph and the step-by-step checkpoints of its latest cycle."""
        last = self.threads[-1] if self.threads else None
        return {"engine": "LangGraph", "tracing": tracing.status(), "mermaid": graph.mermaid(self.graph), "nodes": [n for n in self.graph.get_graph().nodes if not n.startswith("__")],
                "last_cycle": {"thread": last, "steps": await graph.steps(self.graph, last)} if last else None}

    # ------------------------------------------------------------------ loop
    async def worker(self) -> None:
        self.queue = asyncio.Queue()
        while True:
            market_id, trigger = await self.queue.get()
            try:
                await self.run_cycle(market_id, trigger)
            except Exception:
                log.exception("worker")

    def enqueue(self, market_id: str, trigger: str) -> None:
        if self.queue is not None:
            self.queue.put_nowait((market_id, trigger))

    async def check_new_bars(self) -> None:
        if self.status != "running":
            return
        tf = self.settings["timeframe"]
        for mid in self.settings["markets"]:
            try:
                df, _ = await asyncio.to_thread(FEED.candles, mid, tf)
            except Exception:
                continue
            closed = int(df["time"].iloc[-2]) if len(df) > 1 else 0
            prev = self.last_bar.get(mid)
            self.last_bar[mid] = closed
            if prev is not None and closed > prev:
                self.enqueue(mid, "bar")


DESKS = {"hybrid": Desk("hybrid"), "algo": Desk("algo")}


async def runner() -> None:
    """Background loop: price ticks, stop/target triggers, new-bar detection for both desks."""
    for d in DESKS.values():
        asyncio.create_task(d.worker())
    while True:
        try:
            mids = sorted({m for d in DESKS.values() for m in d.settings["markets"]} | {"USDINR"})
            quotes = []
            for mid in mids:
                try:
                    quotes.append(await asyncio.to_thread(FEED.quote, mid))
                except Exception:
                    pass
            BUS.publish(_json_safe({"type": "ticks", "quotes": quotes}))
            events = await asyncio.to_thread(BROKER.check_triggers)
            for ev in events:
                desk = DESKS.get(ev["account"])
                if desk and ev["type"] in ("stop", "take_profit"):
                    await desk.say("RISK" if ev["type"] == "stop" else "EXEC",
                                   f"{'Stop-loss' if ev['type'] == 'stop' else 'Take-profit'} hit on {ev['market']} at "
                                   f"{ev['price']:,.4g}; P&L ₹{ev['pnl_inr']:,.0f}.", kind="exec", market=ev["market"])
                BUS.publish(_json_safe({"type": "broker_event", **ev}))
            await asyncio.to_thread(BROKER.record_equity)
            for d in DESKS.values():
                await d.check_new_bars()
        except Exception:
            log.exception("runner loop")
        await asyncio.sleep(config.POLL_SECONDS)
