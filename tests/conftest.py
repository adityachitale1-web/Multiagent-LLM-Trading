"""Test setup: tests never read the shared LangSmith key and never send traces to the real service.

This runs before any test imports the backend. Tests that exercise tracing start their own process
with their own settings and a local stand-in server.
"""
import os

os.environ["NAVTARK_SHARED_ENV"] = "0"        # do not load .env.shared (see backend/config.py)
os.environ.setdefault("LANGSMITH_TRACING", "false")
os.environ.setdefault("NAVTARK_AUTH", "off")        # sign-in is tested on its own in test_auth.py
os.environ.setdefault("ECON_CALENDAR_FEED", "0")      # tests never call the live economic calendar feed
os.environ.setdefault("NAVTARK_MODELS", "off")         # desks start without the trained models; tests/test_models.py switches them on
