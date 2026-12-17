"""What the tests share: a throwaway home with a stand-in agy, a stand-in for the vendors' servers, and the switch
run as a person or a program runs it. Nothing here reads or writes the machine's own agy or store."""

from __future__ import annotations

import fcntl
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SWITCH = Path(os.environ.get("AGY_SWITCH_UNDER_TEST") or ROOT / "bin" / "agy-switch")
sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_agy import token_for  # noqa: E402


def family(name: str, five_hour_left: float | None, week_left: float | None, *, reset_in: float = 3600) -> dict:
    now = time.time()
    buckets = []
    for window, left, after in (("5h", five_hour_left, reset_in), ("weekly", week_left, 5 * reset_in)):
        bucket: dict[str, Any] = {"window": window, "reset_time": now + after}
        if left:
            bucket["remaining_fraction"] = left
        buckets.append(bucket)
    return {"name": name, "buckets": buckets}


class Vendor:
    """The servers a key is checked against and a gateway's budget is read from."""

    def __init__(self) -> None:
        self.bad_keys: set[str] = set()
        self.budgets: dict[str, Any] = {}
        self.requests: list[tuple[str, str, str]] = []
        vendor = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                pass

            def _answer(self, status: int, body: Any) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802
                key = self.headers.get("x-goog-api-key") or \
                    (self.headers.get("Authorization") or "").removeprefix("Bearer ")
                vendor.requests.append(("GET", self.path, key))
                if self.path.endswith("/models"):
                    return self._answer(400 if key in vendor.bad_keys else 200, {"models": []})
                if self.path.endswith("/key/info"):
                    if key in vendor.bad_keys:
                        return self._answer(401, {"error": "invalid key"})
                    if key in vendor.budgets:
                        return self._answer(200, {"info": vendor.budgets[key]})
                    return self._answer(404, {"error": "not here"})
                self._answer(404, {})

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class Rig(unittest.TestCase):
    """A test with its own home: HOME, agy's folder, the store, a stand-in agy on PATH and a stand-in vendor."""

    def setUp(self) -> None:
        self.base = Path(tempfile.mkdtemp(prefix="agy-switch-test-"))
        self.home = self.base / "home"
        self.agy_dir = self.home / ".gemini" / "antigravity-cli"
        self.agy_dir.mkdir(parents=True)
        self.store = self.home / ".agy-accounts"
        self.fake = self.base / "fake"
        (self.fake / "usage").mkdir(parents=True)
        bindir = self.base / "bin"
        bindir.mkdir()
        wrapper = bindir / "agy"
        wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {ROOT / 'tests' / 'fake_agy.py'} \"$@\"\n")
        wrapper.chmod(0o755)
        self.vendor = Vendor()
        self.env = {"HOME": str(self.home), "PATH": f"{bindir}:/usr/bin:/bin", "LANG": "C.UTF-8",
                    "FAKE_AGY_DIR": str(self.fake), "AGY_SWITCH_NO_TIMERS": "1",
                    "AGY_SWITCH_GEMINI_URL": f"{self.vendor.url}/v1beta",
                    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent/bus", "GEMINI_API_KEY": "from-the-shell"}

    def tearDown(self) -> None:
        self.vendor.close()
        flows = self.store / ".flows"
        for state in flows.glob("*/state.json") if flows.is_dir() else []:
            try:
                pid = json.loads(state.read_text()).get("pid")
                if pid:
                    os.killpg(int(pid), 15)
            except (OSError, ValueError):
                pass
        shutil.rmtree(self.base, ignore_errors=True)

    def run_switch(self, *args: str, stdin: str | None = None, env: dict[str, str] | None = None,
                   timeout: float = 60) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, "-I", str(SWITCH), *args], input=stdin if stdin is not None else "",
                              capture_output=True, text=True, timeout=timeout, env={**self.env, **(env or {})},
                              cwd=str(self.base))

    def call(self, *args: str, stdin: str | None = None, status: int = 0,
             env: dict[str, str] | None = None) -> dict[str, Any]:
        done = self.run_switch(*args, "--json", stdin=stdin, env=env)
        lines = [line for line in done.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, f"one JSON line, not {done.stdout!r} (stderr {done.stderr!r})")
        answer = json.loads(lines[0])
        self.assertEqual(answer.get("protocol"), 1)
        self.assertEqual(done.returncode, status, f"{args}: {answer} {done.stderr}")
        self.assertEqual(answer["ok"], status == 0, answer)
        if status:
            self.assertTrue(answer["error"]["message"])
        return answer

    # agy's files ------------------------------------------------------------------------------------------------

    @property
    def token_path(self) -> Path:
        return self.agy_dir / "antigravity-oauth-token"

    def set_token(self, token: dict[str, Any]) -> None:
        self.token_path.write_text(json.dumps(token))
        self.token_path.chmod(0o600)

    def token(self) -> dict[str, Any] | None:
        """The sign-in agy reads: the newest of its file names there is."""
        unified = "antigravity-cli/antigravity-oauth-token-unified"
        names = ["antigravity-cli/antigravity-oauth-token"]
        if (self.home / ".gemini" / (unified + "-session")).exists():
            names.insert(0, unified)
        for name in names:
            try:
                return json.loads((self.home / ".gemini" / name).read_text())
            except FileNotFoundError:
                continue
        return None

    def settings(self) -> dict[str, Any]:
        try:
            return json.loads((self.agy_dir / "settings.json").read_text())
        except FileNotFoundError:
            return {}

    def usage(self, email: str, *families: dict) -> None:
        (self.fake / "usage" / f"{email}.json").write_text(json.dumps({"groups": list(families)}))

    def accounts(self, *extra: str) -> dict[str, dict[str, Any]]:
        return {account["name"]: account for account in self.call("list", "--all-groups", *extra)["accounts"]}

    def kept(self, name: str) -> dict[str, Any]:
        for path in (self.store / "accounts").glob("*.json"):
            account = json.loads(path.read_text())
            if account["name"] == name:
                return account
        raise AssertionError(f"no account {name}")

    def calls(self) -> list[dict[str, Any]]:
        try:
            return [json.loads(line) for line in (self.fake / "calls").read_text().splitlines()]
        except FileNotFoundError:
            return []

    def hold(self, path: Path) -> int:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.addCleanup(os.close, fd)
        return fd

    def later(self, seconds: float = 70) -> dict[str, str]:
        return {"AGY_SWITCH_NOW": str(time.time() + seconds)}

    def wait_for(self, test, seconds: float = 20.0, step: float = 0.2):
        end = time.time() + seconds
        while time.time() < end:
            value = test()
            if value:
                return value
            time.sleep(step)
        self.fail("waited in vain")
