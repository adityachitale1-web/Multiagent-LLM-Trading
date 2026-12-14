"""Set up sign-in for Navtark on this computer. Everything goes into .env, which git ignores.

    python set_up_login.py password aditya        # set (or change) an admin's password: aditya, geetanjali or karan
    python set_up_login.py google                 # save the Google OAuth client id and secret
    python set_up_login.py admins a@gmail.com b@gmail.com c@gmail.com   # Google addresses that sign in as admins

Passwords are never stored: only a scrypt hash goes into .env. Each admin can run the password command
on their own copy, or one person can set all three and share each password with its owner privately.
For the hosted app (Streamlit Community Cloud), the command prints the line to paste into the app's
Settings > Secrets instead.
"""
from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from backend.auth import ADMINS, hash_password
from connect_langsmith import ROOT, write_env


def hidden(prompt: str) -> str:
    if sys.stdin.isatty():
        return getpass.getpass(prompt).strip()
    return sys.stdin.readline().strip()


def main() -> int:
    ap = argparse.ArgumentParser(description="Set up Navtark sign-in (admin passwords, Google, admin emails).")
    ap.add_argument("what", choices=["password", "google", "admins"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--env-file", default=str(ROOT / ".env"), help=argparse.SUPPRESS)
    a = ap.parse_args()
    env = Path(a.env_file)

    if a.what == "password":
        user = (a.args[0] if a.args else input(f"Which admin ({', '.join(ADMINS)})? ")).strip().lower()
        if user not in ADMINS:
            print(f"Admins are {', '.join(ADMINS)}. Nothing was changed.")
            return 1
        pw = hidden(f"New password for {ADMINS[user]} (hidden): ")
        if len(pw) < 8:
            print("Use at least 8 characters. Nothing was changed.")
            return 1
        if hidden("Type it again: ") != pw:
            print("The two passwords differ. Nothing was changed.")
            return 1
        name, value = f"NAVTARK_ADMIN_PASSWORD_{user.upper()}", hash_password(pw)
        write_env(env, {name: value})
        print(f"Saved {ADMINS[user]}'s password hash to {env}. Sign in as '{user}' after restarting the app.")
        print("For the hosted app, add this line to Streamlit secrets (it is a hash, not the password):")
        print(f'  {name} = "{value}"')
        return 0

    if a.what == "google":
        cid = hidden("Google OAuth client ID: ")
        secret = hidden("Google OAuth client secret (hidden): ")
        if not cid.endswith(".apps.googleusercontent.com") or not secret:
            print("That does not look like a Google OAuth client (the ID ends in .apps.googleusercontent.com). Nothing was changed.")
            return 1
        write_env(env, {"GOOGLE_CLIENT_ID": cid, "GOOGLE_CLIENT_SECRET": secret})
        print(f"Saved the Google client to {env}.")
        print("In Google Cloud Console, the client's authorised redirect URIs must include:")
        print("  http://127.0.0.1:8000/auth/google/callback          (this computer)")
        print("  https://<your-app>.streamlit.app/oauth2callback      (the hosted app; see the README for its secrets)")
        return 0

    emails = [e.strip().lower() for e in a.args if "@" in e]
    if not emails:
        print("Give the admins' Google addresses, for example: python set_up_login.py admins you@gmail.com")
        return 1
    write_env(env, {"NAVTARK_ADMIN_EMAILS": ",".join(emails)})
    print(f"Saved {len(emails)} admin Google address(es) to {env}. For the hosted app, add to Streamlit secrets:")
    print(f'  NAVTARK_ADMIN_EMAILS = "{",".join(emails)}"')
    return 0


if __name__ == "__main__":
    sys.exit(main())
