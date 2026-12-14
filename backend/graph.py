"""The desk's decision cycle as a LangGraph state graph.

Each agent is a node; the edges are the desk's procedure:

    frame ─┬─ quant ─┐
           ├─ fund  ─┤                      ┌────────────┐
           ├─ tech  ─┼─ reports ─ openings ─┤debate_round├─ synthesis ─ cos ─ risk ─ exec ─ record
           └─ news  ─┘                      └──── ⟲ ─────┘                      └───────────┘

* QUANT and the three analysts run in parallel and are joined before anyone speaks.
* The debate is a loop: `debate_round` repeats until the commutator check says the order of
  arguments no longer changes the answer (or the round cap is hit), then `synthesis` closes it.
* RISK routes: an approved order goes to EXEC, anything else (hold, no trade, veto) goes straight
  to the record.
* The Algorithmic desk uses the same graph without the analysts and the debate.

The state holds plain data only, and LangGraph saves a checkpoint after every step, so each
decision can be inspected step by step afterwards (`steps()` below). Bars and other heavy objects
stay outside the state, in `desk._work`.

The agents' reasoning lives in agents.py and risk.py; this file only wires them together.
"""
from __future__ import annotations

import asyncio
import json
import operator
import time
from typing import Annotated, TypedDict

import numpy as np

from . import tracing  # noqa: F401  (first: reads .env before langgraph looks for LangSmith settings)

from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402
from langgraph.graph import END, START, StateGraph  # noqa: E402

from . import agents, audit, guardrails, indicators, knowledge, risk  # noqa: E402
from .ml import MODELS  # noqa: E402
from .ml import registry as ml  # noqa: E402
from .econ_calendar import CALENDAR  # noqa: E402
from .broker import BROKER, BrokerError
from .feed import FEED, TIMEFRAMES
from .fundamentals import get_fundamentals
from .markets import get
from .news import NEWS
from .store import STRATEGIES

ANALYSTS = ("FUND", "TECH", "NEWS")
NO_DEBATE = {"score": 0.0, "delta": 0.0, "rounds": 0, "unsettled": False}


def json_safe(o):
    return json.loads(json.dumps(o, default=lambda x: float(x) if isinstance(x, (np.floating, np.integer)) else str(x)))


class CycleInput(TypedDict, total=False):
    """What a run is started with. In LangGraph Studio this is the whole input form."""
    market: str                  # a market id such as GOLD, RELIANCE or USDINR (default: the desk's first market)
    tf: str                      # 5m, 15m, 1h or 1d (default: the desk's timeframe)
    trigger: str                 # who asked for the run


class CycleState(TypedDict, total=False):
    market: str
    tf: str
    trigger: str
    enough: bool                 # False when there is too little history to decide
    bar_time: int
    price: float
    source: str
    snapshot: dict               # indicator values on the last closed bar
    position: dict | None        # the desk's open position in this market, if any
    strategies: list             # one row per strategy QUANT ran
    quant: dict
    analysts: Annotated[list, operator.add]     # FUND, TECH and NEWS write here in parallel
    bull: dict
    bear: dict
    round: int
    delta: float
    final: float
    unsettled: bool
    diagnosis: str
    evidence_share: float
    debate_done: bool
    transcript: Annotated[list, operator.add]   # every debate position and commutator check
    debate: dict
    call: dict                   # COS's decision
    order: dict                  # RISK's approved size, stop and target
    outcome: dict
    record: dict
    path: Annotated[list, operator.add]         # nodes in the order they ran


def build(desk, checkpointer="memory"):
    """Compile the graph for one desk. Nodes are closures over the desk, which owns the speech
    bubbles, agent status lights, settings and the paper account. The app keeps checkpoints in memory;
    pass checkpointer=None where the host supplies its own (LangGraph Studio does)."""
    hybrid = desk.name == "hybrid"
    view = lambda d: agents.View(**d)                                        # noqa: E731
    work = lambda s: desk._work[s["market"]]                                 # noqa: E731
    ordered = lambda s: sorted(s.get("analysts", []), key=lambda v: ANALYSTS.index(v["agent"]))   # noqa: E731
    views = lambda s: [view(v) for v in ordered(s)]                          # noqa: E731
    pool = lambda s: agents.evidence_pool(views(s) + [view(s["quant"])])     # noqa: E731

    # ---------------------------------------------------------------- frame
    async def frame(s: CycleState) -> dict:
        market = s.get("market") or desk.settings["markets"][0]         # runs started outside the app may omit these
        tf = s.get("tf") or desk.settings["timeframe"]
        s = {**s, "market": market, "tf": tf}
        m = get(market)
        df_all, src = await asyncio.to_thread(FEED.candles, s["market"], tf)
        df = df_all.iloc[:-1].reset_index(drop=True)   # decisions use CLOSED bars only
        if len(df) < 120:
            await desk.say("COS", f"Not enough {tf} history for {m.name} yet ({len(df)} bars).", kind="decision")
            return {"market": market, "tf": tf, "trigger": s.get("trigger") or "manual", "enough": False, "path": ["frame"]}
        price = float(df_all["close"].iloc[-1])
        acct = await asyncio.to_thread(BROKER.snapshot, desk.name)
        desk._work[s["market"]] = {"m": m, "df": df, "df_all": df_all, "acct": acct,
                                   "models": await load_models(m, tf, df, src)}
        await desk.say("COS", f"New {tf} bar on {m.name} at {price:,.{m.decimals}f}"
                              f"{' (demo data)' if src == 'demo' else ''}. "
                       + ("Analysts, your reads please." if hybrid else "QUANT, run the strategies."),
                       to="ALL", kind="frame", market=s["market"])
        return json_safe({"market": market, "tf": tf, "trigger": s.get("trigger") or "manual",
                          "enough": True, "bar_time": int(df["time"].iloc[-1]), "price": price, "source": src,
                          "snapshot": indicators.snapshot(df), "path": ["frame"],
                          "position": next((p for p in acct["positions"] if p["market"] == s["market"]), None)})

    async def load_models(m, tf, df, src) -> dict | None:
        """The trained models for this market and timeframe, if any is switched on (trains them on first use)."""
        on = {k for k, v in (desk.settings.get("models") or {}).items() if v}
        if not on:
            return None
        if not MODELS.fresh(MODELS.cached(m.id, tf), src, tf):
            await desk.say("QUANT", f"Training the models for {m.name} {tf} on {len(df)} closed bars of "
                                    f"{'demo' if src == 'demo' else src} history: XGBoost, LSTM, then the RL weights for COS.",
                           to="COS", kind="analysis")
        try:
            b = await asyncio.to_thread(MODELS.get, m.id, tf, df, src, m.asset_class, list(desk.settings["strategies"]))
        except Exception as e:      # a model problem never stops the desk: it falls back to the rules
            audit.record("model_error", "ML", {"market": m.id, "tf": tf, "error": f"{type(e).__name__}: {e}"})
            return None
        if b is None:
            audit.record("model_skip", "ML", {"market": m.id, "tf": tf, "reason": f"only {len(df)} bars, need {ml.MIN_BARS}"})
            return None
        return {"bundle": b, "on": on}

    def model_call(s, kind: str, actor: str, fn):
        """Run one model on the latest closed bar and write the call to the audit log."""
        mods = work(s).get("models")
        if not mods or kind not in mods["on"]:
            return None
        try:
            sig = fn(mods["bundle"], work(s)["df"])
        except Exception as e:
            audit.record("model_error", actor, {"model": kind, "market": s["market"], "error": f"{type(e).__name__}: {e}"})
            return None
        if sig:
            audit.record("model", actor, {**sig, "market": s["market"], "tf": s["tf"]})
        return sig

    def after_frame(s: CycleState):
        if not s.get("enough"):
            return END
        return ["quant", "fund", "tech", "news"] if hybrid else "quant"

    # ---------------------------------------------------------------- QUANT and the analysts (parallel)
    async def quant(s: CycleState) -> dict:
        desk.state("QUANT", "working", "", "running strategies")
        df, rows = work(s)["df"], []
        for sid in desk.settings["strategies"]:
            st = STRATEGIES.get(sid)
            if not st:
                continue
            params = (st.last_backtest or {}).get("tuned_params", {}).get(f"{s['market']}|{s['tf']}")
            tgt = await asyncio.to_thread(st.target, df, params)
            row = {"id": st.id, "name": st.name, "target": float(tgt.iloc[-1])}
            if st.source != "default":          # the trader's own strategy: keep their words with the signal
                row.update(yours=True, words=(st.user_text or st.description or "")[:300],
                           rules={k: getattr(st, k) for k in ("long_entry", "long_exit", "short_entry", "short_exit") if getattr(st, k)})
            rows.append(row)
        sig = await asyncio.to_thread(model_call, s, "xgb", "QUANT", ml.xgb_signal)
        if sig:
            rows.append({"id": "xgb", "name": "XGBoost model", "target": sig["score"], "model": "xgb", "signal": sig})
        q = agents.quant_view(rows)
        desk.state("QUANT", "done", f"{q.score:+.2f}", q.say[:80])
        return json_safe({"quant": q.to_dict(), "strategies": rows, "path": ["quant"]})

    async def fund(s: CycleState) -> dict:
        desk.state("FUND", "working", "", "analysing")
        v = await agents.fundamental(work(s)["m"], await asyncio.to_thread(get_fundamentals, s["market"]))
        return json_safe({"analysts": [v.to_dict()], "path": ["fund"]})

    async def tech(s: CycleState) -> dict:
        desk.state("TECH", "working", "", "analysing")
        sig = await asyncio.to_thread(model_call, s, "lstm", "TECH", ml.lstm_signal)
        v = await agents.technical(work(s)["m"], s["snapshot"], s["tf"], lstm=sig)
        return json_safe({"analysts": [v.to_dict()], "path": ["tech"]})

    async def news(s: CycleState) -> dict:
        desk.state("NEWS", "working", "", "analysing")
        heads, _ = await asyncio.to_thread(NEWS.headlines, s["market"])
        v = await agents.sentiment(work(s)["m"], heads, s["bar_time"] + TIMEFRAMES[s["tf"]])
        return json_safe({"analysts": [v.to_dict()], "path": ["news"]})

    async def reports(s: CycleState) -> dict:
        """Everyone is back: the analysts speak in turn, then QUANT."""
        for v in ordered(s):
            desk.state(v["agent"], "done", f"{v['score']:+.2f}", v["say"][:80])
            await desk.say(v["agent"], v["say"], to="COS", kind="analysis")
        await desk.say("QUANT", s["quant"]["say"], to="COS", kind="analysis")
        return {"path": ["reports"]}

    # ---------------------------------------------------------------- debate (a loop)
    async def openings(s: CycleState) -> dict:
        m = work(s)["m"]
        desk.state("BULL", "working", "", "opening")
        desk.state("BEAR", "working", "", "opening")
        await desk.say("COS", "BULL, BEAR: independent openings, neither of you sees the other yet.", to="BULL", kind="frame")
        bull, bear = await asyncio.gather(agents.opening("BULL", m, pool(s)), agents.opening("BEAR", m, pool(s)))
        await desk.say("BULL", bull.say, to="BEAR", kind="debate")
        await desk.say("BEAR", bear.say, to="BULL", kind="debate")
        return json_safe({"bull": bull.to_dict(), "bear": bear.to_dict(), "round": 0, "delta": 1.0, "unsettled": False,
                          "final": agents.synthesize(bull, bear), "diagnosis": "", "evidence_share": 0.0, "debate_done": False,
                          "transcript": [{"round": 0, "phase": "opening", **bull.to_dict()}, {"round": 0, "phase": "opening", **bear.to_dict()}],
                          "path": ["openings"]})

    async def debate_round(s: CycleState) -> dict:
        m, p, rnd = work(s)["m"], pool(s), s["round"] + 1
        thr, max_rounds = float(desk.settings["delta_threshold"]), int(desk.settings["max_rounds"])
        # cross-examination
        bull, bear = await asyncio.gather(agents.revise(view(s["bull"]), view(s["bear"]), m, p),
                                          agents.revise(view(s["bear"]), view(s["bull"]), m, p))
        log = [{"round": rnd, "phase": "cross-exam", **bull.to_dict()}, {"round": rnd, "phase": "cross-exam", **bear.to_dict()}]
        await desk.say("BULL", bull.say, to="BEAR", kind="debate")
        await desk.say("BEAR", bear.say, to="BULL", kind="debate")
        desk.state("BULL", "working", f"{bull.score:+.2f}", f"round {rnd}")
        desk.state("BEAR", "working", f"{bear.score:+.2f}", f"round {rnd}")
        # commutator check: debate-then-synthesise (A) against synthesise-then-debate (B)
        interim = agents.synthesize(bull, bear)
        (bA, eA), (bB, eB) = await asyncio.gather(
            asyncio.gather(agents.revise(bull, bear, m, p), agents.revise(bear, bull, m, p)),
            asyncio.gather(agents.revise(bull, bear, m, p, interim), agents.revise(bear, bull, m, p, interim)))
        a, b = agents.synthesize(bA, eA), agents.synthesize(bB, eB)
        delta = abs(a - b)
        changes = [v for v in (bull, bear) if v.changed]
        ev_share = (sum(1 for v in changes if v.because and "consensus" not in v.because) / len(changes)) if changes else 1.0
        small = delta <= thr
        diagnosis = ("genuine convergence" if small and ev_share >= 0.5 else
                     "premature consensus" if small else
                     "genuine disagreement" if ev_share >= 0.5 else "conformity")
        log.append({"round": rnd, "phase": "commutator", "a": a, "b": b, "delta": delta,
                    "evidence_share": ev_share, "diagnosis": diagnosis})
        await desk.say("COS", f"Commutator check: debate-then-synthesis gives {a:+.2f}, synthesis-then-debate "
                              f"gives {b:+.2f}. δ = {delta:.3f} vs threshold {thr:.3f}; evidence share "
                              f"{ev_share:.0%} → {diagnosis}.", to="ALL", kind="commutator")
        out = {"round": rnd, "delta": delta, "final": (a + b) / 2, "diagnosis": diagnosis, "evidence_share": ev_share,
               "transcript": log, "bull": bull.to_dict(), "bear": bear.to_dict(), "debate_done": True, "path": ["debate_round"]}
        if small:
            await desk.say("COS", "Order no longer changes the answer. Consolidating.", kind="frame")
        elif rnd >= max_rounds:
            out["unsettled"] = True
            await desk.say("COS", "Round cap reached with δ still high. Answer is unsettled; I'll size it down "
                                  "and keep the minority report.", kind="frame")
        else:
            msg = ("Positions moved toward the interim view without new evidence. Withholding it and asking for "
                   "fresh arguments." if diagnosis == "conformity" else "Still order-dependent. One more round.")
            await desk.say("COS", msg, to="ALL", kind="frame")
            out.update(bull=bA.to_dict(), bear=eA.to_dict(), debate_done=False)   # branch A is the debate that continues
        return json_safe(out)

    def after_round(s: CycleState) -> str:
        return "synthesis" if s["debate_done"] else "debate_round"

    async def synthesis(s: CycleState) -> dict:
        bull, bear = s["bull"], s["bear"]
        minority_side = bear if s["final"] > 0 else bull
        minority = f"{minority_side['agent']}: {minority_side['claim']}" if minority_side["claim"] else ""
        desk.state("BULL", "done", f"{bull['score']:+.2f}", bull["claim"][:80])
        desk.state("BEAR", "done", f"{bear['score']:+.2f}", bear["claim"][:80])
        return {"debate": {"score": s["final"], "delta": s["delta"], "rounds": s["round"], "unsettled": s["unsettled"],
                           "diagnosis": s["diagnosis"], "evidence_share": s["evidence_share"], "bull": bull["score"],
                           "bear": bear["score"], "minority": minority, "threshold": float(desk.settings["delta_threshold"])},
                "path": ["synthesis"]}

    # ---------------------------------------------------------------- COS
    async def cos(s: CycleState) -> dict:
        desk.state("COS", "working", "", "deciding")
        m = work(s)["m"]
        near = [e for e in CALENDAR.events(time.time() - 3600, time.time() + 2 * 86400) if m.id in e["markets"]]
        kb = await asyncio.to_thread(knowledge.evidence_for, m, near)
        mods = work(s).get("models")
        learned = ml.rl_weights(mods["bundle"]) if mods and "rl" in mods["on"] and hybrid else None
        call = await agents.cos_decide(m, views(s), view(s["quant"]), s.get("debate") or dict(NO_DEBATE),
                                       desk.settings["weights"], s.get("position"), desk.name,
                                       trader=[r for r in s["strategies"] if r.get("yours")], knowledge=kb,
                                       learned=learned)
        if call.get("rl"):
            audit.record("model", "COS", {"model": "rl", "market": s["market"], "tf": s["tf"], **call["rl"],
                                          "trained_until": mods["bundle"]["meta"]["history"][1],
                                          "source": mods["bundle"]["meta"]["source"]})
        call["knowledge"] = [{k: v for k, v in x.items() if k != "text"} for x in kb]
        call["events_ahead"] = [{"title": e["title"], "time": e["time"], "currency": e["currency"]} for e in near[:3]]
        desk.state("COS", "done", call["action"].upper(), call["say"][:80])
        await desk.say("COS", call["say"], to="RISK", kind="decision")
        return json_safe({"call": call, "path": ["cos"]})

    # ---------------------------------------------------------------- RISK, then EXEC only for an approved order
    async def risk_node(s: CycleState) -> dict:
        m, st, call, price = work(s)["m"], desk.settings, s["call"], s["price"]
        acct, position, score = work(s)["acct"], s.get("position"), s["call"]["score"]
        direction = 1 if call["action"] == "buy" else -1 if call["action"] == "sell" else 0
        done = lambda outcome: json_safe({"outcome": outcome, "path": ["risk"]})   # noqa: E731
        if position:                                    # exit or flip an existing position
            held = 1 if position["qty"] > 0 else -1
            if direction == -held and abs(score) >= st["exit_threshold"]:
                desk.state("EXEC", "working", "", "closing")
                r = await asyncio.to_thread(BROKER.close_market, desk.name, m.id, "signal flip")
                await desk.say("EXEC", f"Closed {m.name} {'long' if held > 0 else 'short'} at {r['price']:,.{m.decimals}f}, "
                                       f"P&L ₹{r['pnl_inr']:,.0f}.", to="COS", kind="exec")
                desk.state("EXEC", "done", "CLOSED", m.name)
                acct = await asyncio.to_thread(BROKER.snapshot, desk.name)
            else:
                await desk.say("RISK", f"Already {'long' if held > 0 else 'short'} {m.name}; the call doesn't reverse it. Holding.",
                               to="COS", kind="risk")
                return done({"type": "hold", "reason": "existing position kept"})
        if direction == 0 or abs(score) < st["entry_threshold"] or call["conviction"] <= 0:
            await desk.say("RISK", f"Score {score:+.2f} is inside the ±{st['entry_threshold']:.2f} no-trade band. No order.",
                           to="COS", kind="risk")
            desk.state("RISK", "done", "PASS", "no trade")
            return done({"type": "no_trade", "reason": "below entry threshold"})
        desk.state("RISK", "working", "", "guardrails")
        guard = await asyncio.to_thread(guardrails.check_entry, st, m.id, acct, desk.decisions, None, "RISK", direction)
        if not guard.allowed:
            desk.state("RISK", "done", "BLOCKED", guard.reason[:80])
            await desk.say("RISK", f"Guardrail: {guard.reason}. No new trade.", to="COS", kind="risk")
            return done({"type": "guardrail", "reason": guard.reason, "guardrails": guard.to_dict()})
        if guard.size_mult < 1 or guard.stop_widen > 1:
            await desk.say("RISK", "; ".join(d for n, ok, d in guard.checks if n in ("Correlated exposure", "Economic calendar")
                                             and ("halved" in d or "widened" in d)) + ".", to="COS", kind="risk")
        desk.state("RISK", "working", "", "sizing")
        dec = risk.evaluate(acct, m.id, direction, call["conviction"] * guard.size_mult, s["snapshot"]["atr14"], price,
                            {**st, "timeframe": st["timeframe"], "_stop_widen": guard.stop_widen})
        dec.checks = guard.checks + dec.checks
        desk.state("RISK", "done", dec.verdict.upper(), "; ".join(dec.reasons)[:80])
        if dec.verdict == "veto":
            await desk.say("RISK", "No. " + " ".join(dec.reasons), to="COS", kind="risk")
            return done({"type": "veto", "risk": dec.to_dict()})
        stop_txt = f", stop {dec.stop:,.{m.decimals}f}" if dec.stop else ""
        tp_txt = f", target {dec.take_profit:,.{m.decimals}f}" if dec.take_profit else ""
        await desk.say("RISK", f"{'Approved' if dec.verdict == 'approve' else 'Approved, resized'}: "
                               f"{'buy' if direction > 0 else 'sell'} {dec.qty:g} {m.id} at {dec.leverage:g}x{stop_txt}{tp_txt}. "
                       + " ".join(dec.reasons), to="EXEC", kind="risk")
        return json_safe({"order": {**dec.to_dict(), "direction": direction}, "path": ["risk"]})

    def after_risk(s: CycleState) -> str:
        if s.get("order") and not s.get("outcome"):
            return "copilot" if desk.settings.get("mode") == "copilot" else "exec"
        return "record"

    def thesis(s: CycleState) -> dict:
        """What the desk expected when it decided: kept with the position for the post-trade journal."""
        call, order = s["call"], s.get("order") or {}
        return {"decision": f"{s['market']}-{s['bar_time']}-{desk.name}", "say": call.get("say", ""),
                "score": call.get("score"), "conviction": call.get("conviction"), "price": s["price"],
                "stop": order.get("stop"), "take_profit": order.get("take_profit"), "tf": s["tf"],
                "votes": agents.votes(s), "bar_time": s["bar_time"], "knowledge": call.get("knowledge", []),
                "citations": call.get("citations", [])}

    async def copilot(s: CycleState) -> dict:
        """Co-pilot mode: RISK's approved order becomes a trade card. Nothing is sent to the broker
        until the trader presses Execute (POST /api/desk/{name}/cards/{id}/execute)."""
        m, order = work(s)["m"], s["order"]
        card = desk.add_card({"market": s["market"], "name": m.name, "side": "buy" if order["direction"] > 0 else "sell",
                              "qty": order["qty"], "leverage": order["leverage"], "stop": order["stop"],
                              "take_profit": order["take_profit"], "price": s["price"], "decimals": m.decimals,
                              "risk": {k: v for k, v in order.items() if k != "direction"}, "thesis": thesis(s),
                              "minority_report": s["call"].get("minority_report", "")})
        desk.state("EXEC", "idle", "CARD", "waiting for you")
        await desk.say("COS", f"Trade card ready: {card['side']} {card['qty']:g} {m.id} near {s['price']:,.{m.decimals}f}. "
                              "Co-pilot mode: it waits for your click.", to="ALL", kind="decision")
        return json_safe({"outcome": {"type": "card", "card_id": card["id"], "side": card["side"], "qty": card["qty"],
                                      "risk": card["risk"]}, "path": ["copilot"]})

    async def exec_node(s: CycleState) -> dict:
        """EXEC: fill the approved order in TWAP slices and report slippage against the arrival price."""
        m, st, order, call, price = work(s)["m"], desk.settings, s["order"], s["call"], s["price"]
        direction = order["direction"]
        risk_dict = {k: v for k, v in order.items() if k != "direction"}
        desk.state("EXEC", "working", "", "TWAP")
        n = max(1, int(st.get("twap_slices", 3)))
        slices = [((order["qty"] / n) // m.lot) * m.lot for _ in range(n)]
        slices[-1] = round(order["qty"] - sum(slices[:-1]), 8)
        slices = [q for q in slices if q > 0]
        fills, filled_qty, notional = [], 0.0, 0.0
        for i, q in enumerate(slices):
            try:
                r = await asyncio.to_thread(BROKER.market_order, desk.name, m.id, "buy" if direction > 0 else "sell", q,
                                            order["leverage"], order["stop"], order["take_profit"],
                                            "COS" if hybrid else "QUANT", call["say"][:120], st["timeframe"],
                                            ref=f"{s['market']}-{s['bar_time']}-{desk.name}", thesis=thesis(s))
            except BrokerError as e:
                await desk.say("EXEC", f"Slice {i + 1} rejected: {e}", to="RISK", kind="exec")
                break
            fills.append({"qty": q, "price": r["price"]})
            filled_qty += q
            notional += q * r["price"]
            if i < len(slices) - 1 and st.get("pace", 1) > 0:
                await asyncio.sleep(1.5 * float(st.get("pace", 1)))
        if not fills:
            desk.state("EXEC", "done", "FAILED", "")
            return {"outcome": {"type": "failed"}, "path": ["exec"]}
        avg = notional / filled_qty
        shortfall = (avg / price - 1) * 1e4 * direction
        await desk.say("EXEC", f"Filled {filled_qty:g} {m.id} in {len(fills)} TWAP slices, average "
                               f"{avg:,.{m.decimals}f} vs arrival {price:,.{m.decimals}f} "
                               f"({shortfall:+.1f} bps slippage).", to="COS", kind="exec")
        desk.state("EXEC", "done", "FILLED", f"{filled_qty:g} {m.id}")
        return json_safe({"outcome": {"type": "trade", "side": "buy" if direction > 0 else "sell", "qty": filled_qty, "avg_price": avg,
                                      "arrival": price, "shortfall_bps": shortfall, "fills": fills, "risk": risk_dict},
                          "path": ["exec"]})

    # ---------------------------------------------------------------- record
    async def record(s: CycleState) -> dict:
        m, call, debate = work(s)["m"], s["call"], s.get("debate") or dict(NO_DEBATE)
        rec = {"id": f"{s['market']}-{s['bar_time']}-{desk.name}", "market": s["market"], "name": m.name, "tf": s["tf"],
               "bar_time": s["bar_time"], "time": int(time.time()), "price": s["price"], "source": s["source"],
               "action": call["action"], "score": call["score"], "conviction": call["conviction"],
               "cos_say": call["say"], "minority_report": call.get("minority_report", ""),
               "knowledge": call.get("knowledge", []), "citations": call.get("citations", []),
               "events_ahead": call.get("events_ahead", []),
               "analysts": ordered(s), "quant": s["quant"], "strategies": s["strategies"],
               "debate": debate, "debate_transcript": s.get("transcript", []), "votes": agents.votes(s),
               "cycle": audit.CYCLE.get(),
               "outcome": s["outcome"], "snapshot": s["snapshot"], "path": s["path"] + ["record"],
               "chart": [{"time": int(t), "open": o, "high": h, "low": lo, "close": c} for t, o, h, lo, c in
                         work(s)["df_all"][["time", "open", "high", "low", "close"]].tail(80).itertuples(index=False)]}
        rec = json_safe(rec)
        desk.decisions.append(rec)
        desk.cycles += 1
        desk.save()
        desk.emit({"type": "decision", "decision": rec})
        return {"record": rec, "path": ["record"]}

    # ---------------------------------------------------------------- audit: every node's state update
    def logged(name, fn):
        actor = {"frame": "COS", "quant": "QUANT", "fund": "FUND", "tech": "TECH", "news": "NEWS", "reports": "DESK",
                 "openings": "BULL+BEAR", "debate_round": "BULL+BEAR+COS", "synthesis": "COS", "cos": "COS",
                 "risk": "RISK", "exec": "EXEC", "record": "DESK", "approval": "HUMAN"}.get(name, name.upper())

        async def node(s: CycleState) -> dict:
            t0 = time.perf_counter()
            out = await fn(s)
            upd = {k: v for k, v in (out or {}).items() if k not in ("path", "record")}
            if name == "record" and out.get("record"):
                upd = {"decision_id": out["record"]["id"], "action": out["record"]["action"], "outcome": out["record"]["outcome"]}
            audit.record("node", actor, {"node": name, "market": s.get("market"), "update": upd,
                                         "ms": round((time.perf_counter() - t0) * 1000, 1)})
            return out
        node.__name__ = name
        return node

    frame, quant, reports, cos, risk_node, exec_node, record, copilot = (logged(n, f) for n, f in (
        ("frame", frame), ("quant", quant), ("reports", reports), ("cos", cos), ("risk", risk_node),
        ("exec", exec_node), ("record", record), ("copilot", copilot)))
    fund, tech, news, openings, debate_round, synthesis = (logged(n, f) for n, f in (
        ("fund", fund), ("tech", tech), ("news", news), ("openings", openings), ("debate_round", debate_round),
        ("synthesis", synthesis)))

    # ---------------------------------------------------------------- wiring
    g = StateGraph(CycleState, input_schema=CycleInput)
    g.add_node("frame", frame)
    g.add_node("quant", quant)
    g.add_node("reports", reports)
    g.add_node("cos", cos)
    g.add_node("risk", risk_node)
    g.add_node("exec", exec_node)
    g.add_node("record", record)
    g.add_edge(START, "frame")
    if hybrid:
        for name, fn in (("fund", fund), ("tech", tech), ("news", news), ("openings", openings),
                         ("debate_round", debate_round), ("synthesis", synthesis)):
            g.add_node(name, fn)
        g.add_conditional_edges("frame", after_frame, ["quant", "fund", "tech", "news", END])
        g.add_edge(["quant", "fund", "tech", "news"], "reports")       # wait for all four
        g.add_edge("reports", "openings")
        g.add_edge("openings", "debate_round")
        g.add_conditional_edges("debate_round", after_round, ["debate_round", "synthesis"])
        g.add_edge("synthesis", "cos")
    else:
        g.add_conditional_edges("frame", after_frame, ["quant", END])
        g.add_edge("quant", "reports")
        g.add_edge("reports", "cos")
    g.add_edge("cos", "risk")
    g.add_node("copilot", copilot)
    g.add_conditional_edges("risk", after_risk, ["exec", "copilot", "record"])
    g.add_edge("exec", "record")
    g.add_edge("copilot", "record")
    g.add_edge("record", END)
    return g.compile(checkpointer=InMemorySaver() if checkpointer == "memory" else checkpointer)


def mermaid(graph) -> str:
    """The graph as Mermaid text (GitHub and most report tools render it)."""
    return graph.get_graph().draw_mermaid()


async def steps(graph, thread_id: str) -> list[dict]:
    """The checkpoints of one cycle, oldest first: which nodes had run and the key numbers so far."""
    out = []
    async for h in graph.aget_state_history({"configurable": {"thread_id": thread_id}}):
        v = h.values
        out.append({"step": h.metadata.get("step"), "at": h.created_at, "ran": list(v.get("path", [])), "next": list(h.next),
                    "quant": (v.get("quant") or {}).get("score"), "analysts": {a["agent"]: a["score"] for a in v.get("analysts", [])},
                    "debate_round": v.get("round"), "delta": v.get("delta"), "call": (v.get("call") or {}).get("action"),
                    "score": (v.get("call") or {}).get("score"), "outcome": (v.get("outcome") or {}).get("type")})
    return out[::-1]
