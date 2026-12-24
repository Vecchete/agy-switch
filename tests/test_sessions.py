"""The agy sessions in tmux follow a switch: each comes back in its pane on the account in use, and one that a limit
stopped goes on. Each test runs agy-switch in a home of its own, with a tmux server of its own, against a stand-in for
agy's session (fake_session.py) that shows what agy 1.6.3 shows and keeps the sign-in it started with, as that agy does."""

from __future__ import annotations

import base64
import fcntl
import json
import os
import shlex
import socketserver
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from support import ROOT, Rig, family, token_for

sys.path.insert(0, str(ROOT))
from agy_switch import rotation, sessions  # noqa: E402

CARRY_ON = ("Resume after the account change: this session's Google account reached its usage limit, and the last turn "
            "stopped before its end. Antigravity now runs on another account. "
            "Continue where you left off. Check what was already done before you repeat a step.")
AGAIN = ("Resume after the limit's reset: this session's Google account reached its usage limit, and the last turn "
         "stopped before its end. It has room again. "
         "Continue where you left off. Check what was already done before you repeat a step.")
ANA, BOB = "ana@example.com", "bob@example.com"
RULER = "─" * 40
COMES, STAYS = ("1 agy session comes along, once it waits for you.",
                "1 agy session running started on the previous account: restart it to move.")


class SessionsRig(Rig):
    """Two Google accounts, ana in use, and a tmux server of the test's own."""

    def setUp(self) -> None:
        super().setUp()
        for email in (ANA, BOB, ANA):
            self.set_token(token_for(email))
            self.usage(email, family("Gemini", 0.9, 0.8), family("Claude", 0.9, 0.8))
            self.call("list")
        self.work = self.base / "work"
        self.work.mkdir()
        self.socket = self.base / "tmux.sock"
        self.env.pop("GEMINI_API_KEY")

    def tearDown(self) -> None:
        # Before the test's home goes, which holds the server's socket: its panes and their sessions end with it.
        self.tmux("kill-server")
        super().tearDown()

    def tmux(self, *arguments: str) -> str:
        return subprocess.run(["tmux", "-u", "-S", str(self.socket), *arguments], capture_output=True, text=True,
                              timeout=10, env=self.env).stdout

    def pane(self, *words: str, name: str = "agy", width: int = 120) -> None:
        self.tmux("-f", "/dev/null", "new-session", "-d", "-s", name, "-x", str(width), "-y", "30", "-c", str(self.work),
                  *words)

    def in_a_shell(self, line: str, name: str = "agy", shell: str = "bash --noprofile --rcfile /dev/null") -> None:
        self.pane(shell, name=name)
        self.type(line, name)

    def type(self, text: str, name: str = "agy", *, enter: bool = True) -> None:
        # The session of that name: a window is named after its program, agy, too.
        self.tmux("send-keys", "-t", f"={name}:", "-l", text)
        if enter:
            self.tmux("send-keys", "-t", f"={name}:", "Enter")

    def screen(self, name: str = "agy") -> str:
        return self.tmux("capture-pane", "-p", "-t", f"={name}:")

    def lines(self, *, started: bool | None = None) -> list[dict]:
        """What the stand-ins noted: their starts, or their messages with STARTED False."""
        try:
            found = [json.loads(line) for line in (self.fake / "sessions").read_text().splitlines()]
        except FileNotFoundError:
            return []
        return [each for each in found if started is None or each.get("started", False) is started]

    def starts(self) -> list[dict]:
        return self.lines(started=True)

    def messages(self) -> list[tuple[str, str]]:
        return [(each["account"], each["message"]) for each in self.lines(started=False)]

    def begin(self, count: int = 1) -> None:
        self.wait_for(lambda: len(self.starts()) >= count and "? for shortcuts" in self.screen())

    def ask(self, text: str, name: str = "agy") -> None:
        before = len(self.messages())
        self.type(text, name)
        self.wait_for(lambda: len(self.messages()) > before)
        self.wait_for(lambda: text in self.screen(name) and "? for shortcuts" in self.screen(name))

    def limited(self, *emails: str) -> None:
        (self.fake / "limited").write_text("\n".join(emails))

    def rotate(self) -> dict:
        """Rotation leaves ana, out of room, for bob."""
        self.call("auto", "on")
        self.usage(ANA, family("Gemini", 0, 0.4), family("Claude", 0.9, 0.8))
        answer = self.call("watch", env=self.later())
        self.assertTrue(answer["changed"], answer)
        return answer

    def agy_that_waits(self, *words: str, holds: tuple = ()) -> None:
        """An `agy WORDS` that does nothing but hold the files HOLDS open: a shell under its name, which runs a script
        named as its first word."""
        folder = self.base / "waits"
        folder.mkdir(exist_ok=True)
        opens = "".join(f"exec {number}>>'{path}'\n" for number, path in enumerate(holds, 7))
        (folder / words[0]).write_text(f"{opens}read _\n")
        process = subprocess.Popen(["agy", *words], executable="/bin/sh", cwd=folder, stdin=subprocess.PIPE,
                                   env={**os.environ, "HOME": str(self.home)})
        self.addCleanup(process.wait)
        self.addCleanup(process.stdin.close)


class ASwitch(SessionsRig):
    def test_a_session_comes_back_in_its_pane_with_its_conversation_and_options(self):
        self.pane("agy", "--effort", "high", "-i", "first question", "--model=pro")
        self.begin()
        self.wait_for(lambda: "REPLY on ana" in self.screen())

        answer = self.rotate()

        self.wait_for(lambda: len(self.starts()) == 2)
        before, after = self.starts()
        self.assertEqual((before["account"], after["account"]), (ANA, BOB))
        self.assertEqual(after["argv"], ["--effort", "high", "--model=pro",
                                         f"--conversation={self.lines(started=False)[0]['conversation']}"])
        self.assertEqual(after["cwd"], str(self.work))
        self.assertEqual(self.messages(), [(ANA, "first question")], "its last turn ended well: no message")
        self.assertIn(COMES, answer["notes"])
        self.assertFalse([note for note in answer["notes"] if "restart" in note], answer)
        self.ask("second question")
        self.assertEqual(self.messages()[-1], (BOB, "second question"))
        self.assertEqual(self.tmux("show-options", "-p", "-t", "agy").strip(), "", "the pane keeps no option of ours")

    def test_one_in_a_shell_comes_back_under_that_shell(self):
        self.in_a_shell("agy --effort high")
        self.begin()
        self.ask("first question")
        self.rotate()
        self.wait_for(lambda: len(self.starts()) == 2 and "REPLY on ana" in self.screen())
        self.assertEqual(self.starts()[1]["argv"][:2], ["--effort", "high"])
        self.wait_for(lambda: "? for shortcuts" in self.screen())
        for _ in range(2):
            self.tmux("send-keys", "-t", "agy", "C-d")
            time.sleep(0.4)
        self.type("echo still $((40 + 2))")
        self.wait_for(lambda: "still 42" in self.screen())

    def test_one_started_in_another_folder_goes_back_there(self):
        other = self.base / "other place"
        other.mkdir()
        self.in_a_shell(f"(cd '{other}' && agy)")
        self.begin()
        self.ask("first question")
        self.rotate()
        self.wait_for(lambda: len(self.starts()) == 2)
        self.assertEqual([start["cwd"] for start in self.starts()], [str(other)] * 2)

    def test_a_switch_by_hand_brings_it_along_in_the_background(self):
        self.pane("agy")
        self.begin()
        self.ask("first question")
        answer = self.call("use", "bob")
        self.assertEqual(answer["message"], "agy uses bob from its next session.")
        self.assertIn(COMES, answer["notes"])
        self.wait_for(lambda: len(self.starts()) == 2)
        self.assertEqual(self.starts()[1]["account"], BOB)
        self.wait_for(lambda: "followed the switch" in (self.store / ".sessions.log").read_text())

    def test_one_without_a_message_starts_anew(self):
        self.pane("agy", "-c", "--sandbox")
        self.begin()
        self.rotate()
        self.wait_for(lambda: len(self.starts()) == 2)
        self.assertEqual(self.starts()[1]["argv"], ["--sandbox"])

    def test_one_that_started_since_the_switch_stays(self):
        self.call("use", "bob")
        time.sleep(0.5)
        self.pane("agy")
        self.begin()
        self.ask("first question")
        self.call("watch", env=self.later(400))
        self.assertEqual(len(self.starts()), 1)

    def test_an_agy_that_ends_at_the_first_press_leaves_its_shell_alone(self):
        (self.fake / "one-press").touch()
        self.in_a_shell("agy")
        self.begin()
        self.ask("first question")
        self.rotate()
        self.wait_for(lambda: len(self.starts()) == 2)
        self.assertEqual(self.starts()[1]["account"], BOB)

    def test_one_whose_account_signed_in_again_takes_the_new_sign_in(self):
        self.pane("agy")
        self.begin()
        self.ask("first question")
        (self.fake / "email").write_text(ANA)
        ana = self.kept("ana")["id"]
        flow = self.call("login", "start", "--renew", ana)["flow"]["id"]
        self.wait_for(lambda: self.call("login", "state", flow)["flow"]["state"] == "enter-code")
        self.call("login", "input", flow, stdin="GOOD-CODE\n")
        self.wait_for(lambda: self.call("login", "state", flow)["flow"]["state"] == "done")
        self.wait_for(lambda: len(self.starts()) == 2)


class AMomentToWait(SessionsRig):
    """What a session does when it can't be ended: the next look brings it back."""

    def held(self) -> None:
        self.rotate()
        self.assertEqual(len(self.starts()), 1, self.screen())

    def comes(self) -> None:
        self.call("watch", env=self.later(400))
        self.wait_for(lambda: len(self.starts()) == 2)
        self.assertEqual(self.starts()[1]["account"], BOB)

    def test_while_something_is_typed(self):
        self.pane("agy")
        self.begin()
        self.ask("first question")
        self.type("half a sentence", enter=False)
        self.wait_for(lambda: "half a sentence" in self.screen())
        self.held()
        self.assertIn("half a sentence", self.screen())
        self.tmux("send-keys", "-t", "agy", "C-u")
        self.wait_for(lambda: "? for shortcuts" in self.screen())
        self.comes()

    def test_while_a_task_runs_in_the_background(self):
        self.pane("agy")
        self.begin()
        self.ask("first question")
        (self.fake / "tasks").write_text("1")
        self.wait_for(lambda: "1 task(s)" in self.screen())
        self.held()
        (self.fake / "tasks").unlink()
        self.wait_for(lambda: "task" not in self.screen())
        self.comes()

    def test_while_it_works(self):
        self.pane("agy")
        self.begin()
        (self.fake / "slow").touch()
        self.type("a long question")
        self.wait_for(lambda: "esc to cancel" in self.screen())
        self.held()
        (self.fake / "slow").unlink()
        self.wait_for(lambda: "REPLY on ana" in self.screen())
        self.comes()

    def test_a_program_that_tells_of_a_refusal_does_not_wait_for_it(self):
        self.pane("agy")
        self.begin()
        self.call("auto", "on")
        (self.fake / "slow").touch()
        self.type("a long question")
        self.wait_for(lambda: "esc to cancel" in self.screen())
        self.assertTrue(self.call("watch", "--refused", "limit")["changed"])
        (self.fake / "slow").unlink()
        self.wait_for(lambda: len(self.starts()) == 2, 30)
        self.assertEqual(self.starts()[1]["account"], BOB)

    def test_while_its_person_reads_back_in_the_pane(self):
        self.pane("agy")
        self.begin()
        self.ask("first question")
        self.tmux("copy-mode", "-t", "agy")
        self.held()
        self.tmux("send-keys", "-t", "agy", "-X", "cancel")
        self.comes()

    def test_while_another_program_is_in_front(self):
        self.in_a_shell("agy")
        self.begin()
        self.ask("first question")
        os.kill(self.starts()[0]["pid"], 19)
        self.addCleanup(os.kill, self.starts()[0]["pid"], 9)
        self.wait_for(lambda: "Stopped" in self.screen())
        self.held()

    def test_what_agy_writes_at_an_empty_prompt_is_not_typed(self):
        (self.fake / "placeholder").write_text("Accept-edits mode: file edits auto-approved (shift+tab to cycle)")
        self.pane("agy", width=50)
        self.begin()
        self.rotate()
        self.wait_for(lambda: len(self.starts()) == 2)


class ALimit(SessionsRig):
    def stopped(self, refusal: str | None = None, width: int = 120) -> None:
        self.pane("agy", width=width)
        self.begin()
        self.limited(ANA)
        if refusal:
            (self.fake / "refusal").write_text(refusal)
        self.ask("first question")

    def test_a_session_it_stopped_goes_on_on_the_new_account(self):
        self.stopped()
        self.rotate()
        self.wait_for(lambda: len(self.messages()) == 2)
        self.assertEqual(self.messages()[1], (BOB, CARRY_ON))
        self.assertEqual(self.starts()[1]["argv"], [f"--conversation={self.starts()[1]['conversation']}", "-i", CARRY_ON])

    def test_in_a_narrow_pane_too(self):
        self.stopped(width=46)
        self.assertNotIn("Individual quota reached", self.screen(), "the pane breaks the words")
        self.rotate()
        self.wait_for(lambda: len(self.messages()) == 2)
        self.assertEqual(self.messages()[1], (BOB, CARRY_ON))

    def test_an_error_of_another_kind_calls_for_no_message(self):
        self.stopped("⚠ INTERNAL (code 500): An internal error has occurred. Your usage limit has been reached")
        self.rotate()
        self.wait_for(lambda: len(self.starts()) == 2 and "? for shortcuts" in self.screen())
        self.assertEqual(self.messages(), [(ANA, "first question")])

    def test_nor_does_a_limit_the_session_went_on_from(self):
        self.stopped()
        self.limited()
        self.ask("second question")
        self.rotate()
        self.wait_for(lambda: len(self.starts()) == 2 and "? for shortcuts" in self.screen())
        self.assertEqual([message for _account, message in self.messages()], ["first question", "second question"])


class AReset(SessionsRig):
    """No other account had room, so nothing switched, and the limit has reset since."""

    def setUp(self) -> None:
        super().setUp()
        self.call("auto", "on")
        self.pane("agy")
        self.begin()
        self.limited(ANA)
        self.ask("first question")
        self.usage(ANA, family("Gemini", 0, 0.4))
        self.usage(BOB, family("Gemini", 0, 0.4))
        self.call("watch", env=self.later(100))
        self.assertEqual(len(self.messages()), 1)

    def back(self, *families: dict) -> None:
        self.usage(ANA, *(families or (family("Gemini", 0.9, 0.4),)))

    def test_the_session_goes_on_at_its_prompt(self):
        self.back()
        self.limited()
        self.call("watch", env=self.later(500))
        self.wait_for(lambda: len(self.messages()) == 2)
        self.assertEqual(self.messages()[1], (ANA, AGAIN))
        self.assertEqual(len(self.starts()), 1, "in the same session")
        self.call("watch", env=self.later(900))
        self.assertEqual(len(self.messages()), 2, "its turn ended well")

    def test_three_times_in_six_hours_while_it_is_refused_again(self):
        self.back()
        for look in range(1, 6):
            self.call("watch", env=self.later(500 * look))
            self.wait_for(lambda: len(self.messages()) == min(look, 3) + 1 and "? for shortcuts" in self.screen())
        self.assertEqual([message for _account, message in self.messages()], ["first question", *[AGAIN] * 3])
        self.call("watch", env=self.later(7 * 3600))
        self.wait_for(lambda: len(self.messages()) == 5)

    def steps(self):
        return self.agy_dir / "brain" / self.lines()[-1]["conversation"] / ".system_generated" / "logs" / "transcript_full.jsonl"

    def test_not_on_a_reading_from_before_the_limit(self):
        self.back()
        os.utime(self.steps(), (time.time() + 460,) * 2)
        self.call("watch", env=self.later(500))
        self.assertEqual(len(self.messages()), 1)

    def test_not_while_a_limit_rotation_does_not_count_is_used_up(self):
        self.call("auto", "5-hour", "off")
        self.assertEqual(self.call("watch", env=self.later(500))["message"], "ana has room.")
        self.assertEqual(len(self.messages()), 1)

    def test_not_with_rotation_off(self):
        self.back()
        self.call("auto", "off")
        self.call("list", "--refresh", env=self.later(500))
        self.call("watch", env=self.later(510))
        self.assertEqual(len(self.messages()), 1)

    def test_not_for_a_sign_in_google_refuses(self):
        (self.fake / "refusal").write_text("⚠ UNAUTHENTICATED (code 401): Request had invalid authentication credentials.")
        self.ask("second question")
        self.back()
        self.call("watch", env=self.later(500))
        self.assertEqual(len(self.messages()), 2)

    def test_not_over_what_is_typed(self):
        self.back()
        self.type("half a sentence", enter=False)
        self.wait_for(lambda: "half a sentence" in self.screen())
        self.call("watch", env=self.later(500))
        self.assertEqual(len(self.messages()), 1)


class AFamily(SessionsRig):
    """agy counts its limits by family of models, and a session needs its own family alone."""

    def setUp(self) -> None:
        super().setUp()
        self.left(ana=(0.8, 0.8), bob=(0.8, 0.8))
        self.call("auto", "on")

    def left(self, **accounts: tuple[float, float]) -> None:
        """What each account has left of its week: of Gemini, then of Claude and GPT."""
        for name, (gemini, claude) in accounts.items():
            self.usage(f"{name}@example.com", family("Gemini Models", 0.9, gemini),
                       family("Claude and GPT models", 0.9, claude))

    def session(self, *words: str, name: str = "agy") -> None:
        """A session in the pane NAME whose first question was answered."""
        self.pane("agy", *words, name=name)
        self.wait_for(lambda: "? for shortcuts" in self.screen(name))
        self.ask("first question", name)

    def refused(self, name: str = "agy") -> None:
        """The session in the pane NAME asks more, and its account refuses it."""
        self.ask("more work", name)
        self.wait_for(lambda: "quota reached" in self.screen(name))

    def watch(self, after: float) -> dict:
        return self.call("watch", env=self.later(after))

    def test_a_session_goes_on_once_its_own_has_room(self):
        self.session()
        self.limited(ANA)
        self.left(ana=(0, 0), bob=(0, 0))
        self.refused()
        self.assertFalse(self.watch(100)["changed"])
        self.assertEqual(len(self.messages()), 2)
        self.left(ana=(0.9, 0), bob=(0, 0))
        self.limited()
        self.watch(500)
        self.wait_for(lambda: len(self.messages()) == 3)
        self.assertEqual(self.messages()[2], (ANA, AGAIN))

    def test_it_goes_on_where_it_is_though_an_earlier_account_could_serve_it(self):
        self.call("order", "bob", "ana")
        self.call("auto", "off")
        self.call("use", "ana")
        self.call("auto", "on")
        self.session()
        self.limited(ANA)
        self.left(ana=(0, 0), bob=(0, 0))
        self.refused()
        self.watch(100)
        self.left(ana=(0.9, 0), bob=(0.9, 0))
        self.limited()
        self.assertFalse(self.watch(500)["changed"])
        self.wait_for(lambda: len(self.messages()) == 3)
        self.assertEqual(self.messages()[2], (ANA, AGAIN))

    def test_not_while_only_another_has_room(self):
        self.session()
        self.limited(ANA)
        self.left(ana=(0, 0.9), bob=(0, 0))
        self.refused()
        self.watch(500)
        self.assertEqual(len(self.messages()), 2)

    def test_the_first_message_of_a_session_has_the_family_agy_shows(self):
        self.limited(ANA)
        self.left(ana=(0, 0.9), bob=(0, 0))
        self.pane("agy", "--model=claude-opus-5-5")
        self.begin()
        self.refused()
        self.limited()
        self.watch(500)
        self.wait_for(lambda: len(self.messages()) == 2)
        self.assertEqual(self.messages()[1], (ANA, AGAIN))

    def test_rotation_goes_where_the_one_it_stopped_has_room(self):
        self.session()
        self.limited(ANA)
        self.left(ana=(0, 0), bob=(0.9, 0))
        self.refused()
        answer = self.watch(100)
        self.assertEqual(answer["message"], "ana has no room left: agy uses bob from its next session.")
        self.wait_for(lambda: len(self.messages()) == 3)
        self.assertEqual(self.messages()[2], (BOB, CARRY_ON))
        self.left(ana=(0.9, 0))
        self.limited()
        for look in (500, 900):
            self.assertEqual(self.watch(look)["message"], "No account of group own has room now.")
            self.assertTrue(self.accounts()["bob"]["active"], "it stays where the session works")

    def test_of_two_that_it_stopped_one_goes_on_at_least(self):
        self.session("--model=claude-opus-5-5", name="other")
        self.session()
        self.limited(ANA, f"{BOB} Claude")
        self.left(ana=(0, 0), bob=(0.9, 0))
        for name in ("agy", "other"):
            self.refused(name)
        self.assertTrue(self.watch(100)["changed"])
        self.wait_for(lambda: len(self.messages()) == 6)
        self.assertEqual({account for account, message in self.messages()[4:]}, {BOB})
        self.wait_for(lambda: "REPLY on bob" in self.screen() and "? for shortcuts" in self.screen("other"))
        self.left(ana=(0, 0.9))
        self.assertFalse(self.watch(500)["changed"], "the one at work would stop there")

    def test_it_stays_where_another_session_at_work_would_stop(self):
        self.session("--model=claude-opus-5-5", name="other")
        self.session()
        self.limited(f"{ANA} Gemini")
        self.left(ana=(0, 0.9), bob=(0.9, 0))
        self.refused()
        self.assertFalse(self.watch(100)["changed"])
        self.assertTrue(self.accounts()["ana"]["active"])

    def test_two_that_started_in_the_same_second_share_a_log(self):
        (self.fake / "one-log").write_text(time.strftime("cli-%Y%m%d_%H%M%S.log"))
        self.session()
        self.session("--model=claude-opus-5-5", name="other")
        self.limited(ANA)
        self.left(ana=(0, 0), bob=(0.9, 0))
        self.refused()
        self.assertFalse(self.watch(100)["changed"], "the one on Claude was answered: it counts as at work, not as stopped")
        self.refused("other")
        self.assertTrue(self.watch(500)["changed"], "the one on Gemini goes on there")

    def test_one_that_waited_for_hours_holds_nothing(self):
        self.session("--model=claude-opus-5-5", name="other")
        steps = next(self.agy_dir.glob("brain/*/.system_generated/logs/transcript_full.jsonl"))
        os.utime(steps, (time.time() - 3 * 3600,) * 2)
        self.session()
        self.limited(f"{ANA} Gemini")
        self.left(ana=(0, 0.9), bob=(0.9, 0))
        self.refused()
        self.assertTrue(self.watch(100)["changed"])

    def test_with_no_session_stopped_it_stays(self):
        self.session()
        self.left(ana=(0, 0), bob=(0.9, 0))
        self.assertEqual(self.watch(100)["message"], "No account of group own has room now.")

    def test_an_account_with_room_in_all_goes_first(self):
        self.session()
        self.limited(ANA)
        self.set_token(token_for("cid@example.com"))
        self.left(ana=(0, 0), bob=(0.9, 0), cid=(0.9, 0.9))
        self.call("list")
        self.set_token(token_for(ANA))
        self.call("list")
        self.refused()
        self.assertIn("agy uses cid", self.watch(100)["message"])

    def test_a_session_of_another_program_counts_too(self):
        """One of Yep Anywhere, which tells of the refusal: no terminal and no lock, but its conversation and its log."""
        conversation, folder = "0d697ee9-6894-453c-b5f4-9c5e2d3865b8", self.agy_dir
        steps = folder / "brain" / conversation / ".system_generated" / "logs" / "transcript_full.jsonl"
        for each in (steps.parent, folder / "conversations", folder / "log"):
            each.mkdir(parents=True, exist_ok=True)
        steps.write_text("{}\n")
        os.utime(steps, (time.time() - 5,) * 2)
        log = folder / "log" / time.strftime("acp-server-%Y%m%d_%H%M%S-303.log")
        log.write_text(time.strftime(
            "I%m%d %H:%M:%S.000001      24 config_options.go:220] Setting default model override: Gemini 3.8 Pro (High)\n"
            "E%m%d %H:%M:%S.000001     193 errorreport.go:271] agent executor error: generating and executing: transport error "
            "(ResourceExhausted, HTTP 429): Individual quota reached. Resets in 71h59m59s.\n"))
        self.agy_that_waits("acp", holds=(folder / "conversations" / f"{conversation}.db", log))
        self.left(ana=(0.9, 0.9), bob=(0.9, 0))
        self.assertIn("agy uses bob", self.call("watch", "--refused", "limit", env=self.later())["message"])
        # Its week is up for Gemini alone: a session on Claude still goes there.
        log.write_text(log.read_text() + time.strftime(
            f"I%m%d %H:%M:%S.000001     325 config_options.go:48] Switching model in session {conversation} to: Claude Opus 5.5 "
            "(enum: MODEL_PLACEHOLDER_M26)\n"))
        self.left(ana=(0, 0.9))
        self.assertIn("agy uses ana", self.call("watch", "--refused", "limit", env=self.later(500))["message"])


class Service(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    """Stands in for the agy-switch-remote service: it keeps each request, and answers ANSWER. With "resumed" it does what
    the service does, in the terminal of the session, which TERMINALS has the other end of."""
    daemon_threads = True

    def __init__(self, path: Path, answer: str) -> None:
        self.requests: list[list[str]] = []
        self.terminals: dict[str, int] = {}
        self.answer = answer
        super().__init__(str(path), ServiceRequest)


class ServiceRequest(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        words = self.rfile.readline().decode().split()
        self.server.requests.append(words)
        if self.server.answer == "resumed":
            _verb, pid, _start, conversation, kind, program = words
            terminal = self.server.terminals[os.readlink(f"/proc/{pid}/fd/0")]
            for _ in range(2):
                os.write(terminal, b"\x04")
                time.sleep(0.3)
            while sessions._alive(int(pid)):
                time.sleep(0.05)
            time.sleep(0.5)
            line = shlex.join([base64.b64decode(program).decode(), f"--conversation={conversation}", "-i",
                               {"c": CARRY_ON, "a": AGAIN}[kind]])
            os.write(terminal, b"\x15" + line.encode() + b"\r")
        self.wfile.write(self.server.answer.encode() + b"\n")


class OutsideRig(SessionsRig):
    """A session at a shell in a terminal outside tmux, with the agy-switch-remote service."""

    def service(self, answer: str = "resumed") -> Service:
        service = Service(self.base / "remote.sock", answer)
        self.addCleanup(service.server_close)
        self.addCleanup(service.shutdown)
        threading.Thread(target=service.serve_forever, daemon=True).start()
        self.env["AGY_SWITCH_REMOTE_SOCKET"] = str(self.base / "remote.sock")
        self.asked = service
        return service

    def at_a_shell(self, line: str = "agy") -> None:
        """LINE at a bash in a terminal of its own, whose agy answers a first question."""
        self.master, slave = os.openpty()
        self.addCleanup(os.close, self.master)
        fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))
        self.tty = os.ttyname(slave)
        self.asked.terminals[self.tty] = self.master
        shell = subprocess.Popen(["bash", "--noprofile", "--norc", "-i"], stdin=slave, stdout=slave, stderr=slave,
                                 env=self.env, cwd=self.work, start_new_session=True,
                                 preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0))
        os.close(slave)
        self.addCleanup(shell.wait)
        self.addCleanup(shell.kill)
        threading.Thread(target=self.drain, args=(self.master,), daemon=True).start()
        os.write(self.master, line.encode() + b"\r")
        self.wait_for(self.starts)
        self.say("first question")

    @staticmethod
    def drain(master: int) -> None:
        try:
            while os.read(master, 65536):
                pass
        except OSError:
            pass

    def say(self, text: str) -> None:
        before = len(self.messages())
        os.write(self.master, text.encode() + b"\r")
        self.wait_for(lambda: len(self.messages()) > before)
        time.sleep(0.5)

    def refused(self) -> None:
        self.limited(ANA)
        self.say("more work")

    def key_at(self, seconds: float) -> None:
        """The last key its person pressed there, SECONDS from now."""
        os.utime(self.tty, (time.time() + seconds,) * 2)


class Outside(OutsideRig):
    def test_one_that_a_limit_stopped_comes_back_through_the_service(self):
        service = self.service()
        self.at_a_shell("agy --effort high")
        self.refused()
        first = self.starts()[0]
        started = Path(f"/proc/{first['pid']}/stat").read_text().rpartition(")")[2].split()[19]
        notes = self.rotate()["notes"]
        self.assertIn(COMES, notes)
        self.assertNotIn(STAYS, notes)
        self.wait_for(lambda: len(self.messages()) == 3)
        self.assertEqual(self.messages()[2], (BOB, CARRY_ON))
        self.assertEqual(service.requests, [["resume", str(first["pid"]), started, self.lines()[-1]["conversation"], "c",
                                             base64.b64encode(b"agy").decode()]])

    def test_after_a_switch_by_hand_too(self):
        self.service()
        self.at_a_shell()
        self.refused()
        self.key_at(-60)
        self.assertIn(COMES, self.call("use", "bob")["notes"])
        self.wait_for(lambda: len(self.messages()) == 3)
        self.assertEqual(self.messages()[2], (BOB, CARRY_ON))

    def test_one_that_was_answered_stays_until_its_account_refuses_it(self):
        service = self.service()
        self.at_a_shell()
        self.assertIn(STAYS, self.rotate()["notes"])
        self.assertEqual(service.requests, [])
        self.refused()
        self.call("watch", env=self.later(400))
        self.wait_for(lambda: len(self.messages()) == 3)
        self.assertEqual(self.messages()[2], (BOB, CARRY_ON))

    def stopped_with_no_room_anywhere(self) -> None:
        self.call("auto", "on")
        self.at_a_shell()
        for email in (ANA, BOB):
            self.usage(email, family("Gemini", 0, 0.4))
        self.refused()
        self.call("watch", env=self.later(100))
        self.assertEqual(self.asked.requests, [])
        self.usage(ANA, family("Gemini", 0.9, 0.4))

    def test_it_goes_on_once_its_own_account_has_room_again(self):
        service = self.service()
        self.stopped_with_no_room_anywhere()
        self.limited()
        self.call("watch", env=self.later(500))
        self.wait_for(lambda: len(self.messages()) == 3)
        self.assertEqual(self.messages()[2], (ANA, AGAIN))
        self.assertEqual([request[4] for request in service.requests], ["a"])
        self.call("watch", env=self.later(900))
        self.assertEqual(len(service.requests), 1, "its turn was answered")

    def test_three_times_in_six_hours_while_it_is_refused_again(self):
        service = self.service()
        self.stopped_with_no_room_anywhere()
        for look in range(1, 6):
            self.call("watch", env=self.later(500 * look))
            self.wait_for(lambda: len(self.messages()) == min(look, 3) + 2)
            time.sleep(0.5)
        self.assertEqual(len(service.requests), 3)

    def test_not_with_rotation_off_nor_for_a_sign_in_google_refuses(self):
        service = self.service()
        self.stopped_with_no_room_anywhere()
        self.call("auto", "off")
        self.call("watch", env=self.later(500))
        self.call("auto", "on")
        (self.fake / "refusal").write_text("⚠ UNAUTHENTICATED (code 401): Request had invalid authentication credentials.")
        self.say("once more")
        self.call("watch", env=self.later(900))
        self.assertEqual(service.requests, [])


class OutsideAMomentToWait(OutsideRig):
    def held(self) -> None:
        self.rotate()
        self.assertEqual(self.asked.requests, [])

    def comes(self) -> None:
        self.call("watch", env=self.later(400))
        self.wait_for(lambda: len(self.messages()) == 3)

    def test_it_waits_while_its_person_is_at_the_keyboard(self):
        self.service()
        self.at_a_shell()
        self.refused()
        self.key_at(60)
        self.held()
        self.comes()

    def test_it_waits_while_a_command_of_it_runs_in_the_background(self):
        self.service()
        (self.fake / "command").write_text("sleep 300")
        self.at_a_shell()
        (self.fake / "command").unlink()
        self.refused()
        self.held()
        for entry in Path("/proc").iterdir():
            if entry.name.isdigit() and (entry / "cmdline").read_bytes() == b"sleep\x00300\x00":
                os.kill(int(entry.name), 9)
        self.comes()

    def test_it_waits_while_another_program_is_in_front(self):
        self.service()
        self.at_a_shell()
        self.refused()
        os.kill(self.starts()[0]["pid"], 19)
        self.held()

    def test_keys_it_did_not_end_on_are_pressed_again_only_after_its_persons_next_one(self):
        service = self.service("later")
        self.at_a_shell()
        self.refused()
        self.assertIn(COMES, self.rotate()["notes"])
        for look in (400, 800):
            self.call("watch", env=self.later(look))
        self.assertEqual(len(service.requests), 1, "they fell on a draft")
        self.key_at(1000)
        self.call("watch", env=self.later(1100))
        self.assertEqual(len(service.requests), 2)

    def test_one_the_service_refuses_is_the_note(self):
        service = self.service("refused others")
        self.at_a_shell()
        self.refused()
        notes = self.rotate()["notes"]
        self.assertIn(STAYS, notes)
        self.assertNotIn(COMES, notes)
        self.call("watch", env=self.later(400))
        self.assertEqual(len(service.requests), 1)

    def test_a_refusal_of_the_moment_is_asked_again(self):
        service = self.service("refused foreground")
        self.at_a_shell()
        self.refused()
        self.assertIn(COMES, self.rotate()["notes"])
        self.call("watch", env=self.later(400))
        self.assertEqual(len(service.requests), 2)

    def test_a_shell_that_finds_no_agy_gets_the_program_it_runs(self):
        service = self.service("later")
        self.at_a_shell(f"PATH=/usr/bin:/bin {self.base}/bin/agy")
        self.refused()
        self.rotate()
        self.assertEqual(base64.b64decode(service.requests[0][5]).decode(),
                         os.readlink(f"/proc/{self.starts()[0]['pid']}/exe"))


class LeftAlone(SessionsRig):
    def answer(self) -> dict:
        answer = self.rotate()
        self.assertEqual(len(self.starts()), 1)
        return answer

    def test_a_session_outside_tmux(self):
        master, slave = os.openpty()
        fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))
        self.addCleanup(os.close, master)
        session = subprocess.Popen(["agy"], stdin=slave, stdout=slave, stderr=slave, env=self.env, start_new_session=True)
        os.close(slave)
        self.addCleanup(session.wait)
        self.addCleanup(session.kill)
        self.wait_for(self.starts)
        self.assertIn(STAYS, self.answer()["notes"])

    def test_one_with_another_home(self):
        home = self.base / "another"
        (home / ".gemini" / "antigravity-cli").mkdir(parents=True)
        (home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").write_text(json.dumps(token_for(ANA)))
        self.pane("env", f"HOME={home}", "agy")
        self.wait_for(self.starts)
        self.answer()

    def test_one_of_a_shared_server(self):
        """The server holds its conversation, so nothing tells it from a session without a message."""
        self.agy_that_waits("server", "run")
        self.pane("agy")
        self.begin()
        self.answer()

    def test_one_whose_shell_ends_with_it(self):
        self.pane("sh", "-c", "agy; true")
        self.begin()
        self.ask("first question")
        self.answer()
        self.assertIn("? for shortcuts", self.screen())

    def test_every_one_while_a_key_is_in_use(self):
        self.pane("agy")
        self.begin()
        self.ask("first question")
        answer = self.call("add", "--method", "api-key", "--name", "ci", "--switch", stdin="AIza" + "k" * 35 + "\n")
        self.assertIn("restart it to move", " ".join(answer["notes"]))
        time.sleep(2)
        self.assertEqual(len(self.starts()), 1)

    def test_yep_anywhere_s_own_are_not_counted(self):
        (self.base / "acp").write_text("read _\n")
        (self.base / "yepanywhere").write_text(
            "import subprocess, sys; subprocess.run(['agy', 'acp'], executable='/bin/sh', stdin=sys.stdin)")
        server = subprocess.Popen([sys.executable, "yepanywhere"], cwd=self.base, stdin=subprocess.PIPE)
        self.addCleanup(server.wait)
        self.addCleanup(server.stdin.close)
        time.sleep(1)
        self.assertEqual([note for note in self.rotate()["notes"] if "restart" in note], [])

    def test_an_agy_acp_of_another_program_is(self):
        self.agy_that_waits("acp")
        self.assertIn(STAYS,
                      self.rotate()["notes"])


class WhatAScreenSays(unittest.TestCase):
    @staticmethod
    def screen(*above: str, prompt: str = ">", hint: str = "? for shortcuts      Gemini 3.8 Pro (High)") -> list[str]:
        return [*above, RULER, prompt, RULER, hint]

    def test_an_agy_that_waits(self):
        self.assertTrue(sessions.waits(self.screen("  REPLY")))
        self.assertTrue(sessions.waits(self.screen(prompt="> Accept-edits mode: file edits auto-approved")))
        self.assertTrue(sessions.waits(self.screen(hint="? for shortcuts   accept-edits · Gemini 3.8 Pro (High)")))

    def test_one_that_does_not(self):
        for lines in (self.screen(hint="esc to cancel      Gemini 3.8 Pro (High)"), self.screen(hint="      Gemini"),
                      self.screen(hint="press ctrl+d again to exit"), self.screen(prompt="Upgrade to keep going"),
                      self.screen(hint="? for shortcuts    Gemini 3.8 Pro (High) · 1 task(s) · /tasks"),
                      self.screen(hint="? for shortcuts    Gemini 3.8 Pro (High) · 2 agent(s)"),
                      [*self.screen()[:-1], "  ● sleep 40 running", RULER, self.screen()[-1]], [], ["$ "]):
            self.assertFalse(sessions.waits(lines), lines)

    def test_it_waits_only_where_two_looks_say_so(self):
        waiting, working = self.screen("  REPLY"), self.screen("⢿ Generating...", hint="esc to cancel")
        session = {"pid": 1, "tmux": ("/socket", "%1")}
        for second, ready in ((waiting, waiting), (working, None), (self.screen("  REPLY", "  and more"), None)):
            with mock.patch.multiple(sessions, QUIET=0, _pane=lambda _session: {"mode": False}, _foreground=lambda _pid: True,
                                     _screen=mock.Mock(side_effect=[waiting, second])):
                self.assertEqual(sessions._ready(session), ready)
        for mode, front in ((True, True), (False, False)):
            with mock.patch.multiple(sessions, QUIET=0, _pane=lambda _session: {"mode": mode}, _foreground=lambda _pid: front,
                                     _screen=lambda _session: waiting):
                self.assertIsNone(sessions._ready(session), "no key goes to copy mode, nor to the program in front")

    def test_what_stopped_its_last_turn(self):
        for said, kind in (("⚠ RESOURCE_EXHAUSTED (code 429): Individual quota reached. Resets in 2h30m0s.", "limit"),
                           ("⚠ You have exhausted your quota on this model.", "limit"),
                           ("⚠ Your AI credits balance is too low to continue.", "limit"),
                           ("⚠ UNAUTHENTICATED (code 401): Request had invalid authentication credentials.", "sign-in"),
                           ("⚠ Authentication expired. Please log back in.", "sign-in"),
                           ("⚠ INTERNAL (code 500): Your usage limit has been reached, said nobody", "limit"),
                           ("⚠ UNAVAILABLE (code 503): The model is overloaded.", None),
                           ("  You have exhausted your quota on this model.", None)):
            self.assertEqual(sessions.stopped_by(self.screen("> go on", said, "Error ID: 1")), kind, said)
            self.assertIsNone(sessions.stopped_by(self.screen("> go on", said, "> and then", "  REPLY")), said)


class WhatALogSays(unittest.TestCase):
    """When a limit stopped the last turn of a session, by the log it holds open."""
    LIMIT = "transport error (ResourceExhausted, HTTP 429): Individual quota reached. Resets in 2h.: RESOURCE_EXHAUSTED (code 429)"

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.log, self.steps = Path(folder.name) / "cli-20261231_235000.log", Path(folder.name) / "steps"

    def of_agy(self, *others: int):
        """The agy with the pid 1 holds the log open, and so do OTHERS."""
        return mock.patch.multiple(sessions, _links=lambda pid: ["/dev/pts/1", *([str(self.log)] if pid in (1, *others) else [])],
                                   _transcript=lambda _id: self.steps,
                                   daemon=mock.Mock(agy_programs=lambda: [(1, ["agy"]), (2, ["agy"])]))

    def said(self, *lines: tuple[str, str], written: str = "2026-12-31 23:58:00", last: str = "USER_INPUT") -> str | None:
        """What refused_at() makes of LINES, each its time and its words, with a conversation written last at WRITTEN, whose
        last step is one of the type LAST."""
        self.log.write_text("".join(f"{at}.123456     607 errorreport.go:271] {words}\n" for at, words in lines))
        self.steps.write_text('{"type": "PLANNER_RESPONSE"}\n' + json.dumps({"type": last}) + "\n")
        os.utime(self.steps, (time.mktime(time.strptime(written, "%Y-%m-%d %H:%M:%S")),) * 2)
        with self.of_agy():
            found = sessions.refused_at(1, "1")
        return None if found is None else f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(found[0]))} {found[1]}"

    def test_the_last_error_with_no_step_since(self):
        self.assertEqual(self.said(("E1231 23:58:01", f"agent executor error: generating and executing: {self.LIMIT}")),
                         "2026-12-31 23:58:01 limit")

    def test_past_midnight_of_the_year(self):
        self.assertEqual(self.said(("E0101 00:03:00", f"agent executor error: generating: {self.LIMIT}")),
                         "2027-01-01 00:03:00 limit")

    def test_nothing_once_the_conversation_went_on(self):
        self.assertIsNone(self.said(("E1231 23:57:00", f"agent executor error: generating: {self.LIMIT}")))

    def test_nothing_of_a_turn_that_was_answered(self):
        """The error is of another session then, one that started in the same second."""
        self.assertIsNone(self.said(("E1231 23:58:01", f"agent executor error: generating: {self.LIMIT}"), last="PLANNER_RESPONSE"))

    def test_another_error_after_it_is_what_stopped_the_turn(self):
        self.assertIsNone(self.said(("E1231 23:58:01", f"agent executor error: generating: {self.LIMIT}"),
                                    ("E1231 23:59:00", "agent executor error: generating: transport error (Unavailable, "
                                                       "HTTP 503): The model is overloaded.")))

    def test_a_sign_in_google_refuses(self):
        self.assertEqual(self.said(("E1231 23:58:01", "agent executor error: generating: transport error (Unauthenticated, HTTP "
                                    "401): Request had invalid authentication credentials.")), "2026-12-31 23:58:01 sign-in")

    def test_the_words_of_a_limit_in_another_line_are_no_error_of_a_turn(self):
        self.assertIsNone(self.said(("I1231 23:58:01", f"quota_manager.go: {self.LIMIT}"),
                                    ("E1231 23:58:02", f"title generator: {self.LIMIT}")))

    def test_no_log_no_answer(self):
        self.steps.write_text("")
        with self.of_agy():
            self.assertIsNone(sessions.refused_at(2, "1"))
            self.assertIsNone(sessions.family(2, "1"))

    def test_the_family_of_the_model_it_named_last(self):
        started = 'I1231 23:50:01.123456     1 manager.go:379] Propagating selected model override to backend: label="Gemini 4 (High)"\n'
        self.log = self.log.with_name("acp-server-20261231_235000-303.log")
        for line, family in (("", "gemini"),
                             (started.replace("Gemini 4", "Claude Opus 5.5"), "claude"),
                             ("I1231 23:51:01.123456     1 options.go:220] Setting default model override: GPT-OSS 120B\n", "claude"),
                             ("I1231 23:51:01.123456     1 options.go:48] Switching model in session 1 to: Claude Opus 5.5\n", "claude"),
                             ("I1231 23:51:01.123456     1 options.go:48] Switching model in session 2 to: Claude Opus 5.5\n", "gemini"),
                             ("I1231 23:51:01.123456     1 options.go:220] Setting default model override: Other 1\n", None)):
            self.log.write_text(started + line + "I1231 23:52:00.123456     1 any.go:1] Claude is only named here\n")
            self.steps.write_text('{"type": "PLANNER_RESPONSE", "model": "gpt-oss-120b"}\n')
            with self.of_agy():
                self.assertEqual(sessions.family(1, "1"), family, line)

    def test_or_of_the_last_answer_where_the_log_is_not_its_own(self):
        self.log.write_text('I1231 23:50:01.123456     1 manager.go:379] Propagating selected model override to backend: label="Gemini 4"\n')
        for steps, family in (('{"type": "PLANNER_RESPONSE", "model": "gemini-4-neon-high"}\n'
                               '{"type": "PLANNER_RESPONSE", "model": "claude-opus-5-5"}\n{"type": "USER_INPUT"}\n{"cut', "claude"),
                              ('{"type": "USER_INPUT"}\n', None), ("", None)):
            self.steps.write_text(steps)
            with self.of_agy(2):
                self.assertEqual(sessions.family(1, "1"), family, steps)


class WhichFamily(unittest.TestCase):
    def test_by_the_name_of_a_model_or_a_limit(self):
        for name, found in (("gemini-3.8-pro-high", "gemini"), ("Gemini · 5-hour limit", "gemini"),
                            ("orchestrator-neon", "gemini"), ("claude-opus-5-5", "claude"), ("gpt-oss-120b", "claude"),
                            ("Claude and GPT · Weekly limit", "claude"), ("Models · Weekly limit", None), ("", None), (None, None)):
            self.assertEqual(rotation.family_of(name), found, name)

    def test_a_limit_of_a_family_nobody_asks_for_is_no_reason(self):
        reading = {"windows": [{"label": "Gemini · Weekly limit", "used": 20, "resets_at": None},
                               {"label": "Claude and GPT · Weekly limit", "used": 100, "resets_at": None}]}
        for families, room in ((None, False), ({"gemini"}, True), ({"claude"}, False), ({"gemini", "claude"}, False)):
            self.assertEqual(rotation.room({}, reading, five_hour=True, families=families)[0], room, families)
        unnamed = {"windows": [{"label": "Models · Weekly limit", "used": 100, "resets_at": None}]}
        self.assertFalse(rotation.room({}, unnamed, five_hour=True, families={"gemini"})[0], "nothing says whose it is")

    def test_nor_is_what_agy_was_refused_for_another_one(self):
        later = time.time() + 900
        for refused, families, room in ((["gemini"], {"claude"}, True), (["gemini"], {"gemini"}, False), (["gemini"], None, False),
                                        (["gemini"], {"claude", "gemini"}, False), ([], {"claude"}, False), (None, {"claude"}, False)):
            account = {"refused_until": later, "refused_for": "limit", "refused_families": refused}
            self.assertEqual(rotation.room(account, {}, five_hour=True, families=families)[0], room, (refused, families))


class WhatItRanWith(unittest.TestCase):
    def test_the_options_stay_but_those_that_open_a_conversation(self):
        for given, kept in ((["--effort", "high", "-c"], ["--effort", "high"]),
                            (["--conversation", "1", "--sandbox"], ["--sandbox"]),
                            (["--conversation=1", "-i", "go on", "--add-dir", "/a", "--add-dir=/b"],
                             ["--add-dir", "/a", "--add-dir=/b"]),
                            (["-r", "1", "--dangerously-skip-permissions", "--new-project"],
                             ["--dangerously-skip-permissions"])):
            self.assertEqual(sessions.options_of(["agy", *given]), kept)

    def test_which_agy_is_a_session(self):
        for words in ([], ["--effort", "high"], ["-i", "server"], ["--conversation=1"], ["--agent", "usage"]):
            self.assertTrue(sessions.in_terminal(["agy", *words]), words)
        for words in (["acp"], ["--add-dir", "/a", "server"], ["-p", "hello"], ["--print=hello"], ["remote-control", "serve"],
                      ["--hub"], ["--server"], ["--remote-agent", "--project", "x"]):
            self.assertFalse(sessions.in_terminal(["agy", *words]), words)


if __name__ == "__main__":
    unittest.main()
