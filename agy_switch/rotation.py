"""Room, and the best account with room: what rotation keeps agy on.

agy counts its limits per family of models, each with a 5-hour and a weekly bucket. An account has room while
every family has room in its week, and in its 5-hour bucket too when the 5-hour limit counts: a family used up
would stop the person on the models they use, so rotation moves on. Where no account has room in all of them, the
families that the sessions use decide (ops.py). A gateway key has room under its budget. The best account is the
first with room in the group's order: the person's own order, strictly, or by kind (sign-ins, then gateway keys, then
API keys), where the account in use stays while it has room.
"""

from __future__ import annotations

import re
from typing import Any, Callable

from .store import Store, now


#: The families agy counts its limits by, told by the name of a model or of a limit: "gemini-4-neon-high", "Gemini ·
#: Weekly limit". Google puts the models of others in one family.
_FAMILIES = (("gemini", re.compile(r"gemini|orchestrator", re.I)), ("claude", re.compile(r"claude|gpt", re.I)))


def family_of(name: str | None) -> str | None:
    """The family of models *name* is of, None for a name that tells of none."""
    return next((family for family, pattern in _FAMILIES if pattern.search(name or "")), None)


def _long(label: str) -> bool:
    return "Weekly" in label or label.endswith("-day limit")


def room(account: dict[str, Any], reading: dict[str, Any], *, five_hour: bool,
         families: set[str] | None = None) -> tuple[bool, str, float | None]:
    """(room, state, until): whether *account* can take requests now, its state for people, and until when. With
    *families*, a limit of another family of models doesn't count."""
    moment = now()
    if account.get("signed_out"):
        return False, "signed-out", None
    refused, refused_families = float(account.get("refused_until") or 0), account.get("refused_families")
    if refused > moment and not (families and refused_families and families.isdisjoint(refused_families)):
        signed_out = account.get("refused_for") in ("sign-in", "ended")
        return (False, "signed-out", None) if signed_out else (False, "refused", refused)
    blocking: list[float | None] = []
    for window in reading.get("windows") or []:
        label = str(window.get("label") or "")
        used = window.get("used")
        if used is None or used < 100 or not (_long(label) or five_hour):
            continue
        if families and family_of(label) not in (None, *families):
            continue
        resets = window.get("resets_at")
        if resets is not None and resets <= moment:
            continue
        blocking.append(resets)
    budget = reading.get("budget")
    if isinstance(budget, dict) and budget.get("max") is not None and float(budget.get("spent") or 0) >= budget["max"]:
        resets = budget.get("resets_at")
        if resets is None or resets > moment:
            blocking.append(resets)
    if blocking:
        until = None if any(value is None for value in blocking) else max(value for value in blocking if value)
        return False, "no-room", until
    return True, "ok", None


def best(store: Store, group_name: str, has_room: Callable[[dict[str, Any]], bool]) -> dict[str, Any] | None:
    """The account of the group to use, of those that *has_room* is true for: None without one."""
    state = store.state()
    group = store.group(state, group_name)
    with_room = [account for account in store.accounts(group_name) if has_room(account)]
    if not with_room:
        return None
    if isinstance(group.get("order"), list):
        return with_room[0]
    active = next((account for account in with_room if account["id"] == group.get("active")), None)
    if active is not None and active.get("kind") == with_room[0].get("kind"):
        return active
    return with_room[0]
