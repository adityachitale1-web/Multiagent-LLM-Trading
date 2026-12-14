"""Navtark on Streamlit:  streamlit run streamlit_app.py

This is the entry point for Streamlit Community Cloud (deploy the repository with this file as the
main file) and it also runs on your own computer. It shows the same app as `python run.py`: the same
pages, the same Python backend, the same paper accounts and agents.

How it works: the app's frontend (frontend/) is loaded as a full-height Streamlit component, the
FastAPI backend runs inside this process, and the page's API calls travel through Streamlit's
component channel (backend/streamlit_bridge.py and frontend/js/streamlit.js explain the details).

Broker logins (Kite, Upstox) come back to this page's own address with the token in the query string,
so the redirect URL registered with the broker must be this app's URL (see the README).
"""
from __future__ import annotations

import os

import streamlit as st
import streamlit.components.v1 as components

st.set_page_config(page_title="Navtark", page_icon="🟣", layout="wide", initial_sidebar_state="collapsed")

# Streamlit secrets (Settings > Secrets on Community Cloud) become environment variables, so keys can
# live there instead of in the repository. This must happen before the backend reads its settings.
try:
    for _k, _v in st.secrets.items():
        if isinstance(_v, (str, int, float, bool)) and str(_v) != "":
            os.environ[_k] = str(_v)
except Exception:  # no secrets configured
    pass

# on a host where the repository folder cannot be written to, keep the paper accounts in a temporary folder
if not os.environ.get("NAVTARK_DATA_DIR"):
    _data = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    try:
        os.makedirs(_data, exist_ok=True)
        with open(os.path.join(_data, ".write-test"), "w"):
            pass
        os.remove(os.path.join(_data, ".write-test"))
    except OSError:
        import tempfile
        os.environ["NAVTARK_DATA_DIR"] = os.path.join(tempfile.gettempdir(), "navtark-data")

# Google sign-in on the hosted app goes through Streamlit's own sign-in (st.login), set up in Streamlit
# secrets under [auth] and [auth.google] (see the README). The backend then needs to know Google is on.
try:
    if "google" in st.secrets.get("auth", {}):
        os.environ["NAVTARK_GOOGLE_VIA_STREAMLIT"] = "1"
except Exception:
    pass

from backend import auth  # noqa: E402
from backend import streamlit_bridge as bridge  # noqa: E402


@st.cache_resource(show_spinner="Starting the trading desk...")
def backend():
    return bridge.start_backend()


@st.cache_resource
def ui_folder() -> str:
    return str(bridge.build_ui_folder())


client, pool = backend()

# a Kite or Upstox login returns here with its token in the address (handled before sign-in: the login
# comes back in a new tab, where an admin who signed in with a password is not signed in yet)
_login = bridge.login_callback(client, {k: st.query_params[k] for k in st.query_params})
if _login:
    st.query_params.clear()
    if _login[1]:
        st.toast(f"Logged in to {_login[0]}. Live prices are on.", icon="✅")
    else:
        st.error(f"The {_login[0]} login did not complete. Click the data chip at the top of the app to try again.")


PROFILE_LABELS = {"retail": "Retail trader", "institutional": "Institutional player"}


def _google_on() -> bool:
    return bool(os.environ.get("NAVTARK_GOOGLE_VIA_STREAMLIT"))


def _logged_in_with_google() -> bool:
    try:
        return _google_on() and bool(st.user.is_logged_in)
    except Exception:
        return False


if st.session_state.pop("_navtark_logout", False):
    st.session_state.pop("navtark_user", None)
    if _logged_in_with_google():
        st.logout()


def signed_in_user() -> dict | None:
    """The signed-in user: an admin from the password form, or a Google account from st.login."""
    if not auth.enabled():
        return dict(auth.LOCAL_ADMIN, profile=auth.profile_of("local"))
    user = st.session_state.get("navtark_user")
    if not user and _logged_in_with_google():
        try:
            user = auth.google_user(st.user.get("email", ""), st.user.get("name", ""), bool(st.user.get("email_verified", True)))
        except auth.AuthError as e:
            st.error(str(e))
            return None
        st.session_state["navtark_user"] = user
    if user:
        user["profile"] = auth.profile_of(user["id"]) or user.get("profile")
    return user


def sign_in_page() -> None:
    """Sign-in / sign-up: choose retail or institutional, then Google (anyone) or a password (admins)."""
    st.markdown("""<style>
      [data-testid="stMainBlockContainer"] { max-width: 460px !important; padding-top: 6vh !important; margin: auto; }
      .stApp, .stApp p, .stApp label, .stApp h1, .stApp h3 { color: #e6e8f5; }
    </style>""", unsafe_allow_html=True)
    st.markdown("<h1 style='margin-bottom:0'>Navtark</h1><p style='opacity:.7;margin-top:2px'>Multi-agent LLM trading desk "
                "· paper money only</p>", unsafe_allow_html=True)
    settings = auth.public_settings()
    profile = st.radio("I am a", list(PROFILE_LABELS), format_func=PROFILE_LABELS.get, horizontal=True,
                       help="Decides which features the app shows you. New accounts only: after sign-up an admin can change it.")
    st.session_state["_navtark_signup_profile"] = profile
    if settings["google"]:
        st.button("Continue with Google", type="primary", use_container_width=True, on_click=st.login, args=("google",))
        st.caption("Anyone can sign in with a Google account.")
    if settings["password"]:
        with st.expander("Admin sign-in (Aditya, Geetanjali, Karan)", expanded=not settings["google"]):
            with st.form("admin_login"):
                username = st.text_input("Username", placeholder="aditya, geetanjali or karan")
                password = st.text_input("Password", type="password")
                if st.form_submit_button("Sign in", use_container_width=True):
                    try:
                        st.session_state["navtark_user"] = auth.admin_login(username, password, profile)
                        st.rerun()
                    except auth.AuthError as e:
                        st.error(str(e))
    if not settings["google"] and not settings["password"]:
        st.warning("Sign-in is switched on but no sign-in method is set up. Add an admin password or Google sign-in "
                   "in Streamlit secrets (see the README).")


def choose_profile_page(user: dict) -> None:
    """A Google account signing in for the first time picks retail or institutional here."""
    st.markdown("""<style>[data-testid="stMainBlockContainer"] { max-width: 460px !important; padding-top: 8vh !important;
      margin: auto; } .stApp, .stApp p, .stApp label, .stApp h3 { color: #e6e8f5; }</style>""", unsafe_allow_html=True)
    st.markdown(f"### Welcome, {user['name']}")
    st.write("One question before you start. It decides which features Navtark shows you.")
    pick = st.radio("I am a", list(PROFILE_LABELS), format_func=PROFILE_LABELS.get, horizontal=True,
                    index=list(PROFILE_LABELS).index(st.session_state.get("_navtark_signup_profile", "retail")))
    c1, c2 = st.columns(2)
    if c1.button("Continue", type="primary", use_container_width=True):
        auth.set_profile(user["id"], pick)
        st.rerun()
    if c2.button("Sign out", use_container_width=True):
        st.session_state["_navtark_logout"] = True
        st.rerun()


USER = signed_in_user()
if not USER:
    sign_in_page()
    st.stop()
if not USER.get("profile"):
    choose_profile_page(USER)
    st.stop()

# the app fills the whole window: no Streamlit padding, header or footer around it
st.markdown("""<style>
  .block-container, [data-testid="stMainBlockContainer"] { padding: 0 !important; max-width: 100% !important; }
  header[data-testid="stHeader"], [data-testid="stToolbar"], footer { display: none !important; }
  [data-testid="stAppViewContainer"], .stApp { background: #0b0d1a; }
  [data-testid="stVerticalBlock"] { gap: 0 !important; }
  iframe { display: block; }
</style>""", unsafe_allow_html=True)

_page = components.declare_component("navtark_ui", path=ui_folder())


@st.fragment
def app_frame() -> None:
    me = st.session_state.setdefault("_navtark", bridge.new_session())
    me["token"] = auth.session_token(USER) if auth.enabled() else None
    answer = bridge.process(me, st.session_state.get("navtark_ui"), client, pool)
    if me.pop("logout", False):                      # the page's "Sign out" (see backend/streamlit_bridge.py)
        st.session_state["_navtark_logout"] = True
        st.session_state.pop("_navtark", None)
        st.rerun(scope="app")
    _page(answer=answer, key="navtark_ui", default=None)


app_frame()
