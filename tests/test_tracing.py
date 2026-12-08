"""LangSmith tracing: off unless asked for, never leaks the key, and uploads one trace per decision."""
import json
import os
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from backend import tracing
from backend.main import app

ROOT = Path(__file__).resolve().parent.parent


def test_off_by_default_and_status_has_no_key():
    if os.getenv("LANGSMITH_TRACING", "").lower() not in ("1", "true", "yes", "on"):
        assert tracing.enabled() is False
    with TestClient(app) as c:
        st = c.get("/api/status").json()["tracing"]
        assert set(st) == {"langsmith", "project", "url", "note"}
        flow = c.get("/api/desk/hybrid/graph").json()
        assert flow["tracing"] == st
        assert "key" not in json.dumps(st).lower()


def test_run_config_names_and_tags_the_trace():
    cfg = tracing.run_config("hybrid", "Hybrid desk", "GOLD", "1h", "manual", "hybrid-GOLD-1")
    assert cfg["configurable"] == {"thread_id": "hybrid-GOLD-1"}
    assert cfg["run_name"] == "Hybrid desk · GOLD 1h"
    assert {"navtark", "desk:hybrid", "market:GOLD", "tf:1h", "paper"} <= set(cfg["tags"])
    assert cfg["metadata"]["paper_money"] is True and cfg["metadata"]["trigger"] == "manual"


def test_tracing_without_a_key_switches_itself_off(tmp_path):
    env = {**os.environ, "LANGSMITH_TRACING": "true", "LANGSMITH_API_KEY": "", "DATA_SOURCE": "demo", "NAVTARK_DATA_DIR": str(tmp_path)}
    env.pop("LANGCHAIN_API_KEY", None)
    out = subprocess.run([sys.executable, "-c", "import os, json; from backend import tracing; "
                          "print(json.dumps([tracing.enabled(), os.environ['LANGSMITH_TRACING'], tracing.status()['note']]))"],
                         cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    on, flag, note = json.loads(out.stdout.strip().splitlines()[-1])
    assert on is False and flag == "false" and "LANGSMITH_API_KEY" in note


def test_a_decision_is_uploaded_as_one_trace_with_a_run_per_node(tmp_path):
    env = {**os.environ, "NAVTARK_DATA_DIR": str(tmp_path)}
    out = subprocess.run([sys.executable, str(ROOT / "tests" / "trace_probe.py")], cwd=ROOT, env=env,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout.strip().splitlines()[-1])
    assert got["status"]["langsmith"] is True and got["status"]["project"] == "navtark"
    assert got["keys"] == ["local-test-key"]                       # the key travels only as the request header
    roots = [r for r in got["runs"] if r["parent"] is None]
    assert [r["name"] for r in roots] == ["Algorithmic desk · GOLD 1h"]
    assert roots[0]["project"] == "navtark" and "desk:algo" in roots[0]["tags"] and "market:GOLD" in roots[0]["tags"]
    nodes = [r["name"] for r in got["runs"] if r["parent"] == roots[0]["name"]]
    assert sorted(nodes) == sorted(got["path"])                    # one child run per node that ran
    assert "local-test-key" not in json.dumps(got["runs"])
