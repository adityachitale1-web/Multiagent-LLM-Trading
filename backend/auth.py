"""Sign-in: who is using the app, and whether they are an admin.

Two kinds of user:

* Admins: Aditya Chitale, Geetanjali Dwivedi and Karan Baid (the group 7 team). They sign in with a
  username and password, or with Google when their Google address is on the admin list.
* Traders: anyone else, signed in with their Google account.

Nothing secret lives in the repository. Each admin's password is stored only as a scrypt hash in an
environment variable (NAVTARK_ADMIN_PASSWORD_<USERNAME>, written by `python set_admin_password.py`),
the Google OAuth client comes from GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET, and the admins' Google
addresses from NAVTARK_ADMIN_EMAILS. All of these go in your own .env or in Streamlit secrets.

A signed-in browser carries a session token (HMAC-signed, 7 days) in the `navtark_session` cookie, or
in an `Authorization: Bearer` header (the Streamlit build adds that header for its signed-in user).

Other parts of the app can ask who is calling with `user_of(request)`: it returns
{"id", "name", "email", "role", "provider"} or None. `id` is stable per person ("admin:aditya" or
"google:<email>"), so it can key per-user data such as a trading profile.

Whether sign-in is required: NAVTARK_AUTH=on (always), off (never; everyone is an admin, for tests and
offline development) or auto (the default: on as soon as an admin password or a Google client is set).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

from . import config

COOKIE = "navtark_session"
SESSION_DAYS = 7
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"

# The group 7 team. Usernames are what they type on the sign-in page.
ADMINS = {
    "aditya": "Aditya Chitale",
    "geetanjali": "Geetanjali Dwivedi",
    "karan": "Karan Baid",
}

# What only admins may do: (HTTP method, path pattern). Everything else needs any signed-in user.
ADMIN_ONLY = [
    ("GET", r"/api/(kite|upstox)/login(_url)?"),           # connect live data (the broker login)
    ("POST", r"/api/(kite|upstox)/(logout|finish)"),
    ("POST", r"/api/data/source"),                          # switch between live and demo prices
    ("POST", r"/api/providers"),                            # which model the agents use
    ("POST", r"/api/account/[^/]+/reset"),                  # wipe a paper account
    ("POST", r"/api/account/(?!manual$)[^/]+/close-all"),   # the desks' own positions
    ("POST", r"/api/positions/(?!manual/)[^/]+/.+"),
    ("DELETE", r"/api/orders/(?!manual/)[^/]+/.+"),
    ("POST", r"/api/desk/[^/]+/settings"),   # a desk's setup; start, pause, stop and run are open to every user
    ("GET", r"/api/admin(/.*)?"),
    ("POST", r"/api/admin(/.*)?"),
]
# Reachable without signing in: the sign-in itself, and broker logins coming back to the app.
PUBLIC = [r"/api/auth(/.*)?", r"/kite/callback", r"/api/kite/callback", r"/api/upstox/callback"]


class AuthError(Exception):
    pass


# ------------------------------------------------------------------ settings (read when used, so tests can change them)
def admin_password_hash(username: str) -> str:
    return os.getenv(f"NAVTARK_ADMIN_PASSWORD_{username.upper()}", "").strip()


def admin_emails() -> set[str]:
    return {e.strip().lower() for e in re.split(r"[,\s;]+", os.getenv("NAVTARK_ADMIN_EMAILS", "")) if e.strip()}


def google_configured() -> bool:
    return bool(os.getenv("GOOGLE_CLIENT_ID") and os.getenv("GOOGLE_CLIENT_SECRET"))


def google_redirect_uri() -> str:
    return os.getenv("GOOGLE_REDIRECT_URI", "http://127.0.0.1:8000/auth/google/callback")


def password_login_configured() -> bool:
    return any(admin_password_hash(u) for u in ADMINS)


def enabled() -> bool:
    mode = os.getenv("NAVTARK_AUTH", "auto").lower()
    if mode in ("on", "1", "true", "yes"):
        return True
    if mode in ("off", "0", "false", "no"):
        return False
    return password_login_configured() or google_configured() or bool(os.getenv("NAVTARK_GOOGLE_VIA_STREAMLIT"))


def public_settings() -> dict:
    """What the sign-in page needs to know (no secrets)."""
    return {"enabled": enabled(), "google": google_configured() or bool(os.getenv("NAVTARK_GOOGLE_VIA_STREAMLIT")),
            "password": password_login_configured(),
            "admins": [{"username": u, "name": n, "password_set": bool(admin_password_hash(u))} for u, n in ADMINS.items()]}


# ------------------------------------------------------------------ passwords
def hash_password(password: str) -> str:
    """scrypt$<salt hex>$<hash hex>: the only form a password is ever stored in."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        kind, salt, want = stored.split("$")
        if kind != "scrypt":
            return False
        got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1, dklen=32)
        return hmac.compare_digest(got.hex(), want)
    except (ValueError, TypeError):
        return False


_fails: dict[str, list[float]] = {}


PROFILES = ("retail", "institutional")


def admin_login(username: str, password: str, profile: str | None = None) -> dict:
    """Check an admin's username and password. Returns the user, or raises AuthError."""
    u = (username or "").strip().lower()
    recent = [t for t in _fails.get(u, []) if time.time() - t < 300]
    if len(recent) >= 5:
        raise AuthError("Too many wrong passwords. Wait five minutes and try again.")
    stored = admin_password_hash(u) if u in ADMINS else ""
    if not stored:
        hashlib.scrypt(b"x", salt=b"0" * 16, n=2 ** 14, r=8, p=1, dklen=32)   # same time as a real check
        _fails[u] = recent + [time.time()]
        raise AuthError("Wrong username or password." if u in ADMINS or not u else "Wrong username or password. "
                        "Only the three admins sign in with a password; everyone else uses Google.")
    if not verify_password(password or "", stored):
        _fails[u] = recent + [time.time()]
        raise AuthError("Wrong username or password.")
    _fails.pop(u, None)
    return remember({"id": f"admin:{u}", "name": ADMINS[u], "email": "", "role": "admin", "provider": "password"}, profile)


def google_user(email: str, name: str = "", verified: bool = True, profile: str | None = None) -> dict:
    """The app's user for a Google account: an admin if the address is on the admin list."""
    email = (email or "").strip().lower()
    if not email or not verified:
        raise AuthError("Google did not confirm this account's email address.")
    role = "admin" if email in admin_emails() else "trader"
    return remember({"id": f"google:{email}", "name": name or email.split("@")[0], "email": email,
                     "role": role, "provider": "google"}, profile)


# ------------------------------------------------------------------ session tokens
_secret_lock = threading.Lock()
_secret: bytes | None = None


def _key() -> bytes:
    """NAVTARK_SESSION_SECRET if set, else a random key kept in the data folder (so sessions survive a
    restart on your computer; on a host whose disk is wiped, everyone signs in again)."""
    global _secret
    with _secret_lock:
        if _secret is None:
            env = os.getenv("NAVTARK_SESSION_SECRET", "")
            if env:
                _secret = env.encode()
            else:
                f = Path(config.DATA_DIR) / "session_secret"
                try:
                    _secret = bytes.fromhex(f.read_text().strip())
                except (OSError, ValueError):
                    _secret = secrets.token_bytes(32)
                    try:
                        f.write_text(_secret.hex())
                        os.chmod(f, 0o600)
                    except OSError:
                        pass
        return _secret


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def sign(payload: dict) -> str:
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    return body + "." + _b64(hmac.new(_key(), body.encode(), hashlib.sha256).digest())


def unsign(token: str) -> dict | None:
    try:
        body, sig = (token or "").split(".")
        if not hmac.compare_digest(_unb64(sig), hmac.new(_key(), body.encode(), hashlib.sha256).digest()):
            return None
        data = json.loads(_unb64(body))
        return data if data.get("exp", 0) > time.time() else None
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


def session_token(user: dict) -> str:
    return sign({**{k: user.get(k, "") for k in ("id", "name", "email", "role", "provider", "profile")},
                 "kind": "session", "exp": int(time.time()) + SESSION_DAYS * 86400})


def user_from_token(token: str) -> dict | None:
    data = unsign(token)
    if not data or data.get("kind") != "session":
        return None
    if data.get("provider") == "password" and not admin_password_hash(data.get("id", "").split(":")[-1]):
        return None
    user = {k: data.get(k, "") for k in ("id", "name", "email", "role", "provider")}
    user["profile"] = data.get("profile") or None
    # an admin removed from the list (or a password admin no longer configured) loses the admin role
    if user["provider"] == "google":
        user["role"] = "admin" if user["email"] in admin_emails() else "trader"
    return user


LOCAL_ADMIN = {"id": "local", "name": "Local user", "email": "", "role": "admin", "provider": "none", "profile": None}


def user_of(request) -> dict | None:
    """The signed-in user of an HTTP request or WebSocket. With sign-in off, everyone is a local admin."""
    if not enabled():
        return dict(LOCAL_ADMIN)
    token = request.cookies.get(COOKIE, "")
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
    user = user_from_token(token) if token else None
    if user:
        user["profile"] = profile_of(user["id"]) or user["profile"]   # the token's copy, if the disk was wiped
    return user


def is_public(path: str) -> bool:
    return any(re.fullmatch(p, path) for p in PUBLIC)


def needs_admin(method: str, path: str) -> bool:
    return any(method == m and re.fullmatch(p, path) for m, p in ADMIN_ONLY)


# ------------------------------------------------------------------ Google sign-in (the app on your computer)
def google_login_url(next_path: str = "/", profile: str | None = None) -> str:
    if not google_configured():
        raise AuthError("Google sign-in is not set up: put GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env and restart.")
    state = sign({"kind": "google_state", "next": next_path if next_path.startswith("/") else "/", "profile": profile,
                  "n": secrets.token_hex(8), "exp": int(time.time()) + 600})
    return GOOGLE_AUTH_URL + "?" + urlencode({
        "client_id": os.getenv("GOOGLE_CLIENT_ID"), "redirect_uri": google_redirect_uri(), "response_type": "code",
        "scope": "openid email profile", "state": state, "prompt": "select_account"})


async def google_finish(code: str, state: str) -> tuple[dict, str]:
    """Exchange Google's code for the user's profile. Returns (user, path to go back to)."""
    import httpx
    st = unsign(state)
    if not st or st.get("kind") != "google_state":
        raise AuthError("This Google sign-in link has expired. Please sign in again.")
    async with httpx.AsyncClient(timeout=15) as http:
        r = await http.post(GOOGLE_TOKEN_URL, data={
            "code": code, "client_id": os.getenv("GOOGLE_CLIENT_ID"), "client_secret": os.getenv("GOOGLE_CLIENT_SECRET"),
            "redirect_uri": google_redirect_uri(), "grant_type": "authorization_code"})
        if r.status_code != 200:
            raise AuthError(f"Google refused the sign-in ({r.status_code}). Check GOOGLE_CLIENT_SECRET and the redirect URI.")
        access = r.json().get("access_token", "")
        info = await http.get(GOOGLE_USERINFO_URL, headers={"Authorization": f"Bearer {access}"})
        if info.status_code != 200:
            raise AuthError("Could not read the Google account's profile.")
        p = info.json()
    return (google_user(p.get("email", ""), p.get("name", ""), bool(p.get("email_verified")), st.get("profile")),
            st.get("next", "/"))


# ------------------------------------------------------------------ who has signed in (the Admin page)
_users_lock = threading.Lock()


def _users_file() -> Path:
    return Path(config.DATA_DIR) / "users.json"


def _load_users() -> dict:
    try:
        return json.loads(_users_file().read_text())
    except (OSError, ValueError):
        return {}


def remember(user: dict, profile: str | None = None) -> dict:
    """Record a sign-in, for the Admin page. `profile` (retail or institutional, picked on the sign-in
    page) is kept the first time only: after that only an admin changes it."""
    with _users_lock:
        users = _load_users()
        now = int(time.time())
        rec = users.get(user["id"], {"first_seen": now, "logins": 0})
        rec.update({k: user[k] for k in ("name", "email", "role", "provider")}, last_seen=now, logins=rec["logins"] + 1)
        if not rec.get("profile") and profile in PROFILES:
            rec["profile"] = profile
        users[user["id"]] = rec
        _save_users(users)
    return {**user, "profile": rec.get("profile")}


def _save_users(users: dict) -> None:
    try:
        _users_file().write_text(json.dumps(users, indent=1))
    except OSError:
        pass


def profile_of(user_id: str) -> str | None:
    with _users_lock:
        return _load_users().get(user_id, {}).get("profile")


def set_profile(user_id: str, profile: str, force: bool = False) -> str:
    """Store whether a user is a retail trader or an institutional player. Without force (an admin
    changing it), only a user who has not picked yet can set it."""
    if profile not in PROFILES:
        raise AuthError("profile must be retail or institutional")
    with _users_lock:
        users = _load_users()
        if user_id not in users:
            if not force and user_id != "local":
                raise AuthError("Unknown user")
            users[user_id] = {"name": user_id, "email": "", "role": "", "provider": "", "first_seen": int(time.time()),
                              "last_seen": int(time.time()), "logins": 0}
        if users[user_id].get("profile") and not force:
            raise AuthError("Your profile was set when you signed up. Ask an admin to change it.")
        users[user_id]["profile"] = profile
        _save_users(users)
    return profile


def list_users() -> list[dict]:
    with _users_lock:
        users = _load_users()
    return sorted(({"id": k, **v} for k, v in users.items()), key=lambda u: -u.get("last_seen", 0))
