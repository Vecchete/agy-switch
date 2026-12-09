"""What an agy login is: its kind, whose it is, and how two copies of it are told apart."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .files import fingerprint, jwt_claims, mask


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
    return str(token.get("id_token_email") or jwt_claims(token.get("id_token")).get("email") or "")


def has_login(token: Any) -> bool:
    inner = token.get("token") if isinstance(token, dict) else None
    return isinstance(inner, dict) and bool(inner.get("refresh_token"))


def describe_login(token: Any) -> Identity | None:
    """The identity of the content of agy's token file, or None when it holds no sign-in."""
    if not has_login(token):
        return None
    email = email_of(token)
    who = email or f"refresh:{fingerprint(str(token['token']['refresh_token']))}"
    return Identity("login", f"google:{who.lower()}", "Google account", email, email)


def describe_key(key: str, base_url: str | None) -> Identity:
    kind = "gateway-key" if base_url else "api-key"
    title = "Gateway key" if base_url else "Gemini API key"
    return Identity(kind, f"key:{fingerprint(key)}", title, mask(key))
