"""A stand-in for an agy session in a terminal, for the tests: fake_agy.py runs it for the bare command and its options.

It reads the sign-in once as it starts, as agy 1.6.3 does, and shows what that agy shows: the messages, its prompt
between two rulers and the line of hints below. It names itself `agy` in /proc, holds the lock of its conversation once
it has one, and writes a step of the conversation for each message, with the model of each answer. The log it holds open,
named by the second it started in, names its model too, and the error of a message that Google refuses. Ctrl+D ends it,
twice, over an empty prompt. Over a draft it deletes the character after the cursor, which Ctrl+A takes to the start and
Ctrl+E to the end.

FAKE_AGY_DIR holds its record: `sessions`, one line for each start and each message with the account it went out on,
`keys-PID`, every key it read, and `draft-PID`, what is typed at its prompt. And what the test decides:
    limited      the accounts, one a line, whose messages Google refuses, "ACCOUNT Claude" for those of its Claude alone
    refusal      what agy shows then (default its words for a quota that is used up)
    slow         a turn goes on while this file is there
    tasks        this many tasks run in the background
    one-press    Ctrl+D ends it at once
    placeholder  what agy itself writes at an empty prompt
    one-log      every session writes in the log of this name, as those do that start in the same second
    command      each turn leaves this command running in the background
    cooked       it leaves its terminal in the mode of a line, as no agy does
    linger       once it gave its terminal back it writes `ending-PID`, and ends only once `go-PID` is there
"""

from __future__ import annotations

import ctypes
import json
import os
import select
import shlex
import shutil
import subprocess
import sys
import termios
import textwrap
import time
import tty
import uuid
from pathlib import Path

STATE = Path(os.environ.get("FAKE_AGY_DIR") or ".")
HOME = Path(os.environ.get("HOME") or ".")
CLI = HOME / ".gemini" / "antigravity-cli"
#: The model agy uses on its own, and those of its option --model.
MODEL, MODELS = "Gemini 3.8 Pro (High)", {"--model=claude-opus-5-5": "Claude Opus 5.5"}
REFUSAL = ("⚠ RESOURCE_EXHAUSTED (code 429): Individual quota reached. Please upgrade your subscription to increase "
           "your limits. Your quota will reset after 2h59m58s.\nError ID: 0738f14c-3")


def named_agy(argv: list[str]) -> None:
    """This process shows as `agy` and *argv* in /proc, as the real one does, without the Python in front of them."""
    ctypes.CDLL(None).prctl(15, b"agy", 0, 0, 0)
    fields = Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()
    start, end = int(fields[45]), int(fields[46])
    words = "\0".join(["agy", *argv]).encode() + b"\0"
    ctypes.memmove(start, words.ljust(end - start, b"\0"), end - start)


def said(name: str) -> str:
    try:
        return (STATE / name).read_text().strip("\n")
    except OSError:
        return ""


class Session:
    def __init__(self, argv: list[str], account: str) -> None:
        self.argv, self.account = argv, account
        self.conversation = None
        self.lock = None
        self.messages: list[str] = []
        self.draft, self.cursor = "", 0
        self.leaving = 0.0
        self.working = False
        self.model = next((MODELS[word] for word in argv if word in MODELS), MODEL)
        (CLI / "log").mkdir(parents=True, exist_ok=True)
        name = said("one-log") or time.strftime(f"cli-%Y%m%d_%H%M%S{os.getpid()}.log")
        self.log = open(CLI / "log" / name, "a", encoding="utf-8")
        self.logged("I", f'model_config_manager.go:379] Propagating selected model override to backend: label="{self.model}"')

    def logged(self, level: str, words: str) -> None:
        self.log.write(time.strftime(f"{level}%m%d %H:%M:%S.000001     607 ") + words + "\n")
        self.log.flush()

    def note(self, **what) -> None:
        with open(STATE / "sessions", "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"pid": os.getpid(), "argv": self.argv, "cwd": os.getcwd(), "account": self.account,
                                     "conversation": self.conversation, "at": time.time(), **what}) + "\n")

    def steps(self) -> Path:
        return CLI / "brain" / str(self.conversation) / ".system_generated" / "logs" / "transcript_full.jsonl"

    def open(self, conversation: str) -> None:
        self.conversation = conversation
        (CLI / "presence").mkdir(parents=True, exist_ok=True)
        self.lock = open(CLI / "presence" / f"{conversation}.lock", "a", encoding="utf-8")
        self.steps().parent.mkdir(parents=True, exist_ok=True)
        shown = CLI / "brain" / conversation / "shown.json"
        self.messages = json.loads(shown.read_text()) if shown.exists() else []

    def step(self, kind: str, text: str) -> None:
        with open(self.steps(), "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": kind, "status": "DONE", "content": text,
                                     **({"model": self.model} if kind == "PLANNER_RESPONSE" else {})}) + "\n")

    def send(self, text: str) -> None:
        if self.conversation is None:
            self.open(str(uuid.uuid4()))
        self.messages.append(f"> {text}")
        self.step("USER_INPUT", text)
        self.note(message=text)
        self.working = True
        self.draw()
        while (STATE / "slow").exists():
            time.sleep(0.05)
        if said("command"):
            # In a process group of its own, as agy runs each.
            subprocess.Popen(shlex.split(said("command")), preexec_fn=os.setpgrp, stdin=subprocess.DEVNULL)
        self.working = False
        if {self.account, f"{self.account} {self.model.split()[0]}"} & set(said("limited").splitlines()):
            self.messages.append(said("refusal") or REFUSAL)
            self.logged("E", "errorreport.go:271] agent executor error: generating and executing: transport error: "
                        + self.messages[-1].split("\n")[0].partition(": ")[2])
        else:
            self.messages.append(f"  REPLY on {self.account}")
            self.step("PLANNER_RESPONSE", "REPLY")
        (CLI / "brain" / str(self.conversation) / "shown.json").write_text(json.dumps(self.messages))

    def draw(self) -> None:
        width, height = shutil.get_terminal_size()
        lines = [f"  Antigravity CLI 1.6.3  {self.account}"]
        for message in self.messages:
            if message.startswith("> "):
                lines.append("─" * min(60, width))
            for line in message.split("\n"):
                lines += textwrap.wrap(line, width - 2, subsequent_indent="  " if line.startswith(">") else "") or [""]
        if self.working:
            lines.append("⢿ Generating...")
        ruler, tasks = "─" * width, int(said("tasks") or 0)
        prompt = f"> {self.draft or said('placeholder')}"
        hint = "press ctrl+d again to exit" if self.leaving else "esc to cancel" if self.working \
            else "" if self.draft else "? for shortcuts"
        status = self.model + (f" · {tasks} task(s) · /tasks" if tasks else "")
        below = [ruler, *textwrap.wrap(prompt, width - 1), ruler,
                 *([*(f"  ● sleep {number} running" for number in range(tasks)), ruler] if tasks else []),
                 hint + status.rjust(width - len(hint) - 1) if len(hint + status) < width - 1 else hint]
        shown = [*lines, *below][-height:]
        sys.stdout.write("\x1b[2J\x1b[H" + "\r\n".join(shown))
        sys.stdout.flush()

    def run(self) -> int:
        terminal = sys.stdin.fileno()
        saved = termios.tcgetattr(terminal)
        if not (STATE / "cooked").exists():
            tty.setraw(terminal)
        try:
            while True:
                self.draw()
                ready, _, _ = select.select([terminal], [], [], 0.2)
                if self.leaving and time.monotonic() - self.leaving > 1.5:
                    self.leaving = 0.0
                if not ready:
                    continue
                keys = os.read(terminal, 4096)
                if not keys:
                    return 1
                with open(STATE / f"keys-{os.getpid()}", "ab") as handle:
                    handle.write(keys)
                for key in keys.decode("utf-8", "replace"):
                    if key == "\x04" and not self.draft:
                        if self.leaving or (STATE / "one-press").exists():
                            return 0
                        self.leaving = time.monotonic()
                    elif key == "\x04":
                        self.draft = self.draft[:self.cursor] + self.draft[self.cursor + 1:]
                    elif key in "\x01\x05":
                        self.cursor = 0 if key == "\x01" else len(self.draft)
                    elif key == "\x15":
                        self.draft, self.cursor = "", 0
                    elif key == "\r" and self.draft:
                        text, self.draft, self.cursor = self.draft, "", 0
                        self.send(text)
                    elif key.isprintable():
                        self.draft = self.draft[:self.cursor] + key + self.draft[self.cursor:]
                        self.cursor += 1
                (STATE / f"draft-{os.getpid()}").write_text(self.draft)
        finally:
            termios.tcsetattr(terminal, termios.TCSADRAIN, saved)
            if (STATE / "linger").exists():
                (STATE / f"ending-{os.getpid()}").touch()
                while not (STATE / f"go-{os.getpid()}").exists():
                    time.sleep(0.02)
            sys.stdout.write(f"\r\nResume with -c (or command below):\r\nagy --conversation={self.conversation}\r\n")
            sys.stdout.flush()


def main(argv: list[str], account: str) -> int:
    named_agy(argv)
    session = Session(argv, account)
    items, first = list(argv), None
    while items:
        name, given, value = items.pop(0).lstrip("-").partition("=")
        if name in ("conversation", "r", "resume", "i", "prompt-interactive"):
            value = value if given else items.pop(0)
            if name in ("i", "prompt-interactive"):
                first = value
            else:
                session.open(value)
    session.note(started=True)
    # What stands for an MCP server: a child in agy's own process group, which ends with it.
    subprocess.Popen(["cat"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
    if first:
        session.send(first)
    return session.run()
