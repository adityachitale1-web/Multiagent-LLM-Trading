"""LLM access for the agents: Claude (Anthropic API), a local Ollama model, or offline.

Every call asks for JSON that matches a schema (structured output), and every answer is cached
on disk by provider, model, prompt version and inputs, so re-running a backtest or a demo does not
pay twice (proposal §4.8). With provider "offline" no call is made and the agents fall back to
their deterministic, rule-based reasoning.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
import urllib.request

from . import config

log = logging.getLogger(__name__)
PROMPT_VERSION = "v1"
_CACHE_FILE = config.DATA_DIR / "llm_cache.json"
_lock = threading.Lock()
try:
    _cache: dict[str, dict] = json.loads(_CACHE_FILE.read_text()) if _CACHE_FILE.exists() else {}
except Exception:
    _cache = {}


def _save_cache() -> None:
    with _lock:
        if len(_cache) > 5000:
            for k in list(_cache)[: len(_cache) - 5000]:
                _cache.pop(k, None)
        _CACHE_FILE.write_text(json.dumps(_cache))


try:  # LangSmith shows each model call under the agent that made it (only when tracing is on, see tracing.py)
    from langsmith import traceable
except Exception:  # pragma: no cover - langsmith comes with langgraph
    def traceable(*_a, **_k):
        return lambda fn: fn


def _trace_inputs(inputs: dict) -> dict:
    return {"system": inputs.get("system"), "prompt": inputs.get("prompt")}


class LLM:
    def __init__(self, provider: str):
        self.provider = provider
        self._client = None
        self.last_error: str | None = None
        if provider == "anthropic":
            try:
                import anthropic
                self._client = anthropic.AsyncAnthropic()
            except Exception as e:  # missing package or credentials
                log.error("Anthropic client unavailable (%s); agents run offline", e)
                self.provider = "offline"
                self.last_error = str(e)

    @property
    def label(self) -> str:
        return {"anthropic": f"Claude ({config.ANTHROPIC_MODEL})", "ollama": f"Ollama ({config.OLLAMA_MODEL})"}.get(
            self.provider, "Offline rules")

    @property
    def enabled(self) -> bool:
        return self.provider in ("anthropic", "ollama")

    async def json(self, system: str, prompt: str, schema: dict, max_tokens: int = 1500) -> dict | None:
        if not self.enabled:
            return None
        model = config.ANTHROPIC_MODEL if self.provider == "anthropic" else config.OLLAMA_MODEL
        return await self._json(system, prompt, schema, max_tokens, model, langsmith_extra={
            "name": self.label, "metadata": {"ls_provider": self.provider, "ls_model_name": model}})

    @traceable(run_type="llm", name="Agent model call", process_inputs=_trace_inputs)
    async def _json(self, system: str, prompt: str, schema: dict, max_tokens: int, model: str) -> dict | None:
        key = hashlib.sha256(json.dumps([self.provider, model, PROMPT_VERSION, system, prompt]).encode()).hexdigest()
        if key in _cache:
            return _cache[key]
        try:
            if self.provider == "anthropic":
                out = await self._anthropic(system, prompt, schema, max_tokens)
            else:
                out = await asyncio.to_thread(self._ollama, system, prompt, schema)
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {e}"
            log.warning("LLM call failed (%s): %s", self.provider, e)
            return None
        if out is not None:
            _cache[key] = out
            await asyncio.to_thread(_save_cache)
        return out

    async def _anthropic(self, system: str, prompt: str, schema: dict, max_tokens: int) -> dict | None:
        import anthropic
        fmt = {"format": {"type": "json_schema", "schema": schema}, "effort": config.ANTHROPIC_EFFORT}
        kwargs = dict(model=config.ANTHROPIC_MODEL, max_tokens=max_tokens, system=system,
                      messages=[{"role": "user", "content": prompt}], output_config=fmt)
        try:
            # server-side fallback: if the model declines a request, the API retries it on a fallback model
            resp = await self._client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
        except anthropic.BadRequestError:
            resp = await self._client.messages.create(**kwargs)
        if resp.stop_reason == "refusal":
            self.last_error = "model declined the request"
            return None
        text = next((b.text for b in resp.content if b.type == "text"), None)
        return json.loads(text) if text else None

    def _ollama(self, system: str, prompt: str, schema: dict) -> dict | None:
        body = json.dumps({"model": config.OLLAMA_MODEL, "stream": False, "format": schema,
                           "options": {"temperature": 0},
                           "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]})
        req = urllib.request.Request(config.OLLAMA_URL.rstrip("/") + "/api/chat", data=body.encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as r:
            data = json.loads(r.read())
        return json.loads(data["message"]["content"])


AGENT_LLM = LLM(config.AGENT_PROVIDER)
COS_LLM = LLM(config.COS_PROVIDER)


def set_providers(agent: str | None = None, cos: str | None = None) -> None:
    global AGENT_LLM, COS_LLM
    if agent:
        AGENT_LLM = LLM(agent)
    if cos:
        COS_LLM = LLM(cos)
