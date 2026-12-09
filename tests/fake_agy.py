#!/usr/bin/env python3
"""A stand-in for the `agy` command, for the tests: what agy-switch runs of it, and a record of each run.

FAKE_AGY_DIR holds its record (`calls`) and what the test decides:
    usage/<email>.json   what `agy usage --json` answers for that account (its `data`)
    email                the Google account a sign-in ends as
    good-code            the code the sign-in takes (default GOOD-CODE)
"""

import json
import os
import sys
import time
from pathlib import Path

STATE = Path(os.environ.get("FAKE_AGY_DIR") or ".")
HOME = Path(os.environ.get("HOME") or ".")
TOKEN = HOME / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"


def record(*words: str) -> None:
    with open(STATE / "calls", "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"argv": list(words), "home": str(HOME),
                                 "key": os.environ.get("GEMINI_API_KEY"),
                                 "dbus": os.environ.get("DBUS_SESSION_BUS_ADDRESS")}) + "\n")


def token_for(email: str, generation: int = 1) -> dict:
    user = email.split("@")[0]
    return {"token": {"access_token": f"ya29.access-{user}-{generation}", "token_type": "Bearer",
                      "refresh_token": f"1//refresh-{user}", "expiry": "2026-12-09T10:00:00Z", "expires_in": 3599},
            "auth_method": "oauth", "id_token_email": email, "writer_id": "fake"}


def write_token(token: dict) -> None:
    TOKEN.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(TOKEN, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        os.ftruncate(fd, 0)
        os.write(fd, json.dumps(token).encode())
    finally:
        os.close(fd)


def usage() -> int:
    try:
        token = json.loads(TOKEN.read_text())
    except (OSError, ValueError):
        print(json.dumps({"status": "ERROR", "error": "not signed in"}))
        return 1
    email = token.get("id_token_email")
    answer = STATE / "usage" / f"{email}.json"
    if not answer.exists():
        print(json.dumps({"status": "ERROR", "error": "quota unavailable"}))
        return 1
    # agy renews its access token as it reads, and writes its token file in place.
    access = token["token"]["access_token"]
    generation = int(access.rsplit("-", 1)[1]) + 1
    token["token"]["access_token"] = access.rsplit("-", 1)[0] + f"-{generation}"
    write_token(token)
    print(json.dumps({"status": "SUCCESS", "command": {"data": json.loads(answer.read_text())}}))
    return 0


def sign_in() -> int:
    print("Welcome to the Antigravity CLI. You are currently not signed in.\nSelect login method:\n"
          "> 1. Google OAuth\n  2. Use a Google Cloud project\n", flush=True)
    sys.stdin.readline()
    print("Open the URL below in your browser:\n"
          "https://accounts.google.com/o/oauth2/auth?client_id=fake&state=abc123\n"
          "After authenticating, copy the code displayed in the browser and paste it below:\n"
          "authorization code...", flush=True)
    good = (STATE / "good-code").read_text().strip() if (STATE / "good-code").exists() else "GOOD-CODE"
    while True:
        line = sys.stdin.readline()
        if not line:
            return 1
        if line.strip() == good:
            write_token(token_for((STATE / "email").read_text().strip()))
            print("Signed in. Starting a session...", flush=True)
            time.sleep(120)
            return 0
        print("Error: invalid authorization code, try again", flush=True)


def main(argv: list[str]) -> int:
    record(*argv)
    if argv[:1] == ["usage"]:
        return usage()
    if not argv:
        if TOKEN.exists():
            time.sleep(120)
            return 0
        return sign_in()
    print(f"fake agy: {' '.join(argv)}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
