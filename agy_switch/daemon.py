"""The agy program and the agy sessions that run."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from . import files

_EXTRA_BINS = (".local/bin", "bin")
#: What a child agy must not inherit: a key exported for another account, and the desktop's keyring, which would
#: make agy read a sign-in other than the one in the home it is given.
_DROPPED = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GEMINI_BASE_URL", "DBUS_SESSION_BUS_ADDRESS")


def search_path() -> str:
    parts = [part for part in os.environ.get("PATH", "").split(os.pathsep) if part]
    for extra in _EXTRA_BINS:
        folder = str(files.home() / extra)
        if folder not in parts:
            parts.append(folder)
    return os.pathsep.join(parts)


def agy() -> str | None:
    return shutil.which("agy", path=search_path())


def child_env(**extra: str) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("AGY_SWITCH_") and key not in _DROPPED}
    env["PATH"] = search_path()
    env.update(extra)
    return env


def running_sessions() -> list[int]:
    """The process ids of this user's agy sessions."""
    found = []
    uid = os.getuid()
    proc = Path("/proc")
    if not proc.is_dir():
        return found
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != uid:
                continue
            argv = (entry / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        words = [part.decode("utf-8", "replace") for part in argv if part]
        if words and os.path.basename(words[0]) == "agy" and "usage" not in words[1:2]:
            found.append(int(entry.name))
    return sorted(found)
