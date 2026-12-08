"""Connect the app to your LangSmith account:  python connect_langsmith.py

Asks for your LangSmith API key (typing is hidden), checks it against LangSmith, finds out whether
your account is in the US or EU region, and writes the LangSmith lines to .env on this computer.
The key is never printed and never leaves this machine except to LangSmith itself.
.env is git-ignored: do not commit it.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REGIONS = {"US": "https://api.smith.langchain.com", "EU": "https://eu.api.smith.langchain.com"}


def check(url: str, key: str) -> tuple[str, str]:
    """('ok' | 'rejected' | 'unreachable', detail) for one LangSmith address."""
    req = urllib.request.Request(url.rstrip("/") + "/sessions?limit=1", headers={"x-api-key": key, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return ("ok", "") if r.status == 200 else ("rejected", f"HTTP {r.status}")
    except urllib.error.HTTPError as e:
        return ("rejected" if e.code in (401, 403) else "unreachable"), f"HTTP {e.code}"
    except Exception as e:  # no network, proxy, DNS, timeout
        return "unreachable", f"{type(e).__name__}: {e}"


def set_line(lines: list[str], name: str, value: str | None) -> None:
    """Set NAME=value in place (also over a commented-out '# NAME=' line), or comment it out when value is None."""
    pat = re.compile(rf"^\s*#?\s*{re.escape(name)}\s*=")
    hits = [i for i, line in enumerate(lines) if pat.match(line)]
    new = f"{name}={value}" if value is not None else None
    if hits:
        first, rest = hits[0], hits[1:]
        if new is None:
            if not lines[first].lstrip().startswith("#"):
                lines[first] = "# " + lines[first]
        else:
            lines[first] = new
        for i in reversed(rest):
            del lines[i]
    elif new is not None:
        lines.append(new)


def write_env(path: Path, values: dict[str, str | None]) -> None:
    example = ROOT / ".env.example"
    text = path.read_text() if path.exists() else (example.read_text() if example.exists() else "")
    lines = text.splitlines()
    for name, value in values.items():
        set_line(lines, name, value)
    path.write_text("\n".join(lines) + "\n")
    try:
        path.chmod(0o600)          # readable by you only (no effect on Windows)
    except OSError:
        pass


def test_trace(url: str, key: str, project: str) -> str | None:
    """Send one tiny trace so the project shows up in LangSmith. Returns an error text, or None."""
    try:
        from langsmith import Client
        from langsmith.run_trees import RunTree
        client = Client(api_url=url, api_key=key)
        run = RunTree(name="Navtark connection test", run_type="chain", project_name=project, client=client,
                      inputs={"message": "Hello from Navtark"}, tags=["navtark", "connection-test"])
        run.post()
        run.end(outputs={"connected": True})
        run.patch()
        client.flush()
        return None
    except Exception as e:
        return f"{type(e).__name__}: {str(e)[:200]}"


def main() -> int:
    ap = argparse.ArgumentParser(description="Save your LangSmith key to .env and test the connection.")
    ap.add_argument("--project", default="navtark", help="LangSmith project the desk's traces go to")
    ap.add_argument("--env-file", default=str(ROOT / ".env"), help=argparse.SUPPRESS)
    args = ap.parse_args()
    env_file = Path(args.env_file)

    if sys.stdin.isatty():
        key = getpass.getpass("Paste your LangSmith API key and press Enter (it stays hidden): ").strip()
    else:
        key = sys.stdin.readline().strip()
    if not key:
        print("No key entered. Nothing was changed.")
        return 1

    custom = os.getenv("LANGSMITH_ENDPOINT", "").strip()
    places = {"custom": custom} if custom else REGIONS
    found, notes = None, []
    for label, url in places.items():
        state, detail = check(url, key)
        notes.append(f"{label}: {state}{' (' + detail + ')' if detail else ''}")
        if state == "ok":
            found = (label, url)
            break
    if not found and all("rejected" in n for n in notes):
        print("LangSmith did not accept this key (" + "; ".join(notes) + ").")
        print("Nothing was saved. Create a new key in LangSmith under Settings > API Keys and run this again.")
        return 1

    label, url = found or ("US", REGIONS["US"])
    write_env(env_file, {"LANGSMITH_TRACING": "true", "LANGSMITH_API_KEY": key, "LANGSMITH_PROJECT": args.project,
                         "LANGSMITH_ENDPOINT": url if (custom or label == "EU") else None})
    print(f"Saved the LangSmith settings to {env_file} (key ending ...{key[-2:]}). Keep that file private; git ignores it.")
    if not found:
        print("LangSmith could not be reached from here, so the key was saved but NOT tested (" + "; ".join(notes) + ").")
        print("If your account is in the EU region, add LANGSMITH_ENDPOINT=" + REGIONS["EU"] + " to .env.")
        return 2
    site = "https://eu.smith.langchain.com" if label == "EU" else "https://smith.langchain.com"
    print(f"Key accepted by LangSmith ({label} region).")
    err = test_trace(url, key, args.project)
    print(f"A test trace was sent to project '{args.project}'." if err is None else f"The key works, but the test trace failed: {err}")
    print(f"Next: start the app (python run.py), press Run now on the AI Desk, then open {site} > Tracing > {args.project}.")
    print(json.dumps({"connected": True, "region": label, "project": args.project, "test_trace": err is None}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
