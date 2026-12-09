"""agy-switch: keep several Antigravity CLI accounts and keys, and switch the one agy uses."""

from __future__ import annotations

from pathlib import Path

VERSION = "0.1.0"
PROTOCOL = 1


def commit() -> str | None:
    """The commit install.sh installed from, -dirty when its checkout had changes; None run from a checkout."""
    try:
        found = (Path(__file__).resolve().parent.parent / "version").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return found or None
