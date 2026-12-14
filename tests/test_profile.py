"""Setup tab profile: saved per user, retail or institutional only, and the sign-up choice wins."""
import os
import tempfile

os.environ.setdefault("DATA_SOURCE", "demo")
os.environ.setdefault("NAVTARK_DATA_DIR", tempfile.mkdtemp(prefix="navtark-test-"))

from types import SimpleNamespace  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

from backend import profile  # noqa: E402
from backend.main import app  # noqa: E402

client = TestClient(app)


def test_profile_round_trip():
    client.delete("/api/profile")
    r = client.get("/api/profile").json()
    assert r["kind"] is None and r["profile"] is None and r["locked"] is False and r["user"] == "local"
    body = {"profile": "institutional", "answers": {"goal": "steady", "markets": ["equities", "forex"]}, "plan": {"desk": "algo"}}
    r = client.put("/api/profile", json=body).json()
    assert r["kind"] == "institutional" and r["profile"]["answers"]["markets"] == ["equities", "forex"]
    assert client.get("/api/profile").json()["profile"]["plan"] == {"desk": "algo"}


def test_profile_rejects_unknown_kind_and_huge_bodies():
    assert client.put("/api/profile", json={"profile": "whale"}).status_code == 400
    assert client.put("/api/profile", json={"profile": "retail", "answers": {"x": "y" * 30000}}).status_code == 400


def test_owner_and_signup_kind_come_from_the_signed_in_user():
    req = SimpleNamespace(state=SimpleNamespace(user={"id": "google:a@b.c", "email": "a@b.c", "profile": "retail"}))
    assert profile.owner(req) == "google:a@b.c"
    assert profile.account_kind(req) == "retail"
    assert profile.owner(SimpleNamespace(state=SimpleNamespace())) == "local"
    assert profile.account_kind(SimpleNamespace(state=SimpleNamespace(user={"id": "x", "profile": None}))) is None
