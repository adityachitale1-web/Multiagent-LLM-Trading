"""The desk graphs for LangGraph Studio (see langgraph.json and the README).

`langgraph dev --allow-blocking` serves these two graphs on your machine, and Studio on the LangChain
site (smith.langchain.com/studio) draws them and lets you run a decision step by step:

    hybrid_desk   frame -> QUANT + FUND + TECH + NEWS -> reports -> debate loop -> COS -> RISK -> EXEC
    algo_desk     frame -> QUANT -> reports -> COS -> RISK -> EXEC

Runs started from Studio are real desk cycles on paper money, but they use their own paper accounts
and settings in data/studio, so they never touch what the app is doing at the same time.
"""
from __future__ import annotations

import os
from pathlib import Path

# before anything reads the data folder: keep Studio runs apart from the app's accounts
os.environ.setdefault("NAVTARK_DATA_DIR", str(Path(__file__).resolve().parent.parent / "data" / "studio"))

from . import graph  # noqa: E402
from .desk import DESKS  # noqa: E402

for _desk in DESKS.values():
    _desk.settings["pace"] = 0          # speech-bubble pauses are for the app's animation only

# no checkpointer of our own here: the LangGraph server keeps the checkpoints Studio shows
hybrid = graph.build(DESKS["hybrid"], checkpointer=None)
algo = graph.build(DESKS["algo"], checkpointer=None)
