"""What an agy login is: its kind, whose it is, and how two copies of it are told apart."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .files import AUTH_NAMES, COMPANIONS, Refused, auth_file, fingerprint, jwt_claims, mask, read_json, readable


@dataclass
class Identity:
    kind: str          # login | api-key | gateway-key
    key: str           # what tells two copies apart: the Google account, or the key's fingerprint
    title: str
    detail: str
    email: str = ""


def email_of(token: Any) -> str:
    if not isinstance(token, dict):
        return ""
    return str(token.get("id_token_email") or token.get("email")
               or jwt_claims(token.get("id_token")).get("email") or "")


def refresh_of(token: Any) -> str:
    """The refresh token of a sign-in, nested under `token` as agy used to write it, or at the top."""
    if not isinstance(token, dict):
        return ""
    inner = token.get("token")
    found = inner.get("refresh_token") if isinstance(inner, dict) else None
    return str(found or token.get("refresh_token") or "")


def has_login(token: Any) -> bool:
    return bool(refresh_of(token))


def find_login(base: Path | None = None) -> tuple[str, dict[str, Any]] | None:
    """(name, content) of the sign-in agy has in a home: the first of agy's file names, newest first, that exists
    and holds a login. A file another user owns is Refused, as it cannot be told from a missing one."""
    for name in AUTH_NAMES:
        if not all(auth_file(base, extra).exists() for extra in COMPANIONS.get(name, ())):
            continue  # agy opens the unified file only when its companion is there
        path = auth_file(base, name)
        state = readable(path)
        if state is None:
            continue
        if state is False:
            raise Refused("unwritable", f"{path} cannot be read: it belongs to another user.")
        found = read_json(path)
        if has_login(found):
            return name, found
    return None


def describe_login(token: Any) -> Identity | None:
    """The identity of the content of agy's token file, or None when it holds no sign-in."""
    if not has_login(token):
        return None
    email = email_of(token)
    who = email or f"refresh:{fingerprint(refresh_of(token))}"
    return Identity("login", f"google:{who.lower()}", plan_of(token) or "Google account", email, email)


def plan_of(token: Any) -> str:
    """The Google plan a sign-in names (`tier_display_name`), or '' when it names none: agy rewrites its file without
    it at times, so a missing plan says nothing about the account's."""
    plan = token.get("tier_display_name") if isinstance(token, dict) else None
    return plan.strip() if isinstance(plan, str) else ""


def describe_key(key: str, base_url: str | None) -> Identity:
    kind = "gateway-key" if base_url else "api-key"
    title = "Gateway key" if base_url else "Gemini API key"
    return Identity(kind, f"key:{fingerprint(key)}", title, mask(key))
