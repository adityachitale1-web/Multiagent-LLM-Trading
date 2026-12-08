"""The desk's decision cycle as a LangGraph state graph (backend/graph.py).

Run:  DATA_SOURCE=demo python -m pytest -q
"""
import asyncio
import os
import tempfile

os.environ.setdefault("DATA_SOURCE", "demo")
os.environ.setdefault("NAVTARK_DATA_DIR", tempfile.mkdtemp())

from fastapi.testclient import TestClient  # noqa: E402

from backend import graph  # noqa: E402
from backend.broker import BROKER  # noqa: E402
from backend.desk import DESKS  # noqa: E402
from backend.main import app  # noqa: E402

client = TestClient(app)


def cycle(name, market="GOLD"):
    d = DESKS[name]
    d.settings["pace"] = 0
    BROKER.reset(name)
    return d, asyncio.run(d.run_cycle(market, "test"))


def test_hybrid_graph_shape():
    nodes = set(DESKS["hybrid"].graph.get_graph().nodes)
    assert {"frame", "quant", "fund", "tech", "news", "reports", "openings", "debate_round", "synthesis", "cos", "risk", "exec", "record"} <= nodes
    text = graph.mermaid(DESKS["hybrid"].graph)
    assert "debate_round -.-> debate_round" in text          # the debate is a loop
    assert "risk -.-> exec" in text and "risk -.-> record" in text


def test_algo_graph_has_no_llm_nodes():
    nodes = set(DESKS["algo"].graph.get_graph().nodes)
    assert {"frame", "quant", "reports", "cos", "risk", "exec", "record"} <= nodes
    assert not nodes & {"fund", "tech", "news", "openings", "debate_round", "synthesis"}


def test_hybrid_cycle_path_and_parallel_step():
    d, rec = cycle("hybrid")
    path = rec["path"]
    assert path[0] == "frame" and path[-1] == "record"
    assert sorted(path[1:5]) == ["fund", "news", "quant", "tech"]        # the four run in the same step
    assert path[5:7] == ["reports", "openings"]
    assert path.count("debate_round") == rec["debate"]["rounds"] >= 1
    assert path.index("synthesis") < path.index("cos") < path.index("risk")
    assert ("exec" in path) == (rec["outcome"]["type"] in ("trade", "failed"))
    assert [a["agent"] for a in rec["analysts"]] == ["FUND", "TECH", "NEWS"]   # stable order whatever finished first


def test_checkpoints_of_last_cycle():
    d, rec = cycle("hybrid")
    flow = asyncio.run(d.flow())
    steps = flow["last_cycle"]["steps"]
    assert flow["engine"] == "LangGraph" and "graph TD" in flow["mermaid"]
    assert steps[-1]["ran"] == rec["path"] and steps[-1]["next"] == []
    after_parallel = next(s for s in steps if "reports" in s["next"])
    assert set(after_parallel["analysts"]) == {"FUND", "TECH", "NEWS"} and after_parallel["quant"] is not None
    assert steps[-1]["call"] == rec["action"] and steps[-1]["outcome"] == rec["outcome"]["type"]
    r = client.get("/api/desk/hybrid/graph")
    assert r.status_code == 200 and r.json()["last_cycle"]["steps"][-1]["ran"] == rec["path"]


def test_algo_cycle_skips_debate():
    d, rec = cycle("algo")
    assert rec["path"][:4] == ["frame", "quant", "reports", "cos"]
    assert rec["debate"]["rounds"] == 0 and rec["analysts"] == []
    assert rec["score"] == rec["quant"]["score"]


def test_risk_routes_no_trade_past_exec():
    d = DESKS["algo"]
    before = d.settings["entry_threshold"]
    d.settings["entry_threshold"] = 2.0                      # nothing can clear this bar
    try:
        _, rec = cycle("algo")
    finally:
        d.settings["entry_threshold"] = before
    assert rec["outcome"]["type"] == "no_trade" and "exec" not in rec["path"]


def test_old_checkpoints_are_pruned():
    from backend import desk as desk_mod
    d = DESKS["algo"]
    d.settings["pace"] = 0
    keep, desk_mod.KEEP_CYCLES = desk_mod.KEEP_CYCLES, 2
    try:
        for _ in range(4):
            asyncio.run(d.run_cycle("GOLD", "test"))
        assert len(d.threads) == 2
        assert asyncio.run(graph.steps(d.graph, d.threads[-1]))
    finally:
        desk_mod.KEEP_CYCLES = keep
    BROKER.reset("algo")
