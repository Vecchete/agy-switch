#!/usr/bin/env -S python3 -I -S
"""Brings back an agy session outside tmux that its account's limit stopped, for the user the session belongs to. agy
keeps the sign-in it started with in memory, so such a session goes on with the account it started on until it ends.
agy-switch ends it and resumes its conversation by itself in tmux. Outside tmux, only CAP_SYS_ADMIN can put a key in
a terminal that isn't one's own (TIOCSTI), and only CAP_SYS_PTRACE can read which files a program of another user
holds, so this runs as root: systemd starts it for each connection to the agy-switch-remote socket, with the
connection as its standard input and output.

The request is one line: ping, answered ready, or

    resume PID START CONVERSATION WORDS PROGRAM

for the agy process PID that started at START, field 22 of /proc/PID/stat, and holds CONVERSATION: WORDS is c for the
message a session goes on with after a switch, a for the one it goes on with once its account has room again, and
PROGRAM, in base64, the name the session's shell finds agy by, agy, or else the path of the program PID runs. The
answer is one line: resumed, later when agy didn't end (as with something typed at its prompt), ended when agy ended
but its shell didn't wait for a command again, or refused and why.

It presses Ctrl+E, which takes the cursor to the end of a draft, where Ctrl+D deletes nothing, then Ctrl+D, and a
second later the second Ctrl+D agy asks for, only while agy still reads keys there. Once agy ended and its shell waits
for a command again, it types there Ctrl+U, which empties what was typed at the shell meanwhile, then agy with the
options PID runs with, but for those that say which conversation it opens, that conversation and the message, then
Enter. When agy runs in another folder than its shell, all of it goes in ( ) after a cd to that folder. It does that
and nothing else, and only when
- the process runs as the user who asks, read from the socket, is called agy and started at START,
- it holds the lock of CONVERSATION, a file of that user,
- PROGRAM is agy, or the program the process runs,
- its controlling terminal is a pseudo-terminal of that user, which is its standard input too, where it is the
  foreground, in raw mode, as agy keeps it while it reads keys,
- every process on that terminal runs as that user, so no program of another user, a root shell the session runs
  under for one, ever reads a key it presses. A container's terminal of the same number, in a devpts of its own, is
  another terminal, of another session,
- the session of that terminal is the one of a shell of that user, which runs agy as a job of its own, so that it
  takes the terminal back once agy ended: bash, zsh, fish, sh, dash, ash, ksh, mksh, tcsh, csh or yash,
- that shell reads the line as it is meant: no control character in it, no more of it than a terminal takes at once,
  and in fish, tcsh and csh neither a folder to go to nor a \\ or a ! in an option,
- it didn't do the same for that process in the last 20 seconds.
Ctrl+D goes only while all of that holds, and each key of the line only while the shell is still the foreground. An
agy that didn't end within 15 seconds is left as it is, and gets no further key.
"""
import base64
import fcntl
import os
import re
import shlex
import socket
import stat
import struct
import sys
import termios
import time

CTRL_D, CTRL_E, CTRL_U, ENTER = b"\x04", b"\x05", b"\x15", b"\r"
WAIT = 20
# How long after the first Ctrl+D the second goes, how long agy may take to end after it, and its shell to wait for a
# command again, which it must do SETTLE seconds on end before the first key of the line goes. The tests shorten the
# second and the third.
AGAIN_AFTER = 1.0
QUIT = float(os.environ.get("AGY_SWITCH_REMOTE_QUIT") or 15)
BACK = float(os.environ.get("AGY_SWITCH_REMOTE_BACK") or 5)
SETTLE = 0.3
# The majors of Unix98 pseudo-terminals, /dev/pts/N, and what a terminal takes of one line.
PTS, LINE = range(136, 144), 4000
STATE = os.environ.get("RUNTIME_DIRECTORY") or "/run/agy-switch-remote"
UUID = rb"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
REQUEST = re.compile(rb"resume ([0-9]{1,10}) ([0-9]{1,20}) (" + UUID + rb") ([ac]) ([A-Za-z0-9+/=]{4,5464})\n?")
LONGEST = 8192
SHELLS = frozenset({"bash", "zsh", "fish", "sh", "dash", "ash", "ksh", "mksh", "tcsh", "csh", "yash"})
# Those that read ( ), \ and ! in their own way.
OTHERWISE = frozenset({"fish", "tcsh", "csh"})
# The options of agy that take a value, and those that say which conversation it opens or how it starts, as agy-switch
# has them.
WITH_VALUE = frozenset({"add-dir", "agent", "effort", "hub-port", "input-format", "json-schema", "log-file", "mode",
                        "model", "output-format", "print-timeout", "project", "settings"})
OPENS = frozenset({"conversation", "r", "resume", "prompt-interactive", "i"})
OPENS_ALONE = frozenset({"continue", "c", "new-project"})
# The words a session that a limit stopped goes on with, as agy-switch types them in tmux.
CARRY_ON = ("Resume after the account change: this session's Google account reached its usage limit, and the last turn "
            "stopped before its end. Antigravity now runs on another account. "
            "Continue where you left off. Check what was already done before you repeat a step.")
AGAIN = ("Resume after the limit's reset: this session's Google account reached its usage limit, and the last turn "
         "stopped before its end. It has room again. "
         "Continue where you left off. Check what was already done before you repeat a step.")
WORDS = {b"c": CARRY_ON, b"a": AGAIN}


class Refused(Exception):
    pass


def read(folder, name):
    fd = os.open(name, os.O_RDONLY | os.O_CLOEXEC, dir_fd=folder)
    try:
        data = b""
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                return data.decode("ascii", "replace")
            data += chunk
    finally:
        os.close(fd)


def process(pid, terminal=None):
    """What /proc says of PID: its name, state, process group, session, controlling terminal, the foreground group
    there, its start and its user ids, all of one process even when its pid is taken again meanwhile. With TERMINAL,
    only its terminal when that is another. None when it's gone."""
    try:
        folder = os.open(f"/proc/{pid}", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        text = read(folder, "stat")
        fields = text[text.rfind(")") + 2:].split()
        found = {"name": text[text.find("(") + 1:text.rfind(")")], "state": fields[0], "pgrp": int(fields[2]),
                 "session": int(fields[3]), "tty": int(fields[4]), "tpgid": int(fields[5]), "start": fields[19]}
        if terminal is not None and found["tty"] != terminal:
            return found
        uids = next(line.split()[1:5] for line in read(folder, "status").splitlines() if line.startswith("Uid:"))
        found["uids"] = {int(uid) for uid in uids}
        return found
    except (OSError, ValueError, IndexError, StopIteration):
        return None
    finally:
        os.close(folder)


def users_on(terminal, session):
    """The user ids of every process whose controlling terminal is TERMINAL, the terminal of SESSION. A terminal is the
    controlling terminal of one session at a time, so a process of another session with a terminal of that number is
    on another terminal: one of a container, whose pseudo-terminals are numbered from 0 too."""
    users = set()
    for entry in os.listdir("/proc"):
        if entry.isdigit():
            found = process(entry, terminal)
            if found is not None and found["tty"] == terminal and found["session"] == session:
                users |= found["uids"]
    return users


def holds(uid, pid, conversation):
    """True when PID holds the lock of CONVERSATION open, a file of UID in a folder presence, as agy keeps it."""
    fds = f"/proc/{pid}/fd"
    try:
        names = os.listdir(fds)
    except OSError:
        return False
    for name in names:
        try:
            if os.readlink(f"{fds}/{name}").endswith(f"/presence/{conversation}.lock"):
                info = os.stat(f"{fds}/{name}")
                if stat.S_ISREG(info.st_mode) and info.st_uid == uid:
                    return True
        except OSError:
            continue
    return False


def printable(text):
    return bool(text) and not any(ord(character) < 32 or ord(character) == 127 for character in text)


def words_of(pid):
    with open(f"/proc/{pid}/cmdline", "rb") as handle:
        return [word.decode("utf-8", "replace") for word in handle.read().split(b"\0") if word]


def options_of(words):
    """The options a session ran with, without those that say what it opens."""
    kept, items = [], words[1:]
    while items:
        word = items.pop(0)
        name = word.lstrip("-").partition("=")[0] if re.match(r"^--?[a-z]", word) else None
        value = [items.pop(0)] if name in WITH_VALUE | OPENS and "=" not in word and items else []
        if name not in OPENS | OPENS_ALONE:
            kept += [word, *value]
    return kept


def line_of(shell, here, folder, words):
    """What to type at SHELL, which is in the folder HERE, for the command WORDS in FOLDER. Raises Refused for what that
    shell would read otherwise."""
    if folder != here and (shell in OTHERWISE or not printable(folder) or folder.endswith(" (deleted)")):
        raise Refused("folder")
    if not all(map(printable, words)) or shell in OTHERWISE and any(set("\\!") & set(word) for word in words):
        raise Refused("options")
    line = shlex.join(words)
    if folder != here:
        line = f"(cd {shlex.quote(folder)} && {line})"
    if len(line.encode("utf-8")) > LINE:
        raise Refused("options")
    return CTRL_U + line.encode("utf-8") + ENTER


def session_of(uid, pid, start, conversation, message, program):
    """The session, once Ctrl+D may go there: its terminal, opened, and the line to type at its shell. Raises
    Refused."""
    found = process(pid)
    if found is None or found["start"] != start:
        raise Refused("process")
    if found["uids"] != {uid}:
        raise Refused("user")
    if found["name"] != "agy":
        raise Refused("agy")
    if not holds(uid, pid, conversation):
        raise Refused("conversation")
    try:
        runs, folder = os.readlink(f"/proc/{pid}/exe"), os.readlink(f"/proc/{pid}/cwd")
        options = options_of(words_of(pid))
    except OSError:
        raise Refused("process") from None
    if not printable(program) or not (program == "agy" or (program == runs and program.startswith("/"))):
        raise Refused("program")
    leader = found["session"]
    shell = process(leader)
    if shell is None or leader == pid or shell["uids"] != {uid} or shell["tty"] != found["tty"] \
            or shell["session"] != leader or shell["name"] not in SHELLS or shell["pgrp"] == found["pgrp"]:
        raise Refused("shell")
    try:
        here = os.readlink(f"/proc/{leader}/cwd")
    except OSError:
        raise Refused("shell") from None
    line = line_of(shell["name"], here, folder, [program, *options, f"--conversation={conversation}", "-i", message])
    major, minor = os.major(found["tty"]), os.minor(found["tty"])
    if major not in PTS:
        raise Refused("terminal")
    try:
        # The one it holds, not /dev/pts/N: a container has terminals of its own under the same numbers.
        fd = os.open(f"/proc/{pid}/fd/0", os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        raise Refused("terminal") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISCHR(info.st_mode) or (os.major(info.st_rdev), os.minor(info.st_rdev)) != (major, minor) \
                or info.st_uid != uid:
            raise Refused("terminal")
        if not raw(fd):
            raise Refused("mode")
        if users_on(found["tty"], leader) != {uid}:
            raise Refused("others")
    except BaseException:
        os.close(fd)
        raise
    return {"fd": fd, "uid": uid, "pid": pid, "start": start, "pgrp": found["pgrp"], "terminal": found["tty"],
            "shell": leader, "shell_start": shell["start"], "shell_pgrp": shell["pgrp"], "line": line}


def raw(fd):
    """True while the terminal gives each key to the program that reads it: False too once it is closed."""
    try:
        return not termios.tcgetattr(fd)[3] & (termios.ICANON | termios.ECHO)
    except termios.error:
        return False


def in_front(pid, start, terminal, pgrp):
    """True while PID, which started at START, is alive in the process group PGRP, the foreground on TERMINAL."""
    found = process(pid, terminal)
    return found is not None and found["start"] == start and found["tty"] == terminal and found["pgrp"] == pgrp \
        and found["tpgid"] == pgrp and found["state"] not in ("Z", "X", "T", "t")


def gone(pid, start):
    found = process(pid)
    return found is None or found["start"] != start or found["state"] in ("Z", "X")


def until(test, seconds, steady=0.0):
    """Waits up to SECONDS for TEST to hold STEADY seconds on end. True when it did."""
    end = time.monotonic() + seconds
    since = None
    while True:
        moment = time.monotonic()
        if test():
            since = moment if since is None else since
            if moment - since >= steady:
                return True
        else:
            since = None
        if moment >= end:
            return False
        time.sleep(0.05)


def press(fd, key):
    try:
        fcntl.ioctl(fd, termios.TIOCSTI, key)
    except OSError:
        raise Refused("kernel") from None


def bring_back(session):
    """Ctrl+D twice, then the resume at the shell, on the terminal session_of opened, which it closes. Raises
    Refused."""
    fd, terminal, shell = session["fd"], session["terminal"], session["shell"]

    def reads():
        return in_front(session["pid"], session["start"], terminal, session["pgrp"]) and raw(fd)

    def back():
        found = process(shell, terminal)
        return found is not None and found["state"] == "S" \
            and in_front(shell, session["shell_start"], terminal, session["shell_pgrp"])

    try:
        if not reads():
            raise Refused("foreground")
        press(fd, CTRL_E)
        press(fd, CTRL_D)
        # An agy that ends on the first one gave its terminal back by then, so the second one never reaches the shell,
        # which it would end.
        time.sleep(AGAIN_AFTER)
        if reads():
            press(fd, CTRL_D)
        if not until(lambda: gone(session["pid"], session["start"]), QUIT):
            return "later"
        if not until(back, BACK, SETTLE) or users_on(terminal, shell) != {session["uid"]}:
            return "ended"
        for byte in session["line"]:
            if not in_front(shell, session["shell_start"], terminal, session["shell_pgrp"]):
                return "ended"
            press(fd, bytes([byte]))
        return "resumed"
    finally:
        os.close(fd)


def answer(uid, request):
    if request.rstrip(b"\n") == b"ping":
        return "ready"
    match = REQUEST.fullmatch(request)
    try:
        program = base64.b64decode(match.group(5), validate=True).decode("utf-8") if match else None
    except ValueError:
        program = None
    if program is None:
        print(f"refused (request) for uid {uid}", file=sys.stderr)
        return "refused request"
    pid, start, conversation = int(match.group(1)), match.group(2).decode(), match.group(3).decode()
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    try:
        with open(os.path.join(STATE, "lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for name in os.listdir(STATE):
                path = os.path.join(STATE, name)
                try:
                    if name != "lock" and time.time() - os.stat(path).st_mtime > 3600:
                        os.unlink(path)
                except OSError:
                    pass
            mark = os.path.join(STATE, f"{uid}-{pid}-{start}")
            if os.path.exists(mark) and time.time() - os.stat(mark).st_mtime < WAIT:
                raise Refused("again")
            session = session_of(uid, pid, start, conversation, WORDS[match.group(4)], program)
            # From here on it counts as done, whatever comes of it.
            open(mark, "w").close()
        result = bring_back(session)
    except Refused as refusal:
        print(f"refused ({refusal.args[0]}) for uid {uid}, pid {pid}", file=sys.stderr)
        return f"refused {refusal.args[0]}"
    print(f"{result}: the agy session of uid {uid}, pid {pid}, conversation {conversation}", file=sys.stderr)
    return result


def main():
    connection = socket.socket(fileno=0)
    try:
        connection.settimeout(5)
        _, uid, _ = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                                              struct.calcsize("3i")))
        request = b""
        while not request.endswith(b"\n") and len(request) <= LONGEST:
            chunk = connection.recv(LONGEST)
            if not chunk:
                break
            request += chunk
        reply = answer(uid, request)
        connection.sendall(reply.encode() + b"\n")
    except OSError:
        return 1
    finally:
        connection.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
