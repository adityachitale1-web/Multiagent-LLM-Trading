"""The Streamlit build: the bridge that answers the page's API calls, the UI folder, events for pollers,
and broker logins that come back to the app's own address."""
import json
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

os.environ.setdefault("DATA_SOURCE", "demo")
os.environ.setdefault("NAVTARK_DATA_DIR", tempfile.mkdtemp())

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from backend import config, streamlit_bridge as bridge  # noqa: E402
from backend import main as app_main  # noqa: E402
from backend.desk import Bus  # noqa: E402
from backend.kite import Kite  # noqa: E402


@pytest.fixture()
def client():
    with TestClient(app_main.app, raise_server_exceptions=False) as c:
        yield c


def test_calls_reach_the_backend_and_only_the_api(client):
    ok = bridge.call(client, {"id": "a-1", "method": "GET", "path": "/api/markets"})
    assert ok["id"] == "a-1" and ok["status"] == 200 and len(ok["data"]["markets"]) > 20
    q = bridge.call(client, {"id": "a-2", "method": "GET", "path": "/api/candles/GOLD?tf=1h&limit=50"})
    assert q["status"] == 200 and len(q["data"]["candles"]) == 50
    missing = bridge.call(client, {"id": "a-3", "method": "GET", "path": "/api/quote/NOPE"})
    assert missing["status"] == 404 and "detail" in missing["data"]
    for bad in ({"id": 1, "path": "/static/js/app.js"}, {"id": 2, "path": "https://example.com/api/x"},
                {"id": 3, "path": "/api/markets", "method": "TRACE"}, {"id": 4}):
        assert bridge.call(client, bad)["status"] == 400


def test_batches_answer_fast_calls_and_carry_slow_ones_over():
    class SlowClient:
        def request(self, method, path, json=None, follow_redirects=False, headers=None):
            if "slow" in path:
                time.sleep(0.6)

            class R:
                status_code = 200

                def json(self_inner):
                    return {"path": path}
            return R()

    me, pool = bridge.new_session(), ThreadPoolExecutor(4)
    first = bridge.process(me, {"seq": 1, "requests": [{"id": "p-1", "path": "/api/fast"}, {"id": "p-2", "path": "/api/slow"}]},
                           SlowClient(), pool, wait_seconds=0.15)
    assert first["seq"] == 1 and [d["id"] for d in first["done"]] == ["p-1"] and first["pending"] == ["p-2"]
    assert bridge.process(me, {"seq": 1, "requests": []}, SlowClient(), pool) is first        # a repeated batch is not run twice
    assert bridge.process(me, None, SlowClient(), pool) is first
    second = bridge.process(me, {"seq": 2, "requests": []}, SlowClient(), pool, wait_seconds=2)   # the page asks again
    assert [d["id"] for d in second["done"]] == ["p-2"] and second["pending"] == [] and not me["jobs"]
    json.dumps(second)                                                                         # answers are plain data


def test_ui_folder_is_self_contained_and_switches_transport(tmp_path):
    out = bridge.build_ui_folder(tmp_path / "ui")
    html = (out / "index.html").read_text()
    assert "window.NAVTARK_STREAMLIT = true" in html and "/static/" not in html
    assert html.index("NAVTARK_STREAMLIT") < html.index("js/app.js")             # the flag is set before the app loads
    assert "body { height: 100%; overflow-y: auto;" in html                      # the iframe has scrolling="no": body scrolls
    for f in ("css/app.css", "js/app.js", "js/ui.js", "js/streamlit.js", "vendor/lightweight-charts.standalone.production.js"):
        assert (out / f).is_file()
    assert "streamlit:setComponentValue" in (out / "js" / "streamlit.js").read_text()


def test_events_for_pollers(client):
    bus = Bus()
    assert bus.since(0) == {"seq": 0, "events": []}
    bus.publish({"type": "say", "text": "one"})
    bus.publish({"type": "ticks", "quotes": [1]})
    bus.publish({"type": "ticks", "quotes": [2]})
    bus.publish({"type": "decision", "id": "d"})
    assert bus.since(0) == {"seq": 4, "events": []}                              # a new page starts from "now"
    got = bus.since(1)
    assert got["seq"] == 4 and [e["type"] for e in got["events"]] == ["ticks", "decision"]
    assert got["events"][0]["quotes"] == [2]                                     # only the newest prices
    assert bus.since(4)["events"] == []
    for i in range(600):
        bus.publish({"type": "say", "text": str(i)})
    assert bus.since(2) == {"seq": 604, "events": []}                            # too far behind: start from "now"
    assert set(client.get("/api/events?since=0").json()) == {"seq", "events"}


def test_broker_login_comes_back_to_the_app_address(client, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "KITE_API_KEY", "key")
    monkeypatch.setattr(config, "KITE_API_SECRET", "secret")
    monkeypatch.setattr(config, "KITE_ACCESS_TOKEN", "")

    def fake_http(method, url, body=None, headers=None, raw=False):
        assert url.endswith("/session/token")
        return {"status": "success", "data": {"access_token": "tok", "user_name": "Test User"}}

    kite = Kite(http=fake_http)
    monkeypatch.setattr(app_main, "KITE", kite)
    monkeypatch.setattr(app_main.FEED, "start_stream", lambda: None)
    url = bridge.call(client, {"id": 1, "path": "/api/kite/login_url"})
    assert url["status"] == 200 and url["data"]["url"].startswith("https://kite.zerodha.com/connect/login")
    assert bridge.call(client, {"id": 2, "path": "/api/nobody/login_url"})["status"] == 404
    assert bridge.login_callback(client, {}) is None and bridge.login_callback(client, {"page": "x"}) is None
    assert bridge.login_callback(client, {"request_token": "r", "status": "success", "state": "forged"}) == ("Kite", False)
    bridge.call(client, {"id": 3, "path": "/api/kite/login_url"})
    assert bridge.login_callback(client, {"request_token": "r", "action": "login", "status": "success", "state": kite._state}) == ("Kite", True)
    assert kite.connected


def test_kite_login_can_finish_from_a_pasted_address(client, tmp_path, monkeypatch):
    """The redirect URL registered with Kite may point at another address (this app on the user's own
    computer); the address that tab ends on, pasted into the app, finishes the login."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "KITE_API_KEY", "key")
    monkeypatch.setattr(config, "KITE_API_SECRET", "secret")
    monkeypatch.setattr(config, "KITE_ACCESS_TOKEN", "")
    kite = Kite(http=lambda *a, **k: {"status": "success", "data": {"access_token": "tok", "user_name": "Test User"}})
    monkeypatch.setattr(app_main, "KITE", kite)
    monkeypatch.setattr(app_main.FEED, "start_stream", lambda: None)
    post = lambda address: bridge.call(client, {"id": 1, "method": "POST", "path": "/api/kite/finish", "body": {"address": address}})
    assert post("http://127.0.0.1:8000/kite/callback")["status"] == 400
    kite.login_url()
    bad = post("http://127.0.0.1:8000/kite/callback?request_token=r&action=login&status=success&state=forged")
    assert bad["status"] == 400 and "did not start from this app" in bad["data"]["detail"] and not kite.connected
    kite.login_url()
    good = post(f"  http://127.0.0.1:8000/kite/callback?action=login&status=success&request_token=r&state={kite._state}\n")
    assert good["status"] == 200 and good["data"]["kite"]["connected"] and kite.connected


def test_streamlit_page_runs(tmp_path):
    """The Streamlit script itself runs without errors (skipped where Streamlit is not installed)."""
    testing = pytest.importorskip("streamlit.testing.v1")
    at = testing.AppTest.from_file(str(config.ROOT / "streamlit_app.py"), default_timeout=60)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
