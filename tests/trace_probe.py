"""Helper for test_tracing.py, run as its own process so the LangSmith settings are read fresh.

Starts a small stand-in for the LangSmith API on a local port, points the SDK at it with a dummy key,
runs one decision cycle on the Algorithmic desk and prints, as JSON, the runs the SDK uploaded.
"""
import asyncio
import json
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RUNS: list[dict] = []
KEYS: set[str] = set()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _reply(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        info = {"version": "0.18.0", "batch_ingest_config": {
            "use_multipart_endpoint": True, "size_limit": 100, "size_limit_bytes": 20971520,
            "scale_up_nthreads_limit": 4, "scale_up_qsize_trigger": 1000, "scale_down_nempty_trigger": 4}}
        self._reply(info if self.path.startswith("/info") else {})

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        KEYS.add(self.headers.get("x-api-key", ""))
        ctype = self.headers.get("Content-Type", "")
        if "multipart" in ctype:
            boundary = re.search(r"boundary=([^;]+)", ctype).group(1).strip('"').encode()
            for part in body.split(b"--" + boundary):
                head, _, data = part.partition(b"\r\n\r\n")
                if re.search(rb'name="post\.[0-9a-f-]+"', head):
                    RUNS.append(json.loads(data.rstrip(b"\r\n")))
        else:
            try:
                RUNS.extend(json.loads(body or b"{}").get("post", []))
            except Exception:
                pass
        self._reply({})

    do_PATCH = do_POST


def main() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    os.environ.update({"LANGSMITH_TRACING": "true", "LANGSMITH_API_KEY": "local-test-key", "DATA_SOURCE": "demo",
                       "LANGSMITH_ENDPOINT": f"http://127.0.0.1:{server.server_port}", "NO_PROXY": "127.0.0.1,localhost"})
    for k in ("LANGSMITH_PROJECT", "LANGSMITH_AGENT_ID", "LANGSMITH_AGENT_ENVIRONMENT", "LANGCHAIN_PROJECT"):
        os.environ.pop(k, None)
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

    from backend import tracing
    from backend.desk import DESKS

    async def cycle():
        desk = DESKS["algo"]
        desk.settings["pace"] = 0
        return await desk.run_cycle("GOLD", "manual")

    record = asyncio.run(cycle())
    from langsmith.run_trees import get_cached_client
    get_cached_client().flush()
    by_id = {r["id"]: r for r in RUNS}
    print(json.dumps({
        "status": tracing.status(), "path": record["path"], "keys": sorted(KEYS),
        "runs": [{"name": r.get("name"), "parent": by_id.get(r.get("parent_run_id"), {}).get("name"),
                  "project": r.get("session_name"), "tags": r.get("tags") or []} for r in RUNS]}))


if __name__ == "__main__":
    main()
