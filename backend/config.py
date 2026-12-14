"""Runtime settings, read from environment variables (or a .env file in the repo root)."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("NAVTARK_DATA_DIR", ROOT / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)


def _load_env_file(env: Path) -> None:
    """Read KEY=value lines into the environment. Whatever is already set wins, and an empty value
    (in the file or already in the environment) counts as not set."""
    if not env.is_file():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.split(" #")[0].strip().strip('"').strip("'")
        if v and not os.environ.get(k):
            os.environ[k] = v


# 1. the real environment, 2. your own .env (git-ignored), 3. .env.shared (committed: settings the
# repository owner chose to share with everyone who has the code, such as the LangSmith key).
# NAVTARK_SHARED_ENV=0 skips the shared file; a path there reads that file instead.
_load_env_file(ROOT / ".env")
_shared = os.getenv("NAVTARK_SHARED_ENV", "")
if _shared != "0":
    _load_env_file(Path(_shared) if _shared else ROOT / ".env.shared")

# Market data: "auto" uses Kite when you are logged in to it, else Upstox when logged in, else the
# demo feed; "kite" or "upstox" uses that one only (a market it cannot price shows demo prices, marked
# as such); "demo" forces the synthetic feed (offline development). An admin can switch this from the
# app (the Live / Demo control in the top bar); the choice is kept in data/data_source.json and wins
# over this setting unless DATA_SOURCE is set to demo.
DATA_SOURCE = os.getenv("DATA_SOURCE", "auto").lower()
DATA_SOURCES = ("auto", "upstox", "kite", "demo")

# Zerodha Kite Connect (data APIs only; needs the paid Connect plan). Create an app at
# https://developers.kite.trade with the redirect URL below, then put its key and secret in .env
# (python connect_kite.py does that). Tokens expire at 6 AM; log in from the app once a day.
KITE_API_KEY = os.getenv("KITE_API_KEY", "")
KITE_API_SECRET = os.getenv("KITE_API_SECRET", "")
KITE_REDIRECT_URI = os.getenv("KITE_REDIRECT_URI", "http://127.0.0.1:8000/kite/callback")   # set in the Kite console
KITE_ACCESS_TOKEN = os.getenv("KITE_ACCESS_TOKEN", "")       # optional: paste a token instead of logging in
KITE_STREAM = os.getenv("KITE_STREAM", "1") == "1"           # WebSocket ticks (needs websocket-client)

# Upstox data APIs (free). Create an app at https://account.upstox.com/developer/apps with the
# redirect URL below, then put its key and secret in .env. Tokens expire daily; log in from the app.
UPSTOX_API_KEY = os.getenv("UPSTOX_API_KEY", "")
UPSTOX_API_SECRET = os.getenv("UPSTOX_API_SECRET", "")
UPSTOX_REDIRECT_URI = os.getenv("UPSTOX_REDIRECT_URI", "http://127.0.0.1:8000/api/upstox/callback")
UPSTOX_ACCESS_TOKEN = os.getenv("UPSTOX_ACCESS_TOKEN", "")   # optional: paste a token instead of logging in
UPSTOX_STREAM = os.getenv("UPSTOX_STREAM", "1") == "1"        # WebSocket ticks (needs websocket-client)

# LLM providers. "anthropic" (Claude API), "ollama" (local open-weight model) or "offline"
# (deterministic, template-based agents: no key needed, free, used for demos and tests).
# The proposal runs analysts on a local model and uses a paid model only for the portfolio
# manager (COS), so the two are configured separately.
AGENT_PROVIDER = os.getenv("AGENT_PROVIDER", "offline").lower()
COS_PROVIDER = os.getenv("COS_PROVIDER", os.getenv("AGENT_PROVIDER", "offline")).lower()
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-opus-5-5")
ANTHROPIC_EFFORT = os.getenv("ANTHROPIC_EFFORT", "low")

# Latency and cost routing (llm.py): high-frequency monitoring and parsing (TECH, NEWS, FUND, the
# BULL/BEAR debate, the journal) goes to a fast, low-cost model; final trade synthesis (COS) and macro
# synthesis go to the larger reasoning model above. Set ROUTE_FAST_MODEL to the same id as
# ANTHROPIC_MODEL to turn routing off.
ROUTE_FAST_MODEL = os.getenv("ROUTE_FAST_MODEL", "claude-haiku-5-5")
ROUTE_FAST_EFFORT = os.getenv("ROUTE_FAST_EFFORT", "low")
ROUTE_DEEP_AGENTS = {a.strip().upper() for a in os.getenv("ROUTE_DEEP_AGENTS", "COS,MACRO").split(",") if a.strip()}
# USD per million tokens (input, output), Anthropic list prices as of Dec 2026; used for the cost column
# of the audit log only. Override with MODEL_PRICES="model:in:out,model:in:out".
MODEL_PRICES = {"claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50)}
for _item in filter(None, os.getenv("MODEL_PRICES", "").split(",")):
    try:
        _mid, _pin, _pout = _item.split(":")
        MODEL_PRICES[_mid.strip()] = (float(_pin), float(_pout))
    except ValueError:
        pass
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:7b-instruct")

# Paper account
BASE_CURRENCY = "INR"
STARTING_CAPITAL = float(os.getenv("STARTING_CAPITAL", "1000000"))  # ₹10 lakh

# How often the desk loop polls prices (seconds)
POLL_SECONDS = float(os.getenv("POLL_SECONDS", "10"))
