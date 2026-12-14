"""Trader profiles from the Setup tab: who the user is (retail trader or institutional player), their
goals-quiz answers and the plan the quiz suggested. Saved to data/profiles.json.

Profiles are kept per user id. The sign-in middleware sets `request.state.user` = {"id", "name", "email",
"role", "provider", "profile"}; with sign-in off (or before it exists) everyone is the one user "local".
The retail/institutional choice is made at sign-up and lives on the account (`user["profile"]`); the
profile saved here only stands in for it when the account has none (sign-in off).
The quiz and the recommendations live in the frontend (frontend/js/setup.js), so they also work in the
Claude preview with no server; the backend only checks and stores what the page sends.
"""
from __future__ import annotations

import json
import threading
import time

from . import config

_FILE = config.DATA_DIR / "profiles.json"
# Add a third profile here and in PROFILES in frontend/js/setup.js.
KINDS = ("retail", "institutional")
MAX_BYTES = 20_000


def owner(request) -> str:
    """Whose profile a request reads or writes: the signed-in user if a login set one, else "local"."""
    user = getattr(getattr(request, "state", None), "user", None)
    if isinstance(user, dict):
        user = user.get("id")
    return str(user or "local").strip() or "local"


def account_kind(request) -> str | None:
    """The kind the user picked when signing up, if a login put it on the request."""
    user = getattr(getattr(request, "state", None), "user", None)
    kind = user.get("profile") if isinstance(user, dict) else None
    return kind if kind in KINDS else None


class ProfileStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.items: dict[str, dict] = {}
        if _FILE.exists():
            try:
                self.items = {str(k): v for k, v in json.loads(_FILE.read_text()).items() if isinstance(v, dict)}
            except Exception:
                self.items = {}

    def get(self, user: str) -> dict | None:
        return self.items.get(user)

    def put(self, user: str, body: dict) -> dict:
        kind = body.get("profile")
        if kind not in KINDS:
            raise ValueError(f"profile must be one of: {', '.join(KINDS)}")
        answers = body.get("answers") or {}
        plan = body.get("plan") or {}
        if not isinstance(answers, dict) or not isinstance(plan, dict):
            raise ValueError("answers and plan must be objects")
        rec = {"profile": kind, "answers": answers, "plan": plan, "updated_at": time.time()}
        if len(json.dumps(rec)) > MAX_BYTES:
            raise ValueError("profile is too large")
        with self._lock:
            self.items[user] = rec
            _FILE.write_text(json.dumps(self.items))
        return rec

    def delete(self, user: str) -> None:
        with self._lock:
            if self.items.pop(user, None) is not None:
                _FILE.write_text(json.dumps(self.items))


PROFILES = ProfileStore()
