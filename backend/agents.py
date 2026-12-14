"""The agents and their reasoning.

Each agent works in one of two ways:
* LLM mode: a prompt with the agent's role and the point-in-time data, answered as JSON that
  matches a schema (score, confidence, evidence, a short English line for the speech bubble).
* Offline mode (no LLM configured, or the call failed): transparent rules over the same data.
Both return the same structure, so the desk, the debate and the UI do not care which ran.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field

import numpy as np

from . import finmath, llm
from .markets import Market

ROSTER = [
    {"id": "COS", "name": "COS", "title": "Chief of Strategy", "role": "Portfolio manager: weighs every view and writes the call", "color": "#f5b942", "tag": "LEAD"},
    {"id": "FUND", "name": "FUND", "title": "Fundamental analyst", "role": "Valuation, quality and value-vs-history", "color": "#4fc3f7", "tag": "FILINGS"},
    {"id": "TECH", "name": "TECH", "title": "Technical analyst", "role": "Trend, momentum and volatility indicators", "color": "#ff6b8b", "tag": "CHARTS"},
    {"id": "NEWS", "name": "NEWS", "title": "Sentiment analyst", "role": "Reads timestamped headlines and scores the mood", "color": "#57d9a3", "tag": "NEWS"},
    {"id": "QUANT", "name": "QUANT", "title": "Algorithmic engine", "role": "Runs the rule-based and trained strategies", "color": "#b39dff", "tag": "ALGOS"},
    {"id": "BULL", "name": "BULL", "title": "Bull researcher", "role": "Builds the strongest case for buying", "color": "#2ecc71", "tag": "DEBATE"},
    {"id": "BEAR", "name": "BEAR", "title": "Bear researcher", "role": "Builds the strongest case for selling", "color": "#ff5252", "tag": "DEBATE"},
    {"id": "RISK", "name": "RISK", "title": "Risk manager", "role": "Sizes every trade and can always say no", "color": "#ff9f43", "tag": "RULES"},
    {"id": "EXEC", "name": "EXEC", "title": "Execution trader", "role": "Slices orders (TWAP) and reports fills", "color": "#7ed6df", "tag": "ORDERS"},
]


def clip(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return 0.0
    return float(max(lo, min(hi, x)))


def fmt(x, nd=2):
    if x is None or (isinstance(x, float) and not math.isfinite(x)):
        return "n/a"
    return f"{x:,.{nd}f}"


@dataclass
class View:
    agent: str
    score: float           # -1 (strong sell) .. +1 (strong buy)
    confidence: float      # 0..1
    say: str               # one or two sentences for the speech bubble
    evidence: list = field(default_factory=list)
    claim: str = ""
    changed: bool = False
    because: str = ""
    brain: str = "rules"
    model: dict = field(default_factory=dict)     # trained-model readings behind this view (XGBoost, LSTM)

    def to_dict(self) -> dict:
        return self.__dict__.copy()


ANALYST_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["score", "confidence", "say", "evidence"],
    "properties": {
        "score": {"type": "number", "description": "-1 strong sell .. +1 strong buy"},
        "confidence": {"type": "number", "description": "0..1"},
        "say": {"type": "string", "description": "One or two technical sentences, at most 35 words, quoting numbers."},
        "evidence": {"type": "array", "items": {"type": "string"}, "description": "2-4 short facts from the data"},
    },
}
RESEARCHER_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["score", "confidence", "claim", "evidence", "changed", "because", "say"],
    "properties": {
        "score": {"type": "number"}, "confidence": {"type": "number"},
        "claim": {"type": "string"}, "evidence": {"type": "array", "items": {"type": "string"}},
        "changed": {"type": "boolean"}, "because": {"type": "string"},
        "say": {"type": "string", "description": "At most 35 words, addressed to the other researcher by name."},
    },
}
COS_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["action", "conviction", "rationale", "say", "minority_report"],
    "properties": {
        "action": {"type": "string", "enum": ["buy", "sell", "hold"]},
        "conviction": {"type": "number", "description": "0..1"},
        "rationale": {"type": "string"}, "say": {"type": "string", "description": "At most 35 words."},
        "minority_report": {"type": "string", "description": "Strongest dissenting argument, one sentence."},
        "citations": {"type": "array", "items": {"type": "string"},
                      "description": "ids of the knowledge passages your call relied on, if any"},
    },
}

_RULES = ("Use only the data given; never invent numbers. Data is point-in-time: nothing after the decision "
          "time exists. Scores: -1 strong sell, 0 neutral, +1 strong buy. Keep 'say' conversational but technical.")


async def _ask(agent: str, role: str, data: dict, schema: dict, cos: bool = False) -> dict | None:
    client = llm.COS_LLM if cos else llm.AGENT_LLM
    if not client.enabled:
        return None
    system = f"You are {agent}, the {role} on a multi-agent trading desk for Indian and global markets. {_RULES}"
    out = await client.json(system, json.dumps(data, default=str), schema, agent=agent)
    return finmath.guard_llm_output(agent, out)     # an LLM never sets a size, stop or price level


def _brain(cos: bool = False) -> str:
    c = llm.COS_LLM if cos else llm.AGENT_LLM
    return c.label if c.enabled else "rules"


def _from_llm(agent: str, out: dict, cos: bool = False) -> View:
    return View(agent=agent, score=clip(out.get("score", 0)), confidence=clip(out.get("confidence", 0.5), 0, 1),
                say=str(out.get("say", ""))[:400], evidence=[str(e) for e in out.get("evidence", [])][:5],
                claim=str(out.get("claim", "")), changed=bool(out.get("changed", False)),
                because=str(out.get("because", "")), brain=_brain(cos))


# ======================================================================== analysts
LSTM_SHARE = 0.35      # how much of TECH's score comes from the LSTM forecast when it is switched on


def lstm_line(sig: dict) -> str:
    return (f"LSTM forecast: {sig['p_up'] * 100:.0f}% chance the next bar closes higher "
            f"(out-of-sample accuracy {sig['test_accuracy'] * 100:.1f}% on {sig['test_n']} test bars).")


async def technical(m: Market, snap: dict, tf: str, lstm: dict | None = None) -> View:
    rules = technical_rules(snap)
    data = {"market": m.name, "timeframe": tf, "indicators": snap}
    if lstm:
        data["lstm_forecast"] = {"p_up_next_bar": lstm["p_up"], "score": lstm["score"],
                                 "out_of_sample_accuracy": lstm["test_accuracy"], "out_of_sample_auc": lstm["test_auc"],
                                 "note": "a trained sequence model's forecast; weigh it by its out-of-sample accuracy"}
    out = await _ask("TECH", "technical analyst", data, ANALYST_SCHEMA)
    model = {"rules_score": round(rules.score, 4)}
    if lstm:
        model["lstm"] = lstm
    if out:
        v = _from_llm("TECH", out)
        v.model = model
        return v
    if not lstm:
        rules.model = model
        return rules
    s = clip((1 - LSTM_SHARE) * rules.score + LSTM_SHARE * lstm["score"])
    say = rules.say.rsplit(" I score", 1)[0] + f" {lstm_line(lstm)} Rules {rules.score:+.2f}, LSTM {lstm['score']:+.2f}: I score {s:+.2f}."
    return View("TECH", s, rules.confidence, say, rules.evidence + [f"LSTM P(up) {lstm['p_up'] * 100:.0f}%"], model=model)


def technical_rules(snap: dict) -> View:
    """TECH's transparent indicator rules (also replayed bar by bar in ml/data.py:tech_rules)."""
    c = snap["close"]
    s, ev = 0.0, []
    if snap.get("sma50"):
        d = (c / snap["sma50"] - 1) * 100
        s += 0.3 * np.tanh(d / 2)
        ev.append(f"price {fmt(abs(d), 1)}% {'above' if d >= 0 else 'below'} SMA50")
    if snap.get("sma200"):
        up = c > snap["sma200"]
        s += 0.2 if up else -0.2
        ev.append(f"{'above' if up else 'below'} SMA200")
    h, hp = snap["macd_hist"], snap["macd_hist_prev"]
    s += 0.25 * np.sign(h) * (1 if abs(h) > abs(hp) else 0.5)
    ev.append(f"MACD hist {fmt(h, 3)} {'rising' if h > hp else 'falling'}")
    r = snap["rsi14"]
    if r > 70:
        s -= 0.2; ev.append(f"RSI(14) {fmt(r, 1)} overbought")
    elif r < 30:
        s += 0.2; ev.append(f"RSI(14) {fmt(r, 1)} oversold")
    else:
        s += 0.15 * (r - 50) / 20; ev.append(f"RSI(14) {fmt(r, 1)}")
    adx = snap.get("adx14") or 20
    strength = min(1.0, adx / 30)
    s *= 0.6 + 0.4 * strength
    s = clip(s)
    trend = "strong trend" if adx > 25 else "weak trend / range"
    say = (f"RSI(14) {fmt(r, 1)}, MACD histogram {fmt(h, 3)} and {'rising' if h > hp else 'falling'}; "
           f"ADX {fmt(adx, 0)} says {trend}. ATR is {fmt(snap['atr_pct'], 2)}% of price. I score {s:+.2f}.")
    return View("TECH", s, 0.45 + 0.4 * strength, say, ev)


async def fundamental(m: Market, f: dict) -> View:
    out = await _ask("FUND", "fundamental analyst", {"market": m.name, "asset_class": m.asset_class,
                                                      "sector": m.sector, "fundamentals": f}, ANALYST_SCHEMA)
    if out:
        return _from_llm("FUND", out)
    ev, s = [], 0.0
    if m.asset_class == "equities" and "pe" in f:
        rel = f["pe"] / f["sector_pe"] - 1 if f.get("pe") else 0
        s += clip(-rel, -0.4, 0.4)
        ev.append(f"P/E {fmt(f.get('pe'), 1)} vs sector {f['sector_pe']}")
        roe = f.get("roe") or 0
        s += clip((roe - 0.15) * 2, -0.25, 0.25); ev.append(f"ROE {fmt(roe * 100, 1)}%")
        eg = f.get("earnings_growth") or 0
        s += clip(eg * 1.5, -0.3, 0.3); ev.append(f"earnings growth {fmt(eg * 100, 1)}%")
        de = f.get("debt_to_equity") or 0
        if de > 100:
            s -= 0.1; ev.append(f"debt/equity {fmt(de, 0)}")
        s = clip(s)
        say = (f"P/E {fmt(f.get('pe'), 1)} against a sector norm near {f['sector_pe']}, ROE {fmt(roe * 100, 1)}%, "
               f"earnings growth {fmt(eg * 100, 1)}%. On fundamentals I score {s:+.2f}.")
        conf = 0.5
    else:
        z = f.get("value_z", 0)
        s = clip(-0.35 * z + 0.25 * np.tanh(f.get("ret_1y", 0) * 3))
        ev = [f"price is {fmt(z, 2)} s.d. from its 3-year average", f"1-year return {fmt(f.get('ret_1y', 0) * 100, 1)}%"]
        say = (f"No earnings here, so I use value: price sits {fmt(z, 2)} standard deviations from its 3-year mean, "
               f"1-year return {fmt(f.get('ret_1y', 0) * 100, 1)}%. Score {s:+.2f}.")
        conf = 0.35
    if f.get("source") == "demo":
        say += " (demo data)"
    return View("FUND", s, conf, say, ev)


async def sentiment(m: Market, heads: list[dict], now: int) -> View:
    visible = [h for h in heads if h["time"] <= now][:12]   # point-in-time
    out = await _ask("NEWS", "sentiment analyst", {"market": m.name, "decision_time_unix": now,
                     "headlines": [{"title": h["title"], "hours_ago": round((now - h["time"]) / 3600, 1),
                                    "lexicon_score": round(h["score"], 2)} for h in visible]}, ANALYST_SCHEMA)
    if out:
        return _from_llm("NEWS", out)
    if not visible:
        return View("NEWS", 0.0, 0.1, "No headlines in the window, so sentiment is neutral.", [])
    w = np.array([math.exp(-(now - h["time"]) / (12 * 3600)) for h in visible])
    sc = np.array([h["score"] for h in visible])
    s = clip(float((w * sc).sum() / w.sum()) * 0.8)
    b, br = int((sc > 0).sum()), int((sc < 0).sum())
    top = max(visible, key=lambda h: abs(h["score"]))
    say = (f"{len(visible)} headlines: {b} bullish, {br} bearish, {len(visible) - b - br} neutral. "
           f"Loudest: \"{top['title'][:70]}\". Mood {s:+.2f}.")
    return View("NEWS", s, min(0.8, 0.2 + 0.05 * len(visible)), say, [h["title"][:90] for h in visible[:3]])


def quant_view(results: list[dict]) -> View:
    """results: [{"name", "target", "detail"}] from the strategy set; a row with "model" is the
    XGBoost direction model, which counts as one more strategy in the average."""
    if not results:
        return View("QUANT", 0.0, 0.0, "No strategies selected.", [])
    s = clip(float(np.mean([r["target"] for r in results])))
    parts = [f"{r['name']} {r['target']:+.2f}" for r in results]
    agree = sum(1 for r in results if np.sign(r["target"]) == np.sign(s) and s != 0)
    say = "; ".join(parts) + f". Algo score {s:+.2f}" + (f", {agree}/{len(results)} agree." if s else ".")
    model = {}
    rules = [r for r in results if not r.get("model")]
    xgb = next((r for r in results if r.get("model") == "xgb"), None)
    if xgb:
        model = {"rules_score": round(clip(float(np.mean([r["target"] for r in rules]))) if rules else 0.0, 4),
                 "xgb": xgb["signal"]}
        say += (f" XGBoost gives {xgb['signal']['p_up'] * 100:.0f}% odds of an up bar "
                f"(out-of-sample accuracy {xgb['signal']['test_accuracy'] * 100:.1f}%).")
    return View("QUANT", s, 0.3 + 0.6 * (agree / len(results) if s else 0.2), say, parts, model=model)


# ======================================================================== debate
def evidence_pool(views: list[View]) -> list[dict]:
    def fact(v):
        if v.agent == "QUANT" and v.evidence:      # every strategy's reading, including the trader's own
            return "; ".join(v.evidence)[:240]
        return v.evidence[0] if v.evidence else v.say[:80]
    return [{"source": v.agent, "score": v.score, "confidence": v.confidence, "fact": fact(v)} for v in views]


async def opening(side: str, m: Market, pool: list[dict]) -> View:
    """Round 1: independent opening position (neither researcher sees the other)."""
    agent = side
    out = await _ask(agent, f"{'bull' if side == 'BULL' else 'bear'} researcher", {
        "task": f"Independent opening: build the strongest honest case for {'buying' if side == 'BULL' else 'selling'} "
                f"{m.name}. Your score is your honest estimate of direction after making that case.",
        "analyst_reports": pool}, RESEARCHER_SCHEMA)
    if out:
        return _from_llm(agent, out)
    sign = 1 if side == "BULL" else -1
    wsum = sum(e["confidence"] for e in pool) or 1
    base = sum(e["score"] * e["confidence"] for e in pool) / wsum
    mine = sorted([e for e in pool if np.sign(e["score"]) == sign], key=lambda e: -abs(e["score"]) * e["confidence"])
    lean = 0.3 + 0.2 * (len(mine) / max(1, len(pool)))
    score = clip(base + sign * lean)
    conf = clip(0.4 + 0.15 * len(mine), 0, 0.9)
    if mine:
        best = mine[0]
        claim = f"{best['source']} {best['score']:+.2f}: {best['fact']}"
        say = (f"Case for {'buying' if sign > 0 else 'selling'}: {best['source']} gives {best['score']:+.2f} "
               f"({best['fact']}). {len(mine)} of {len(pool)} desks lean my way. My estimate {score:+.2f}.")
    else:
        claim = "No analyst supports my side; arguing from risk of a reversal."
        say = f"Thin case for my side: no analyst leans {'long' if sign > 0 else 'short'}. I'll keep my estimate modest at {score:+.2f}."
    return View(agent, score, conf, say, [e["fact"] for e in mine[:3]], claim=claim)


async def revise(me: View, other: View, m: Market, pool: list[dict], interim: float | None = None) -> View:
    """Cross-examination / revision round. If `interim` is given, the interim consensus is visible
    (this is the Q-then-P branch of the commutator check)."""
    data = {"task": "Revise your position after reading the other researcher. State what changed and why; "
                    "only move for a specific argument or evidence, not because of the majority.",
            "your_position": me.to_dict(), "other_position": other.to_dict(), "analyst_reports": pool}
    if interim is not None:
        data["interim_consensus_score"] = interim
    out = await _ask(me.agent, f"{'bull' if me.agent == 'BULL' else 'bear'} researcher", data, RESEARCHER_SCHEMA)
    if out:
        return _from_llm(me.agent, out)
    # rule-based revision: concede in proportion to the other's confidence and evidence strength
    gap = other.score - me.score
    strength = other.confidence / (me.confidence + other.confidence + 1e-9)
    alpha = 0.35 * strength * (1.0 if other.evidence else 0.3)   # an argument without evidence barely moves me
    new = me.score + alpha * gap
    because = ""
    if abs(alpha * gap) > 0.03 and other.evidence:
        because = f"{other.agent}'s point: {other.claim[:80]}"
    if interim is not None:   # conformity pull towards the visible consensus
        new += 0.3 * (interim - new)
        because = (because + "; " if because else "") + f"interim consensus {interim:+.2f}"
    new = clip(new)
    changed = abs(new - me.score) > 0.03
    name = "BEAR" if me.agent == "BULL" else "BULL"
    if changed and not other.evidence:
        say = f"{name}, you have no analyst behind you, but I'll allow for a reversal risk. {me.score:+.2f} to {new:+.2f}."
    elif changed:
        say = f"{name}, I take your point on {other.claim[:60] or 'the evidence'}. Moving from {me.score:+.2f} to {new:+.2f}."
    else:
        say = f"{name}, nothing new there. I hold {me.score:+.2f}: {me.claim[:70]}."
    return View(me.agent, new, clip(me.confidence + 0.05, 0, 0.95), say, me.evidence, claim=me.claim,
                changed=changed, because=because)


def synthesize(bull: View, bear: View) -> float:
    """Non-participant read-out: confidence-weighted average of the two final positions."""
    w = bull.confidence + bear.confidence + 1e-9
    return clip((bull.score * bull.confidence + bear.score * bear.confidence) / w)


# ======================================================================== COS
def trader_note(trader: list[dict] | None) -> str:
    """One sentence on what the trader's own strategies say right now (shown in COS's call)."""
    if not trader:
        return ""
    bits = [f"'{t['name']}' says {'long' if t['target'] > 0 else 'short' if t['target'] < 0 else 'stay flat'}" for t in trader[:3]]
    return f" Your {'strategy' if len(trader) == 1 else 'strategies'}: " + ", ".join(bits) + "."


async def cos_decide(m: Market, analysts: list[View], quant: View, debate: dict, weights: dict,
                     position: dict | None, mode: str, trader: list[dict] | None = None,
                     knowledge: list[dict] | None = None, learned: dict | None = None) -> dict:
    llm_score = debate["score"] if mode == "hybrid" else 0.0
    analyst_avg = (sum(v.score * v.confidence for v in analysts) / (sum(v.confidence for v in analysts) + 1e-9)) if analysts else 0.0
    rl = learned_blend(analysts, quant, debate, weights, learned) if mode == "hybrid" and learned else None
    if rl:
        blend = rl["blend"]
    elif mode == "hybrid":
        # learned-weight slot θ: default 50/50 between the LLM side and the algorithmic engine
        blend = clip(weights.get("llm", 0.5) * (0.6 * llm_score + 0.4 * analyst_avg) + weights.get("algo", 0.5) * quant.score)
    else:
        blend = quant.score
    delta = debate.get("delta", 0.0)
    unsettled = debate.get("unsettled", False)
    conviction = abs(blend) * (1 - min(delta, 0.9)) * (0.5 if unsettled else 1.0)
    out = None
    if mode == "hybrid":
        out = await _ask("COS", "Chief of Strategy (portfolio manager)", {
            "market": m.name, "analysts": [v.to_dict() for v in analysts], "algorithmic_engine": quant.to_dict(),
            "debate": {k: v for k, v in debate.items() if k != "transcript"},
            "formula_blend_score": round(blend, 3), "current_position": position,
            **({"learned_weights_rl": rl} if rl else {}),
            "trader_strategies": trader or [],
            "knowledge": knowledge or [],
            "instructions": "Decide buy, sell or hold. Respect the formula blend unless the evidence clearly "
                            "contradicts it; lower conviction when the debate delta is large or unsettled. "
                            "trader_strategies are the trader's own rules in their words with their current "
                            "signal (+1 long, -1 short, 0 flat): they are already inside the algorithmic score, "
                            "so do not double count them, but say in one clause how your call relates to them. "
                            "knowledge holds retrieved playbook, policy-history and rule passages with ids: use them only "
                            "where relevant and list the ids you relied on in citations."},
            COS_SCHEMA, cos=True)
    if out:
        act = out.get("action", "hold")
        conv = clip(out.get("conviction", conviction), 0, 1)
        ids = {k["id"] for k in knowledge or []}
        return {"action": act, "score": blend, "conviction": conv, "say": out.get("say", ""),
                "rationale": out.get("rationale", ""), "minority_report": out.get("minority_report", ""),
                "citations": [c for c in out.get("citations", []) if c in ids], "brain": _brain(True),
                **({"rl": rl} if rl else {})}
    act = "buy" if blend > 0 else "sell" if blend < 0 else "hold"
    side_txt = {"buy": "long", "sell": "short", "hold": "flat"}[act]
    if rl:
        w = rl["weights"]
        say = (f"Blend {blend:+.2f}: LLM side {rl['llm_side']:+.2f} at {rl['llm_share']:.0%}, then my RL-learned weights "
               + ", ".join(f"{LABELS[k]} {w[k]:.2f}" for k in w if w[k] > 0.005)
               + f" on the models and rules; δ {delta:.2f}{' unsettled' if unsettled else ''}. "
               f"Leaning {side_txt}, conviction {conviction:.2f}." + trader_note(trader))
        minority = debate.get("minority", "")
    elif mode == "hybrid":
        say = (f"Blend {blend:+.2f} (debate {llm_score:+.2f}, analysts {analyst_avg:+.2f}, algos {quant.score:+.2f}); "
               f"δ {delta:.2f}{' unsettled' if unsettled else ''}. Leaning {side_txt}, conviction {conviction:.2f}."
               + trader_note(trader))
        minority = debate.get("minority", "")
    else:
        say = f"Algorithms say {quant.score:+.2f}. Leaning {side_txt}, conviction {conviction:.2f}." + trader_note(trader)
        minority = ""
    return {"action": act, "score": blend, "conviction": conviction, "say": say,
            "rationale": say, "minority_report": minority, "brain": "rules", **({"rl": rl} if rl else {})}


LABELS = {"QUANT_RULES": "QUANT rules", "XGB": "XGBoost", "TECH_RULES": "TECH rules", "LSTM": "LSTM"}


def learned_blend(analysts: list[View], quant: View, debate: dict, weights: dict, learned: dict) -> dict | None:
    """COS's blend with reinforcement-learned weights.

    blend = llm_share * (0.6 * debate + 0.4 * FUND/NEWS average) + (1 - llm_share) * sum_i w_i * s_i
    where s = (QUANT rules, XGBoost, TECH rules, LSTM) on this bar and w comes from the RL agent
    (ml/rl.py). A model that is switched off has s = 0 and its weight is shared out among the rest."""
    tech = next((v for v in analysts if v.agent == "TECH"), None)
    s = {"QUANT_RULES": quant.model.get("rules_score", quant.score) if quant.model else quant.score,
         "XGB": (quant.model.get("xgb") or {}).get("score"),
         "TECH_RULES": (tech.model.get("rules_score", tech.score) if tech.model else tech.score) if tech else None,
         "LSTM": ((tech.model.get("lstm") or {}).get("score")) if tech else None}
    w = {k: float(learned.get(k, 0.0)) if s[k] is not None else 0.0 for k in s}
    tot = sum(w.values())
    if tot <= 0:
        return None
    w = {k: v / tot for k, v in w.items()}
    algo = sum(w[k] * (s[k] or 0.0) for k in s)
    others = [v for v in analysts if v.agent != "TECH"]
    oth = (sum(v.score * v.confidence for v in others) / (sum(v.confidence for v in others) + 1e-9)) if others else 0.0
    llm_side = 0.6 * debate.get("score", 0.0) + 0.4 * oth
    share = float(weights.get("llm", 0.5))
    return {"blend": clip(share * llm_side + (1 - share) * algo), "llm_side": round(llm_side, 4), "llm_share": share,
            "weights": {k: round(v, 4) for k, v in w.items()}, "inputs": {k: (round(v, 4) if v is not None else None) for k, v in s.items()},
            "algo_side": round(algo, 4)}


# ======================================================================== votes vs consensus
VOTE_BAND = 0.10     # |score| below this counts as HOLD


def vote_of(score: float | None) -> str:
    s = float(score or 0.0)
    return "BUY" if s > VOTE_BAND else "SELL" if s < -VOTE_BAND else "HOLD"


def votes(state: dict) -> dict:
    """How each agent voted on this trade idea and how far the consensus agreed with COS's call.
    Votes are read from the agents' own scores (no extra model call): BUY above +0.10, SELL below
    -0.10, HOLD between."""
    rows = []
    for v in sorted(state.get("analysts", []) or [], key=lambda v: ROSTER_ORDER.get(v["agent"], 99)):
        rows.append(v)
    for k in ("quant", "bull", "bear"):
        if state.get(k):
            rows.append(state[k])
    out = [{"agent": v["agent"], "vote": vote_of(v.get("score")), "score": round(float(v.get("score") or 0), 3),
            "confidence": round(float(v.get("confidence") or 0), 3), "brain": v.get("brain", "rules"),
            "why": (v.get("claim") or v.get("say") or "")[:220], "evidence": (v.get("evidence") or [])[:4]} for v in rows]
    call = state.get("call") or {}
    final = {"buy": "BUY", "sell": "SELL"}.get(call.get("action"), "HOLD")
    w = sum(r["confidence"] for r in out) or 1e-9
    weighted = sum(r["score"] * r["confidence"] for r in out) / w if out else 0.0
    tally = {k: sum(1 for r in out if r["vote"] == k) for k in ("BUY", "SELL", "HOLD")}
    agree = sum(1 for r in out if r["vote"] == final)
    return {"rows": out, "tally": tally, "consensus": vote_of(weighted), "weighted_score": round(weighted, 3),
            "final": final, "final_score": round(float(call.get("score") or 0), 3), "agreement": round(agree / len(out), 3) if out else None,
            "dissent": [r["agent"] for r in out if r["vote"] not in (final, "HOLD")]}


ROSTER_ORDER = {a["id"]: i for i, a in enumerate(ROSTER)}
