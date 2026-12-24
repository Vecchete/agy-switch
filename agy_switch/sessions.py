"""The agy sessions in a terminal follow a switch.

agy reads its sign-in as a session starts, renews it for itself and never looks at the file again (1.6.3, against a
stand-in for Google). So a session that runs keeps the account it started on, whatever the switch wrote since. In tmux
it comes along: once it waits for its person, agy-switch ends it with Ctrl+D, twice as agy asks, and starts agy in the
same pane on the same conversation, with the options it ran with. A session that a limit stopped before the switch goes
on with CARRY_ON. Where no other account had room nothing switched, and the session goes on with AGAIN, typed at its
prompt, once a reading made after the limit says its account has room again.

What a session does is read off its screen. agy draws its prompt between two rulers, and below them a line that says
`? for shortcuts` while it waits with nothing typed, and counts the tasks in its background. The last message of a turn
that failed stands above, after ⚠. Which conversation it has is the one whose lock it holds in agy's presence folder.

Each agy program holds open a log of its own, which names the error a turn failed on and the model it uses: what tells
of a session that no screen shows, Yep Anywhere's `agy acp` for one, and of the family of models each one uses.

Outside tmux only root can put a key in another terminal, so the agy-switch-remote service does it, when it is installed
(share/root/remote-keys.py). It sees no screen either, so it gets the sessions that a limit stopped alone, by their log.
One that a limit didn't stop, one with another home and one of agy's shared server stay as they are. So does every one
while a key is in use: a key is in the environment of a shell, and the shell of the session has none, or the one of
before.

.sessions.json in the store, under its own lock, keeps which sessions went on without a switch and what the service
answered, and .sessions.log what was done.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Iterator

from . import daemon, files, rotation
from .store import Store, now

#: What a session that a limit stopped goes on with after a switch, in the words dev-ai's Yep Anywhere says it in.
CARRY_ON = ("Resume after the account change: this session's Google account reached its usage limit, and the last turn "
            "stopped before its end. Antigravity now runs on another account. "
            "Continue where you left off. Check what was already done before you repeat a step.")
#: The same where no switch moved agy.
AGAIN = ("Resume after the limit's reset: this session's Google account reached its usage limit, and the last turn "
         "stopped before its end. It has room again. "
         "Continue where you left off. Check what was already done before you repeat a step.")
#: How often a session goes on without a switch in how many seconds: what stops it may be a limit nobody lists.
AGAIN_MOST, AGAIN_IN = 3, 6 * 3600.0

#: The words of agy that are no session in a terminal, and its options that make it none.
NOT_SESSIONS = frozenset({"acp", "agent", "agents", "agentview", "changelog", "conversations", "help", "install", "login",
                          "logout", "mcp", "mic-serve", "models", "plugin", "plugins", "remote-control", "server",
                          "update", "usage"})
NOT_ALONE = frozenset({"p", "print", "prompt", "hub", "remote-agent", "server"})
#: The options of a session that take a value, and those that say which conversation it opens or how it starts.
WITH_VALUE = frozenset({"add-dir", "agent", "effort", "hub-port", "input-format", "json-schema", "log-file", "mode",
                        "model", "output-format", "print-timeout", "project", "settings"})
OPENS = frozenset({"conversation", "r", "resume", "prompt-interactive", "i"})
OPENS_ALONE = frozenset({"continue", "c", "new-project"})

RULER = re.compile(r"^─{10,}$")
WAITS = "? for shortcuts"
UNDER_WAY = re.compile(r"\b\d+ [a-z]+\(s\)")
AGAIN_TO_EXIT = "ctrl+d again to exit"
#: The words of agy for a limit of its account, and for a sign-in Google refuses.
LIMITED = re.compile(r"(?:(?:Individual|Third-party|Weekly) quota reached"
                     r"|You have exhausted your (?:quota|capacity) on this model|Your usage limit has been reached"
                     r"|(?:(?:5-hour|Weekly|Third-party) )*(?:(?:usage|quota) )?limit reached"
                     r"|Your (?:AI credits balance is too low|organization's prepaid balance is insufficient))", re.I)
REFUSED = re.compile(r"(?:Authentication expired|Request had invalid authentication credentials|Verification Required)",
                     re.I)
_FAILED = re.compile(r"^⚠\ufe0f? (?:[A-Z_]+ \(code \d+\): )?(.*)$")
#: The log an agy program holds open, named after the day it started. In it the line of a turn that failed, with the month
#: and the day, the time and the error, and the lines that name the model: at its start, for one its person took since,
#: and for a session of `agy acp`.
_LOG_NAME = re.compile(r"/(?:cli|acp-server)-(\d{8})_[\d-]+\.log$")
_TURN_FAILED = re.compile(r"^E(\d{4}) (\d\d):(\d\d):(\d\d)\.\d+ +\d+ \S+\] agent executor error: (.*)$")
_MODEL = re.compile(r"\] (?:Propagating selected model override to backend: label=\"|Setting default model override: "
                    r"|Switching model in session (\S+) to: )(.+)$")
#: What it holds open of a conversation: the lock of a session in a terminal, and the database, all that `agy acp` holds.
_LOCKED, _DATABASE = (re.compile(rf"{folder}/([0-9a-f]{{8}}(?:-[0-9a-f]{{4}}){{3}}-[0-9a-f]{{12}})\.{ending}")
                      for folder, ending in (("presence", "lock"), ("conversations", "db")))

#: The shells a line can be typed in, and those that take `(cd FOLDER && agy)`.
SHELLS = frozenset({"bash", "zsh", "fish", "sh", "dash", "ash", "ksh", "mksh", "tcsh", "csh", "yash"})
SUBSHELLS = SHELLS - {"fish", "tcsh", "csh"}
_STATE, _LOCK, _FOLLOW, _LOG = ".sessions.json", ".sessions.lock", ".sessions.follow.lock", ".sessions.log"
#: How long the screen of a session that waits stays as it is, how long a switch by hand is followed, how often.
QUIET, KEEP, STEP = 1.0, 3600.0, 10.0
#: agy tries a refused request again for a while before it shows the limit, and its conversation tells of neither.
REFUSAL = 60.0
#: The socket of the agy-switch-remote service, and how long nobody pressed a key in a terminal before it gets one.
REMOTE, IDLE = "/run/agy-switch-remote.sock", 30.0
#: How long after its last step a session counts as at work, and how much of the end of a file is read.
LATELY, TAIL = 3600.0, 1 << 24


# Processes ---------------------------------------------------------------------------------------------------------


def _links(pid: int) -> list[str]:
    folder = f"/proc/{pid}/fd"
    found = []
    try:
        for name in os.listdir(folder):
            try:
                found.append(os.readlink(f"{folder}/{name}"))
            except OSError:
                continue
    except OSError:
        pass
    return found


def _stat(pid: int) -> list[str]:
    """The fields of /proc/PID/stat after the program's name: [0] is its state, [2] its process group, [5] the
    foreground process group of its terminal, [19] when it started, in clock ticks since boot."""
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace")
    except OSError:
        return []
    return text.rsplit(")", 1)[-1].split()


def started(pid: int) -> float | None:
    """When *pid* started, in seconds since the epoch."""
    try:
        ticks = int(_stat(pid)[19])
        uptime = float(Path("/proc/uptime").read_text(encoding="ascii").split()[0])
    except (IndexError, ValueError, OSError):
        return None
    return time.time() - uptime + ticks / os.sysconf("SC_CLK_TCK")


def _alive(pid: int) -> bool:
    fields = _stat(pid)
    return bool(fields) and fields[0] != "Z"


def _foreground(pid: int) -> bool:
    """True when *pid*'s process group is the foreground of its terminal: no program in front of it, not stopped."""
    fields = _stat(pid)
    return len(fields) > 5 and fields[2] == fields[5] and fields[0] != "T"


def _environ(pid: int) -> dict[str, str]:
    try:
        data = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return {}
    found = {}
    for item in data.split(b"\0"):
        key, sep, value = item.partition(b"=")
        if sep:
            found[key.decode("utf-8", "replace")] = value.decode("utf-8", "replace")
    return found


def _option(word: str) -> str | None:
    """The name of the option *word* gives, as Go's flags read it: one dash or two, with or without =VALUE."""
    return word.lstrip("-").partition("=")[0] if re.match(r"^--?[a-z]", word) else None


def in_terminal(words: list[str]) -> bool:
    """True for the words of an agy that draws a session of its own in its terminal."""
    skip = False
    for word in words[1:]:
        if skip:
            skip = False
            continue
        name = _option(word)
        if name is None:
            # The first word that is no option is agy's subcommand.
            return word not in NOT_SESSIONS
        if name in NOT_ALONE and not word.endswith("=false"):
            return False
        skip = "=" not in word and name in WITH_VALUE | OPENS
    return True


def options_of(words: list[str]) -> list[str]:
    """The options a session ran with, without those that say what it opens."""
    kept: list[str] = []
    items = words[1:]
    while items:
        word = items.pop(0)
        name = _option(word)
        value = [items.pop(0)] if name in WITH_VALUE | OPENS and "=" not in word and items else []
        if name not in OPENS | OPENS_ALONE:
            kept += [word, *value]
    return kept


def _held(pid: int) -> list[str]:
    """The conversations agy program *pid* holds: that of a session in a terminal by its lock, those of `agy acp`, which
    takes none, by their databases."""
    folder = os.path.realpath(str(files.agy_dir())) + os.sep
    paths = [path[len(folder):] for path in map(os.path.realpath, _links(pid)) if path.startswith(folder)]
    for kind in (_LOCKED, _DATABASE):
        found = {match.group(1) for match in map(kind.fullmatch, paths) if match}
        if found:
            return sorted(found)
    return []


def _log_of(pid: int) -> str:
    """The path of the log agy program *pid* holds open, empty without one."""
    return next(filter(_LOG_NAME.search, _links(pid)), "")


def _lines(path: str | Path) -> list[str]:
    """The lines of the file at *path*, the last one first: none of a file that can't be read."""
    try:
        with open(path, "rb") as handle:
            handle.seek(max(handle.seek(0, os.SEEK_END) - TAIL, 0))
            return handle.read().decode("utf-8", "replace").split("\n")[::-1]
    except OSError:
        return []


def _steps(conversation: str) -> Iterator[dict[str, Any]]:
    """The steps of *conversation*, the last one first."""
    for line in _lines(_transcript(conversation)):
        try:
            step = json.loads(line)
        except ValueError:
            continue
        if isinstance(step, dict):
            yield step


def lone_sessions() -> list[dict[str, Any]]:
    """This user's agy sessions in a terminal, with this home: each one's pid, words, start, terminal, tmux pane, folder,
    and the conversation it holds, None before its first message."""
    found = []
    programs = daemon.agy_programs()
    # A session of agy's shared server, off by default, holds no conversation: the server does.
    shared = any("server" in words[1:3] for _pid, words in programs)
    for pid, words in programs:
        if not in_terminal(words):
            continue
        environ = _environ(pid)
        try:
            terminal = os.readlink(f"/proc/{pid}/fd/0")
            folder = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            continue
        if not re.match(r"^/dev/(?:pts/|tty)[0-9]+$", terminal) \
                or os.path.realpath(environ.get("HOME") or "/") != os.path.realpath(str(files.home())):
            continue
        held = _held(pid)
        if shared and not held:
            continue
        socket, pane = environ.get("TMUX", "").split(",")[0], environ.get("TMUX_PANE", "")
        found.append({"pid": pid, "words": words, "start": started(pid), "tty": terminal, "folder": folder,
                      "conversation": held[0] if held else None,
                      "tmux": (socket, pane) if socket.startswith("/") and re.fullmatch(r"%[0-9]+", pane) else None})
    return found


def refused_at(pid: int, conversation: str) -> tuple[float, str] | None:
    """When its account stopped the last turn of *conversation*, which *pid* holds, and by what, "limit" or "sign-in": by
    the last error in the log of *pid*. None for a turn that was answered or failed on another error, and once the
    conversation went on."""
    log, written = _log_of(pid), _written_at(conversation)
    error = next(filter(None, map(_TURN_FAILED.match, _lines(log))), None)
    if error is None or written is None or next(_steps(conversation), {}).get("type") == "PLANNER_RESPONSE":
        return None
    date, *time_of_day, said = error.groups()
    # The line names no year: the one of the start, or the next.
    day = _LOG_NAME.search(log).group(1)
    year = int(day[:4]) + (date < day[4:])
    at = time.mktime((year, int(date[:2]), int(date[2:]), *map(int, time_of_day), 0, 0, -1))
    kind = "limit" if LIMITED.search(said) else "sign-in" if REFUSED.search(said) else None
    # The message may have been written in the same second.
    return (at, kind) if kind and written < at + 1 else None


def family(pid: int, conversation: str) -> str | None:
    """The family of the model *pid* uses in *conversation*: of the last one its log names, or that its last answer came
    from where another agy holds the same log, as two do that start in the same second. None when nothing names one."""
    log = _log_of(pid)
    if not any(log in _links(other) for other, _words in daemon.agy_programs() if other != pid):
        for line in _lines(log):
            match = _MODEL.search(line)
            if match and match.group(1) in (None, conversation):
                return rotation.family_of(match.group(2))
    return rotation.family_of(next((str(step["model"]) for step in _steps(conversation) if step.get("model")), None))


def families_in_use() -> tuple[set[str], set[str]]:
    """The families of models of the sessions this home's agy programs hold: of those that a limit of their account
    stopped, and of the others at work lately."""
    stopped, at_work = set(), set()
    for pid, _words in daemon.agy_programs():
        for conversation in _held(pid):
            if (refused_at(pid, conversation) or (0, None))[1] == "limit":
                stopped.add(family(pid, conversation))
            elif time.time() - (_written_at(conversation) or 0) < LATELY:
                at_work.add(family(pid, conversation))
    return stopped - {None}, at_work - {None}


# What was done -----------------------------------------------------------------------------------------------------


def log(line: str) -> None:
    """A line of what was done, in the store's .sessions.log, which keeps about its last megabyte."""
    path = files.store_dir() / _LOG
    try:
        files.ensure_dir(files.store_dir())
        if path.exists() and path.stat().st_size > (1 << 20):
            path.replace(path.with_name(_LOG + ".1"))
        with open(path, "a", encoding="utf-8") as handle:
            os.chmod(path, 0o600)
            handle.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
    except OSError:
        pass


def _kept(name: str) -> dict[str, Any]:
    """What .sessions.json keeps under *name*: "again", when each conversation went on without a switch, or "pressed", what
    the service answered for each session, by its pid and its start, and when."""
    found = files.read_json(files.store_dir() / _STATE)
    kept = found.get(name) if isinstance(found, dict) else None
    return kept if isinstance(kept, dict) else {}


def _keep(name: str, key: str, value: Any) -> None:
    """Keeps *value* under *key* of *name*, and drops what no longer counts."""
    try:
        with files.Lock(wait=10.0, name=_LOCK):
            state = {"again": {each: times for each in _kept("again") for times in [_again_times(each)] if times},
                     "pressed": {each: answer for each, answer in _kept("pressed").items() if _alive(int(each.split("-")[0]))}}
            state[name][key] = value
            files.write_json(files.store_dir() / _STATE, state)
    except files.Busy:
        log(f"busy: {name} of {key} was not kept")


def _again_times(conversation: str) -> list[float]:
    """When the conversation went on without a switch, within AGAIN_IN seconds."""
    return [float(each) for each in _kept("again").get(conversation) or [] if now() - float(each) < AGAIN_IN]


def _went_on_again(conversation: str) -> None:
    _keep("again", conversation, [*_again_times(conversation), now()])


# The panes ---------------------------------------------------------------------------------------------------------


def tmux() -> str | None:
    return shutil.which("tmux", path=daemon.search_path())


def _tmux(socket: str, *arguments: str) -> str | None:
    """A tmux command on the server at *socket*, its output: -u, as agy draws its rulers with no ASCII."""
    program = tmux()
    if program is None:
        return None
    try:
        done = subprocess.run([program, "-u", "-S", socket, *arguments], capture_output=True, encoding="utf-8",
                              errors="replace", timeout=5, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


_PANE = "\t".join(["#{pane_tty}", "#{pane_pid}", "#{pane_in_mode}", "#{pane_current_command}", "#{pane_dead}"])


def _pane(session: dict[str, Any]) -> dict[str, Any] | None:
    socket, pane = session["tmux"]
    shown = _tmux(socket, "display-message", "-p", "-t", pane, _PANE)
    fields = shown.rstrip("\n").split("\t") if shown else []
    if len(fields) != 5 or not fields[1].isdigit():
        return None
    return {"tty": fields[0], "pid": int(fields[1]), "mode": fields[2] != "0", "command": fields[3],
            "dead": fields[4] == "1"}


def _screen(session: dict[str, Any]) -> list[str]:
    """The lines the pane of *session* shows, the empty ones below them left out."""
    socket, pane = session["tmux"]
    lines = [line.rstrip() for line in (_tmux(socket, "capture-pane", "-p", "-t", pane) or "").split("\n")]
    while lines and not lines[-1]:
        lines.pop()
    return lines


def _above_prompt(lines: list[str]) -> int | None:
    """The line of the ruler above agy's prompt, the last thing on its screen but for the line of hints."""
    rulers = [index for index, line in enumerate(lines[:-1]) if RULER.match(line.strip())][-2:]
    if len(rulers) < 2 or rulers[1] != len(lines) - 2 or not lines[rulers[0] + 1].lstrip().startswith(">"):
        return None
    return rulers[0]


def waits(lines: list[str]) -> bool:
    """True for the screen of an agy that waits for its person with nothing typed and nothing in its background. Its hint
    goes with the first letter typed. What agy itself writes at an empty prompt, such as the mode it is in, may stand."""
    return _above_prompt(lines) is not None and lines[-1].lstrip().startswith(WAITS) and not UNDER_WAY.search(lines[-1])


def stopped_by(lines: list[str]) -> str | None:
    """What stopped the last turn of a session that waits, by what its screen shows above its prompt: "limit" or "sign-in"
    of its account, None for a turn that ended well or on another error."""
    above = [line.strip() for line in lines[:_above_prompt(lines) or 0]]
    asked = max((index for index, line in enumerate(above) if line.startswith("> ")), default=-1)
    failed = max((index for index, line in enumerate(above) if index > asked and line.startswith("⚠")), default=None)
    if failed is None:
        return None
    # A narrow pane breaks the message anywhere.
    said = _FAILED.match(" ".join(line for line in above[failed:] if line))
    if said and LIMITED.match(said.group(1)):
        return "limit"
    return "sign-in" if said and REFUSED.match(said.group(1)) else None


def _transcript(conversation: str) -> Path:
    return files.agy_dir() / "brain" / conversation / ".system_generated" / "logs" / "transcript_full.jsonl"


def _written_at(conversation: str) -> float | None:
    """When the last step of the conversation was written. Its database says nothing: any other agy touches it."""
    try:
        return _transcript(conversation).stat().st_mtime
    except OSError:
        return None


def _ready(session: dict[str, Any]) -> list[str] | None:
    """The screen of *session* while it can be reached: in front in its pane, out of copy mode, and waiting, twice the
    same. None at any other moment."""
    pane, lines = _pane(session), _screen(session)
    if pane is None or pane["mode"] or not _foreground(session["pid"]) or not waits(lines):
        return None
    time.sleep(QUIET)
    return lines if _screen(session) == lines else None


def _wait(test: Callable[[], bool], seconds: float) -> bool:
    end = time.monotonic() + seconds
    while True:
        if test():
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(0.1)


def _type(session: dict[str, Any], text: str) -> bool:
    socket, pane = session["tmux"]
    done = _tmux(socket, "send-keys", "-t", pane, "-l", text) is not None
    time.sleep(0.3)
    return done and _tmux(socket, "send-keys", "-t", pane, "Enter") is not None


def _quit(session: dict[str, Any]) -> bool:
    """Ends the agy of *session* at its empty prompt. agy asks for Ctrl+D twice, and gets the second one only while it
    says so: a key that came once agy ended would reach the shell, which Ctrl+D ends too."""
    socket, pane = session["tmux"]

    def asks() -> bool:
        return AGAIN_TO_EXIT in " ".join(_screen(session)[-2:])

    if _tmux(socket, "send-keys", "-t", pane, "C-d") is None:
        return False
    _wait(lambda: not _alive(session["pid"]) or asks(), 2.0)
    if _alive(session["pid"]) and asks() and _foreground(session["pid"]):
        _tmux(socket, "send-keys", "-t", pane, "C-d")
    return _wait(lambda: not _alive(session["pid"]), 15.0)


def resume_words(session: dict[str, Any], stopped: str | None, program: str = "agy") -> list[str]:
    """agy on the conversation of *session*, with the options it ran with, and CARRY_ON when its account stopped it."""
    words = [program, *options_of(session["words"])]
    if session["conversation"]:
        words.append(f"--conversation={session['conversation']}")
        if stopped:
            words += ["-i", CARRY_ON]
    return words


def _agy_for(shell: int) -> str:
    """How the shell of *shell* names agy: `agy`, or its path when that shell's PATH does not find it."""
    path = _environ(shell).get("PATH") or os.environ.get("PATH", "")
    return "agy" if shutil.which("agy", path=path) else daemon.agy() or "agy"


def _folder_of(pid: int) -> str:
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return ""


def _shell(pid: int) -> str | None:
    """The name of the shell *pid*, which takes a line once its program ended. None for another program, and for a shell
    that runs a command line or a script, which ends with it."""
    try:
        name = Path(os.path.realpath(f"/proc/{pid}/exe")).name
        items = daemon.words_of(Path(f"/proc/{pid}"))[1:]
    except OSError:
        return None
    while items:
        word = items.pop(0)
        if not word.startswith(("-", "+")):
            return None
        if word in ("--rcfile", "--init-file", "-o", "+o", "-O", "+O"):
            items = items[1:]
    return name if name in SHELLS else None


def bring_back(session: dict[str, Any]) -> str:
    """Ends *session* and resumes it in its pane, on the account in use now: "done", "later" while it does not wait, or
    "left" where that cannot be done."""
    socket, pane = session["tmux"]
    shown = _pane(session)
    if shown is None or shown["tty"] != session["tty"]:
        return "left"
    own = shown["pid"] == session["pid"]
    shell = _shell(shown["pid"])
    if not own and shell is None:
        return "left"
    elsewhere = not own and _folder_of(shown["pid"]) != session["folder"]
    if elsewhere and shell not in SUBSHELLS:
        return "left"
    lines = _ready(session)
    if lines is None:
        return "later"
    if own and _tmux(socket, "set-option", "-p", "-t", pane, "remain-on-exit", "on") is None:
        # A tmux before 3.0 has no pane option: the pane would close with agy.
        return "left"
    stopped = stopped_by(lines)
    ended = _quit(session)
    if own:
        done = False
        if ended:
            _wait(lambda: bool((_pane(session) or {}).get("dead")), 2.0)
            line = shlex.join(resume_words(session, stopped, daemon.agy() or "agy"))
            # One command line, which tmux runs with its shell, as every tmux runs a single argument.
            done = _tmux(socket, "respawn-pane", "-t", pane, "-c", session["folder"], line) is not None
        _tmux(socket, "set-option", "-p", "-u", "-t", pane, "remain-on-exit")
        if not ended:
            return "later"
    else:
        if not ended:
            return "later"
        if not _wait(lambda: (_pane(session) or {}).get("command") in SHELLS, 3.0):
            log(f"restart {session['conversation']}: agy ended in {pane}, but no shell came back to type its resume in")
            return "left"
        line = shlex.join(resume_words(session, stopped, _agy_for(shown["pid"])))
        if elsewhere:
            line = f"(cd {shlex.quote(session['folder'])} && {line})"
        # Ctrl+U first: what was typed at the shell meanwhile would run as part of the line.
        done = _tmux(socket, "send-keys", "-t", pane, "C-u") is not None and _type(session, line)
    log(f"restart {session['conversation'] or 'a session without a message'} in {pane}: "
        f"{'resumed' if done else 'not resumed'}{', a ' + stopped + ' had stopped it' if stopped else ''}")
    return "done" if done else "left"


# Outside tmux ------------------------------------------------------------------------------------------------------


def _remote_socket() -> str:
    return os.environ.get("AGY_SWITCH_REMOTE_SOCKET") or REMOTE


def remote() -> bool:
    """True when the agy-switch-remote service listens: root's, installed with `sudo ./install.sh --root`."""
    try:
        return stat.S_ISSOCK(os.stat(_remote_socket()).st_mode)
    except OSError:
        return False


def _ask_remote(request: str) -> str:
    """The answer of the agy-switch-remote service to *request*, once it is done, 25 seconds at most. "refused service"
    when it can't be asked."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(60)
            connection.connect(_remote_socket())
            connection.sendall(request.encode() + b"\n")
            answer = connection.makefile("rb").readline(200)
    except OSError:
        return "refused service"
    return answer.decode("ascii", "replace").strip() or "refused service"


def _key_at(session: dict[str, Any]) -> float:
    """When a key was read last from the terminal of *session*. agy has its terminal report nothing by itself, such as a
    window that gets the focus, so it was one its person pressed."""
    try:
        return os.stat(f"/proc/{session['pid']}/fd/0").st_atime
    except OSError:
        return 0.0


def _runs_a_command(pid: int) -> bool:
    """True while a command of agy *pid* runs: each has a process group of its own, which its MCP servers have not."""
    own = _stat(pid)[2:3]
    others = (_stat(int(entry)) for entry in os.listdir("/proc") if entry.isdigit())
    return any(fields[1:2] == [str(pid)] and fields[2:3] != own and fields[0] != "Z" for fields in others)


def _program_of(pid: int) -> str | None:
    """What the shell of agy *pid* finds agy by: `agy` when the PATH it gave *pid* finds one, else the program *pid* runs.
    None when that was replaced since, as an update does."""
    if shutil.which("agy", path=_environ(pid).get("PATH") or "/nonexistent"):
        return "agy"
    try:
        runs = os.readlink(f"/proc/{pid}/exe")
    except OSError:
        return None
    return None if runs.endswith(" (deleted)") else runs


def _session_key(session: dict[str, Any]) -> str:
    return "-".join([str(session["pid"]), *_stat(session["pid"])[19:20]])


def _answered(session: dict[str, Any]) -> str | None:
    """What the service answered for *session*, while its person pressed no key since: nothing changed then."""
    kept = _kept("pressed").get(_session_key(session)) or {}
    return kept.get("answer") if _key_at(session) <= float(kept.get("at") or 0) else None


def bring_back_outside(session: dict[str, Any], words: str) -> str:
    """Has the agy-switch-remote service end *session*, which a limit stopped, and resume it at its shell on the account in
    use now, with CARRY_ON for the *words* "c", AGAIN for "a": "done", "later" while its person types or something of
    it runs, and once it did not end, which is on a draft, or "left" when the service refuses it."""
    pid, conversation, answer = session["pid"], session["conversation"], _answered(session)
    if answer is None:
        if not _foreground(pid) or now() - _key_at(session) < IDLE or _runs_a_command(pid):
            return "later"
        program, key = _program_of(pid), _session_key(session)
        if program is None:
            return "left"
        answer = _ask_remote(f"resume {key.replace('-', ' ')} {conversation} {words} "
                             f"{base64.b64encode(program.encode()).decode()}")
        log(f"restart {conversation} in {session['tty']}: {answer}")
        # What may be otherwise a moment later is asked again.
        if answer in ("refused again", "refused foreground"):
            return "later"
        if answer not in ("resumed", "refused service"):
            _keep("pressed", key, {"answer": answer, "at": now()})
    return {"resumed": "done", "later": "later"}.get(answer, "left")


# After a switch ----------------------------------------------------------------------------------------------------


def switched_at(store: Store) -> float:
    try:
        return float(store.state().get("switched_at") or 0)
    except (TypeError, ValueError):
        return 0.0


def _on_a_sign_in(store: Store) -> bool:
    state = store.state()
    active = store.group(state, state["active_group"]).get("active")
    return any(account["id"] == active and account.get("kind") == "login" for account in store.accounts())


def reachable(session: dict[str, Any]) -> bool:
    """True for a session that can be brought back: in tmux, and outside it once its account stopped it, where the
    agy-switch-remote service runs and did not refuse it."""
    if session["tmux"]:
        return tmux() is not None
    return session["conversation"] is not None and remote() and _answered(session) in (None, "later") \
        and refused_at(session["pid"], session["conversation"]) is not None


def from_before(store: Store, pid: int) -> bool:
    """Whether *pid* started before the last switch."""
    start = started(pid)
    return start is not None and start < switched_at(store)


def _before(store: Store) -> list[dict[str, Any]]:
    """The sessions that started before the last switch, which a switch to a sign-in brings along."""
    moment = switched_at(store)
    if not moment or not _on_a_sign_in(store):
        return []
    return [session for session in lone_sessions() if session["start"] is not None and session["start"] < moment
            and reachable(session)]


def coming(store: Store) -> list[int]:
    """The pids of the sessions the last switch is to bring along."""
    return [session["pid"] for session in _before(store)]


def _come_back(session: dict[str, Any]) -> str:
    return bring_back(session) if session["tmux"] else bring_back_outside(session, "c")


def follow(store: Store) -> set[int]:
    """One look after a switch: each session of before comes back on the account in use. Returns the pids of those that
    can't."""
    try:
        with files.Lock(wait=2.0, name=_FOLLOW):
            return {session["pid"] for session in _before(store) if _come_back(session) == "left"}
    except files.Busy:
        return set()


def keep_following(store: Store) -> None:
    """After a switch by hand, in the background: one look, then another every STEP seconds while a session waits for a
    moment it can be brought back, an hour at most. One follower at a time."""
    try:
        with files.Lock(wait=30.0, name=_FOLLOW):
            end = time.monotonic() + KEEP
            while files.store_dir().is_dir():
                later = sum(_come_back(session) == "later" for session in _before(store))
                if not later or time.monotonic() >= end:
                    return
                time.sleep(STEP)
    except files.Busy:
        return


def follow_in_background() -> bool:
    """Starts `agy-switch watch sessions`, in a scope of its own of the user's systemd when one runs, so that it outlives
    the command."""
    entry = os.path.realpath(sys.argv[0])
    if not os.path.isfile(entry):
        return False
    path = files.store_dir() / _LOG
    try:
        files.ensure_dir(files.store_dir())
        with open(path, "a", encoding="utf-8") as output:
            os.chmod(path, 0o600)
            subprocess.Popen(daemon.in_own_scope([sys.executable, "-I", entry, "watch", "sessions"],
                                                 "agy-switch: the agy sessions follow the switch"),
                             stdin=subprocess.DEVNULL, stdout=output, stderr=output, cwd="/", start_new_session=True)
    except OSError:
        return False
    return True


def _go_on(session: dict[str, Any]) -> bool:
    """Has *session* go on with AGAIN where a limit stopped it: at its prompt in tmux, and outside it, where no screen says
    what is typed there, in an agy started again at its shell."""
    if not session["tmux"]:
        return (refused_at(session["pid"], session["conversation"]) or (0, None))[1] == "limit" \
            and bring_back_outside(session, "a") == "done"
    lines = _ready(session) if (_pane(session) or {}).get("tty") == session["tty"] else None
    return bool(lines) and stopped_by(lines) == "limit" and _type(session, AGAIN)


def go_on_again(store: Store, room_read_at: Callable[[str | None], float | None]) -> None:
    """One look while no switch moved agy, once the account in use has room again for the family of models a session uses:
    *room_read_at* says when a reading said so, None when none did. Each session a limit of that account stopped before
    gets AGAIN at its prompt, AGAIN_MOST times in AGAIN_IN seconds."""
    since = switched_at(store)
    if not _on_a_sign_in(store):
        return
    try:
        with files.Lock(wait=2.0, name=_FOLLOW):
            for session in lone_sessions():
                conversation = session["conversation"]
                # One from before the switch runs on the account of then: the switch brings it back.
                if conversation is None or session["start"] is None or session["start"] < since or not reachable(session):
                    continue
                written = _written_at(conversation)
                if written is None or len(_again_times(conversation)) >= AGAIN_MOST \
                        or (room_read_at(family(session["pid"], conversation)) or 0) < written + REFUSAL:
                    continue
                if _go_on(session):
                    _went_on_again(conversation)
                    log(f"{conversation} goes on after the limit's reset, in {session['tty']}")
    except files.Busy:
        return
