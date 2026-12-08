"""LangSmith tracing: off unless asked for, never leaks the key, and uploads one trace per decision."""
import json
import os
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from backend import tracing
from backend.main import app

ROOT = Path(__file__).resolve().parent.parent


def test_off_by_default_and_status_has_no_key():
    if os.getenv("LANGSMITH_TRACING", "").lower() not in ("1", "true", "yes", "on"):
        assert tracing.enabled() is False
    with TestClient(app) as c:
        st = c.get("/api/status").json()["tracing"]
        assert set(st) == {"langsmith", "project", "url", "note"}
        flow = c.get("/api/desk/hybrid/graph").json()
        assert flow["tracing"] == st
        assert "key" not in json.dumps(st).lower()


def test_run_config_names_and_tags_the_trace():
    cfg = tracing.run_config("hybrid", "Hybrid desk", "GOLD", "1h", "manual", "hybrid-GOLD-1")
    assert cfg["configurable"] == {"thread_id": "hybrid-GOLD-1"}
    assert cfg["run_name"] == "Hybrid desk · GOLD 1h"
    assert {"navtark", "desk:hybrid", "market:GOLD", "tf:1h", "paper"} <= set(cfg["tags"])
    assert cfg["metadata"]["paper_money"] is True and cfg["metadata"]["trigger"] == "manual"


def test_tracing_without_a_key_switches_itself_off(tmp_path):
    env = {**os.environ, "LANGSMITH_TRACING": "true", "LANGSMITH_API_KEY": "", "DATA_SOURCE": "demo", "NAVTARK_DATA_DIR": str(tmp_path)}
    env.pop("LANGCHAIN_API_KEY", None)
    out = subprocess.run([sys.executable, "-c", "import os, json; from backend import tracing; "
                          "print(json.dumps([tracing.enabled(), os.environ['LANGSMITH_TRACING'], tracing.status()['note']]))"],
                         cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    on, flag, note = json.loads(out.stdout.strip().splitlines()[-1])
    assert on is False and flag == "false" and "LANGSMITH_API_KEY" in note


def test_a_decision_is_uploaded_as_one_trace_with_a_run_per_node(tmp_path):
    env = {**os.environ, "NAVTARK_DATA_DIR": str(tmp_path)}
    out = subprocess.run([sys.executable, str(ROOT / "tests" / "trace_probe.py")], cwd=ROOT, env=env,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout.strip().splitlines()[-1])
    assert got["status"]["langsmith"] is True and got["status"]["project"] == "navtark"
    assert got["keys"] == ["local-test-key"]                       # the key travels only as the request header
    roots = [r for r in got["runs"] if r["parent"] is None]
    assert [r["name"] for r in roots] == ["Algorithmic desk · GOLD 1h"]
    assert roots[0]["project"] == "navtark" and "desk:algo" in roots[0]["tags"] and "market:GOLD" in roots[0]["tags"]
    nodes = [r["name"] for r in got["runs"] if r["parent"] == roots[0]["name"]]
    assert sorted(nodes) == sorted(got["path"])                    # one child run per node that ran
    assert "local-test-key" not in json.dumps(got["runs"])


# ---------------------------------------------------------------- connect_langsmith.py
def _stand_in(good_key: str):
    """A local stand-in for LangSmith that accepts one key."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path.startswith("/info"):
                return self._send(200, {"version": "0.18.0", "batch_ingest_config": {
                    "use_multipart_endpoint": True, "size_limit": 100, "size_limit_bytes": 20971520,
                    "scale_up_nthreads_limit": 4, "scale_up_qsize_trigger": 1000, "scale_down_nempty_trigger": 4}})
            ok = self.headers.get("x-api-key") == good_key
            self._send(200 if ok else 401, [] if ok else {"detail": "Invalid token"})

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self._send(200, {})

        do_PATCH = do_POST

    server = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _connect(key: str, env_file: Path, port: int):
    env = {**os.environ, "LANGSMITH_ENDPOINT": f"http://127.0.0.1:{port}", "NO_PROXY": "127.0.0.1,localhost"}
    return subprocess.run([sys.executable, str(ROOT / "connect_langsmith.py"), "--env-file", str(env_file)], input=key + "\n",
                          cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)


def test_connect_script_saves_a_working_key_without_printing_it(tmp_path):
    server = _stand_in("good-key-123456")
    env_file = tmp_path / ".env"
    env_file.write_text("DATA_SOURCE=demo\nLANGSMITH_TRACING=true\nLANGSMITH_API_KEY=\nLANGSMITH_PROJECT=navtark\n")
    out = _connect("good-key-123456", env_file, server.server_port)
    server.shutdown()
    assert out.returncode == 0, out.stdout + out.stderr
    assert "good-key-123456" not in out.stdout + out.stderr
    lines = env_file.read_text().splitlines()
    assert "LANGSMITH_API_KEY=good-key-123456" in lines and "LANGSMITH_TRACING=true" in lines and "DATA_SOURCE=demo" in lines
    assert sum(line.startswith("LANGSMITH_API_KEY=") for line in lines) == 1
    assert json.loads(out.stdout.strip().splitlines()[-1])["connected"] is True


def test_connect_script_saves_nothing_when_the_key_is_rejected(tmp_path):
    server = _stand_in("good-key-123456")
    env_file = tmp_path / ".env"
    out = _connect("wrong-key", env_file, server.server_port)
    server.shutdown()
    assert out.returncode == 1 and not env_file.exists()
    assert "did not accept" in out.stdout and "wrong-key" not in out.stdout


def test_the_only_key_in_the_repo_is_the_shared_one():
    example = (ROOT / ".env.example").read_text()
    assert "lsv2_" not in example
    assert ".env" in (ROOT / ".gitignore").read_text().split()     # your own .env stays out of git
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout
    if tracked:                                                    # in a git checkout: key-shaped text only in .env.shared
        hits = subprocess.run(["git", "grep", "-l", "-E", "lsv2_(pt|sk)_[0-9a-f]{20,}"], cwd=ROOT, capture_output=True, text=True).stdout
        assert set(hits.split()) <= {".env.shared"}
    shared = ROOT / ".env.shared"
    if shared.exists() and tracked:                                # shared secrets appear in no other tracked file
        for line in shared.read_text().splitlines():
            name, _, value = line.partition("=")
            if name in ("KITE_API_SECRET", "KITE_API_KEY", "LANGSMITH_API_KEY") and value:
                found = subprocess.run(["git", "grep", "-l", "-F", value], cwd=ROOT, capture_output=True, text=True).stdout
                assert set(found.split()) <= {".env.shared"}, name


def _settings(tmp_path, extra_env):
    code = ("import os, json; from backend import tracing; from langsmith import utils; "
            "print(json.dumps([tracing.enabled(), tracing.status()['project'], utils.tracing_is_enabled() is True, "
            "os.environ.get('LANGSMITH_API_KEY', '')]))")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("LANGSMITH_", "LANGCHAIN_"))}
    env.update({"DATA_SOURCE": "demo", "NAVTARK_DATA_DIR": str(tmp_path), **extra_env})
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_shared_settings_file_switches_tracing_on_and_your_own_settings_win(tmp_path):
    shared = tmp_path / "shared.env"
    shared.write_text("# shared\nLANGSMITH_TRACING=true\nLANGSMITH_API_KEY=shared-test-key\nLANGSMITH_PROJECT=navtark\n")
    assert _settings(tmp_path, {"NAVTARK_SHARED_ENV": str(shared)}) == [True, "navtark", True, "shared-test-key"]
    # an empty key line (as in a copied .env.example) does not hide the shared key
    assert _settings(tmp_path, {"NAVTARK_SHARED_ENV": str(shared), "LANGSMITH_API_KEY": ""})[3] == "shared-test-key"
    # your own key wins, and LANGSMITH_TRACING=false switches it off
    assert _settings(tmp_path, {"NAVTARK_SHARED_ENV": str(shared), "LANGSMITH_API_KEY": "my-own-key"})[3] == "my-own-key"
    assert _settings(tmp_path, {"NAVTARK_SHARED_ENV": str(shared), "LANGSMITH_TRACING": "false"})[0] is False
    # and with the shared file skipped there is no key at all
    assert _settings(tmp_path, {"NAVTARK_SHARED_ENV": "0"}) == [False, None, False, ""]


def test_studio_graphs_take_a_short_input_and_fill_in_the_rest(tmp_path):
    code = ("import asyncio, json; from backend import studio; "
            "out = asyncio.run(studio.algo.ainvoke({})); "
            "print(json.dumps([out['market'], out['tf'], out['path'], sorted(studio.algo.get_input_jsonschema()['properties'])]))")
    env = {**os.environ, "DATA_SOURCE": "demo", "NAVTARK_DATA_DIR": str(tmp_path), "LANGSMITH_TRACING": "false"}
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    market, tf, path, form = json.loads(out.stdout.strip().splitlines()[-1])
    assert market and tf and path[0] == "frame" and path[-1] == "record"
    assert form == ["market", "tf", "trigger"]
    cfg = json.loads((ROOT / "langgraph.json").read_text())
    assert cfg["graphs"] == {"hybrid_desk": "backend.studio:hybrid", "algo_desk": "backend.studio:algo"}
