"""What each command does, with the store's lock held by the caller."""

from __future__ import annotations

import concurrent.futures
import functools
import json
import os
import re
import urllib.error
import urllib.request
from typing import Any

from . import PROTOCOL, VERSION, commit, daemon, files, live, rotation, sessions, timers, usage
from .files import Refused
from .identity import describe_key, describe_login
from .store import KINDS, Store, now

KIND_LABELS = {"login": "Google sign-in", "gateway-key": "Gateway key", "api-key": "Gemini API key"}
METHODS = [
    {"id": "google", "kind": "login", "label": "Google account", "hint": "Sign in with Google, then paste the code",
     "flow": "code", "groups": ["own"], "fields": []},
    {"id": "api-key", "kind": "api-key", "label": "Gemini API key", "hint": "Billed by use", "flow": "secret",
     "groups": ["own"],
     "fields": [{"id": "secret", "label": "API key", "type": "secret", "prefix": "AIza", "placeholder": "AIza…"}]},
    {"id": "gateway-key", "kind": "gateway-key", "label": "Gateway key", "hint": "An LLM gateway such as LiteLLM",
     "flow": "secret", "groups": ["own", "proxy"],
     "fields": [{"id": "secret", "label": "Key", "type": "secret"},
                {"id": "base_url", "label": "Gateway URL", "type": "url"}]},
]
CAPABILITIES = ["groups", "login", "add", "renew", "usage", "auto", "five-hour", "order", "rename", "refresh", "refused"]
READ_AFTER = 7 * 86400
#: How long an account that refused a session stays out of rotation when nothing says until when, by what it refused.
REFUSED_FOR = {"limit": 900, "budget": 3600, "sign-in": 3600}
#: The same for a sign-in that ended by agy's reading of the usage, which another reading lifts.
ENDED_FOR = 3600
#: Two Google accounts read this close to each other were read while Google answered.
SAME_TIME = 60
_KEY = re.compile(r"^[\x21-\x7e]{8,1024}$")
GEMINI = "https://generativelanguage.googleapis.com/v1beta"


def protocol() -> dict[str, Any]:
    return {"versions": [PROTOCOL], "tool": {"name": "agy-switch", "version": VERSION, "commit": commit(),
                                             "harness": "agy"},
            "capabilities": CAPABILITIES, "kinds": [{"id": kind, "label": KIND_LABELS[kind]} for kind in KINDS],
            "methods": METHODS}


# Reading ---------------------------------------------------------------------------------------------------------


def live_id(store: Store) -> str | None:
    state = store.state()
    return store.group(state, state["active_group"]).get("active")


def readings(store: Store, accounts: list[dict[str, Any]], *, refresh: bool) -> dict[str, dict[str, Any]]:
    active = live_id(store)

    def one(account: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        return account["id"], usage.current(store, account, refresh=refresh, active=account["id"] == active)

    if not refresh or len(accounts) < 2:
        return dict(one(account) for account in accounts)
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(accounts))) as pool:
        found = dict(pool.map(one, accounts))
    _ended_sign_ins(store, accounts, found)
    return found


def _has_room(group: dict[str, Any], found: dict[str, dict[str, Any]], account: dict[str, Any],
              families: set[str] | None = None) -> bool:
    """Whether an account of *group* has room by the readings *found*, for the *families* of models alone where given."""
    return rotation.room(account, found.get(account["id"], {}), five_hour=bool(group.get("five_hour")),
                         families=families)[0]


def _refuse(store: Store, account: dict[str, Any], kind: str, until: float | None = None) -> None:
    account["refused_until"] = until if until and until > now() else now() + REFUSED_FOR.get(kind, ENDED_FOR)
    account["refused_for"] = kind
    # A limit is one of a family of models: that of the sessions it stopped, where they tell.
    account["refused_families"] = sorted(sessions.families_in_use()[0]) if kind == "limit" else []
    store.save(account)


def _ended_sign_ins(store: Store, accounts: list[dict[str, Any]], found: dict[str, dict[str, Any]]) -> None:
    """The Google accounts whose sign-in ended, out of rotation for an hour, then tried again. agy asks to sign in where
    Google does not answer too, so it is the sign-in only where another account was read at the same time."""
    logins = [account for account in accounts if account.get("kind") == "login"]
    for account in logins:
        asked = found[account["id"]].get("sign_in_at")
        if asked and any(abs(float(found[other["id"]].get("at") or 0) - asked) <= SAME_TIME for other in logins):
            if account.get("refused_for") != "sign-in":
                _refuse(store, account, "ended")
        elif not asked and account.get("refused_for") == "ended" and \
                float(found[account["id"]].get("at") or 0) > float(account["refused_until"]) - ENDED_FOR:
            account.pop("refused_until", None)
            account.pop("refused_for", None)
            store.save(account)


_WORDS = {"no-room": "No room left", "signed-out": "Signed out: sign in again", "refused": "Refused a request",
          "token-refused": "Its usage cannot be read", "unreadable": None, "unknown": None, "ok": None}


def view(store: Store, account: dict[str, Any], reading: dict[str, Any], position: int) -> dict[str, Any]:
    state = store.state()
    group = store.group(state, account["group"])
    is_live = state["active_group"] == account["group"] and group.get("active") == account["id"]
    has_room, condition, until = rotation.room(account, reading, five_hour=bool(group.get("five_hour")))
    if has_room and reading.get("state") == "unreadable":
        condition = "unreadable"
    words = _WORDS.get(condition)
    if condition == "no-room":
        blocked = [window["label"] for window in reading.get("windows") or [] if (window.get("used") or 0) >= 100]
        words = f"{blocked[0]} reached" if blocked else "Over its budget"
    facts = []
    if account.get("kind") == "gateway-key" and account.get("base_url"):
        facts.append({"label": "Gateway", "value": account["base_url"]})
    facts.append({"label": "Added", "at": account.get("added_at")})
    logo = "gateway" if account.get("kind") == "gateway-key" else "gemini"
    return {"id": account["id"], "name": account["name"], "group": account["group"], "kind": account["kind"],
            "position": position, "title": account.get("title") or KIND_LABELS.get(account["kind"], ""),
            "detail": account.get("detail") or "", "logo": logo, "active": is_live,
            "held": group.get("held") == account["id"], "room": has_room, "state": condition, "until": until,
            "words": words, "limits": reading.get("windows") or [], "budget": reading.get("budget"),
            "reading": {"at": reading.get("at"), "source": reading.get("source") or "", "error": reading.get("error")},
            "facts": [fact for fact in facts if fact.get("at") or fact.get("value")],
            "removable": not is_live, "renamable": True}


def groups_view(store: Store) -> list[dict[str, Any]]:
    state = store.state()
    counts: dict[str, int] = {}
    for account in store.accounts():
        counts[account["group"]] = counts.get(account["group"], 0) + 1
    names = sorted(set(state["groups"]) | set(counts), key=lambda name: (name != "own", name))
    return [{"name": name, "active": name == state["active_group"], "auto": bool(store.group(state, name)["auto"]),
             "five_hour": bool(store.group(state, name)["five_hour"]),
             "order": "own" if isinstance(store.group(state, name).get("order"), list) else "kind",
             "accounts": counts.get(name, 0)} for name in names]


def listing(store: Store, *, group: str | None, all_groups: bool, refresh: bool) -> dict[str, Any]:
    state = store.state()
    chosen = group or state["active_group"]
    accounts = store.accounts(None if all_groups else chosen)
    found = readings(store, accounts, refresh=refresh)
    positions: dict[str, int] = {}
    shown = []
    for account in accounts:
        positions[account["group"]] = positions.get(account["group"], 0) + 1
        shown.append(view(store, account, found.get(account["id"], {}), positions[account["group"]]))
    state = store.state()
    current = store.group(state, state["active_group"])
    return {"group": chosen, "read_at": now(), "groups": groups_view(store),
            "active": current.get("active"), "held": current.get("held"), "accounts": shown}


# Switching -------------------------------------------------------------------------------------------------------


def is_live(account: dict[str, Any]) -> bool:
    """Whether agy uses *account* now, by its files."""
    block = live.read_block()
    if account.get("kind") == "login":
        found = live.read_auth()
        return block is None and found is not None and found[1] == account.get("auth") \
            and found[0] == (account.get("auth_name") or files.LEGACY_NAME)
    return block is not None and describe_key(*block).key == account.get("key") \
        and (block[1] or "") == (account.get("base_url") or "")


def moved(store: Store, *, wait: bool = False) -> set[int]:
    """Keeps the moment agy's account changed, and has the agy sessions in tmux follow it (sessions.py): right away for
    the watch's timer, whose service ends the moment it returns, else in the background. Returns the processes of those
    that come along."""
    state = store.state()
    state["switched_at"] = now()
    store.save_state(state)
    coming = set(sessions.coming(store))
    if coming and wait:
        sessions.follow(store)
    elif coming:
        sessions.follow_in_background()
    return coming


def _after_switch(store: Store, notes: list[str], account: dict[str, Any], *, wait: bool = False) -> None:
    if account.get("kind") != "login":
        notes.append("A key reaches agy through the environment: new terminals take it, open ones after "
                     "`source ~/.bashrc`.")
    coming = moved(store, wait=wait)
    if coming:
        notes.append(f"{len(coming)} agy sessions in tmux come along, each once it waits for you." if len(coming) > 1
                     else "1 agy session in tmux comes along, once it waits for you.")
    left = [pid for pid in daemon.running_sessions() if pid not in coming and sessions.from_before(store, pid)]
    if left:
        many = len(left) > 1
        notes.append(f"{len(left)} agy session{'s' if many else ''} running started on the previous account: "
                     f"restart {'them' if many else 'it'} to move.")


def use(store: Store, wanted: str, *, by_hand: bool) -> dict[str, Any]:
    notes = live.sync(store)
    account = store.get(wanted)
    if account.get("signed_out"):
        raise Refused("signed-out", f"{account['name']}'s sign-in ended: sign in again with "
                                    f"`agy-switch login start --renew {account['id']}`.")
    state = store.state()
    group = store.group(state, account["group"])
    if state["active_group"] == account["group"] and group.get("active") == account["id"] and is_live(account):
        if by_hand and group.get("auto") and group.get("held") != account["id"]:
            group["held"] = account["id"]
            store.save_state(state)
        return {"changed": False, "message": f"agy uses {account['name']} already.", "notes": notes}
    live.put(account)
    another = state["active_group"] != account["group"]
    state["active_group"] = account["group"]
    group["active"] = account["id"]
    group["held"] = account["id"] if by_hand and group.get("auto") else None
    store.save_state(state)
    if another:
        notes.append(f"Group {account['group']} is the active group now.")
    _after_switch(store, notes, account)
    return {"changed": True, "message": f"agy uses {account['name']} from its next session.", "notes": notes}


def group_use(store: Store, name: str) -> dict[str, Any]:
    notes = live.sync(store)
    accounts = store.accounts(name)
    if not accounts:
        raise Refused("empty", f"Group {name} has no account: add one to it first.")
    state = store.state()
    group = store.group(state, name)
    chosen = None
    if group.get("auto"):
        chosen = rotation.best(store, name, functools.partial(_has_room, group, readings(store, accounts, refresh=False)))
    if chosen is None:
        chosen = next((account for account in accounts if account["id"] == group.get("active")), None) or accounts[0]
    if state["active_group"] == name and group.get("active") == chosen["id"] and is_live(chosen):
        return {"changed": False, "message": f"Group {name} is active already, on {chosen['name']}.", "notes": notes}
    if chosen.get("signed_out"):
        raise Refused("signed-out", f"{chosen['name']}'s sign-in ended: sign in again first.")
    live.put(chosen)
    state["active_group"] = name
    group["active"] = chosen["id"]
    group["held"] = None
    store.save_state(state)
    _after_switch(store, notes, chosen)
    return {"changed": True, "message": f"Group {name} is active, on {chosen['name']}.", "notes": notes}


def group_move(store: Store, wanted: str, name: str) -> dict[str, Any]:
    _check_group(name)
    notes = live.sync(store)
    account = store.get(wanted)
    if account["group"] == name:
        return {"changed": False, "message": f"{account['name']} is in group {name} already.", "notes": notes}
    state = store.state()
    old = store.group(state, account["group"])
    was_live = state["active_group"] == account["group"] and old.get("active") == account["id"]
    for slot in ("active", "held"):
        if old.get(slot) == account["id"]:
            old[slot] = None
    for group in state["groups"].values():
        if isinstance(group.get("order"), list) and account["id"] in group["order"]:
            group["order"].remove(account["id"])
    new = store.group(state, name)
    if isinstance(new.get("order"), list):
        new["order"].append(account["id"])
    if was_live:
        state["active_group"] = name
        new["active"] = account["id"]
        new["held"] = None
        notes.append(f"agy uses it now, so group {name} is the active group.")
    account["group"] = name
    store.save(account)
    store.save_state(state)
    return {"changed": True, "message": f"{account['name']} is in group {name} now.", "notes": notes}


# Adding ----------------------------------------------------------------------------------------------------------


def _check_group(name: str) -> None:
    if not re.match(r"^[a-z][a-z0-9-]{0,31}$", name or ""):
        raise Refused("invalid", f"{name!r} cannot be a group's name: lower-case letters, digits and -.")


def _check_key(secret: str, *, prefix: str | None) -> str:
    key = secret.strip()
    if not _KEY.match(key):
        raise Refused("invalid", "A key is one word of 8 to 1024 printable characters, with no space.")
    if prefix and (not key.startswith(prefix) or len(key) < 30):
        raise Refused("invalid", f"A Gemini API key starts with {prefix} and is longer than that.")
    return key


def _get(url: str, headers: dict[str, str], timeout: float = 8.0) -> Any:
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "agy-switch",
                                                   **headers})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - the URL the person gave
        return json.loads(response.read(1_000_000) or b"null")


def _verify(kind: str, key: str, base_url: str | None, notes: list[str]) -> None:
    """Asks the vendor or the gateway whether it knows the key: a refusal refuses it, silence lets it in."""
    if kind == "api-key":
        attempts = [(f"{(os.environ.get('AGY_SWITCH_GEMINI_URL') or GEMINI).rstrip('/')}/models",
                     {"x-goog-api-key": key})]
    else:
        base = (base_url or "").rstrip("/")
        origin = re.sub(r"^(https?://[^/]+).*$", r"\1", base)
        attempts = [(url, {"Authorization": f"Bearer {key}"})
                    for url in dict.fromkeys([f"{base}/key/info", f"{origin}/key/info"])]
    for url, headers in attempts:
        try:
            _get(url, headers)
            return
        except urllib.error.HTTPError as error:
            if error.code in (400, 401, 403):
                raise Refused("refused", "The key was refused: it is wrong, or revoked.") from None
            if error.code == 404:
                continue
            notes.append(f"The key could not be checked: the server answered {error.code}.")
            return
        except (urllib.error.URLError, OSError, ValueError):
            notes.append("The key could not be checked: the server did not answer.")
            return
    notes.append("The key could not be checked: the gateway gives no key information.")


def add(store: Store, *, method: str, name: str | None, group: str | None, fields: dict[str, str], secret: str,
        switch: bool) -> dict[str, Any]:
    notes = live.sync(store)
    state = store.state()
    group = group or state["active_group"]
    _check_group(group)
    chosen = next((found for found in METHODS if found["id"] == method), None)
    if chosen is None or chosen["flow"] != "secret":
        raise Refused("not-found", f"No way to add an account named {method}: "
                                   f"{', '.join(found['id'] for found in METHODS if found['flow'] == 'secret')}.")
    if group not in chosen["groups"] and group in ("own", "proxy"):
        raise Refused("invalid", f"A {chosen['label']} cannot go to group {group}.")
    key = _check_key(secret, prefix="AIza" if chosen["kind"] == "api-key" else None)
    base_url = None
    if chosen["kind"] == "gateway-key":
        base_url = (fields.get("base_url") or "").strip().rstrip("/")
        if not re.match(r"^https?://[^\s/]+", base_url):
            raise Refused("invalid", "The gateway's URL starts with https:// (or http://).")
    identity = describe_key(key, base_url)
    existing = store.find_by_key(identity.key)
    if existing is not None:
        raise Refused("exists", f"That key is kept already, as {existing['name']} in group {existing['group']}.",
                      account=existing["id"])
    if name is not None:
        store.check_name(name)
    _verify(identity.kind, key, base_url, notes)
    host = re.sub(r"^[a-z]+://([^/:]+).*$", r"\1", base_url or "")
    account = store.add({"name": name or store.free_name("gateway" if base_url else "api-key"), "group": group,
                         "kind": identity.kind, "key": identity.key, "title": identity.title,
                         "detail": f"{identity.detail} · {host}" if host else identity.detail,
                         "auth": {"key": key}, "base_url": base_url or "", "added_at": now()})
    message = f"{account['name']} is kept, in group {group}."
    if switch:
        result = use(store, account["id"], by_hand=True)
        message += " " + result["message"]
        notes += result["notes"]
    return {"changed": True, "message": message, "account": account["id"], "notes": notes}


def renew(store: Store, wanted: str, secret: str) -> dict[str, Any]:
    notes = live.sync(store)
    account = store.get(wanted)
    if account["kind"] == "login":
        raise Refused("usage", f"{account['name']} is a sign-in: `agy-switch login start --renew "
                               f"{account['id']}` signs in again.")
    key = _check_key(secret, prefix="AIza" if account["kind"] == "api-key" else None)
    identity = describe_key(key, account.get("base_url") or None)
    if identity.key == account.get("key"):
        return {"changed": False, "message": f"{account['name']} has that key already.", "notes": notes}
    other = store.find_by_key(identity.key)
    if other is not None:
        raise Refused("exists", f"That key is kept already, as {other['name']}.", account=other["id"])
    _verify(account["kind"], key, account.get("base_url"), notes)
    was_live = is_live(account)
    host = re.sub(r"^[a-z]+://([^/:]+).*$", r"\1", account.get("base_url") or "")
    account.update(auth={"key": key}, key=identity.key,
                   detail=f"{identity.detail} · {host}" if host else identity.detail)
    account.pop("refused_until", None)
    account.pop("refused_for", None)
    store.save(account)
    (store.root / ".usage" / f"{account['id']}.json").unlink(missing_ok=True)
    if was_live:
        live.put(account)
        _after_switch(store, notes, account)
    return {"changed": True, "message": f"{account['name']} has its new key.", "notes": notes}


def delete(store: Store, wanted: str) -> dict[str, Any]:
    notes = live.sync(store)
    account = store.get(wanted)
    if live_id(store) == account["id"]:
        raise Refused("active", f"agy uses {account['name']}: switch to another account first.")
    store.delete(account)
    usage.forget_home(store, account["id"])
    return {"changed": True, "message": f"{account['name']} is forgotten here. Nothing was revoked.", "notes": notes}


def rename(store: Store, wanted: str, new: str) -> dict[str, Any]:
    notes = live.sync(store)
    account = store.get(wanted)
    if account["name"] == new:
        return {"changed": False, "message": f"{new} has that name already.", "notes": notes}
    store.check_name(new, exclude=account["id"])
    old = account["name"]
    account["name"] = new
    store.save(account)
    return {"changed": True, "message": f"{old} is {new} now.", "notes": notes}


def order(store: Store, *, group: str | None, ids: list[str], by_kind: list[str] | None) -> dict[str, Any]:
    notes = live.sync(store)
    state = store.state()
    name = group or state["active_group"]
    settings = store.group(state, name)
    accounts = store.accounts(name)
    if by_kind is not None:
        unknown = [kind for kind in by_kind if kind not in KINDS]
        if unknown:
            raise Refused("invalid", f"No kind {unknown[0]}: {', '.join(KINDS)}.")
        before = (settings.get("order"), settings.get("kind_order"))
        settings["order"] = None
        settings["kind_order"] = list(dict.fromkeys(by_kind)) or None
        changed = before != (settings["order"], settings["kind_order"])
    elif ids:
        chosen = []
        for wanted in ids:
            account = store.get(wanted)
            if account["group"] != name:
                raise Refused("invalid", f"{account['name']} is in group {account['group']}, not {name}.")
            if account["id"] not in chosen:
                chosen.append(account["id"])
        new = chosen + [account["id"] for account in accounts if account["id"] not in chosen]
        changed = settings.get("order") != new
        settings["order"] = new
    else:
        changed = False
    if changed:
        store.save_state(state)
    shown = [account["name"] for account in store.accounts(name)]
    kind = "your order" if isinstance(store.group(store.state(), name).get("order"), list) else "kind"
    return {"changed": changed, "message": f"Group {name}, by {kind}: {', '.join(shown) or 'no account'}.",
            "notes": notes, "order": [account["id"] for account in store.accounts(name)]}


def auto(store: Store, *, group: str | None, setting: str, value: bool | None) -> dict[str, Any]:
    state = store.state()
    name = group or state["active_group"]
    _check_group(name)
    settings = store.group(state, name)
    words = {"auto": "Rotation", "five_hour": "The 5-hour limit"}[setting]
    if value is None:
        shown = "on" if settings.get(setting) else "off"
        return {"changed": False, "message": f"{words} is {shown} in group {name}.", "notes": [],
                "auto": settings.get("auto"), "five_hour": settings.get("five_hour")}
    changed = bool(settings.get(setting)) != value
    settings[setting] = value
    if setting == "auto" and not value:
        settings["held"] = None
    store.save_state(state)
    notes: list[str] = []
    if setting == "auto":
        notes += timers.follow(any(group.get("auto") for group in store.state()["groups"].values()))
    if value and name == store.state()["active_group"]:
        result = watch(store)
        if result["changed"]:
            notes.append(result["message"])
    if setting == "five_hour":
        message = f"{words} counts in group {name}." if value else f"{words} does not count in group {name}."
    else:
        message = f"{words} is {'on' if value else 'off'} in group {name}."
    return {"changed": changed, "message": message, "notes": notes}


# Rotation and keeping the sign-ins alive -------------------------------------------------------------------------


def watch(store: Store, *, refused: str | None = None, until: float | None = None) -> dict[str, Any]:
    """One look at the active group: with rotation on and no room left on the account in use, the best one. *refused* is
    what that account refused a session for, as a program that runs agy says, until *until* when agy named the moment.
    Then the agy sessions in tmux: those a switch left to bring along, and those a limit stopped on the account in use,
    once it has room again for the family of models each one uses."""
    result = _rotate(store, refused, until)
    if not result["changed"]:
        sessions.follow(store)
        sessions.go_on_again(store, lambda family: _room_read_at(store, family))
    return result


def _room_read_at(store: Store, family: str | None) -> float | None:
    """When the account in use was read last, with rotation on and room in every limit of *family*, of every family of
    models for None, the 5-hour one too even where rotation does not count it: a request would be refused all the same.
    None otherwise."""
    state = store.state()
    group = store.group(state, state["active_group"])
    account = next((each for each in store.accounts(state["active_group"]) if each["id"] == group.get("active")), None)
    if account is None or not group.get("auto"):
        return None
    reading = readings(store, [account], refresh=False)[account["id"]]
    families = {family} if family else None
    if reading.get("state") != "ok" or not rotation.room(account, reading, five_hour=True, families=families)[0]:
        return None
    return reading.get("at")


def follow_switch(store: Store) -> dict[str, Any]:
    """`agy-switch watch sessions`, which a switch by hand starts in the background (sessions.keep_following)."""
    sessions.keep_following(store)
    return {"changed": False, "message": "The agy sessions in tmux followed the switch.", "notes": []}


def _rotate(store: Store, refused: str | None, until: float | None) -> dict[str, Any]:
    """Rotation's look at the active group, see watch. Where no account has room in every family of models, the sessions
    decide: agy moves to an account where one that a limit stopped can go on, unless it can on the one in use, and only
    to one with room for those at work."""
    notes = live.sync(store)
    state = store.state()
    name = state["active_group"]
    group = store.group(state, name)
    accounts = store.accounts(name)
    current = next((account for account in accounts if account["id"] == group.get("active")), None)
    if refused and current is not None:
        _refuse(store, current, refused, until)
    if not group.get("auto"):
        return {"changed": False, "message": f"Rotation is off in group {name}.", "notes": notes}
    found = readings(store, accounts, refresh=True)
    has_room = functools.partial(_has_room, group, found)
    if current is not None and has_room(current):
        return {"changed": False, "message": f"{current['name']} has room.", "notes": notes}
    chosen = rotation.best(store, name, has_room)
    if chosen is None:
        stopped, at_work = sessions.families_in_use()
        if current is None or not any(has_room(current, {family}) for family in stopped):
            chosen = rotation.best(store, name, lambda account: any(has_room(account, {family, *at_work})
                                                                    for family in stopped))
    if chosen is None:
        return {"changed": False, "message": f"No account of group {name} has room now.", "notes": notes}
    if current is not None and chosen["id"] == current["id"]:
        return {"changed": False, "message": f"{current['name']} has room.", "notes": notes}
    live.put(chosen)
    state = store.state()
    group = store.group(state, name)
    group["active"] = chosen["id"]
    group["held"] = None
    store.save_state(state)
    left = ""
    if current is not None:
        ended = rotation.room(current, found.get(current["id"], {}), five_hour=False)[1] == "signed-out"
        left = f"{current['name']} is signed out: " if ended else f"{current['name']} has no room left: "
    # A program that told of a refusal has a session of its own to bring back, and waits for the answer.
    _after_switch(store, notes, chosen, wait=refused is None)
    return {"changed": True, "message": f"{left}agy uses {chosen['name']} from its next session.", "notes": notes}


def refresh(store: Store) -> dict[str, Any]:
    """Reads the sign-ins that waited a week, which renews them as agy does, so none grows too old."""
    notes = live.sync(store)
    read = []
    for account in store.accounts():
        if account.get("kind") != "login" or account.get("signed_out"):
            continue
        last = files.read_json(store.root / ".usage" / f"{account['id']}.json") or {}
        if now() - float(last.get("at") or 0) < READ_AFTER:
            continue
        reading = usage.current(store, account, refresh=True, active=account["id"] == live_id(store))
        if reading.get("error"):
            notes.append(f"{account['name']}: {reading['error']}")
        else:
            read.append(account["name"])
    message = f"Renewed {', '.join(read)}." if read else "No sign-in needed renewing."
    return {"changed": bool(read), "message": message, "notes": notes}
