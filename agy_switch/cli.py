"""agy-switch's command line: the words people type, and the same verbs with --json for programs."""

from __future__ import annotations

import getpass
import json
import os
import sys
from typing import Any, Callable

from . import PROTOCOL, VERSION, files, live, ops, signin
from .files import Busy, Refused
from .store import Store, now

HELP = """\
Usage: agy-switch [NAME]
       agy-switch COMMAND [ARGUMENTS] [--json]

Keeps several Antigravity CLI (agy) accounts and keys, and switches the one agy
uses. Without a command it lists the accounts; with a name it switches to it.

Commands:
  list [--group G | --all-groups] [--refresh]   The accounts, their limits
  use NAME                        Switch agy to NAME
  login                           Sign in with Google, here: open its page, paste the code
  login start [--name N] [--group G] [--switch] | --renew NAME
  login state|input|cancel FLOW   A sign-in under way, for programs
  add --method api-key|gateway-key [--name N] [--group G]
      [--field base_url=URL] [--switch]
                                  Keep a key, read from standard input
  renew NAME                      Give a key account its new key (standard input)
  delete NAME                     Forget an account here; nothing is revoked
  rename NAME NEW                 Rename an account
  order [--group G] [NAME...]     The order rotation follows
  order --by-kind [KIND...]       Back to sign-ins, gateway keys, API keys
  auto [on|off] [--group G]       Rotation: move on when the account has no room
  auto 5-hour [on|off] [--group G]
                                  Whether the 5-hour limit counts for rotation
  group                           The groups
  group use G                     Make G the active group
  group move NAME G               Move an account to group G
  refresh                         Renew the sign-ins that wait for it
  watch                           One look of rotation, as its timer does
  watch --refused limit|budget|sign-in [--until EPOCH]
                                  The same, told what the account in use just
                                  refused a session, for programs that run agy
  protocol --json                 What this switch speaks, for programs

Options:
  --json         One JSON object on standard output, for programs
  -h, --help     Show this help
  --version      Show the version

A key, and a sign-in's code, are read from standard input, never from the command line.
Exit status: 0 done, 1 refused, 2 a wrong call, 75 busy (try again).
"""

_OPTIONS = {"--group": True, "--method": True, "--name": True, "--field": True, "--renew": True,
            "--refused": True, "--until": True,
            "--all-groups": False, "--refresh": False, "--switch": False, "--by-kind": False, "--json": False,
            "--groups": False}
_VERBS = {"list", "use", "login", "add", "renew", "delete", "rename", "order", "auto", "group", "refresh", "watch",
          "protocol", "help", "version", "names"}


class Usage(Exception):
    pass


def _parse(argv: list[str]) -> tuple[list[str], dict[str, Any]]:
    words: list[str] = []
    options: dict[str, Any] = {"--field": []}
    items = list(argv)
    while items:
        item = items.pop(0)
        if item == "--":
            words += items
            break
        if item in ("-h", "--help"):
            options["--help"] = True
            continue
        if item == "--version":
            options["--version"] = True
            continue
        if item.startswith("--"):
            name, has_value, value = item.partition("=")
            if name not in _OPTIONS:
                raise Usage(f"No option {name}.")
            if _OPTIONS[name]:
                if not has_value:
                    if not items:
                        raise Usage(f"{name} takes a value.")
                    value = items.pop(0)
                if name == "--field":
                    options["--field"].append(value)
                else:
                    options[name] = value
            else:
                if has_value:
                    raise Usage(f"{name} takes no value.")
                options[name] = True
            continue
        if item.startswith("-") and item != "-":
            raise Usage(f"No option {item}.")
        words.append(item)
    return words, options


def _fields(raw: list[str]) -> dict[str, str]:
    fields = {}
    for item in raw:
        key, has_value, value = item.partition("=")
        if not has_value or not key:
            raise Usage(f"--field takes KEY=VALUE, not {item}.")
        if key == "secret":
            raise Usage("A secret is read from standard input, never from the command line.")
        fields[key] = value
    return fields


def _secret(prompt: str) -> str:
    if sys.stdin.isatty():
        return getpass.getpass(prompt)
    line = sys.stdin.readline()
    return line.rstrip("\r\n")


def _onoff(word: str | None) -> bool | None:
    if word is None:
        return None
    if word in ("on", "off"):
        return word == "on"
    raise Usage(f"on or off, not {word}.")


def _expect(words: list[str], count: int, usage: str) -> None:
    if len(words) != count:
        raise Usage(f"Usage: agy-switch {usage}")


def _locked(action: Callable[[Store], dict[str, Any]]) -> dict[str, Any]:
    store = Store()
    with files.Lock():
        return action(store)


def _listing(store: Store, group: str | None, all_groups: bool, refresh: bool) -> dict[str, Any]:
    notes = live.sync(store)
    return {**ops.listing(store, group=group, all_groups=all_groups, refresh=refresh), "notes": notes,
            "changed": False}


def run(words: list[str], options: dict[str, Any], as_json: bool) -> dict[str, Any]:
    verb = words[0] if words else "list"
    rest = words[1:]
    group = options.get("--group")
    if verb == "protocol":
        _expect(words, 1, "protocol --json")
        return ops.protocol()
    if verb == "list":
        if rest:
            raise Usage("Usage: agy-switch list [--group G | --all-groups] [--refresh]")
        return _locked(lambda store: _listing(store, group, bool(options.get("--all-groups")),
                                              bool(options.get("--refresh"))))
    if verb == "use":
        _expect(words, 2, "use NAME")
        return _locked(lambda store: ops.use(store, rest[0], by_hand=True))
    if verb == "add":
        method = options.get("--method")
        if not method or rest:
            raise Usage("Usage: agy-switch add --method api-key|gateway-key [--name N] [--group G] "
                        "[--field K=V]... [--switch]")
        fields = _fields(options["--field"])
        secret = _secret("Key: ")
        return _locked(lambda store: ops.add(store, method=method, name=options.get("--name"), group=group,
                                             fields=fields, secret=secret, switch=bool(options.get("--switch"))))
    if verb == "renew":
        _expect(words, 2, "renew NAME")
        secret = _secret("New key: ")
        return _locked(lambda store: ops.renew(store, rest[0], secret))
    if verb == "delete":
        _expect(words, 2, "delete NAME")
        return _locked(lambda store: ops.delete(store, rest[0]))
    if verb == "rename":
        _expect(words, 3, "rename NAME NEW")
        return _locked(lambda store: ops.rename(store, rest[0], rest[1]))
    if verb == "order":
        by_kind = rest if options.get("--by-kind") else None
        return _locked(lambda store: ops.order(store, group=group, ids=[] if by_kind is not None else rest,
                                               by_kind=by_kind))
    if verb == "auto":
        if rest and rest[0] == "5-hour":
            if len(rest) > 2:
                raise Usage("Usage: agy-switch auto 5-hour [on|off] [--group G]")
            value = _onoff(rest[1] if len(rest) > 1 else None)
            return _locked(lambda store: ops.auto(store, group=group, setting="five_hour", value=value))
        if len(rest) > 1:
            raise Usage("Usage: agy-switch auto [on|off] [--group G]")
        value = _onoff(rest[0] if rest else None)
        return _locked(lambda store: ops.auto(store, group=group, setting="auto", value=value))
    if verb == "group":
        if not rest:
            return _locked(lambda store: {"notes": live.sync(store), "groups": ops.groups_view(store),
                                          "changed": False})
        if rest[0] == "use":
            _expect(rest, 2, "group use G")
            return _locked(lambda store: ops.group_use(store, rest[1]))
        if rest[0] == "move":
            _expect(rest, 3, "group move NAME G")
            return _locked(lambda store: ops.group_move(store, rest[1], rest[2]))
        raise Usage("Usage: agy-switch group [use G | move NAME G]")
    if verb == "refresh":
        _expect(words, 1, "refresh")
        return _locked(ops.refresh)
    if verb == "watch":
        if rest == ["sessions"]:
            # Started by a switch by hand, in the background: never under the store's lock, which it would hold for
            # as long as a session in tmux makes it wait.
            return ops.follow_switch(Store())
        _expect(words, 1, "watch [--refused limit|budget|sign-in [--until EPOCH]]")
        refused, until = options.get("--refused"), options.get("--until")
        if refused is not None and refused not in ops.REFUSED_FOR:
            raise Usage(f"--refused takes {', '.join(ops.REFUSED_FOR)}, not {refused}.")
        if until is not None and not (refused and until.isdigit()):
            raise Usage("--until takes a moment in seconds since the epoch, with --refused.")
        return _locked(lambda store: ops.watch(store, refused=refused, until=float(until) if until else None))
    if verb == "login":
        return _login(rest, options, as_json)
    if verb in ("help", "version"):
        raise Usage("internal")
    _expect(words, 1, "NAME")
    return _locked(lambda store: ops.use(store, verb, by_hand=True))


def _entry() -> str:
    return os.path.realpath(sys.argv[0])


def _login(rest: list[str], options: dict[str, Any], as_json: bool) -> dict[str, Any]:
    step = rest[0] if rest else None
    store = Store()
    if step == "run":
        _expect(rest, 2, "login run FLOW")
        signin.run(store, rest[1])
        return {"changed": True}
    if step in ("state", "cancel", "input"):
        _expect(rest, 2, f"login {step} FLOW")
        if step == "input":
            code = _secret("Code: ")
            return {"flow": signin.public(signin.give(store, rest[1], code)), "changed": True}
        if step == "state":
            return {"flow": signin.public(signin.read(store, rest[1])), "changed": False}
        state, changed = signin.cancel(store, rest[1])
        return {"flow": signin.public(state), "changed": changed}
    if step not in (None, "start"):
        raise Usage("Usage: agy-switch login [start ...|state FLOW|input FLOW|cancel FLOW]")
    if rest[1:]:
        raise Usage("Usage: agy-switch login start [--name N] [--group G] [--switch] | --renew NAME")
    method = options.get("--method") or "google"
    with files.Lock():
        renew = store.get(options["--renew"]) if options.get("--renew") else None
        if renew is not None and renew.get("kind") != "login":
            raise Refused("usage", f"{renew['name']} is a key: `agy-switch renew {renew['id']}` gives it a new one.")
        state = signin.start(store, method=method, name=options.get("--name"), group=options.get("--group"),
                             switch=bool(options.get("--switch")), renew=renew, entry=_entry())
    if step == "start" or as_json:
        return {"flow": signin.public(state), "changed": True}
    final = signin.follow(store, state["id"], lambda text: print(text, flush=True),
                          lambda: input("Code: "))
    if final.get("state") != "done":
        raise Refused("expired" if final.get("state") == "expired" else "refused", final.get("words") or "It failed.")
    return {"changed": True, "message": final.get("words") or "Signed in."}


# Output --------------------------------------------------------------------------------------------------------


def _percent(value: Any) -> str:
    return "?" if value is None else f"{value:.0f}%"


def _short_label(label: str) -> str:
    return {"5-hour limit": "5h", "Weekly limit": "week"}.get(label, label.replace(" limit", ""))


def human(verb: str, result: dict[str, Any]) -> str:
    if "accounts" in result and verb in ("list", None):
        lines = []
        groups = {group["name"]: group for group in result.get("groups", [])}
        group = groups.get(result.get("group"), {})
        flags = [f"rotation {'on' if group.get('auto') else 'off'}"]
        if group.get("auto"):
            flags.append("5-hour counted" if group.get("five_hour") else "5-hour not counted")
        if len(groups) > 1 or result.get("group") != "own":
            lines.append(f"Group {result.get('group')} ({', '.join(flags)})")
        if not result["accounts"]:
            lines.append("No account kept. `agy-switch login` signs in; `agy-switch add` keeps a key.")
        width = max([len(account["name"]) for account in result["accounts"]] + [4])
        for account in result["accounts"]:
            mark = "*" if account["active"] else " "
            limits = "  ".join(f"{_short_label(limit['label'])} {_percent(limit.get('used'))}"
                               for limit in account["limits"] if "·" not in limit["label"])
            budget = account.get("budget")
            if budget:
                limits = f"${budget['spent']:.2f}" + (f" of ${budget['max']:.2f}" if budget.get("max") else "")
            state = f"  ({account['words']})" if account.get("words") else ""
            lines.append(f"{mark} {account['name']:<{width}}  {account['title']:<17} {account['detail']:<28} "
                         f"{limits}{state}".rstrip())
        lines += result.get("notes") or []
        return "\n".join(lines)
    if "groups" in result and verb == "group":
        return "\n".join(f"{'*' if group['active'] else ' '} {group['name']:<10} {group['accounts']} account(s), "
                         f"rotation {'on' if group['auto'] else 'off'}" for group in result["groups"])
    if "flow" in result:
        flow = result["flow"]
        return " ".join(str(part) for part in (flow.get("state"), flow.get("url") or "", flow.get("code") or "",
                                                 flow.get("words") or "") if part)
    lines = [result.get("message") or ""] + list(result.get("notes") or [])
    return "\n".join(line for line in lines if line)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in argv
    try:
        words, options = _parse(argv)
        as_json = bool(options.get("--json"))
        if options.get("--help") or (words and words[0] == "help"):
            print(HELP, end="")
            return 0
        if options.get("--version") or (words and words[0] == "version"):
            print(f"agy-switch {VERSION} (protocol {PROTOCOL})")
            return 0
        if words and words[0] == "names":
            return _names(bool(options.get("--groups")))
        verb = words[0] if words else "list"
        result = run(words, options, as_json)
    except Usage as error:
        return _fail(as_json, "usage", str(error) or "A wrong call.", 2)
    except Busy as busy:
        return _fail(as_json, busy.code, busy.message, 75)
    except Refused as refused:
        status = 75 if refused.code == "busy" else 1
        return _fail(as_json, refused.code, refused.message, status, refused.details)
    except KeyboardInterrupt:
        return _fail(as_json, "internal", "Interrupted.", 1)
    except Exception as error:  # noqa: BLE001 - a program always gets its one JSON object
        return _fail(as_json, "internal", f"{error.__class__.__name__}: {error}", 1)
    if words and words[0] == "login" and len(words) > 1 and words[1] == "run":
        return 0
    if as_json:
        answer = {"protocol": PROTOCOL, "ok": True}
        answer.update({key: value for key, value in result.items() if key != "changed"})
        if verb not in ("protocol",):
            answer["changed"] = bool(result.get("changed", False))
        answer.setdefault("notes", [])
        sys.stdout.write(json.dumps(answer, ensure_ascii=False) + "\n")
    else:
        text = human(verb if verb in ("list", "group") else None, result) if verb != "protocol" else \
            json.dumps(result, indent=2)
        if text:
            print(text)
    return 0


def _names(groups: bool) -> int:
    """The names the completion offers, read from the store's files: no lock, no network, no change."""
    store = Store()
    try:
        found = sorted(set(store.state()["groups"]) | {"own"}) if groups else \
            [account["name"] for account in store.accounts()]
    except Exception:  # noqa: BLE001 - a completion says nothing rather than an error
        return 0
    if found:
        print("\n".join(found))
    return 0


def _fail(as_json: bool, code: str, message: str, status: int, details: dict[str, Any] | None = None) -> int:
    if as_json:
        error = {"code": code, "message": message, **(details or {})}
        sys.stdout.write(json.dumps({"protocol": PROTOCOL, "ok": False, "error": error}, ensure_ascii=False) + "\n")
    else:
        print(f"agy-switch: {message}", file=sys.stderr)
    return status


def at() -> float:
    return now()
