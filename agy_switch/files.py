"""Where things are, and how agy-switch reads and writes them without harming agy's own files.

agy keeps its Google sign-in in ~/.gemini/antigravity-cli/antigravity-oauth-token, which it rewrites in place when
it renews the sign-in, and its settings in settings.json beside it. A key reaches agy through the environment, which
agy-switch exports from a block of its own in ~/.bashrc and ~/.profile. Those files may be symbolic links: the
link stays, and the file it names is written in place, with its mode, owner and group. agy-switch's own store is
a folder of its own, 0700, its files 0600.
"""

from __future__ import annotations

import base64
import errno
import fcntl
import hashlib
import json
import os
import stat
import tempfile
import time
from pathlib import Path
from typing import Any

LOCK_WAIT = 20.0


class Refused(Exception):
    """An action refused, with a code for programs and words for people."""

    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


class Busy(Refused):
    def __init__(self) -> None:
        super().__init__("busy", "Another agy-switch is running: try again in a moment.")


def home() -> Path:
    return Path(os.environ.get("HOME") or os.path.expanduser("~"))


def store_dir() -> Path:
    return Path(os.environ.get("AGY_SWITCH_HOME") or home() / ".agy-accounts")


def agy_dir(base: Path | None = None) -> Path:
    return (base or home()) / ".gemini" / "antigravity-cli"


#: Where agy keeps its Google sign-in, relative to ~/.gemini, the name agy prefers first. agy 1.5.32 saves it as
#: jetski-standalone-oauth-token; older agy as antigravity-oauth-token, which a newer agy leaves behind and no
#: longer reads.
AUTH_NAMES = ("antigravity-cli/jetski-standalone-oauth-token", "jetski-standalone-oauth-token",
              "antigravity-cli/antigravity-oauth-token")
LEGACY_NAME = AUTH_NAMES[-1]
AWAY = ".agy-switch-away"


def auth_file(base: Path | None = None, name: str | None = None) -> Path:
    return (base or home()) / ".gemini" / (name or LEGACY_NAME)


def token_path(base: Path | None = None) -> Path:
    """The legacy name of agy's token file. Reading a sign-in goes through identity.find_login."""
    return auth_file(base, LEGACY_NAME)


def settings_path() -> Path:
    return agy_dir() / "settings.json"


def profiles() -> list[Path]:
    return [home() / ".bashrc", home() / ".profile"]


def ensure_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if stat.S_IMODE(path.stat().st_mode) != 0o700:
        path.chmod(0o700)


def real_path(path: Path) -> Path:
    return Path(os.path.realpath(path)) if path.is_symlink() else path


def read_json(path: Path) -> Any:
    try:
        return json.loads(real_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def readable(path: Path) -> bool | None:
    try:
        with open(real_path(path), "rb"):
            return True
    except FileNotFoundError:
        return None
    except OSError:
        return False


def write_bytes(path: Path, data: bytes, *, mode: int = 0o600) -> None:
    """*data* into a file of agy-switch's own: aside, then renamed."""
    target = real_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        file_mode = stat.S_IMODE(target.stat().st_mode)
    except FileNotFoundError:
        file_mode = mode
    fd, temporary = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".agy-switch")
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), file_mode)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def write_in_place(path: Path, data: bytes, *, mode: int = 0o600) -> None:
    """*data* into the file *path* names, in place, as agy writes its own files: its inode, mode, owner and group
    stay. A file that does not exist yet is made with *mode*."""
    target = real_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, mode)
    try:
        os.ftruncate(fd, 0)
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
    finally:
        os.close(fd)


def write_json(path: Path, value: Any, *, mode: int = 0o600) -> None:
    write_bytes(path, (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8"), mode=mode)


class Lock:
    """The store's lock: a file beside it, flocked; waits up to LOCK_WAIT seconds, then Busy."""

    def __init__(self, wait: float | None = None) -> None:
        self.wait = wait if wait is not None else float(os.environ.get("AGY_SWITCH_LOCK_WAIT") or LOCK_WAIT)
        self.fd = -1

    def __enter__(self) -> "Lock":
        ensure_dir(store_dir())
        self.fd = os.open(store_dir() / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        deadline = time.monotonic() + self.wait
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError as exc:
                if exc.errno not in (errno.EAGAIN, errno.EACCES):
                    raise
                if time.monotonic() >= deadline:
                    os.close(self.fd)
                    self.fd = -1
                    raise Busy() from None
                time.sleep(0.1)

    def __exit__(self, *_exc: object) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1


def mask(secret: str) -> str:
    secret = secret.strip()
    if len(secret) <= 8:
        return "…"
    return f"{secret[:4]}…{secret[-4:]}"


def fingerprint(secret: str) -> str:
    return hashlib.sha256(secret.strip().encode("utf-8")).hexdigest()[:16]


def jwt_claims(token: Any) -> dict[str, Any]:
    if not isinstance(token, str) or token.count(".") < 2:
        return {}
    body = token.split(".")[1]
    try:
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}
