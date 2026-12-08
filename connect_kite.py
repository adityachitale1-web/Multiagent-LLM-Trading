"""Save your Zerodha Kite Connect app's key and secret on this computer:  python connect_kite.py

Asks for the API key and the API secret of the app you created at https://developers.kite.trade
(typing is hidden) and writes them to .env, which git ignores. Nothing is printed or sent anywhere:
Kite only checks them when you log in from the app.
"""
from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from connect_langsmith import ROOT, write_env

REDIRECT = "http://127.0.0.1:8000/kite/callback"


def ask(label: str) -> str:
    if sys.stdin.isatty():
        return getpass.getpass(f"Paste your Kite {label} and press Enter (it stays hidden): ").strip()
    return sys.stdin.readline().strip()


def main() -> int:
    ap = argparse.ArgumentParser(description="Save your Kite Connect API key and secret to .env.")
    ap.add_argument("--env-file", default=str(ROOT / ".env"), help=argparse.SUPPRESS)
    args = ap.parse_args()
    key, secret = ask("API key"), ask("API secret")
    if not key or not secret:
        print("Both the API key and the API secret are needed. Nothing was changed.")
        return 1
    if key == secret or " " in key or " " in secret:
        print("That does not look like a Kite key and secret (they are two different values without spaces). Nothing was changed.")
        return 1
    env_file = Path(args.env_file)
    write_env(env_file, {"KITE_API_KEY": key, "KITE_API_SECRET": secret})
    print(f"Saved the Kite key and secret to {env_file} (key ending ...{key[-2:]}). Keep that file private; git ignores it.")
    print("Next:")
    print(f"  1. In the Kite developer console, the app's redirect URL must be exactly  {REDIRECT}")
    print("  2. Start the app:  python run.py   and open http://127.0.0.1:8000")
    print("  3. Click the 'DEMO DATA · Connect Kite' chip at the top and log in to Zerodha (once a day).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
