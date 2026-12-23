"""agy's own files: what it uses now, and putting an account there.

A Google sign-in is agy's token file. A key is the environment: agy-switch exports GEMINI_API_KEY, and
GOOGLE_GEMINI_BASE_URL for a gateway, from a block of its own in ~/.bashrc and ~/.profile, and agy takes a key only
with `"modelProvider": "gemini"` in its settings.json. While that block is there, agy uses its key; without it, its
token file.

The `proxy` group's keys own their block alone: `modelProvider` is written by the program that set up the gateway.
In any other group agy-switch sets `modelProvider` for a key and takes it away for a sign-in.

Before every command agy-switch saves agy's token file into the account it belongs to, told by its Google account,
never by which account is marked in use: agy renews its sign-in in that file. A sign-in or a block no account keeps
is kept as a new account of the active group.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shlex
import signal
from typing import Any

from . import files
from .files import Refused
from .identity import describe_key, describe_login, find_login, plan_of, refresh_of
from .store import Store, now

BEGIN = "# >>> agy-switch >>>"
END = "# <<< agy-switch <<<"
_BLOCK = re.compile(rf"\n?{re.escape(BEGIN)}\n.*?{re.escape(END)}\n?", re.S)
_EXPORT = re.compile(r"^export (GEMINI_API_KEY|GOOGLE_GEMINI_BASE_URL)=(.*)$", re.M)


# The token file ---------------------------------------------------------------------------------------------


def read_auth() -> tuple[str, dict[str, Any]] | None:
    """(file name, content) of the sign-in agy uses now: the newest name that holds a login."""
    return find_login()


def read_token() -> dict[str, Any] | None:
    found = read_auth()
    return found[1] if found else None


def move_aside(keep: str) -> None:
    """Every sign-in file of agy's but *keep* and its companions in the live home goes to
    `<name>.agy-switch-away`, never deleted: agy reads one name, and the one just written must be it. The account the
    file belonged to was saved by the sync that runs before any switch, as far as agy's own choice of name goes."""
    for name in files.every_auth_name():
        path = files.auth_file(None, name)
        if name != keep and name not in files.COMPANIONS.get(keep, ()) and (path.exists() or path.is_symlink()):
            try:
                os.replace(path, path.with_name(path.name + files.AWAY))
            except OSError as exc:
                raise Refused("unwritable", f"{path} cannot be moved aside: {exc.strerror or exc}.") from None


# The environment block ----------------------------------------------------------------------------------------


def _profile_text(path) -> str:
    try:
        return files.real_path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
    except OSError as exc:
        raise Refused("unwritable", f"{path} cannot be read: {exc.strerror}.") from None


def read_block() -> tuple[str, str | None] | None:
    """(key, base URL) of agy-switch's block, from the first profile that has one."""
    for path in files.profiles():
        found = _BLOCK.search(_profile_text(path))
        if not found:
            continue
        values = {}
        for name, raw in _EXPORT.findall(found.group(0)):
            try:
                words = shlex.split(raw)
            except ValueError:
                words = []
            values[name] = words[0] if words else ""
        if values.get("GEMINI_API_KEY"):
            return values["GEMINI_API_KEY"], values.get("GOOGLE_GEMINI_BASE_URL") or None
    return None


def block_text(key: str, base_url: str | None) -> str:
    lines = [BEGIN, f"export GEMINI_API_KEY={shlex.quote(key)}"]
    if base_url:
        lines.append(f"export GOOGLE_GEMINI_BASE_URL={shlex.quote(base_url)}")
    lines.append(END)
    return "\n".join(lines) + "\n"


def _with_block(text: str, block: str | None) -> str:
    """*text* with agy-switch's block replaced by *block*, added at its end, or taken away for None: the rest of
    the profile byte for byte as it was."""
    found = _BLOCK.search(text)
    if block is None:
        return text[:found.start()] + text[found.end():] if found else text
    if found:
        lead = "\n" if found.group(0).startswith("\n") else ""
        return text[:found.start()] + lead + block + text[found.end():]
    if text and not text.endswith("\n"):
        text += "\n"
    return text + ("\n" if text else "") + block


# settings.json --------------------------------------------------------------------------------------------------


def _settings() -> tuple[dict[str, Any], bool]:
    found = files.read_json(files.settings_path())
    return (found, True) if isinstance(found, dict) else ({}, files.settings_path().exists())


def _settings_with(provider: str | None) -> bytes | None:
    """settings.json with `modelProvider` set to *provider*, or taken away for None; None when nothing changes."""
    settings, exists = _settings()
    if exists and not isinstance(files.read_json(files.settings_path()), dict):
        raise Refused("unwritable", f"{files.settings_path()} is not JSON: agy-switch leaves it alone.")
    if settings.get("modelProvider") == provider or (provider is None and "modelProvider" not in settings):
        return None
    if provider is None:
        settings.pop("modelProvider", None)
    else:
        settings["modelProvider"] = provider
    return (json.dumps(settings, indent=2) + "\n").encode("utf-8")


# What agy uses ------------------------------------------------------------------------------------------------


def sync(store: Store) -> list[str]:
    """Saves the token file into its account; keeps what no account keeps. Returns what to tell the person."""
    notes: list[str] = []
    found = read_auth()
    name, token = found if found else (files.LEGACY_NAME, None)
    extra = files.read_companions(None, name)
    onboarding = files.read_onboarding()
    name = files.written_name(name)
    login = describe_login(token)
    plan = plan_of(token)
    login_account = None
    block = read_block()
    if login is not None:
        login_account = store.find_by_key(login.key)
        if login_account is not None and (login_account.get("auth") != token
                                          or login_account.get("auth_name", files.LEGACY_NAME) != name
                                          or (login_account.get("auth_extra") or {}) != extra
                                          or (plan and login_account.get("title") != plan)
                                          or (onboarding and login_account.get("onboarding") != onboarding)):
            another = refresh_of(token) != refresh_of(login_account.get("auth"))
            login_account["auth"] = token
            login_account["auth_name"] = name
            login_account["auth_extra"] = extra
            if plan:
                login_account["title"] = plan
            if onboarding:
                login_account["onboarding"] = onboarding
            login_account.pop("signed_out", None)
            if login_account.get("refused_for") == "ended" or (another and login_account.get("refused_for") == "sign-in"):
                # agy renewed it, or the person signed in again. A sign-in Google refuses can be renewed all the same.
                login_account.pop("refused_until", None)
                login_account.pop("refused_for", None)
            store.save(login_account)
        if login_account is None and block is not None:
            # A key is in use, and the sign-in in the token file waits: it is kept too, not used.
            wanted = login.email.split("@")[0] if login.email else "google"
            login_account = store.add({"name": store.free_name(wanted), "group": store.state()["active_group"],
                                       "kind": "login", "key": login.key, "title": login.title,
                                       "detail": login.detail, "email": login.email, "auth": token,
                                       "auth_name": name, "auth_extra": extra,
                                       **({"onboarding": onboarding} if onboarding else {}),
                                       "added_at": now()})
            notes.append(f"agy's sign-in was no account kept here: it is kept as {login_account['name']}.")
    state = store.state()
    if block is not None:
        identity = describe_key(*block)
        account = store.find_by_key(identity.key)
        if account is None:
            account = store.add({"name": store.free_name("gateway" if block[1] else "api-key"),
                                 "group": state["active_group"], "kind": identity.kind, "key": identity.key,
                                 "title": identity.title, "detail": _key_detail(identity.detail, block[1]),
                                 "auth": {"key": block[0]}, "base_url": block[1] or "", "added_at": now()})
            notes.append(f"The key agy uses was no account kept here: it is kept as {account['name']}.")
    elif login is not None:
        account = login_account
        if account is None:
            wanted = login.email.split("@")[0] if login.email else "google"
            account = store.add({"name": store.free_name(wanted), "group": state["active_group"], "kind": "login",
                                 "key": login.key, "title": login.title, "detail": login.detail,
                                 "email": login.email, "auth": token, "auth_name": name, "auth_extra": extra,
                                 **({"onboarding": onboarding} if onboarding else {}), "added_at": now()})
            notes.append(f"agy's sign-in was no account kept here: it is kept as {account['name']}.")
    else:
        return notes
    state = store.state()
    group = store.group(state, account["group"])
    if state["active_group"] != account["group"] or group.get("active") != account["id"]:
        state["active_group"] = account["group"]
        group["active"] = account["id"]
        group["held"] = None
        store.save_state(state)
    return notes


def _key_detail(masked: str, base_url: str | None) -> str:
    host = re.sub(r"^[a-z]+://([^/:]+).*$", r"\1", base_url or "")
    return f"{masked} · {host}" if host else masked


def auth_of(account: dict[str, Any]) -> dict[str, Any]:
    auth = account.get("auth")
    if isinstance(auth, dict):
        return auth
    raise Refused("internal", f"The account {account.get('name')} keeps no login.")


def put(account: dict[str, Any]) -> None:
    """Make agy use *account*. Every file is read first, so a refusal changes nothing; a stop in between waits."""
    auth = auth_of(account)
    owns_provider = account.get("group") != "proxy"
    writes: list[tuple[Any, bytes, int | None]] = []
    if account.get("kind") == "login":
        name = files.written_name(str(account.get("auth_name") or files.LEGACY_NAME))
        kept = account.get("auth_extra") or {}
        writes.append((files.auth_file(None, name), json.dumps(auth).encode("utf-8"), 0o600))
        for extra in files.COMPANIONS.get(name, ()):
            writes.append((files.auth_file(None, extra), base64.b64decode(kept.get(extra, "")), 0o600))
        onboarding = files.merged_onboarding(None, account.get("onboarding"))
        if onboarding is not None:
            writes.append((files.auth_file(None, files.ONBOARDING), onboarding, 0o600))
        block = None
        provider = None
    else:
        block = block_text(str(auth.get("key") or ""), account.get("base_url") or None)
        provider = "gemini"
    for path in files.profiles():
        text = _profile_text(path)
        if not text and block is None:
            continue
        new = _with_block(text, block)
        if new != text:
            writes.append((path, new.encode("utf-8"), 0o644))
    if owns_provider:
        settings = _settings_with(provider)
        if settings is not None:
            writes.append((files.settings_path(), settings, None))
    blocked = {signal.SIGTERM, signal.SIGINT, signal.SIGHUP}
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, blocked)
    try:
        for path, data, mode in writes:
            _write(path, data, mode=mode)
        if account.get("kind") == "login":
            move_aside(name)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def _write(path, data: bytes, *, mode: int | None) -> None:
    """In place with *mode* for a new file, as agy and the shells keep theirs; aside then renamed for None."""
    try:
        if mode is not None:
            files.write_in_place(path, data, mode=mode)
        else:
            files.write_bytes(path, data)
    except OSError as exc:
        raise Refused("unwritable", f"{path} cannot be written: {exc.strerror or exc}.") from None
