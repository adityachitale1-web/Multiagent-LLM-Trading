"""Record the Oversight tab's data for the Claude preview (which has no server).

    python preview/record_oversight.py OUT.json

Runs the real backend in this process on demo data with its offline agents, in a temporary data
folder: a few Autonomous cycles on both desks (some positions are then closed so the journal has
trades to review), then Co-pilot cycles on the hybrid desk so there are trade cards waiting. It then
saves what the Oversight API returns. Nothing here is invented for the preview: every number is what
the app computed.
"""
import asyncio
import json
import os
import sys
import tempfile

os.environ["DATA_SOURCE"] = "demo"
os.environ["NAVTARK_SHARED_ENV"] = "0"
os.environ["NAVTARK_DATA_DIR"] = tempfile.mkdtemp()
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["ECON_CALENDAR_FEED"] = "0"
os.environ["NAVTARK_MODELS"] = "on"            # the hybrid desk runs with XGBoost, the LSTM and the RL weights
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402

from backend.broker import BROKER  # noqa: E402
from backend.desk import DESKS  # noqa: E402
from backend.main import app  # noqa: E402


def main(out: str) -> None:
    c = TestClient(app)
    get = lambda p: c.get(p).json()                                      # noqa: E731
    for d in DESKS.values():
        d.settings.update(pace=0, entry_threshold=0.05)
    loop = asyncio.new_event_loop()
    for name in ("hybrid", "algo"):
        for mid in DESKS[name].settings["markets"]:
            loop.run_until_complete(DESKS[name].run_cycle(mid, "recording"))
        for p in BROKER.snapshot(name)["positions"][::2]:                # close half, so the journal has trades
            BROKER.close_position(name, p["id"], "manual")
    DESKS["hybrid"].settings["mode"] = "copilot"
    for mid in DESKS["hybrid"].settings["markets"]:
        loop.run_until_complete(DESKS["hybrid"].run_cycle(mid, "recording"))
    get("/api/journal")                                                  # review the closed trades first, so the log has them
    rec = {
        "desks": {n: get(f"/api/desk/{n}") for n in DESKS},
        "cards": {n: get(f"/api/desk/{n}/cards") for n in DESKS},
        "votes": {n: get(f"/api/desk/{n}/votes?limit=25") for n in DESKS},
        "audit": get("/api/audit?limit=1500")["entries"],
        "verify": get("/api/audit/verify"), "stats": get("/api/audit/stats"),
        "journal": get("/api/journal?limit=100"), "weekly": get("/api/journal/weekly"),
        "calendar": get("/api/calendar?days=60"), "pairs": get("/api/correlation/pairs?window=20"),
        "matrix": get("/api/correlation/matrix?window=60"), "knowledge": get("/api/knowledge"), "routing": get("/api/routing"),
        "models": get("/api/models"),
    }
    rec["verify"]["file"] = "recorded in the app"
    rec["cycles"] = {}
    for d in rec["desks"].values():
        for x in d["decisions"][:12]:
            if x.get("cycle"):
                rec["cycles"][x["cycle"]] = get(f"/api/audit/cycle/{x['cycle']}")
    with open(out, "w") as f:
        json.dump(rec, f, separators=(",", ":"))
    print("recorded", out, os.path.getsize(out), "bytes")


if __name__ == "__main__":
    main(sys.argv[1])
