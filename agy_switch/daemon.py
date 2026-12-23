"""The agy program and the agy sessions that run."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from . import files, timers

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


def in_own_scope(command: list[str], description: str) -> list[str]:
    """*command* in a scope of its own of the user's systemd when one runs, so that it outlives the service or the
    command that starts it."""
    runner = shutil.which("systemd-run", path=search_path())
    if runner and timers.available():
        return [runner, "--user", "--scope", "--quiet", "--collect", f"--description={description}", "--", *command]
    return command


def words_of(entry: Path) -> list[str]:
    """The command line of a process, by its folder in /proc."""
    return [part.decode("utf-8", "replace") for part in (entry / "cmdline").read_bytes().split(b"\0") if part]


def agy_programs() -> list[tuple[int, list[str]]]:
    """This user's agy programs, the reading of the usage left out: each one's process id and words."""
    found = []
    uid = os.getuid()
    proc = Path("/proc")
    if not proc.is_dir():
        return found
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            words = words_of(entry) if entry.stat().st_uid == uid else []
        except OSError:
            continue
        if words and os.path.basename(words[0]) == "agy" and "usage" not in words[1:2]:
            found.append((int(entry.name), words))
    return sorted(found)


def _of_yep_anywhere(pid: int) -> bool:
    """True for an agy that Yep Anywhere runs, whose sessions dev-ai has follow a switch there."""
    try:
        parent = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace").rsplit(")", 1)[-1].split()[1]
        return any("yepanywhere" in word for word in words_of(Path("/proc") / parent)[:2])
    except (OSError, IndexError):
        return False


def running_sessions() -> list[int]:
    """The process ids of this user's agy sessions, without those of Yep Anywhere."""
    return [pid for pid, words in agy_programs() if "acp" not in words[1:2] or not _of_yep_anywhere(pid)]
