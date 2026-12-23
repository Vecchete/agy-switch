#!/usr/bin/env python3
"""Breaks one guard at a time and runs the tests that must catch it. A mutant that stays green is a guard no test
holds. Run it in a test container (tests/run-mutants.sh), never on the machine itself.

Usage: tests/mutants.py [-j JOBS] [NAME...]
"""

from __future__ import annotations

import argparse
import concurrent.futures
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# (name, file, text of the file, what replaces it, the tests that must fail)
MUTANTS = [
    ("waiting-sign-in-not-kept", "agy_switch/live.py",
     "        if login_account is None and block is not None:", "        if False:", "test_switch.Adoption"),
    ("copy-back-by-active", "agy_switch/live.py",
     "        login_account = store.find_by_key(login.key)\n",
     "        login_account = next((found for found in store.accounts() if found[\"id\"] == store.group(store.state(), store.state()[\"active_group\"]).get(\"active\")), None)\n",
     "test_switch.Usage test_switch.Adoption"),
    ("token-not-in-place", "agy_switch/live.py",
     "        writes.append((files.auth_file(None, name), json.dumps(auth).encode(\"utf-8\"), 0o600))",
     "        writes.append((files.auth_file(None, name), json.dumps(auth).encode(\"utf-8\"), None))", "test_switch.Switching"),
    ("profile-rest-changed", "agy_switch/live.py",
     "    if text and not text.endswith(\"\\n\"):\n        text += \"\\n\"\n    return text + (\"\\n\" if text else \"\") + block",
     "    return text.rstrip() + \"\\n\" + block", "test_switch.Switching"),
    ("proxy-takes-the-model-provider", "agy_switch/live.py",
     "    owns_provider = account.get(\"group\") != \"proxy\"", "    owns_provider = True", "test_switch.Switching"),
    ("no-model-provider-for-a-key", "agy_switch/live.py",
     "        provider = \"gemini\"", "        provider = None", "test_switch.Switching"),
    ("sign-in-in-the-real-home", "agy_switch/signin.py",
     "        env = daemon.child_env(HOME=str(base), **_SSH)",
     "        env = daemon.child_env(**_SSH)", "test_switch.SignIn"),
    ("code-taken-when-none-is-asked", "agy_switch/signin.py",
     "    if state.get(\"state\") != \"enter-code\":", "    if False:", "test_switch.SignIn"),
    ("two-sign-ins", "agy_switch/signin.py",
     "    if under_way(store):\n        raise Refused(\"in-progress\"", "    if False:\n        raise Refused(\"in-progress\"",
     "test_switch.SignIn"),
    ("sign-in-never-expires", "agy_switch/signin.py",
     "        if now() > float(state.get(\"expires_at\") or 0) + 30:", "        if False:", "test_switch.SignIn"),
    ("renewal-of-another-account", "agy_switch/signin.py",
     "            if account.get(\"key\") != identity.key:", "            if False:", "test_switch.SignIn"),
    ("a-refused-code-ends-the-sign-in", "agy_switch/signin.py",
     "            if got and not console.exited():\n                words =",
     "            if False:\n                words =", "test_switch.SignIn"),
    ("a-cloud-plan-is-chosen", "agy_switch/signin.py",
     "        if not _NOT_OWN_PLAN.search(plan[1]):", "        if True:", "test_switch.SignIn"),
    ("a-later-screen-word-is-a-refusal", "agy_switch/signin.py",
     "        if _PLAN.search(new):\n            return \"plan\"", "        if _PLAN.search(new):\n            return \"oauth\"",
     "test_switch.SignIn"),
    ("the-token-file-is-not-waited-for", "agy_switch/signin.py",
     "            if _signed(base) is None:\n                console.wait(", "            if False:\n                console.wait(",
     "test_switch.SignIn"),
    ("the-old-name-is-read-first", "agy_switch/identity.py",
     "    for name in AUTH_NAMES:\n        if not all(",
     "    for name in reversed(AUTH_NAMES):\n        if not all(", "test_switch.AgyFileNames"),
    ("the-other-name-is-not-moved-aside", "agy_switch/live.py",
     "        if account.get(\"kind\") == \"login\":\n            move_aside(name)",
     "        if False:\n            move_aside(name)", "test_switch.AgyFileNames"),
    ("an-account-goes-back-under-the-old-name", "agy_switch/live.py",
     "        name = files.written_name(str(account.get(\"auth_name\") or files.LEGACY_NAME))",
     "        name = files.LEGACY_NAME", "test_switch.AgyFileNames"),
    ("a-lost-sign-in-is-not-kept-for-a-look", "agy_switch/signin.py",
     "                if got == \"signed\" and _found(base) is None:", "                if False:",
     "test_switch.SignIn"),
    ("the-companion-is-left-behind-on-a-switch", "agy_switch/files.py",
     "    return list(AUTH_NAMES) + [extra for name in AUTH_NAMES for extra in COMPANIONS.get(name, ())]",
     "    return list(AUTH_NAMES)", "test_switch.AgyFileNames"),
    ("the-unified-file-wins-without-its-companion", "agy_switch/identity.py",
     "        if not all(auth_file(base, extra).exists() for extra in COMPANIONS.get(name, ())):",
     "        if False:", "test_switch.AgyFileNames"),
    ("a-jetski-name-is-written-back-as-it-was", "agy_switch/files.py",
     "    return LEGACY_NAME if name in JETSKI_NAMES else name", "    return name", "test_switch.AgyFileNames"),
    ("the-plan-flips-back-to-a-google-account", "agy_switch/live.py",
     "            if plan:\n                login_account[\"title\"] = plan",
     "            login_account[\"title\"] = plan or \"Google account\"", "test_switch.SignIn"),
    ("a-new-plan-is-not-taken", "agy_switch/live.py",
     "            if plan:\n                login_account[\"title\"] = plan", "            if False:\n                login_account[\"title\"] = plan",
     "test_switch.SignIn"),
    ("the-companion-is-forgotten", "agy_switch/live.py",
     "        for extra in files.COMPANIONS.get(name, ()):\n            writes.append(",
     "        for extra in ():\n            writes.append(",
     "test_switch.AgyFileNames"),
    ("onboarding-is-not-merged", "agy_switch/files.py",
     "    merged = dict(current)\n    for key, value in kept.items():",
     "    return None\n    merged = dict(current)\n    for key, value in kept.items():", "test_switch.AgyFileNames"),
    ("onboarding-flag-turned-off", "agy_switch/files.py",
     "        elif key not in merged:\n            merged[key] = value", "        else:\n            merged[key] = value",
     "test_switch.AgyFileNames"),
    ("an-old-agy-takes-the-login-command", "agy_switch/signin.py",
     "    return \"--no-browser\" in done.stdout + done.stderr", "    return True", "test_switch.SignIn"),
    ("keyring-inherited","agy_switch/daemon.py",
     "_DROPPED = (\"GEMINI_API_KEY\", \"GOOGLE_API_KEY\", \"GOOGLE_GEMINI_BASE_URL\", \"DBUS_SESSION_BUS_ADDRESS\")",
     "_DROPPED = (\"GOOGLE_API_KEY\",)", "test_switch.Usage"),
    ("renewal-not-kept", "agy_switch/usage.py",
     "        account[\"auth\"] = renewed\n        store.save(account)\n", "", "test_switch.Usage"),
    ("read-in-the-live-home", "agy_switch/usage.py",
     "    if active:\n        return parse_usage(_agy_usage(files.home()))",
     "    if True:\n        return parse_usage(_agy_usage(files.home()))", "test_switch.Usage"),
    ("a-family-ignored", "agy_switch/rotation.py",
     "        if used is None or used < 100 or not (_long(label) or five_hour):",
     "        if used is None or used < 100 or \"Claude\" in label or not (_long(label) or five_hour):",
     "test_switch.Usage"),
    ("five-hour-ignored", "agy_switch/rotation.py",
     "not (_long(label) or five_hour):", "not _long(label):", "test_switch.Usage"),
    ("five-hour-always", "agy_switch/rotation.py",
     "not (_long(label) or five_hour):", "False:", "test_switch.Usage"),
    ("switch-with-room", "agy_switch/ops.py",
     "    if current is not None and rotation.room(current, found.get(current[\"id\"], {}),",
     "    if False and rotation.room(current, found.get(current[\"id\"], {}),", "test_switch.Usage"),
    ("a-refusal-unheard", "agy_switch/ops.py",
     "    if refused and current is not None:\n        _refuse(store, current, refused, until)\n", "", "test_switch.Usage"),
    ("a-refusal-s-moment-ignored", "agy_switch/ops.py",
     "until if until and until > now() else now() + REFUSED_FOR", "now() + REFUSED_FOR", "test_switch.Usage"),
    ("a-refusal-with-rotation-off-unheard", "agy_switch/ops.py",
     "    if refused and current is not None:", "    if refused and current is not None and group.get(\"auto\"):",
     "test_switch.Usage"),
    ("an-ended-sign-in-has-room", "agy_switch/ops.py",
     "    _ended_sign_ins(store, accounts, found)\n", "", "test_switch.Usage"),
    ("google-away-signs-everyone-out", "agy_switch/ops.py",
     "        if asked and any(abs(float(found[other[\"id\"]].get(\"at\") or 0) - asked) <= SAME_TIME for other in logins):",
     "        if asked:", "test_switch.Usage"),
    ("a-sign-in-that-works-stays-out", "agy_switch/ops.py",
     "        elif not asked and account.get(\"refused_for\") == \"ended\" and", "        elif False and",
     "test_switch.Usage"),
    ("a-reading-lifts-a-sign-in-google-refused", "agy_switch/ops.py",
     "        elif not asked and account.get(\"refused_for\") == \"ended\" and",
     "        elif not asked and account.get(\"refused_for\") in (\"ended\", \"sign-in\") and", "test_switch.Usage"),
    ("a-signed-out-account-waits-for-a-moment", "agy_switch/rotation.py",
     "        signed_out = account.get(\"refused_for\") in (\"sign-in\", \"ended\")\n", "        signed_out = False\n",
     "test_switch.Usage"),
    ("a-new-sign-in-stays-out", "agy_switch/live.py",
     "login_account.get(\"refused_for\") == \"ended\" or (another and login_account.get(\"refused_for\") == \"sign-in\"):",
     "login_account.get(\"refused_for\") == \"ended\":", "test_switch.Usage"),
    ("a-renewal-lifts-a-sign-in-google-refused", "agy_switch/live.py",
     "(another and login_account.get(\"refused_for\") == \"sign-in\")",
     "login_account.get(\"refused_for\") == \"sign-in\"", "test_switch.Usage"),
    ("a-new-sign-in-lifts-a-limit", "agy_switch/live.py",
     "            if login_account.get(\"refused_for\") == \"ended\" or (another", "            if True or (another",
     "test_switch.Usage"),
    ("empty-group-taken", "agy_switch/ops.py",
     "    if not accounts:\n        raise Refused(\"empty\"", "    if False:\n        raise Refused(\"empty\"",
     "test_switch.Groups"),
    ("active-deleted", "agy_switch/ops.py",
     "    if live_id(store) == account[\"id\"]:\n        raise Refused(\"active\"",
     "    if False:\n        raise Refused(\"active\"", "test_switch.Switching"),
    ("same-key-asked-twice", "agy_switch/ops.py",
     "    existing = store.find_by_key(identity.key)\n    if existing is not None:\n        raise Refused(\"exists\"",
     "    existing = None\n    if existing is not None:\n        raise Refused(\"exists\"", "test_switch.Keys"),
    ("key-not-checked", "agy_switch/ops.py",
     "    \"\"\"Asks the vendor or the gateway whether it knows the key: a refusal refuses it, silence lets it in.\"\"\"\n",
     "    \"\"\"Asks the vendor or the gateway whether it knows the key: a refusal refuses it, silence lets it in.\"\"\"\n    return\n",
     "test_switch.Keys"),
    ("a-session-in-tmux-stays-where-it-is", "agy_switch/ops.py",
     "    if coming and wait:\n        sessions.follow(store)\n", "    if coming and wait:\n        pass\n",
     "test_sessions.ASwitch"),
    ("a-switch-by-hand-brings-none-along", "agy_switch/ops.py",
     "        sessions.follow_in_background()\n", "        pass\n", "test_sessions.ASwitch"),
    ("a-program-waits-for-the-sessions", "agy_switch/ops.py",
     "    _after_switch(store, notes, chosen, wait=refused is None)", "    _after_switch(store, notes, chosen, wait=True)",
     "test_sessions.AMomentToWait"),
    ("one-that-waited-for-a-moment-is-forgotten", "agy_switch/ops.py",
     "    if not result[\"changed\"]:\n        sessions.follow(store)\n", "    if not result[\"changed\"]:\n",
     "test_sessions.AMomentToWait"),
    ("the-one-that-came-back-is-left-behind", "agy_switch/ops.py",
     " if pid not in coming and sessions.from_before(store, pid)]", " if pid not in coming]", "test_sessions.ASwitch"),
    ("a-renewed-sign-in-moves-none", "agy_switch/signin.py",
     "                ops.moved(store)\n", "", "test_sessions.ASwitch"),
    ("what-is-typed-is-lost", "agy_switch/sessions.py",
     "and lines[-1].lstrip().startswith(WAITS) and not UNDER_WAY", "and not UNDER_WAY",
     "test_sessions.AMomentToWait test_sessions.WhatAScreenSays"),
    ("a-task-in-the-background-is-ended", "agy_switch/sessions.py",
     " and not UNDER_WAY.search(lines[-1])", "", "test_sessions.WhatAScreenSays"),
    ("one-look-is-enough", "agy_switch/sessions.py",
     "    return lines if _screen(session) == lines else None", "    return lines", "test_sessions.WhatAScreenSays"),
    ("copy-mode-is-no-reason-to-wait", "agy_switch/sessions.py",
     "    if pane is None or pane[\"mode\"] or not", "    if pane is None or not", "test_sessions.WhatAScreenSays"),
    ("one-behind-another-program-is-ended", "agy_switch/sessions.py",
     "or not _foreground(session[\"pid\"]) or not waits(lines):", "or not waits(lines):",
     "test_sessions.WhatAScreenSays"),
    ("the-second-press-reaches-the-shell", "agy_switch/sessions.py",
     "    if _alive(session[\"pid\"]) and asks() and _foreground(session[\"pid\"]):\n", "    if True:\n",
     "test_sessions.ASwitch"),
    ("no-message-after-a-limit", "agy_switch/sessions.py",
     "        if stopped:\n            words +=", "        if False:\n            words +=", "test_sessions.ALimit"),
    ("a-message-after-any-error", "agy_switch/sessions.py",
     "    if said and LIMITED.match(said.group(1)):", "    if said:", "test_sessions.ALimit"),
    ("a-limit-of-an-earlier-turn-counts", "agy_switch/sessions.py",
     "if index > asked and line.startswith(\"⚠\")", "if line.startswith(\"⚠\")", "test_sessions.ALimit"),
    ("a-narrow-pane-hides-the-limit", "agy_switch/sessions.py",
     "_FAILED.match(\" \".join(line for line in above[failed:] if line))", "_FAILED.match(above[failed])",
     "test_sessions.ALimit"),
    ("its-options-are-lost", "agy_switch/sessions.py",
     "    words = [program, *options_of(session[\"words\"])]", "    words = [program]", "test_sessions.ASwitch"),
    ("its-conversation-is-lost", "agy_switch/sessions.py",
     "        words.append(f\"--conversation={session['conversation']}\")\n", "", "test_sessions.ASwitch"),
    ("it-comes-back-in-another-folder", "agy_switch/sessions.py",
     "        if elsewhere:\n            line =", "        if False:\n            line =", "test_sessions.ASwitch"),
    ("a-session-of-another-home-is-ended", "agy_switch/sessions.py",
     "os.path.realpath(environ.get(\"HOME\") or \"/\") != os.path.realpath(str(files.home())):", "False:",
     "test_sessions.LeftAlone"),
    ("a-session-of-the-shared-server-is-ended", "agy_switch/sessions.py",
     "        if shared and not held:", "        if False:", "test_sessions.LeftAlone"),
    ("a-pane-closes-with-its-script", "agy_switch/sessions.py",
     "    if not own and shell is None:", "    if False:", "test_sessions.LeftAlone"),
    ("a-key-ends-the-sessions", "agy_switch/sessions.py",
     "    if not moment or not _on_a_sign_in(store):", "    if not moment:", "test_sessions.LeftAlone"),
    ("one-from-after-the-switch-is-ended", "agy_switch/sessions.py",
     "session[\"start\"] is not None and session[\"start\"] < moment", "session[\"start\"] is not None",
     "test_sessions.ASwitch"),
    ("the-pane-keeps-our-option", "agy_switch/sessions.py",
     "        _tmux(socket, \"set-option\", \"-p\", \"-u\", \"-t\", pane, \"remain-on-exit\")\n", "",
     "test_sessions.ASwitch"),
    ("yep-anywhere-s-sessions-are-counted", "agy_switch/daemon.py",
     "if \"acp\" not in words[1:2] or not _of_yep_anywhere(pid)]", "]", "test_sessions.LeftAlone"),
    ("none-goes-on-after-a-reset", "agy_switch/ops.py",
     "            sessions.go_on_again(store, read_at)\n", "            pass\n", "test_sessions.AReset"),
    ("on-a-reading-from-before-the-limit", "agy_switch/sessions.py",
     "read_at < written + REFUSAL or ", "", "test_sessions.AReset"),
    ("over-and-over", "agy_switch/sessions.py",
     "len(_again_times(conversation)) >= AGAIN_MOST", "False", "test_sessions.AReset"),
    ("after-a-reset-with-rotation-off", "agy_switch/ops.py",
     "    if account is None or not group.get(\"auto\"):\n        return None\n",
     "    if account is None:\n        return None\n", "test_sessions.AReset"),
    ("while-the-5-hour-limit-is-used-up", "agy_switch/ops.py",
     "not rotation.room(account, reading, five_hour=True)[0]:",
     "not rotation.room(account, reading, five_hour=bool(group.get(\"five_hour\")))[0]:", "test_sessions.AReset"),
    ("a-sign-in-google-refuses-is-tried-again", "agy_switch/sessions.py",
     "stopped_by(lines) == \"limit\" and _type", "stopped_by(lines) and _type", "test_sessions.AReset"),
    ("words-on-stdout", "agy_switch/cli.py",
     "    if as_json:\n        answer = {\"protocol\": PROTOCOL, \"ok\": True}",
     "    if as_json:\n        print(\"done\")\n        answer = {\"protocol\": PROTOCOL, \"ok\": True}",
     "test_switch.Envelope"),
]


def run(mutant: tuple[str, str, str, str, str]) -> tuple[str, bool, str]:
    name, target, old, new, tests = mutant
    work = Path(tempfile.mkdtemp(prefix=f"mutant-{name}-"))
    try:
        for part in ("bin", "agy_switch", "tests"):
            shutil.copytree(ROOT / part, work / part)
        path = work / target
        text = path.read_text()
        if text.count(old) != 1:
            return name, False, f"the text to break is found {text.count(old)} times in {target}"
        path.write_text(text.replace(old, new))
        done = subprocess.run([sys.executable, "-m", "unittest", *tests.split()], cwd=work / "tests",
                              capture_output=True, text=True, timeout=900,
                              env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        killed = done.returncode != 0
        return name, killed, "" if killed else "its tests stay green"
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("-j", type=int, default=4)
    parser.add_argument("names", nargs="*")
    options = parser.parse_args()
    chosen = [mutant for mutant in MUTANTS if not options.names or mutant[0] in options.names]
    survivors = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=options.j) as pool:
        for name, killed, why in pool.map(run, chosen):
            print(f"{'killed  ' if killed else 'SURVIVED'} {name}{': ' + why if why else ''}", flush=True)
            survivors += not killed
    print(f"{len(chosen) - survivors} of {len(chosen)} mutants killed")
    return 1 if survivors else 0


if __name__ == "__main__":
    sys.exit(main())
