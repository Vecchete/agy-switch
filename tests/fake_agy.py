#!/usr/bin/env python3
"""A stand-in for the `agy` command, for the tests: what agy-switch runs of it, and a record of each run.

FAKE_AGY_DIR holds its record (`calls`) and what the test decides:
    usage/<email>.json   what `agy usage --json` answers for that account (its `data`)
    asks-to-sign-in      the accounts, one a line, for which `agy usage` asks to sign in, as agy 1.6.3 does when the
                         sign-in ended and when Google does not answer
    email                the Google account a sign-in ends as
    good-code            the code the sign-in takes (default GOOD-CODE)
    old                  this agy is before `agy login`: its sign-in is the menu of the bare command
    plans                the plan options (one label a line) `agy login` asks for after the good code
    plan-format          how an option is printed, default "{n}. {label}"
    plan-chosen         written by the fake: the number it was given
    token-name           where `agy login` saves the sign-in, relative to ~/.gemini (default: agy 1.5.32's unified
                         file with its companion and the onboarding state; with a name, that file alone)
    token-shape          any content: it saves a flat token ({"refresh_token", "access_token", "email"})
    also-old             it also leaves a stale sign-in of stale@example.com under the old name
    no-email-line        its line after the sign-in names no email ("Done.")
    as-line            its success line is "Signed in as <email> (Google AI Pro)."
    late-token           seconds between `Signed in (...)` and the token file (default 2)
    bad-code          `exit`: a wrong code ends `agy login`; otherwise it asks for the code again

In a terminal the bare command and its options run a session of agy, which fake_session.py stands in for.
"""

import json
import os
import sys
import time
from pathlib import Path

STATE = Path(os.environ.get("FAKE_AGY_DIR") or ".")
HOME = Path(os.environ.get("HOME") or ".")
UNIFIED = "antigravity-cli/antigravity-oauth-token-unified"
LEGACY = "antigravity-cli/antigravity-oauth-token"
TOKEN = HOME / ".gemini" / LEGACY


def existing() -> Path | None:
    """The sign-in file agy 1.5.32 opens: the unified one when its companion exists, else the legacy one."""
    if (HOME / ".gemini" / (UNIFIED + "-session")).exists() and (HOME / ".gemini" / UNIFIED).exists():
        return HOME / ".gemini" / UNIFIED
    return TOKEN if TOKEN.exists() else None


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


def write_token(token: dict, path: Path | None = None) -> None:
    path = path or TOKEN
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        os.ftruncate(fd, 0)
        os.write(fd, json.dumps(token).encode())
    finally:
        os.close(fd)


def usage() -> int:
    path = existing() or TOKEN
    try:
        token = json.loads(path.read_text())
    except (OSError, ValueError):
        print(json.dumps({"status": "ERROR", "error": "not signed in"}))
        return 1
    email = token.get("id_token_email")
    asks = STATE / "asks-to-sign-in"
    if asks.exists() and email in asks.read_text().splitlines():
        print("Error: Please sign in to view account usage. Launch the CLI without arguments to sign in.", file=sys.stderr)
        return 1
    answer = STATE / "usage" / f"{email}.json"
    if not answer.exists():
        print(json.dumps({"status": "ERROR", "error": "quota unavailable"}))
        return 1
    # agy renews its access token as it reads, and writes its token file in place.
    access = token["token"]["access_token"]
    generation = int(access.rsplit("-", 1)[1]) + 1
    token["token"]["access_token"] = access.rsplit("-", 1)[0] + f"-{generation}"
    write_token(token, path)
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


def ask_plan(email: str) -> bool:
    """The plan step after the code: False when the person cancels. Its options are the lines of the `plans` file."""
    labels = (STATE / "plans").read_text().splitlines()
    template = (STATE / "plan-format").read_text().strip("\n") if (STATE / "plan-format").exists() else "{n}. {label}"
    while True:
        print(f"\nSelect a plan for {email}:", flush=True)
        for number, label in enumerate(labels, 1):
            print("  " + template.format(n=number, label=label), flush=True)
        print("- Terms of Service: https://antigravity.google/terms\n- Privacy Policy: https://policies.google.com/privacy\n"
              "Note: sign-in failed for none of these, an error here is no refusal.\n"
              "[Previous] [Done]\n↑/↓ Navigate · enter Toggle", flush=True)
        line = sys.stdin.readline().strip()
        if line == "q":
            print("login cancelled", flush=True)
            return False
        if line.isdigit() and 1 <= int(line) <= len(labels):
            (STATE / "plan-chosen").write_text(line)
            return True
        print(f"Invalid selection {line!r}. Enter a number between 1 and {len(labels)}, or q to cancel.", flush=True)


def save_sign_in(email: str) -> None:
    """Where and how agy saves a sign-in, as the files `token-name`, `token-shape` and `also-old` decide."""
    token = token_for(email)
    if (STATE / "token-shape").exists():
        token = {"refresh_token": token["token"]["refresh_token"], "access_token": token["token"]["access_token"],
                 "email": email}
    if (STATE / "also-old").exists():
        write_token(token_for("stale@example.com"), TOKEN)
    if (STATE / "token-name").exists():
        name = (STATE / "token-name").read_text().strip()
        write_token(token, HOME / ".gemini" / name)
        if name == UNIFIED:
            (HOME / ".gemini" / (UNIFIED + "-session")).write_bytes(b"")
        return
    # What agy 1.5.32's `agy login` writes: the unified file, its empty companion and the onboarding state.
    token = {**token_for(email), "unified": True, "tier_display_name": "Google AI Pro"}
    write_token(token, HOME / ".gemini" / UNIFIED)
    (HOME / ".gemini" / (UNIFIED + "-session")).write_bytes(b"")
    onboarding = HOME / ".gemini" / "antigravity-cli" / "cache" / "onboarding.json"
    onboarding.parent.mkdir(parents=True, exist_ok=True)
    onboarding.write_text(json.dumps({"consumerOnboardingComplete": True, "enterpriseOnboardingComplete": False,
                                      "onboardingComplete": True}))


def login(argv: list[str]) -> int:
    """`agy login --no-browser`; `--help` lists it unless the file `old` says this agy has no such flag."""
    if argv == ["--help"]:
        flags = "" if (STATE / "old").exists() else "  --no-browser  Print the sign-in URL and paste the authorization code\n"
        print(f"Usage: agy login [flags]\n\nSign in to your account\n\nFlags:\n  --help  Show help\n{flags}", end="")
        return 0
    if argv != ["--no-browser"] or (STATE / "old").exists():
        print(f"fake agy: login {' '.join(argv)}", file=sys.stderr)
        return 2
    prompt = "Paste the authorization code (or full callback URL) and press Enter:"
    print("Open this URL in a browser to sign in with Google:\n"
          "  https://accounts.google.com/o/oauth2/auth?client_id=fake&state=abc123\n\n" + prompt, flush=True)
    good = (STATE / "good-code").read_text().strip() if (STATE / "good-code").exists() else "GOOD-CODE"
    mode = (STATE / "bad-code").read_text().strip() if (STATE / "bad-code").exists() else "again"
    while True:
        line = sys.stdin.readline()
        if not line:
            return 1
        if line.strip() == good:
            email = (STATE / "email").read_text().strip()
            if (STATE / "plans").exists():
                time.sleep(0.5)
                if not ask_plan(email):
                    return 1
            said = f"Signed in as {email} (Google AI Pro)." if (STATE / "as-line").exists() else f"Signed in ({email})."
            if (STATE / "no-email-line").exists():
                said = "Done."
            if (STATE / "late-token").exists():
                print(said, flush=True)
                time.sleep(float((STATE / "late-token").read_text() or 2))
                save_sign_in(email)
                return 0
            save_sign_in(email)
            print(said, flush=True)
            return 0
        if mode == "exit":
            print('OAuth: token exchange failed: oauth2: "invalid_grant"', flush=True)
            return 1
        print(prompt, flush=True)


def main(argv: list[str]) -> int:
    record(*argv)
    if argv[:1] == ["usage"]:
        return usage()
    if argv[:1] == ["login"]:
        return login(argv[1:])
    if argv == ["remote-control", "serve"]:
        # As the real agy does on start: it rewrites its sign-in file without the plan, the token as it was.
        path = existing()
        if path is not None:
            token = json.loads(path.read_text())
            token.pop("tier_display_name", None)
            write_token(token, path)
        return 0
    if not argv and not existing():
        return sign_in()
    if sys.stdin.isatty() and argv[:1] != ["acp"]:
        import fake_session
        token = json.loads(existing().read_text())
        return fake_session.main(argv, token.get("id_token_email"))
    if not argv:
        time.sleep(120)
        return 0
    print(f"fake agy: {' '.join(argv)}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
