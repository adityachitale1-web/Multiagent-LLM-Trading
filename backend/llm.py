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
import time
import urllib.request

from . import audit, config

log = logging.getLogger(__name__)
PROMPT_VERSION = "v1"


def route(agent: str | None) -> tuple[str, str]:
    """Latency and cost routing: (tier, Claude model) for an agent. COS and macro synthesis get the
    reasoning model; everything else (monitoring, parsing, the debate) gets the fast one."""
    if agent is None or agent.upper() in config.ROUTE_DEEP_AGENTS:     # unnamed callers (strategy translation) get the big model
        return "deep", config.ANTHROPIC_MODEL
    return "fast", config.ROUTE_FAST_MODEL


def cost_usd(model: str, tokens_in: int, tokens_out: int) -> float | None:
    p = config.MODEL_PRICES.get(model)
    return None if p is None else round((tokens_in * p[0] + tokens_out * p[1]) / 1e6, 8)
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
        if self.provider == "anthropic" and config.ROUTE_FAST_MODEL != config.ANTHROPIC_MODEL:
            return f"Claude ({config.ROUTE_FAST_MODEL} fast / {config.ANTHROPIC_MODEL} deep)"
        return {"anthropic": f"Claude ({config.ANTHROPIC_MODEL})", "ollama": f"Ollama ({config.OLLAMA_MODEL})"}.get(
            self.provider, "Offline rules")

    @property
    def enabled(self) -> bool:
        return self.provider in ("anthropic", "ollama")

    def model_for(self, agent: str | None) -> tuple[str, str]:
        if self.provider == "anthropic":
            return route(agent)
        return ("local" if self.provider == "ollama" else "offline"), (config.OLLAMA_MODEL if self.provider == "ollama" else "rules")

    async def json(self, system: str, prompt: str, schema: dict, max_tokens: int = 1500, agent: str | None = None) -> dict | None:
        if not self.enabled:
            return None
        tier, model = self.model_for(agent)
        return await self._json(system, prompt, schema, max_tokens, model, tier, agent, langsmith_extra={
            "name": f"{agent or 'agent'} · {model}", "metadata": {"ls_provider": self.provider, "ls_model_name": model, "tier": tier}})

    @traceable(run_type="llm", name="Agent model call", process_inputs=_trace_inputs)
    async def _json(self, system: str, prompt: str, schema: dict, max_tokens: int, model: str, tier: str = "deep",
                    agent: str | None = None) -> dict | None:
        key = hashlib.sha256(json.dumps([self.provider, model, PROMPT_VERSION, system, prompt]).encode()).hexdigest()
        entry = {"agent": agent, "provider": self.provider, "model": model, "tier": tier, "prompt_version": PROMPT_VERSION,
                 "system": system, "prompt": prompt, "schema": schema.get("required"), "cache_key": key[:16]}
        if key in _cache:
            audit.record("llm_call", agent or "agent", {**entry, "cached": True, "response": _cache[key],
                                                        "latency_ms": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0})
            return _cache[key]
        t0, usage = time.perf_counter(), {}
        try:
            if self.provider == "anthropic":
                out, usage = await self._anthropic(system, prompt, schema, max_tokens, model, tier)
            else:
                out = await asyncio.to_thread(self._ollama, system, prompt, schema)
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {e}"
            log.warning("LLM call failed (%s): %s", self.provider, e)
            audit.record("llm_call", agent or "agent", {**entry, "cached": False, "error": self.last_error,
                                                        "latency_ms": round((time.perf_counter() - t0) * 1000, 1)})
            return None
        ti, to = int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)
        audit.record("llm_call", agent or "agent", {**entry, "cached": False, "response": out, "served_by": usage.get("model", model),
                                                    "stop_reason": usage.get("stop_reason"), "request_id": usage.get("request_id"),
                                                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                                                    "input_tokens": ti, "output_tokens": to,
                                                    "cost_usd": cost_usd(usage.get("model", model), ti, to) if self.provider == "anthropic" else 0.0})
        if out is not None:
            _cache[key] = out
            await asyncio.to_thread(_save_cache)
        return out

    async def _anthropic(self, system: str, prompt: str, schema: dict, max_tokens: int, model: str | None = None,
                         tier: str = "deep") -> tuple[dict | None, dict]:
        import anthropic
        model = model or config.ANTHROPIC_MODEL
        effort = config.ROUTE_FAST_EFFORT if tier == "fast" else config.ANTHROPIC_EFFORT
        fmt = {"format": {"type": "json_schema", "schema": schema}, "effort": effort}
        kwargs = dict(model=model, max_tokens=max_tokens, system=system,
                      messages=[{"role": "user", "content": prompt}], output_config=fmt)
        if model.startswith("claude-haiku"):
            resp = await self._client.messages.create(**kwargs)     # no server-side fallback on Haiku
        else:
            try:
                # server-side fallback: if the model declines a request, the API retries it on a fallback model
                resp = await self._client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
            except anthropic.BadRequestError:
                resp = await self._client.messages.create(**kwargs)
        u = getattr(resp, "usage", None)
        usage = {"input_tokens": getattr(u, "input_tokens", 0), "output_tokens": getattr(u, "output_tokens", 0),
                 "model": getattr(resp, "model", model), "stop_reason": resp.stop_reason,
                 "request_id": getattr(resp, "_request_id", None)}
        if resp.stop_reason == "refusal":
            self.last_error = "model declined the request"
            return None, usage
        text = next((b.text for b in resp.content if b.type == "text"), None)
        return (json.loads(text) if text else None), usage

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
