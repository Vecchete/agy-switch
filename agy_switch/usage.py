"""What each account has left, read where agy's own `agy usage` reads it, no more often than allowed.

A Google sign-in: `agy usage --json`, which lists a 5-hour and a weekly bucket for each family of models. The
account in use is read in the person's home; another one in a home of its own inside the store, holding its token
file, so agy reads that account and renews its sign-in there, and agy-switch keeps the renewed token. A gateway key:
its budget from the gateway's /key/info (LiteLLM's). A Gemini API key: nothing gives out its credit.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any

from . import daemon, files
from .files import Refused
from .identity import describe_login
from .store import Store, now

INTERVALS = {"login": 60, "gateway-key": 60}
ERROR_WAIT = 300
REFUSED_WAIT = 900
STALE_AFTER = 900
_GROUPS = {"gemini models": "Gemini", "claude and gpt models": "Claude and GPT"}


class SignInNeeded(LookupError):
    """agy asks to sign in: the sign-in ended, or Google did not answer as agy renewed it, which agy says alike."""


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def epoch(value: Any) -> float | None:
    number = _number(value)
    if number is not None:
        number = number / 1000 if number > 10_000_000_000 else number
        return number if number > 0 else None
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        parsed = parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    return None


def parse_usage(data: Any) -> list[dict[str, Any]]:
    """The buckets `agy usage --json` lists: per family of models, the 5-hour one first, then the week. Protobuf
    leaves out a fraction of 0, so a bucket with a reset and no fraction left is used up."""
    if not isinstance(data, dict):
        raise ValueError("not an object")
    command = data.get("command") if isinstance(data.get("command"), dict) else {}
    body = command.get("data") if isinstance(command.get("data"), dict) else data
    windows: list[dict[str, Any]] = []
    for group in body.get("groups") or []:
        if not isinstance(group, dict):
            continue
        name = str(group.get("name") or "").strip()
        short = _GROUPS.get(name.lower(), name or "Models")
        buckets = [bucket for bucket in group.get("buckets") or [] if isinstance(bucket, dict)]
        buckets.sort(key=lambda bucket: {"5h": 0, "weekly": 1}.get(str(bucket.get("window")), 2))
        for bucket in buckets:
            left = _number(bucket.get("remaining_fraction"))
            resets = epoch(bucket.get("reset_time"))
            if left is None and resets is None:
                continue
            used = 100.0 if left is None else round((1.0 - max(0.0, min(1.0, left))) * 100.0, 1)
            span = str(bucket.get("window") or "")
            label = "5-hour limit" if span == "5h" else "Weekly limit" if span == "weekly" else span or "Limit"
            ident = re.sub(r"[^a-z0-9]+", "-", f"{short}-{span}".lower()).strip("-")
            windows.append({"id": str(bucket.get("id") or ident), "label": f"{short} · {label}", "used": used,
                            "resets_at": resets})
    if not windows:
        raise ValueError("no limit in it")
    return windows


def _agy_usage(base) -> Any:
    program = daemon.agy()
    if not program:
        raise LookupError("agy is not installed")
    try:
        done = subprocess.run([program, "usage", "--json"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=60, env=daemon.child_env(HOME=str(base)), cwd=str(base))
    except subprocess.TimeoutExpired:
        raise LookupError("agy did not answer") from None
    try:
        data = json.loads(done.stdout or "null")
    except ValueError:
        raise LookupError("agy's answer is not JSON") from None
    if not isinstance(data, dict) or data.get("status") not in (None, "SUCCESS"):
        # agy 1.6.3 says it on standard error, "Error: Please sign in to view account usage."
        said = data.get("error") if isinstance(data, dict) else re.sub(r"^\s*Error:\s*", "", done.stderr.strip())
        words = str(said or "agy refused to read it")[:120]
        raise SignInNeeded("agy asks to sign in") if "please sign in" in words.lower() else LookupError(words)
    return data


def read_login(store: Store, account: dict[str, Any], *, active: bool) -> list[dict[str, Any]]:
    if active:
        return parse_usage(_agy_usage(files.home()))
    base = store.root / ".homes" / account["id"]
    files.ensure_dir(base)
    name = files.written_name(str(account.get("auth_name") or files.LEGACY_NAME))
    kept = account.get("auth_extra") or {}
    for other in files.every_auth_name():
        if other != name and other not in files.COMPANIONS.get(name, ()):
            files.auth_file(base, other).unlink(missing_ok=True)
    files.write_in_place(files.auth_file(base, name), json.dumps(account.get("auth") or {}).encode("utf-8"))
    files.write_companions(base, name, kept)
    files.write_onboarding(base, account.get("onboarding"))
    data = _agy_usage(base)
    renewed = files.read_json(files.auth_file(base, name))
    identity = describe_login(renewed)
    if identity is not None and identity.key == account.get("key") and renewed != account.get("auth"):
        account["auth"] = renewed
        store.save(account)
    return parse_usage(data)


def forget_home(store: Store, account_id: str) -> None:
    shutil.rmtree(store.root / ".homes" / account_id, ignore_errors=True)


def _request(url: str, *, headers: dict[str, str], timeout: float) -> Any:
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "agy-switch",
                                                   **headers})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - the URL the person gave
        return json.loads(response.read(1_000_000) or b"null")


def read_budget(account: dict[str, Any], *, timeout: float) -> dict[str, Any]:
    key = str((account.get("auth") or {}).get("key") or "")
    base = str(account.get("base_url") or "").rstrip("/")
    if not base or not key:
        raise LookupError("no gateway URL to read")
    origin = re.sub(r"^(https?://[^/]+).*$", r"\1", base)
    last: Exception | None = None
    for url in dict.fromkeys([f"{base}/key/info", f"{origin}/key/info"]):
        try:
            data = _request(url, headers={"Authorization": f"Bearer {key}"}, timeout=timeout)
        except urllib.error.HTTPError as error:
            last = error
            if error.code == 404:
                continue
            raise
        info = data.get("info") if isinstance(data, dict) and isinstance(data.get("info"), dict) else data
        if not isinstance(info, dict):
            raise ValueError("no key info")
        return {"spent": round(_number(info.get("spend")) or 0.0, 2), "max": _number(info.get("max_budget")),
                "currency": "USD", "resets_at": epoch(info.get("budget_reset_at"))}
    raise last or LookupError("the gateway gives no key information")


def _words(error: BaseException) -> tuple[str, int]:
    if isinstance(error, Refused):
        return error.message, ERROR_WAIT
    if isinstance(error, urllib.error.HTTPError):
        if error.code == 429:
            return "the gateway asks to read less often", REFUSED_WAIT
        if error.code in (401, 403):
            return "the gateway refused the key", ERROR_WAIT
        return f"the gateway answered {error.code}", ERROR_WAIT
    if isinstance(error, LookupError):
        return str(error) or "nothing to read", ERROR_WAIT
    if isinstance(error, (urllib.error.URLError, OSError, TimeoutError)):
        return "no answer", ERROR_WAIT
    return "the answer could not be read", ERROR_WAIT


def current(store: Store, account: dict[str, Any], *, refresh: bool, active: bool, timeout: float = 8.0,
            **_ignored: Any) -> dict[str, Any]:
    path = store.root / ".usage" / f"{account['id']}.json"
    found = files.read_json(path)
    reading = found if isinstance(found, dict) else {}
    kind = account.get("kind")
    every = INTERVALS.get(kind)
    if refresh and every and now() >= float(reading.get("next") or 0) and \
            now() - float(reading.get("at") or 0) >= every:
        try:
            if kind == "login":
                reading.update(windows=read_login(store, account, active=active), budget=None, source="agy")
            else:
                reading.update(budget=read_budget(account, timeout=timeout), windows=[], source="the gateway")
            reading.update(at=now(), error=None, next=now() + every, sign_in_at=None)
        except Exception as error:  # noqa: BLE001 - a failed reading keeps the last one
            words, wait = _words(error)
            reading.update(error=words, next=now() + wait, sign_in_at=now() if isinstance(error, SignInNeeded) else None)
        files.ensure_dir(path.parent)
        files.write_json(path, reading)
    at = float(reading.get("at") or 0)
    if kind == "api-key":
        state = "unreadable"
    elif at and now() - at <= max(STALE_AFTER, 3 * (every or 60)):
        state = "ok"
    elif at:
        state = "stale"
    else:
        state = "error" if reading.get("error") else "waiting"
    return {"state": state, "at": at or None, "windows": reading.get("windows") or [],
            "budget": reading.get("budget"), "source": reading.get("source") or "", "error": reading.get("error"),
            "sign_in_at": reading.get("sign_in_at")}
