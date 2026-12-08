"""Optional LangSmith tracing for the desk's LangGraph runs.

Off until there is a key. Settings are read from the environment, then your own .env, then the
committed .env.shared (see config.py). `python connect_langsmith.py` writes your own key to .env:

    LANGSMITH_TRACING=true
    LANGSMITH_API_KEY=<your LangSmith key>
    LANGSMITH_PROJECT=navtark

LangGraph reports to LangSmith by itself once those are set: every decision cycle becomes one trace,
with a child run per node (frame, quant, fund, tech, news, reports, openings, debate_round, synthesis,
cos, risk, exec, record) showing what went in and what the node wrote to the state. This module only
(1) makes sure .env is loaded before LangGraph looks, (2) gives each trace a readable name, tags and
metadata, and (3) tells the app whether tracing is on. The key itself is read by the LangSmith SDK
from the environment and is never returned by any endpoint here.

This module must be imported before langgraph (graph.py does that).
"""
from __future__ import annotations

import os

from . import config  # noqa: F401  (loads .env into the environment)

_TRUE = ("1", "true", "yes", "on")


def _env(name: str) -> str:
    # the SDK accepts the older LANGCHAIN_ prefix too
    return os.getenv(f"LANGSMITH_{name}") or os.getenv(f"LANGCHAIN_{name}") or ""


def _wanted() -> bool:
    return (_env("TRACING") or os.getenv("LANGCHAIN_TRACING_V2", "")).strip().lower() in _TRUE


NOTE = ""
if _env("API_KEY") and not (_env("TRACING") or os.getenv("LANGCHAIN_TRACING_V2")):
    os.environ["LANGSMITH_TRACING"] = "true"          # a key with no on/off line means "trace"
if _wanted() and not _env("API_KEY"):
    # asked for, but no key: switch it off so the SDK does not spam the log with failed uploads
    for _k in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2"):
        if os.getenv(_k):
            os.environ[_k] = "false"
    NOTE = "LANGSMITH_TRACING is on but LANGSMITH_API_KEY is empty, so tracing is off."
elif _wanted() and not (_env("PROJECT") or _env("AGENT_ID")):
    os.environ["LANGSMITH_PROJECT"] = "navtark"

try:  # the SDK remembers settings it has already looked up; make it look again now that ours are loaded
    from langsmith import utils as _ls_utils
    _ls_utils.get_env_var.cache_clear()
except Exception:  # pragma: no cover
    pass


def enabled() -> bool:
    return _wanted() and bool(_env("API_KEY"))


def status() -> dict:
    """What the app may show about tracing. Never includes the key."""
    endpoint = _env("ENDPOINT") or "https://api.smith.langchain.com"
    return {"langsmith": enabled(), "project": (_env("PROJECT") or _env("AGENT_ID") or "default") if enabled() else None,
            "url": "https://eu.smith.langchain.com" if "//eu." in endpoint else "https://smith.langchain.com",
            "note": NOTE}


def run_config(desk: str, label: str, market: str, timeframe: str, trigger: str, thread: str) -> dict:
    """The config for one graph run: its checkpoint thread, plus the name, tags and metadata of its trace."""
    return {"configurable": {"thread_id": thread},
            "run_name": f"{label} · {market} {timeframe}",
            "tags": ["navtark", f"desk:{desk}", f"market:{market}", f"tf:{timeframe}", "paper"],
            "metadata": {"desk": desk, "market": market, "timeframe": timeframe, "trigger": trigger,
                         "data_source": config.DATA_SOURCE, "agent_brain": config.AGENT_PROVIDER,
                         "cos_brain": config.COS_PROVIDER, "paper_money": True}}
