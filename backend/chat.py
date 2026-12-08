"""Ask Claude: the assistant behind the chat panel on the AI Desk.

The browser owns the conversation and the tools (they are the app's own REST API: read the desk,
save a strategy, backtest it, put it on a desk). This module relays one model turn at a time to
Claude with the API key that stays on the server. When Claude asks for a tool, the browser runs
it and calls again with the result, so everything the assistant does goes through the same
checked endpoints as the buttons on the page. Paper money only: there is no tool that could
send a real order because the app has no real-order code at all.
"""
from __future__ import annotations

import logging
import os

from . import config

log = logging.getLogger(__name__)
MAX_TOKENS = 4000
_client = None


class ChatUnavailable(Exception):
    pass


def available() -> bool:
    """True when a Claude credential is configured: an API key, or an `ant auth login` sign-in."""
    if os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"):
        return True
    # where `ant auth login` keeps its sign-in (only checked for existence, never read)
    dirs = [os.getenv("ANTHROPIC_CONFIG_DIR"), os.path.join(os.path.expanduser("~"), ".config", "anthropic"),
            os.path.join(os.getenv("APPDATA", ""), "Anthropic") if os.getenv("APPDATA") else None]
    return any(d and os.path.isdir(os.path.join(d, "credentials")) for d in dirs)


def _get_client():
    global _client
    if _client is None:
        try:
            import anthropic
            _client = anthropic.AsyncAnthropic()
        except Exception as e:  # package missing or no credentials
            raise ChatUnavailable(f"Claude is not connected ({e}). Add ANTHROPIC_API_KEY to .env and restart.") from e
    return _client


def _clean_tools(tools: list) -> list:
    out = []
    for t in tools or []:
        if isinstance(t, dict) and isinstance(t.get("name"), str):
            out.append({"name": t["name"], "description": str(t.get("description", "")),
                        "input_schema": t.get("input_schema") or {"type": "object", "properties": {}}})
    return out


async def turn(system: str, messages: list, tools: list) -> dict:
    """One Claude turn. Returns {"content": [text and tool_use blocks], "stop_reason": ...}."""
    if not available():
        raise ChatUnavailable("Claude is not connected. Add ANTHROPIC_API_KEY to .env (or run `ant auth login`) and restart.")
    import anthropic
    client = _get_client()
    try:
        resp = await client.messages.create(model=config.ANTHROPIC_MODEL, max_tokens=MAX_TOKENS, system=system,
                                            messages=messages, tools=_clean_tools(tools))
    except anthropic.AuthenticationError as e:
        raise ChatUnavailable("Claude rejected the API key. Check ANTHROPIC_API_KEY in .env and restart.") from e
    except anthropic.APIError as e:
        log.warning("chat turn failed: %s", e)
        raise ChatUnavailable(f"Claude could not answer just now ({type(e).__name__}). Try again in a moment.") from e
    content = []
    for b in resp.content:
        if b.type == "text":
            content.append({"type": "text", "text": b.text})
        elif b.type == "tool_use":
            content.append({"type": "tool_use", "id": b.id, "name": b.name, "input": b.input})
    return {"content": content, "stop_reason": resp.stop_reason, "model": config.ANTHROPIC_MODEL}
