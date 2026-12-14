"""Audit log: an append-only, hash-chained record of everything the desks do.

Every entry is one JSON line in data/audit/audit.jsonl. It holds what happened (an LLM prompt and its
answer, a call to one of the verified math tools, the state a graph node wrote, a broker request and
its response, a guardrail check, a human approval) plus two hashes:

    prev  = the hash of the entry before it
    hash  = SHA-256 of (prev + this entry's canonical JSON)

Editing, deleting or reordering any earlier line breaks every hash after it, so `verify()` can prove
the file is exactly what was written, in order. Nothing in the app rewrites or truncates the file;
the only write is an append.

Each entry also carries the id of the decision cycle it belongs to (a context variable set by the
desk before it runs its graph), so one decision can be pulled out with every prompt, tool call, node
state and fill that produced it: `for_cycle(cycle_id)`.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from . import config

GENESIS = "0" * 64
AUDIT_DIR = config.DATA_DIR / "audit"
AUDIT_DIR.mkdir(parents=True, exist_ok=True)

KINDS = ("cycle", "node", "llm_call", "tool_call", "guardrail", "broker", "human", "settings", "journal", "calendar")

# the decision cycle (and desk) the current code is working for; asyncio tasks and to_thread copy it
CYCLE: contextvars.ContextVar[str | None] = contextvars.ContextVar("navtark_cycle", default=None)
DESK: contextvars.ContextVar[str | None] = contextvars.ContextVar("navtark_desk", default=None)


def _default(o: Any):
    try:
        import numpy as np
        if isinstance(o, (np.floating, np.integer)):
            return o.item()
        if isinstance(o, np.ndarray):
            return o.tolist()
    except Exception:  # pragma: no cover
        pass
    return str(o)


def canonical(obj: Any) -> str:
    """The exact bytes that are hashed: sorted keys, no spaces, non-JSON values as text."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=_default, ensure_ascii=False)


def _hash(prev: str, body: dict) -> str:
    return hashlib.sha256((prev + canonical(body)).encode()).hexdigest()


class AuditLog:
    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path or AUDIT_DIR / "audit.jsonl")
        self._lock = threading.Lock()
        self.seq, self.head = 0, GENESIS
        if self.path.exists():
            last = self._last_line()
            if last:
                try:
                    e = json.loads(last)
                    self.seq, self.head = int(e["seq"]), e["hash"]
                except Exception:
                    pass   # a damaged tail is reported by verify(); new entries still chain from genesis

    def _last_line(self) -> str:
        with open(self.path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size, block, data = f.tell(), 4096, b""
            while size > 0 and data.count(b"\n") < 2:
                step = min(block, size)
                size -= step
                f.seek(size)
                data = f.read(step) + data
            lines = [x for x in data.splitlines() if x.strip()]
            return lines[-1].decode() if lines else ""

    # ------------------------------------------------------------------ write
    def write(self, kind: str, actor: str, data: dict | None = None, *, cycle: str | None = None,
              desk: str | None = None) -> dict:
        """Append one entry and return it (with its seq and hash)."""
        with self._lock:
            body = {"seq": self.seq + 1, "ts": round(time.time(), 6), "kind": kind, "actor": actor,
                    "desk": desk if desk is not None else DESK.get(), "cycle": cycle if cycle is not None else CYCLE.get(),
                    "data": json.loads(canonical(data or {})), "prev": self.head}
            body["hash"] = _hash(self.head, body)
            line = canonical(body) + "\n"
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
            try:
                os.write(fd, line.encode())
                os.fsync(fd)
            finally:
                os.close(fd)
            self.seq, self.head = body["seq"], body["hash"]
            return body

    # ------------------------------------------------------------------ read
    def entries(self):
        if not self.path.exists():
            return
        with open(self.path, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    yield json.loads(line)

    def query(self, kind: str | None = None, cycle: str | None = None, desk: str | None = None,
              actor: str | None = None, limit: int = 200, before: int | None = None) -> list[dict]:
        """Newest first."""
        out = []
        for e in self.entries():
            if (kind and e["kind"] != kind) or (cycle and e.get("cycle") != cycle) or (desk and e.get("desk") != desk) \
                    or (actor and e.get("actor") != actor) or (before and e["seq"] >= before):
                continue
            out.append(e)
        return out[::-1][:limit]

    def for_cycle(self, cycle: str) -> list[dict]:
        """Every entry of one decision cycle, in the order written."""
        return [e for e in self.entries() if e.get("cycle") == cycle]

    def verify(self) -> dict:
        """Walk the whole chain. ok=False names the first entry whose hash or link does not match."""
        prev, n = GENESIS, 0
        for i, e in enumerate(self.entries()):
            body = {k: v for k, v in e.items() if k != "hash"}
            if e.get("prev") != prev:
                return {"ok": False, "entries": n, "broken_at": e.get("seq", i + 1),
                        "reason": "link to the previous entry does not match (an entry was removed or reordered)"}
            if _hash(prev, body) != e.get("hash"):
                return {"ok": False, "entries": n, "broken_at": e.get("seq", i + 1),
                        "reason": "content does not match its hash (the entry was edited)"}
            prev, n = e["hash"], n + 1
        return {"ok": True, "entries": n, "head": prev, "file": str(self.path)}

    def stats(self) -> dict:
        kinds: dict[str, int] = {}
        cost, tokens_in, tokens_out, calls_by_model = 0.0, 0, 0, {}
        for e in self.entries():
            kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
            if e["kind"] == "llm_call":
                d = e["data"]
                cost += d.get("cost_usd") or 0.0
                tokens_in += d.get("input_tokens") or 0
                tokens_out += d.get("output_tokens") or 0
                k = f"{d.get('tier', '?')} · {d.get('model', '?')}"
                calls_by_model[k] = calls_by_model.get(k, 0) + 1
        return {"entries": self.seq, "head": self.head, "by_kind": kinds, "llm_cost_usd": round(cost, 6),
                "llm_input_tokens": tokens_in, "llm_output_tokens": tokens_out, "llm_calls_by_route": calls_by_model}


LOG = AuditLog()


def record(kind: str, actor: str, data: dict | None = None, **kw) -> dict:
    """Write to the app's audit log. Never lets a logging error stop trading logic."""
    try:
        return LOG.write(kind, actor, data, **kw)
    except Exception as e:  # pragma: no cover - disk full and the like
        import logging
        logging.getLogger(__name__).error("audit write failed: %s", e)
        return {}
