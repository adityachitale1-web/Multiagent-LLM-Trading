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

from backend import streamlit_bridge as bridge  # noqa: E402


@st.cache_resource(show_spinner="Starting the trading desk...")
def backend():
    return bridge.start_backend()


@st.cache_resource
def ui_folder() -> str:
    return str(bridge.build_ui_folder())


client, pool = backend()

# a Kite or Upstox login returns here with its token in the address
_login = bridge.login_callback(client, {k: st.query_params[k] for k in st.query_params})
if _login:
    st.query_params.clear()
    if _login[1]:
        st.toast(f"Logged in to {_login[0]}. Live prices are on.", icon="✅")
    else:
        st.error(f"The {_login[0]} login did not complete. Click the data chip at the top of the app to try again.")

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
    answer = bridge.process(me, st.session_state.get("navtark_ui"), client, pool)
    _page(answer=answer, key="navtark_ui", default=None)


app_frame()
