"""Sign-in: admin passwords, Google users, roles, the retail/institutional profile, admin-only calls."""
import pytest
from fastapi.testclient import TestClient

from backend import auth, config
from backend.main import app


@pytest.fixture
def on(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setenv("NAVTARK_AUTH", "on")
    monkeypatch.setenv("NAVTARK_ADMIN_PASSWORD_ADITYA", auth.hash_password("correct horse"))
    monkeypatch.setenv("NAVTARK_ADMIN_EMAILS", "boss@example.com")
    monkeypatch.setenv("NAVTARK_SESSION_SECRET", "test-secret")
    monkeypatch.setattr(auth, "_secret", None)
    auth._fails.clear()
    yield TestClient(app)
    monkeypatch.setattr(auth, "_secret", None)


def test_passwords_are_hashed():
    h = auth.hash_password("pw12345678")
    assert h.startswith("scrypt$") and "pw12345678" not in h
    assert auth.verify_password("pw12345678", h) and not auth.verify_password("nope", h)


def test_signed_out_gets_401_but_page_and_sign_in_are_open(on):
    assert on.get("/api/markets").status_code == 401
    assert on.get("/").status_code == 200
    me = on.get("/api/auth/me").json()
    assert me["user"] is None and me["auth"]["enabled"] and me["auth"]["password"]


def test_admin_password_login_and_profile(on):
    bad = on.post("/api/auth/login", json={"username": "aditya", "password": "wrong"})
    assert bad.status_code == 401
    assert on.post("/api/auth/login", json={"username": "karan", "password": "x"}).status_code == 401   # no password set
    r = on.post("/api/auth/login", json={"username": "Aditya", "password": "correct horse", "profile": "institutional"})
    assert r.status_code == 200
    u = on.get("/api/auth/me").json()["user"]
    assert u["id"] == "admin:aditya" and u["role"] == "admin" and u["profile"] == "institutional"
    assert on.get("/api/markets").status_code == 200
    assert on.post("/api/account/manual/reset").status_code == 200
    assert on.get("/api/admin/users").json()["users"][0]["name"] == "Aditya Chitale"
    on.post("/api/auth/logout")
    on.cookies.clear()
    assert on.get("/api/markets").status_code == 401


def test_google_trader_is_limited(on):
    trader = auth.google_user("someone@example.com", "Someone", profile="retail")
    h = {"Authorization": f"Bearer {auth.session_token(trader)}"}
    assert on.get("/api/auth/me", headers=h).json()["user"]["role"] == "trader"
    assert on.get("/api/account/manual", headers=h).status_code == 200
    for method, path in [("POST", "/api/account/manual/reset"), ("POST", "/api/desk/hybrid/settings"),
                         ("POST", "/api/providers"), ("GET", "/api/admin/users"), ("POST", "/api/account/hybrid/close-all")]:
        assert on.request(method, path, headers=h, json={}).status_code == 403, path
    for action in ("start", "pause", "run", "stop"):         # the desk controls are open to everyone (Aditya, 14 Dec)
        assert on.post(f"/api/desk/hybrid/{action}", headers=h).status_code == 200, action
    assert on.post("/api/orders", headers=h, json={"account": "hybrid", "market": "x", "side": "buy", "qty": 1}).status_code == 403
    # the profile was picked at sign-up, so it cannot be changed by the trader
    assert on.post("/api/auth/profile", headers=h, json={"profile": "institutional"}).status_code == 400


def test_google_admin_and_profile_picked_later(on):
    boss = auth.google_user("Boss@Example.com", "Boss")
    assert boss["role"] == "admin" and boss["profile"] is None
    h = {"Authorization": f"Bearer {auth.session_token(boss)}"}
    assert on.post("/api/auth/profile", headers=h, json={"profile": "bad"}).status_code == 400
    assert on.post("/api/auth/profile", headers=h, json={"profile": "retail"}).json()["user"]["profile"] == "retail"
    assert on.post("/api/admin/users/profile", headers=h, json={"id": boss["id"], "profile": "institutional"}).status_code == 200
    assert auth.profile_of(boss["id"]) == "institutional"


def test_tampered_or_expired_tokens_fail(on):
    t = auth.session_token(auth.google_user("a@example.com"))
    body, sig = t.split(".")
    assert auth.user_from_token(body + "." + sig[:-2] + "AA") is None
    assert auth.user_from_token(auth.sign({"kind": "session", "id": "x", "exp": 1})) is None
    assert auth.user_from_token(auth.sign({"kind": "google_state", "exp": 9e9})) is None


def test_google_login_url_carries_profile(on, monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "id.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "s")
    r = on.get("/auth/google/start?profile=retail", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"].startswith(auth.GOOGLE_AUTH_URL)
    from urllib.parse import parse_qs, urlsplit
    state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
    assert auth.unsign(state)["profile"] == "retail"


def test_off_means_everyone_is_local_admin(monkeypatch):
    monkeypatch.setenv("NAVTARK_AUTH", "off")
    c = TestClient(app)
    assert c.get("/api/auth/me").json()["user"]["role"] == "admin"


def test_streamlit_bridge_calls_as_the_signed_in_user(on):
    from backend import streamlit_bridge as bridge
    trader = auth.google_user("t@example.com", "T", profile="retail")
    me = bridge.new_session()
    assert bridge.call(on, {"id": 1, "path": "/api/markets"})["status"] == 401
    me["token"] = auth.session_token(trader)
    assert bridge.call(on, {"id": 2, "path": "/api/auth/me"}, me["token"])["data"]["user"]["id"] == "google:t@example.com"
    from concurrent.futures import ThreadPoolExecutor
    bridge.process(me, {"seq": 1, "requests": [{"id": 3, "method": "POST", "path": "/api/auth/logout"}]}, on, ThreadPoolExecutor(1))
    assert me["logout"] is True
