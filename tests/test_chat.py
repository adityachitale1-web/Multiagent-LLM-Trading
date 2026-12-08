"""Tests for this round: the Ask Claude endpoint, the trader's own strategy on the desk,
several manual positions per market, and the JavaScript engine used by the Claude preview.

Run:  DATA_SOURCE=demo python -m pytest -q
"""
import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("DATA_SOURCE", "demo")
os.environ.setdefault("NAVTARK_DATA_DIR", tempfile.mkdtemp())

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend import chat  # noqa: E402
from backend.main import app  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
client = TestClient(app)
SPEC = {"description": "20-bar breakout in an uptrend", "long_entry": "close > highest(high, {n}) and close > sma({trend})",
        "long_exit": "close < lowest(low, 10)", "allow_short": False, "stop_atr": 2.0, "take_profit_r": None,
        "params": {"n": 20, "trend": 100}, "param_space": {"n": [10, 40, 5], "trend": [50, 200, 10]}}


# ---------------------------------------------------------------- Ask Claude endpoint
def test_chat_without_claude_says_so(monkeypatch):
    monkeypatch.setattr(chat, "available", lambda: False)
    r = client.post("/api/chat", json={"system": "s", "messages": [{"role": "user", "content": "hi"}], "tools": []})
    assert r.status_code == 503
    assert "ANTHROPIC_API_KEY" in r.json()["detail"]
    assert client.get("/api/status").json()["chat"]["claude"] is False


def test_chat_relays_one_turn_with_tools(monkeypatch):
    """The endpoint passes system, messages and tools to Claude and returns text and tool_use blocks only."""
    seen = {}

    class FakeMessages:
        async def create(self, **kw):
            seen.update(kw)
            return SimpleNamespace(stop_reason="tool_use", content=[
                SimpleNamespace(type="text", text="Saving it."),
                SimpleNamespace(type="tool_use", id="tu_1", name="save_strategy", input={"name": "x", "long_entry": "close > sma(20)"}),
                SimpleNamespace(type="thinking", thinking="hidden")])

    monkeypatch.setattr(chat, "available", lambda: True)
    monkeypatch.setattr(chat, "_get_client", lambda: SimpleNamespace(messages=FakeMessages()))
    tools = [{"name": "save_strategy", "description": "Save", "input_schema": {"type": "object", "properties": {"name": {"type": "string"}}}},
             {"description": "no name: dropped"}]
    r = client.post("/api/chat", json={"system": "You are the desk assistant.", "messages": [{"role": "user", "content": "save it"}], "tools": tools})
    assert r.status_code == 200
    out = r.json()
    assert out["stop_reason"] == "tool_use"
    assert [b["type"] for b in out["content"]] == ["text", "tool_use"]
    assert out["content"][1] == {"type": "tool_use", "id": "tu_1", "name": "save_strategy", "input": {"name": "x", "long_entry": "close > sma(20)"}}
    assert seen["system"] == "You are the desk assistant." and len(seen["tools"]) == 1
    assert seen["tools"][0]["input_schema"]["type"] == "object"


# ---------------------------------------------------------------- the trader's strategy on the desk
def test_strategy_api_checks_rules():
    bad = client.post("/api/strategies", json={"name": "bad", "spec": {**SPEC, "long_entry": "close > highest_high(20)"}})
    assert bad.status_code == 400 and "highest_high" in bad.json()["detail"]
    ok = client.post("/api/strategies", json={"name": "Gold breakout", "source": "words", "user_text": "buy 20 bar highs", "spec": SPEC})
    assert ok.status_code == 200 and ok.json()["source"] == "words"
    client.delete(f"/api/strategies/{ok.json()['id']}")


def test_own_strategy_reaches_quant_and_cos():
    from backend.desk import DESKS
    sid = client.post("/api/strategies", json={"name": "Gold breakout", "source": "words", "user_text": "buy 20 bar highs above the 100 SMA", "spec": SPEC}).json()["id"]
    d = DESKS["algo"]
    before = dict(d.settings)
    try:
        r = client.post("/api/desk/algo/settings", json={"strategies": [sid, "not-a-strategy"], "pace": 0})
        assert r.json()["settings"]["strategies"] == [sid]           # unknown ids are dropped
        rec = asyncio.run(d.run_cycle("GOLD", "test"))
        mine = rec["strategies"][0]
        assert mine["yours"] is True and mine["words"].startswith("buy 20 bar highs") and "long_entry" in mine["rules"]
        assert rec["score"] == pytest.approx(mine["target"])          # algorithmic desk: the trader's rules alone decide
        assert "Your strategy: 'Gold breakout' says" in rec["cos_say"]
    finally:
        d.settings.update(before)
        client.delete(f"/api/strategies/{sid}")


def test_debate_sees_every_strategy_reading():
    from backend import agents
    q = agents.quant_view([{"name": "A", "target": 1.0}, {"name": "Mine", "target": -1.0}])
    fact = agents.evidence_pool([q])[0]["fact"]
    assert "A +1.00" in fact and "Mine -1.00" in fact
    assert agents.trader_note([]) == ""
    assert agents.trader_note([{"name": "Mine", "target": 0.0}]) == " Your strategy: 'Mine' says stay flat."


def test_keyword_reader_upper_band_breakout():
    from backend.strategy_ai import parse_offline
    spec = parse_offline("Go long when price closes above the upper Bollinger band with ADX above 20. Long only.")
    assert spec["long_entry"] == "close > bb_upper({bb_n}, {bb_k}) and adx(14) > {adx_min}"
    assert spec["params"]["adx_min"] == 20 and spec["allow_short"] is False


# ---------------------------------------------------------------- several manual positions per market
def test_manual_account_opens_separate_positions():
    from backend.broker import BROKER
    BROKER.reset("manual")
    for side in ("buy", "buy", "sell"):
        BROKER.market_order("manual", "GOLD", side, 1, 5)
    pos = [p for p in BROKER.snapshot("manual")["positions"] if p["market"] == "GOLD"]
    assert sorted(p["qty"] for p in pos) == [-1, 1, 1]
    assert client.post("/api/account/manual/close-all").json()["closed"] == 3
    assert BROKER.snapshot("manual")["positions"] == []
    BROKER.reset("algo")                                              # a desk still nets into one position
    BROKER.market_order("algo", "GOLD", "buy", 1, 5)
    BROKER.market_order("algo", "GOLD", "buy", 1, 5)
    assert [p["qty"] for p in BROKER.snapshot("algo")["positions"]] == [2]
    BROKER.reset("algo")


# ---------------------------------------------------------------- the preview's JavaScript engine
@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_preview_engine_matches_python():
    """preview/engine.js and words.js give the same signals, backtests and keyword-reader rules as the backend."""
    r = subprocess.run([sys.executable, str(ROOT / "preview" / "verify.py")], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    assert "checks passed" in r.stdout
