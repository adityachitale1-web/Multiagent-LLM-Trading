"""Runtime settings, read from environment variables (or a .env file in the repo root)."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("NAVTARK_DATA_DIR", ROOT / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)


def _load_dotenv() -> None:
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()

# Market data: "auto" uses Upstox when you are logged in and the demo feed otherwise;
# "upstox" uses Upstox only (no demo fallback); "demo" forces the synthetic feed (offline development).
DATA_SOURCE = os.getenv("DATA_SOURCE", "auto").lower()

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
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:7b-instruct")

# Paper account
BASE_CURRENCY = "INR"
STARTING_CAPITAL = float(os.getenv("STARTING_CAPITAL", "1000000"))  # ₹10 lakh

# How often the desk loop polls prices (seconds)
POLL_SECONDS = float(os.getenv("POLL_SECONDS", "10"))
