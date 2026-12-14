"""Save your Upstox app's API key and secret on this computer:  python connect_upstox.py

Asks for the API key and the API secret of the app you created at
https://account.upstox.com/developer/apps (typing is hidden) and writes them to .env, which git
ignores. Nothing is printed or sent anywhere: Upstox only checks them when you log in from the app.
Navtark uses Upstox's market data APIs only; it never places an order.
"""
from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from connect_langsmith import ROOT, write_env

REDIRECT = "http://127.0.0.1:8000/api/upstox/callback"


def ask(label: str) -> str:
    if sys.stdin.isatty():
        return getpass.getpass(f"Paste your Upstox {label} and press Enter (it stays hidden): ").strip()
    return sys.stdin.readline().strip()


def main() -> int:
    ap = argparse.ArgumentParser(description="Save your Upstox API key and secret to .env.")
    ap.add_argument("--env-file", default=str(ROOT / ".env"), help=argparse.SUPPRESS)
    args = ap.parse_args()
    key, secret = ask("API key"), ask("API secret")
    if not key or not secret:
        print("Both the API key and the API secret are needed. Nothing was changed.")
        return 1
    if key == secret or " " in key or " " in secret:
        print("That does not look like an Upstox key and secret (they are two different values without spaces). Nothing was changed.")
        return 1
    env_file = Path(args.env_file)
    write_env(env_file, {"UPSTOX_API_KEY": key, "UPSTOX_API_SECRET": secret, "UPSTOX_REDIRECT_URI": REDIRECT})
    print(f"Saved the Upstox key and secret to {env_file} (key ending ...{key[-2:]}). Keep that file private; git ignores it.")
    print("Next:")
    print(f"  1. In Upstox developer apps, the app's redirect URL must be exactly  {REDIRECT}")
    print("  2. Start the app:  python run.py   and open http://127.0.0.1:8000")
    print("  3. Press 'Live' in the top bar, then 'Connect Upstox', and log in to Upstox (once a day).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
