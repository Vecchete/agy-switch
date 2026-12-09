"""The accounts agy-switch keeps, their groups, and which one is in use.

~/.agy-accounts/ (AGY_SWITCH_HOME), folder 0700, files 0600:
    accounts/<id>.json   an account: its name, group, kind and the content of its auth.json
    state.json           the groups: the active one, and in each the account in use, the one a switch by hand
                         holds, rotation on or off, the 5-hour limit counted or not, the order
    .usage/<id>.json     the last reading of an account's limits
    .homes/<id>/         the home an account's limits are read in, with its token file
    .homes/<id>/         the home an account's limits are read in, with its token file
    .lock                the lock every command takes
"""

from __future__ import annotations

import os
import re
import secrets
import time
from pathlib import Path
from typing import Any

from . import files
from .files import Refused

#: Words a name cannot be, since `agy-switch NAME` switches.
RESERVED = {"add", "auto", "delete", "group", "help", "import", "key", "list", "login", "order", "protocol",
            "refresh", "rename", "renew", "status", "use", "version", "watch"}
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@+-]{0,62}$")
KINDS = ("login", "gateway-key", "api-key")
DEFAULT_GROUP = "own"
STATE_FORMAT = 1


def _new_group() -> dict[str, Any]:
    return {"active": None, "held": None, "auto": False, "five_hour": True, "order": None, "kind_order": None}


class Store:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or files.store_dir()

    # Paths ---------------------------------------------------------------------------------------------

    def accounts_dir(self) -> Path:
        return self.root / "accounts"

    def account_path(self, account_id: str) -> Path:
        return self.accounts_dir() / f"{account_id}.json"

    def state_path(self) -> Path:
        return self.root / "state.json"

    def usage_path(self, account_id: str) -> Path:
        return self.root / ".usage" / f"{account_id}.json"

    # State ---------------------------------------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        found = files.read_json(self.state_path())
        state = found if isinstance(found, dict) else {}
        state.setdefault("format", STATE_FORMAT)
        state.setdefault("active_group", DEFAULT_GROUP)
        groups = state.get("groups") if isinstance(state.get("groups"), dict) else {}
        for name, group in list(groups.items()):
            merged = _new_group()
            merged.update(group if isinstance(group, dict) else {})
            groups[name] = merged
        state["groups"] = groups
        return state

    def save_state(self, state: dict[str, Any]) -> None:
        files.ensure_dir(self.root)
        files.write_json(self.state_path(), state)

    def group(self, state: dict[str, Any], name: str) -> dict[str, Any]:
        return state["groups"].setdefault(name, _new_group())

    # Accounts ------------------------------------------------------------------------------------------

    def accounts(self, group: str | None = None) -> list[dict[str, Any]]:
        """The accounts, of *group* or all, in their group's order."""
        found = []
        folder = self.accounts_dir()
        if folder.is_dir():
            for path in sorted(folder.glob("*.json")):
                account = files.read_json(path)
                if isinstance(account, dict) and account.get("id") == path.stem:
                    found.append(account)
        if group is not None:
            found = [account for account in found if account.get("group") == group]
        state = self.state()
        return sorted(found, key=lambda account: self.position(state, account))

    def position(self, state: dict[str, Any], account: dict[str, Any]) -> tuple[int, int, float]:
        group = state["groups"].get(account.get("group"), _new_group())
        order = group.get("order")
        if isinstance(order, list) and account["id"] in order:
            return (0, order.index(account["id"]), 0.0)
        if isinstance(order, list):
            return (1, 0, float(account.get("added_at") or 0))
        kinds = list(group.get("kind_order") or []) + [kind for kind in KINDS if kind not in (group.get("kind_order") or [])]
        rank = kinds.index(account.get("kind")) if account.get("kind") in kinds else len(kinds)
        return (0, rank, float(account.get("added_at") or 0))

    def get(self, wanted: str) -> dict[str, Any]:
        """The account with that id, or that name while it is unique."""
        account = files.read_json(self.account_path(wanted)) if _NAME.match(wanted) else None
        if isinstance(account, dict) and account.get("id") == wanted:
            return account
        named = [account for account in self.accounts() if account.get("name") == wanted]
        if len(named) == 1:
            return named[0]
        if len(named) > 1:
            raise Refused("usage", f"Several accounts are named {wanted}: use its id.")
        raise Refused("not-found", f"No account named {wanted}.")

    def find_by_key(self, key: str) -> dict[str, Any] | None:
        for account in self.accounts():
            if account.get("key") == key:
                return account
        return None

    def check_name(self, name: str, *, exclude: str | None = None) -> None:
        if not _NAME.match(name) or name.lower() in RESERVED:
            raise Refused("invalid", f"{name!r} cannot be an account's name: letters, digits and . _ @ + -, "
                          "not a command's word.")
        if any(account.get("name") == name and account["id"] != exclude for account in self.accounts()):
            raise Refused("exists", f"An account is named {name} already.")

    def free_name(self, wanted: str) -> str:
        base = re.sub(r"[^A-Za-z0-9._@+-]", "-", wanted).strip("-") or "account"
        if base.lower() in RESERVED:
            base = f"{base}-account"
        names = {account.get("name") for account in self.accounts()}
        name, number = base, 2
        while name in names:
            name, number = f"{base}-{number}", number + 1
        return name

    def add(self, account: dict[str, Any]) -> dict[str, Any]:
        existing = self.find_by_key(account["key"])
        if existing is not None:
            raise Refused("exists", f"That credential is kept already, as {existing['name']}.", account=existing["id"])
        self.check_name(account["name"])
        account = dict(account)
        account.setdefault("id", secrets.token_hex(8))
        account.setdefault("group", DEFAULT_GROUP)
        account.setdefault("added_at", time.time())
        self.save(account)
        state = self.state()
        self.group(state, account["group"])
        order = state["groups"][account["group"]].get("order")
        if isinstance(order, list) and account["id"] not in order:
            order.append(account["id"])
        self.save_state(state)
        return account

    def save(self, account: dict[str, Any]) -> None:
        files.ensure_dir(self.accounts_dir())
        files.write_json(self.account_path(account["id"]), account)

    def delete(self, account: dict[str, Any]) -> None:
        self.account_path(account["id"]).unlink(missing_ok=True)
        self.usage_path(account["id"]).unlink(missing_ok=True)
        state = self.state()
        for group in state["groups"].values():
            if isinstance(group.get("order"), list) and account["id"] in group["order"]:
                group["order"].remove(account["id"])
            for slot in ("active", "held"):
                if group.get(slot) == account["id"]:
                    group[slot] = None
        self.save_state(state)


def now() -> float:
    return float(os.environ.get("AGY_SWITCH_NOW") or time.time())
