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


#: Where agy keeps its Google sign-in, relative to ~/.gemini, in the order agy reads it. agy 1.5.32 looks first for the
#: companion of the unified file (`-session`): when it exists agy opens the unified file, and when it does not agy
#: opens the legacy file, even with a unified one beside it. That agy never opens the jetski names, which are read
#: last, so that a stray one never wins over the file agy really reads.
UNIFIED_NAME = "antigravity-cli/antigravity-oauth-token-unified"
LEGACY_NAME = "antigravity-cli/antigravity-oauth-token"
JETSKI_NAMES = ("antigravity-cli/jetski-standalone-oauth-token", "jetski-standalone-oauth-token")
AUTH_NAMES = (UNIFIED_NAME, LEGACY_NAME) + JETSKI_NAMES
#: The files that belong beside a sign-in file and go where it goes: its one place. The unified file counts as
#: the sign-in only while all of them exist.
COMPANIONS = {UNIFIED_NAME: (UNIFIED_NAME + "-session",)}
AWAY = ".agy-switch-away"


def written_name(name: str) -> str:
    """The name an account found under *name* is written back under: a jetski one becomes the legacy name."""
    return LEGACY_NAME if name in JETSKI_NAMES else name


def every_auth_name() -> list[str]:
    """Every file of agy's that holds or goes with a sign-in."""
    return list(AUTH_NAMES) + [extra for name in AUTH_NAMES for extra in COMPANIONS.get(name, ())]


def read_companions(base: Path | None, name: str) -> dict[str, str]:
    """The companions of the sign-in file *name* that exist in a home, as {name: bytes in base64}; empty is ''."""
    found = {}
    for extra in COMPANIONS.get(name, ()):
        try:
            found[extra] = base64.b64encode(real_path(auth_file(base, extra)).read_bytes()).decode("ascii")
        except OSError:
            continue
    return found


#: agy's first-run state after a sign-in: three flags. Without it agy shows its first-run screens again.
ONBOARDING = "antigravity-cli/cache/onboarding.json"


def read_onboarding(base: Path | None = None) -> dict[str, Any] | None:
    found = read_json(auth_file(base, ONBOARDING))
    return found if isinstance(found, dict) else None


def merged_onboarding(base: Path | None, kept: Any) -> bytes | None:
    """What a home's onboarding file becomes with the account's: written whole when the home has none; else every
    flag the kept one has true is set true, the home's other keys stay and no flag is turned off. None: no change."""
    if not isinstance(kept, dict) or not kept:
        return None
    current = read_onboarding(base)
    if current is None:
        return (json.dumps(kept, indent=2) + "\n").encode("utf-8")
    merged = dict(current)
    for key, value in kept.items():
        if value is True:
            merged[key] = True
        elif key not in merged:
            merged[key] = value
    if merged == current:
        return None
    return (json.dumps(merged, indent=2) + "\n").encode("utf-8")


def write_onboarding(base: Path | None, kept: Any) -> None:
    data = merged_onboarding(base, kept)
    if data is not None:
        write_in_place(auth_file(base, ONBOARDING), data, mode=0o600)


def write_companions(base: Path | None, name: str, kept: dict[str, str]) -> list[str]:
    """Writes the companions an account kept beside its sign-in file; returns the names written."""
    written = []
    for extra in COMPANIONS.get(name, ()):
        write_in_place(auth_file(base, extra), base64.b64decode(kept.get(extra, "")), mode=0o600)
        written.append(extra)
    return written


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
    """The store's lock: a file beside it, flocked; waits up to LOCK_WAIT seconds, then Busy. *name* takes another
    file of the store's folder, for a lock of its own."""

    def __init__(self, wait: float | None = None, name: str = ".lock") -> None:
        self.wait = wait if wait is not None else float(os.environ.get("AGY_SWITCH_LOCK_WAIT") or LOCK_WAIT)
        self.name = name
        self.fd = -1

    def __enter__(self) -> "Lock":
        ensure_dir(store_dir())
        self.fd = os.open(store_dir() / self.name, os.O_RDWR | os.O_CREAT, 0o600)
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
