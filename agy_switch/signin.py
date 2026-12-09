"""Signing in a new Google account without touching the sign-in agy uses.

agy has no login command: run without a sign-in, it offers a menu, then prints a Google page and waits for the code
that page shows. agy-switch runs it that way in a home of its own inside the store, under a pseudo-terminal, in a
worker that outlives the command that started it: `login start` writes the sign-in's state and starts the worker,
which picks Google OAuth, reads the page, and types each code `login input` passes it until agy writes its token
file there, kept then as an account. `login state` reads the state, `login cancel` stops it. One sign-in at a time;
each ends after 15 minutes.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import shutil
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import daemon, files, live
from .files import Refused
from .identity import describe_login
from .store import Store, now

FINAL = ("done", "failed", "cancelled", "expired")
SECONDS = 15 * 60
KEEP = 2 * 3600
_ID = re.compile(r"^[0-9a-f]{16}$")
LINK = re.compile(r"https://accounts\.google\.com/o/oauth2/\S*auth\?\S+")
MENU = "Select login method"
_REFUSAL = re.compile(r"(?i)\b(invalid|error|failed|denied|expired|not accepted|unauthori[sz]ed)\b")
_ESCAPES = re.compile(
    r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    r"|\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x1b[PX^_][^\x1b]*\x1b\\"
    r"|\x1b[@-Z\\-_]"
    r"|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HYPERLINK = re.compile(r"\x1b\]8;[^;\x07\x1b]*;(https://[^\x07\x1b]+)(?:\x07|\x1b\\)")
_LONG = re.compile(r"[A-Za-z0-9_\-#+=%]{24,}")
_URL = re.compile(r"https?://\S+")
#: An SSH session's variables make agy print its Google page instead of opening a browser.
_SSH = {"SSH_CONNECTION": "127.0.0.1 22 127.0.0.1 22", "SSH_TTY": "/dev/pts/0"}


def clean(raw: str) -> str:
    raw = _HYPERLINK.sub(lambda found: f" {found.group(1)} ", raw)
    return _ESCAPES.sub("", raw.replace("\r\n", "\n")).replace("\r", "\n")


def masked(line: str) -> str:
    line = _URL.sub(lambda found: found.group(0).split("?", 1)[0] + ("?…" if "?" in found.group(0) else ""), line)
    return _LONG.sub("…", line)


def last(pattern: re.Pattern[str], text: str) -> str | None:
    found = None
    for found in pattern.finditer(text):
        pass
    return found.group(0) if found else None


class Console:
    """agy under a pseudo-terminal of its own, 2000 columns wide so that no link wraps."""

    LIMIT = 1 << 20

    def __init__(self, argv: list[str], env: dict[str, str], cwd: str) -> None:
        master, slave = os.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 2000, 0, 0))
        env = {**env, "TERM": "xterm-256color", "COLUMNS": "2000", "LINES": "50"}

        def controlling() -> None:
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        try:
            self.proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave, env=env, cwd=cwd,
                                         preexec_fn=controlling, close_fds=True)
        finally:
            os.close(slave)
        self._master = master
        self._raw = bytearray()
        self._eof = False
        self._cv = threading.Condition()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        while True:
            try:
                chunk = os.read(self._master, 65536)
            except OSError:
                chunk = b""
            with self._cv:
                if chunk and len(self._raw) < self.LIMIT:
                    self._raw += chunk
                if not chunk:
                    self._eof = True
                self._cv.notify_all()
            if not chunk:
                return

    def text(self) -> str:
        with self._cv:
            return clean(bytes(self._raw).decode("utf-8", "replace"))

    def wait(self, test: Callable[[str], Any], seconds: float, stop: Callable[[], bool]) -> Any:
        end = time.monotonic() + max(0.0, seconds)
        with self._cv:
            while True:
                value = test(clean(bytes(self._raw).decode("utf-8", "replace")))
                if value:
                    return value
                if self._eof or stop():
                    return None
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self._cv.wait(min(left, 0.5))

    def type(self, text: str) -> None:
        try:
            os.write(self._master, text.encode("utf-8"))
        except OSError:
            pass

    def exited(self) -> bool:
        return self._eof or self.proc.poll() is not None

    def detail(self, count: int = 4) -> list[str]:
        lines = [masked(line.strip())[:200] for line in self.text().split("\n") if re.search(r"[A-Za-z0-9]", line)]
        return lines[-count:]

    def close(self) -> None:
        if self.proc.poll() is None:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(self.proc.pid, sig)
                except OSError:
                    pass
                try:
                    self.proc.wait(5)
                    break
                except subprocess.TimeoutExpired:
                    continue
        try:
            os.close(self._master)
        except OSError:
            pass


# The state of a sign-in --------------------------------------------------------------------------------------


def _folder(store: Store, flow_id: str) -> Path:
    if not _ID.match(flow_id or ""):
        raise Refused("not-found", f"No sign-in {flow_id}.")
    return store.root / ".flows" / flow_id


def _alive(pid: Any) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii") as handle:
            return handle.read().rsplit(")", 1)[-1].split()[0] != "Z"
    except OSError:
        return True


def public(state: dict[str, Any]) -> dict[str, Any]:
    view = {key: state.get(key) for key in ("id", "method", "state", "url", "code", "expires_at", "words", "account")}
    if state.get("detail"):
        view["detail"] = state["detail"]
    return view


def _stop(state: dict[str, Any]) -> None:
    pid = state.get("pid")
    if _alive(pid):
        try:
            os.killpg(int(pid), signal.SIGTERM)
        except OSError:
            pass


def read(store: Store, flow_id: str) -> dict[str, Any]:
    folder = _folder(store, flow_id)
    state = files.read_json(folder / "state.json")
    if not isinstance(state, dict):
        raise Refused("not-found", f"No sign-in {flow_id}.")
    if state.get("state") not in FINAL:
        if now() > float(state.get("expires_at") or 0) + 30:
            _stop(state)
            state.update(state="expired", words="The sign-in took too long. Start it again.", url=None)
            files.write_json(folder / "state.json", state)
        elif now() - float(state.get("started") or 0) > 15 and not _alive(state.get("pid")):
            state.update(state="failed", words="The sign-in stopped before it ended. Start it again.", url=None)
            files.write_json(folder / "state.json", state)
    return state


def under_way(store: Store) -> list[dict[str, Any]]:
    found = []
    folder = store.root / ".flows"
    if folder.is_dir():
        for entry in sorted(folder.iterdir()):
            if _ID.match(entry.name):
                try:
                    state = read(store, entry.name)
                except Refused:
                    continue
                if state.get("state") not in FINAL:
                    found.append(state)
    return found


def _sweep(store: Store) -> None:
    folder = store.root / ".flows"
    if not folder.is_dir():
        return
    for entry in folder.iterdir():
        try:
            if _ID.match(entry.name) and now() - entry.stat().st_mtime > KEEP:
                shutil.rmtree(entry, ignore_errors=True)
        except OSError:
            continue


def start(store: Store, *, method: str, name: str | None, group: str | None, switch: bool,
          renew: dict[str, Any] | None, entry: str) -> dict[str, Any]:
    """Starts a sign-in; called with the store's lock held."""
    if method != "google":
        raise Refused("not-found", f"No sign-in method {method}: google is the one.")
    if daemon.agy() is None:
        raise Refused("not-installed", "agy is not installed here.")
    if under_way(store):
        raise Refused("in-progress", "A sign-in is under way already: end it or cancel it first.")
    if name is not None:
        store.check_name(name)
    _sweep(store)
    flow_id = secrets.token_hex(8)
    folder = store.root / ".flows" / flow_id
    files.ensure_dir(folder.parent)
    files.ensure_dir(folder)
    started = now()
    state = {"id": flow_id, "method": method, "state": "starting", "url": None, "code": None,
             "expires_at": started + SECONDS, "words": "Starting the sign-in.", "account": None, "detail": [],
             "started": started, "pid": None, "name": name, "group": group or store.state()["active_group"],
             "switch": switch, "renew": renew["id"] if renew else None}
    files.write_json(folder / "state.json", state)
    env = dict(os.environ)
    env["AGY_SWITCH_HOME"] = str(store.root)
    with open(folder / "log", "ab") as log:
        os.chmod(folder / "log", 0o600)
        process = subprocess.Popen([sys.executable, "-I", entry, "login", "run", flow_id], stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=log, env=env, cwd="/", start_new_session=True)
    state["pid"] = process.pid
    files.write_json(folder / "state.json", state)
    return state


def give(store: Store, flow_id: str, code: str) -> dict[str, Any]:
    """Passes the code the person pasted to the sign-in waiting for it."""
    code = " ".join(code.split())
    if not code or len(code) > 4096:
        raise Refused("invalid", "Paste the code the Google page showed.")
    state = read(store, flow_id)
    if state.get("state") != "enter-code":
        raise Refused("invalid", "The sign-in is not waiting for a code.")
    inbox = _folder(store, flow_id) / "inbox"
    fd = os.open(inbox, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, (json.dumps(code) + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    return state


def cancel(store: Store, flow_id: str) -> tuple[dict[str, Any], bool]:
    folder = _folder(store, flow_id)
    state = read(store, flow_id)
    (folder / "cancel").touch(mode=0o600)
    if state.get("state") in FINAL:
        return state, False
    _stop(state)
    state.update(state="cancelled", words="Cancelled.", url=None)
    files.write_json(folder / "state.json", state)
    return state, True


# The worker ----------------------------------------------------------------------------------------------------


class Flow:
    def __init__(self, store: Store, flow_id: str) -> None:
        self.store = store
        self.folder = _folder(store, flow_id)
        found = files.read_json(self.folder / "state.json")
        if not isinstance(found, dict):
            raise Refused("not-found", f"No sign-in {flow_id}.")
        self.state = found
        self._read = 0

    def set(self, **changes: Any) -> None:
        current = files.read_json(self.folder / "state.json")
        if isinstance(current, dict) and current.get("state") in FINAL:
            self.state = current
            return
        self.state.update(changes)
        self.state["pid"] = os.getpid()
        files.write_json(self.folder / "state.json", self.state)

    def end(self, state: str, words: str, **changes: Any) -> None:
        self.set(state=state, words=words, url=None, **changes)

    def stopped(self) -> bool:
        if (self.folder / "cancel").exists() or now() > float(self.state.get("expires_at") or 0):
            return True
        current = files.read_json(self.folder / "state.json")
        return isinstance(current, dict) and current.get("state") in FINAL

    def take(self) -> str | None:
        """The next code the person pasted, or None once the sign-in is over."""
        while not self.stopped():
            try:
                lines = (self.folder / "inbox").read_text(encoding="utf-8").splitlines()
            except FileNotFoundError:
                lines = []
            if len(lines) > self._read:
                self._read += 1
                try:
                    value = json.loads(lines[self._read - 1])
                except ValueError:
                    continue
                if isinstance(value, str) and value:
                    return value
            time.sleep(0.3)
        return None


def _keep(flow: Flow, token: dict[str, Any]) -> None:
    """The sign-in agy wrote, kept as an account: a new one, or the one it renews."""
    from . import ops

    identity = describe_login(token)
    if identity is None:
        return flow.end("failed", "agy wrote no sign-in.")
    with files.Lock(wait=120):
        store = flow.store
        live.sync(store)
        wanted = flow.state.get("renew")
        if wanted:
            try:
                account = store.get(str(wanted))
            except Refused:
                return flow.end("failed", "The account to sign in again is no longer kept.")
            if account.get("key") != identity.key:
                who = identity.email or "another Google account"
                return flow.end("failed", f"That was {who}, not {account.get('detail') or account['name']}: "
                                          "sign in with the account to renew.")
        else:
            account = store.find_by_key(identity.key)
        if account is not None:
            account.update(auth=token, detail=identity.detail, email=identity.email)
            account.pop("signed_out", None)
            store.save(account)
            state = store.state()
            if store.group(state, account["group"]).get("active") == account["id"] \
                    and state["active_group"] == account["group"]:
                live.put(account)
            words = f"{account['name']} is signed in again." if wanted else \
                f"That account is kept already, as {account['name']}: its sign-in is renewed."
            return flow.end("done", words, account=account["id"])
        name = flow.state.get("name") or store.free_name(identity.email.split("@")[0] if identity.email else "google")
        account = store.add({"name": name, "group": flow.state.get("group") or store.state()["active_group"],
                             "kind": "login", "key": identity.key, "title": identity.title, "detail": identity.detail,
                             "email": identity.email, "auth": token, "added_at": now()})
        words = f"Signed in as {identity.email or account['name']}, kept as {account['name']}."
        if flow.state.get("switch"):
            result = ops.use(store, account["id"], by_hand=True)
            words += " " + result["message"]
        flow.end("done", words, account=account["id"])


def _signed(base: Path) -> dict[str, Any] | None:
    token = files.read_json(files.token_path(base))
    return token if describe_login(token) is not None else None


def run(store: Store, flow_id: str) -> int:
    flow = Flow(store, flow_id)

    def stop(_signal: int, _frame: Any) -> None:
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    base = flow.folder / "home"
    console: Console | None = None
    try:
        files.ensure_dir(base)
        program = daemon.agy()
        if not program:
            flow.end("failed", "agy is not installed here.")
            return 0
        console = Console([program], daemon.child_env(HOME=str(base), **_SSH), str(base))
        seen = console.wait(lambda text: last(LINK, text) or ("menu" if MENU in text else None), 60, flow.stopped)
        if seen == "menu":
            console.type("\r")
            seen = console.wait(lambda text: last(LINK, text), 30, flow.stopped)
        if not seen:
            if not flow.stopped():
                flow.end("failed", "agy did not show a Google sign-in page.", detail=console.detail())
            return 0
        words = "Open the page, sign in with Google, then paste the code it shows."
        while True:
            flow.set(state="enter-code", url=seen, words=words)
            code = flow.take()
            if code is None:
                break
            mark = len(console.text())
            console.type(code.strip())
            time.sleep(0.3)
            console.type("\r")
            flow.set(state="working", words="Checking the code with Google.")

            def outcome(text: str) -> str | None:
                if _signed(base):
                    return "signed"
                found = _REFUSAL.search(text[mark:])
                return f"refused {found.group(0)}" if found else None

            got = console.wait(outcome, 90, flow.stopped)
            if _signed(base):
                break
            if flow.stopped():
                break
            if got and not console.exited():
                words = "Google did not take that code: copy it again and paste it, or start over."
                continue
            flow.end("failed", "agy did not take the code. Start again for a new page.", detail=console.detail())
            return 0
        token = _signed(base)
        if token is not None:
            flow.set(state="working", words="Keeping the sign-in.")
            _keep(flow, token)
        elif not flow.stopped():
            flow.end("failed", "agy did not save a sign-in.", detail=console.detail())
        elif now() > float(flow.state["expires_at"]):
            flow.end("expired", "The sign-in took too long. Start it again when you are ready.")
    except SystemExit:
        if flow.state.get("state") not in FINAL:
            flow.end("cancelled", "Cancelled.")
    except Refused as refused:
        flow.end("failed", refused.message)
    except Exception as exc:  # noqa: BLE001 - a sign-in that breaks says so, never hangs
        flow.end("failed", f"The sign-in stopped: {exc.__class__.__name__}.")
    finally:
        if console is not None:
            console.close()
        shutil.rmtree(base, ignore_errors=True)
        if flow.state.get("state") not in FINAL:
            flow.end("cancelled" if (flow.folder / "cancel").exists() else "failed", "The sign-in ended.")
    return 0


def follow(store: Store, flow_id: str, out: Callable[[str], None], ask: Callable[[], str]) -> dict[str, Any]:
    """For a person in a terminal: show the page, take the code, wait for the end."""
    shown = None
    try:
        while True:
            state = read(store, flow_id)
            if state.get("state") == "enter-code" and shown != (state.get("url"), state.get("words")):
                out(f"Open {state['url']}\n{state.get('words')}")
                shown = (state.get("url"), state.get("words"))
                give(store, flow_id, ask())
            if state.get("state") in FINAL:
                return state
            time.sleep(1)
    except KeyboardInterrupt:
        state, _changed = cancel(store, flow_id)
        return state
