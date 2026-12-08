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
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque

import numpy as np

from . import agents, config, indicators, risk
from .broker import BROKER, BrokerError
from .feed import FEED, TIMEFRAMES
from .fundamentals import get_fundamentals
from .markets import BY_ID, get
from .news import NEWS
from .store import STRATEGIES

log = logging.getLogger(__name__)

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
    def __init__(self) -> None:
        self.subs: set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=500)
        self.subs.add(q)
        return q

    def unsubscribe(self, q) -> None:
        self.subs.discard(q)

    def publish(self, ev: dict) -> None:
        for q in list(self.subs):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                pass


BUS = Bus()


def _json_safe(o):
    return json.loads(json.dumps(o, default=lambda x: float(x) if isinstance(x, (np.floating, np.integer)) else str(x)))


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
        m = get(market_id)
        tf = self.settings["timeframe"]
        self.busy_market = market_id
        self.emit({"type": "cycle_start", "market": market_id, "trigger": trigger})
        try:
            df_all, src = await asyncio.to_thread(FEED.candles, market_id, tf)
            df = df_all.iloc[:-1].reset_index(drop=True)   # decisions use CLOSED bars only
            if len(df) < 120:
                await self.say("COS", f"Not enough {tf} history for {m.name} yet ({len(df)} bars).", kind="decision")
                return None
            bar_time = int(df["time"].iloc[-1])
            snap = indicators.snapshot(df)
            price = float(df_all["close"].iloc[-1])
            acct = await asyncio.to_thread(BROKER.snapshot, self.name)
            position = next((p for p in acct["positions"] if p["market"] == market_id), None)
            hybrid = self.name == "hybrid"
            await self.say("COS", f"New {tf} bar on {m.name} at {price:,.{m.decimals}f}"
                                  f"{' (demo data)' if src == 'demo' else ''}. "
                           + ("Analysts, your reads please." if hybrid else "QUANT, run the strategies."),
                           to="ALL", kind="frame", market=market_id)

            # ---- QUANT
            self.state("QUANT", "working", "", "running strategies")
            qres = []
            for sid in self.settings["strategies"]:
                s = STRATEGIES.get(sid)
                if not s:
                    continue
                params = (s.last_backtest or {}).get("tuned_params", {}).get(f"{market_id}|{tf}")
                tgt = await asyncio.to_thread(s.target, df, params)
                row = {"id": s.id, "name": s.name, "target": float(tgt.iloc[-1])}
                if s.source != "default":          # the trader's own strategy: keep their words with the signal
                    row.update(yours=True, words=(s.user_text or s.description or "")[:300],
                               rules={k: getattr(s, k) for k in ("long_entry", "long_exit", "short_entry", "short_exit") if getattr(s, k)})
                qres.append(row)
            quant = agents.quant_view(qres)
            self.state("QUANT", "done", f"{quant.score:+.2f}", quant.say[:80])

            analysts, debate = [], {"score": 0.0, "delta": 0.0, "rounds": 0, "unsettled": False, "transcript": []}
            if hybrid:
                for a in ("FUND", "TECH", "NEWS"):
                    self.state(a, "working", "", "analysing")
                fund_in = await asyncio.to_thread(get_fundamentals, market_id)
                heads, _nsrc = await asyncio.to_thread(NEWS.headlines, market_id)
                tech, fund, sent = await asyncio.gather(
                    agents.technical(m, snap, tf), agents.fundamental(m, fund_in), agents.sentiment(m, heads, bar_time + TIMEFRAMES[tf]))
                analysts = [fund, tech, sent]
                for v in analysts:
                    self.state(v.agent, "done", f"{v.score:+.2f}", v.say[:80])
                    await self.say(v.agent, v.say, to="COS", kind="analysis")
                await self.say("QUANT", quant.say, to="COS", kind="analysis")
                debate = await self.debate(m, analysts + [quant])
            else:
                await self.say("QUANT", quant.say, to="COS", kind="analysis")

            # ---- COS
            self.state("COS", "working", "", "deciding")
            call = await agents.cos_decide(m, analysts, quant, debate, self.settings["weights"], position, self.name,
                                           trader=[r for r in qres if r.get("yours")])
            self.state("COS", "done", call["action"].upper(), call["say"][:80])
            await self.say("COS", call["say"], to="RISK", kind="decision")

            # ---- act
            outcome = await self.act(m, call, snap, price, position, acct)
            rec = {"id": f"{market_id}-{bar_time}-{self.name}", "market": market_id, "name": m.name, "tf": tf,
                   "bar_time": bar_time, "time": int(time.time()), "price": price, "source": src,
                   "action": call["action"], "score": call["score"], "conviction": call["conviction"],
                   "cos_say": call["say"], "minority_report": call.get("minority_report", ""),
                   "analysts": [v.to_dict() for v in analysts], "quant": quant.to_dict(), "strategies": qres,
                   "debate": {k: v for k, v in debate.items() if k != "transcript"}, "debate_transcript": debate["transcript"],
                   "outcome": outcome, "snapshot": snap,
                   "chart": [{"time": int(t), "open": o, "high": h, "low": lo, "close": c} for t, o, h, lo, c in
                             df_all[["time", "open", "high", "low", "close"]].tail(80).itertuples(index=False)]}
            rec = _json_safe(rec)
            self.decisions.append(rec)
            self.cycles += 1
            self.save()
            self.emit({"type": "decision", "decision": rec})
            return rec
        except Exception as e:
            log.exception("cycle failed")
            await self.say("COS", f"Cycle on {m.name} failed: {e}", kind="error")
            return None
        finally:
            self.busy_market = None
            for a in self.agent_state:
                if self.agent_state[a]["state"] == "working":
                    self.state(a, "idle")
            self.emit({"type": "cycle_end", "market": market_id})
            self.emit({"type": "account", "account": await asyncio.to_thread(BROKER.snapshot, self.name)})

    # ------------------------------------------------------------------ debate
    async def debate(self, m, views) -> dict:
        thr = float(self.settings["delta_threshold"])
        max_rounds = int(self.settings["max_rounds"])
        pool = agents.evidence_pool(views)
        transcript = []

        def log_view(v, rnd, phase):
            transcript.append({"round": rnd, "phase": phase, **v.to_dict()})

        self.state("BULL", "working", "", "opening"); self.state("BEAR", "working", "", "opening")
        await self.say("COS", "BULL, BEAR: independent openings, neither of you sees the other yet.", to="BULL", kind="frame")
        bull, bear = await asyncio.gather(agents.opening("BULL", m, pool), agents.opening("BEAR", m, pool))
        log_view(bull, 0, "opening"); log_view(bear, 0, "opening")
        await self.say("BULL", bull.say, to="BEAR", kind="debate")
        await self.say("BEAR", bear.say, to="BULL", kind="debate")
        delta, unsettled, final, diagnosis, ev_share = 1.0, False, agents.synthesize(bull, bear), "", 0.0
        rnd = 0
        for rnd in range(1, max_rounds + 1):
            # cross-examination
            b2, r2 = await asyncio.gather(agents.revise(bull, bear, m, pool), agents.revise(bear, bull, m, pool))
            bull, bear = b2, r2
            log_view(bull, rnd, "cross-exam"); log_view(bear, rnd, "cross-exam")
            await self.say("BULL", bull.say, to="BEAR", kind="debate")
            await self.say("BEAR", bear.say, to="BULL", kind="debate")
            self.state("BULL", "working", f"{bull.score:+.2f}", f"round {rnd}")
            self.state("BEAR", "working", f"{bear.score:+.2f}", f"round {rnd}")
            # commutator check
            interim = agents.synthesize(bull, bear)
            (bA, eA), (bB, eB) = await asyncio.gather(
                asyncio.gather(agents.revise(bull, bear, m, pool), agents.revise(bear, bull, m, pool)),
                asyncio.gather(agents.revise(bull, bear, m, pool, interim), agents.revise(bear, bull, m, pool, interim)))
            a, b = agents.synthesize(bA, eA), agents.synthesize(bB, eB)
            delta = abs(a - b)
            changes = [v for v in (bull, bear) if v.changed]
            ev_share = (sum(1 for v in changes if v.because and "consensus" not in v.because) / len(changes)) if changes else 1.0
            small = delta <= thr
            diagnosis = ("genuine convergence" if small and ev_share >= 0.5 else
                         "premature consensus" if small else
                         "genuine disagreement" if ev_share >= 0.5 else "conformity")
            transcript.append({"round": rnd, "phase": "commutator", "a": a, "b": b, "delta": delta,
                               "evidence_share": ev_share, "diagnosis": diagnosis})
            await self.say("COS", f"Commutator check: debate-then-synthesis gives {a:+.2f}, synthesis-then-debate "
                                  f"gives {b:+.2f}. δ = {delta:.3f} vs threshold {thr:.3f}; evidence share "
                                  f"{ev_share:.0%} → {diagnosis}.", to="ALL", kind="commutator")
            final = (a + b) / 2
            if small:
                await self.say("COS", "Order no longer changes the answer. Consolidating.", kind="frame")
                break
            if rnd == max_rounds:
                unsettled = True
                await self.say("COS", f"Round cap reached with δ still high. Answer is unsettled; I'll size it down "
                                      f"and keep the minority report.", kind="frame")
                break
            msg = ("Positions moved toward the interim view without new evidence. Withholding it and asking for "
                   "fresh arguments." if diagnosis == "conformity" else "Still order-dependent. One more round.")
            await self.say("COS", msg, to="ALL", kind="frame")
            bull, bear = bA, eA   # branch A is the debate that actually continues
        minority_side = bear if final > 0 else bull
        minority = f"{minority_side.agent}: {minority_side.claim}" if minority_side.claim else ""
        self.state("BULL", "done", f"{bull.score:+.2f}", bull.claim[:80])
        self.state("BEAR", "done", f"{bear.score:+.2f}", bear.claim[:80])
        return {"score": final, "delta": delta, "rounds": rnd, "unsettled": unsettled, "diagnosis": diagnosis,
                "evidence_share": ev_share, "bull": bull.score, "bear": bear.score, "minority": minority,
                "threshold": thr, "transcript": transcript}

    # ------------------------------------------------------------------ act
    async def act(self, m, call, snap, price, position, acct) -> dict:
        st = self.settings
        score = call["score"]
        direction = 1 if call["action"] == "buy" else -1 if call["action"] == "sell" else 0
        # exit / flip an existing position
        if position:
            held = 1 if position["qty"] > 0 else -1
            if direction == -held and abs(score) >= st["exit_threshold"]:
                self.state("EXEC", "working", "", "closing")
                r = await asyncio.to_thread(BROKER.close_market, self.name, m.id, "signal flip")
                await self.say("EXEC", f"Closed {m.name} {'long' if held > 0 else 'short'} at {r['price']:,.{m.decimals}f}, "
                                       f"P&L ₹{r['pnl_inr']:,.0f}.", to="COS", kind="exec")
                self.state("EXEC", "done", "CLOSED", m.name)
                acct = await asyncio.to_thread(BROKER.snapshot, self.name)
                position = None
            else:
                await self.say("RISK", f"Already {'long' if held > 0 else 'short'} {m.name}; the call doesn't reverse it. Holding.",
                               to="COS", kind="risk")
                return {"type": "hold", "reason": "existing position kept"}
        if direction == 0 or abs(score) < st["entry_threshold"] or call["conviction"] <= 0:
            await self.say("RISK", f"Score {score:+.2f} is inside the ±{st['entry_threshold']:.2f} no-trade band. No order.",
                           to="COS", kind="risk")
            self.state("RISK", "done", "PASS", "no trade")
            return {"type": "no_trade", "reason": "below entry threshold"}
        self.state("RISK", "working", "", "sizing")
        dec = risk.evaluate(acct, m.id, direction, call["conviction"], snap["atr14"], price, {**st, "timeframe": st["timeframe"]})
        self.state("RISK", "done", dec.verdict.upper(), "; ".join(dec.reasons)[:80])
        if dec.verdict == "veto":
            await self.say("RISK", "No. " + " ".join(dec.reasons), to="COS", kind="risk")
            return {"type": "veto", "risk": dec.to_dict()}
        stop_txt = f", stop {dec.stop:,.{m.decimals}f}" if dec.stop else ""
        tp_txt = f", target {dec.take_profit:,.{m.decimals}f}" if dec.take_profit else ""
        await self.say("RISK", f"{'Approved' if dec.verdict == 'approve' else 'Approved, resized'}: "
                               f"{'buy' if direction > 0 else 'sell'} {dec.qty:g} {m.id} at {dec.leverage:g}x{stop_txt}{tp_txt}. "
                       + " ".join(dec.reasons), to="EXEC", kind="risk")
        # ---- EXEC: TWAP slices
        self.state("EXEC", "working", "", "TWAP")
        n = max(1, int(st.get("twap_slices", 3)))
        lot = m.lot
        slices = [((dec.qty / n) // lot) * lot for _ in range(n)]
        slices[-1] = round(dec.qty - sum(slices[:-1]), 8)
        slices = [s for s in slices if s > 0]
        arrival = price
        fills, filled_qty, notional = [], 0.0, 0.0
        for i, q in enumerate(slices):
            try:
                r = await asyncio.to_thread(BROKER.market_order, self.name, m.id, "buy" if direction > 0 else "sell", q,
                                            dec.leverage, dec.stop, dec.take_profit, "COS" if self.name == "hybrid" else "QUANT",
                                            call["say"][:120], st["timeframe"])
            except BrokerError as e:
                await self.say("EXEC", f"Slice {i + 1} rejected: {e}", to="RISK", kind="exec")
                break
            px = r["price"]
            fills.append({"qty": q, "price": px})
            filled_qty += q
            notional += q * px
            if i < len(slices) - 1 and st.get("pace", 1) > 0:
                await asyncio.sleep(1.5 * float(st.get("pace", 1)))
        if not fills:
            self.state("EXEC", "done", "FAILED", "")
            return {"type": "failed"}
        avg = notional / filled_qty
        shortfall = (avg / arrival - 1) * 1e4 * direction
        await self.say("EXEC", f"Filled {filled_qty:g} {m.id} in {len(fills)} TWAP slices, average "
                               f"{avg:,.{m.decimals}f} vs arrival {arrival:,.{m.decimals}f} "
                               f"({shortfall:+.1f} bps slippage).", to="COS", kind="exec")
        self.state("EXEC", "done", "FILLED", f"{filled_qty:g} {m.id}")
        return {"type": "trade", "side": "buy" if direction > 0 else "sell", "qty": filled_qty, "avg_price": avg,
                "arrival": arrival, "shortfall_bps": shortfall, "fills": fills, "risk": dec.to_dict()}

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
