"""The agy sessions in tmux follow a switch: each comes back in its pane on the account in use, and one that a limit
stopped goes on. Each test runs agy-switch in a home of its own, with a tmux server of its own, against a stand-in for
agy's session (fake_session.py) that shows what agy 1.6.3 shows and keeps the sign-in it started with, as that agy does."""

from __future__ import annotations

import fcntl
import json
import os
import struct
import subprocess
import sys
import termios
import time
import unittest
from unittest import mock

from support import ROOT, Rig, family, token_for

sys.path.insert(0, str(ROOT))
from agy_switch import sessions  # noqa: E402

CARRY_ON = ("Resume after the account change: this session's Google account reached its usage limit, and the last turn "
            "stopped before its end. Antigravity now runs on another account. "
            "Continue where you left off. Check what was already done before you repeat a step.")
AGAIN = ("Resume after the limit's reset: this session's Google account reached its usage limit, and the last turn "
         "stopped before its end. It has room again. "
         "Continue where you left off. Check what was already done before you repeat a step.")
ANA, BOB = "ana@example.com", "bob@example.com"
RULER = "─" * 40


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
        self.tmux("send-keys", "-t", name, "-l", text)
        if enter:
            self.tmux("send-keys", "-t", name, "Enter")

    def screen(self, name: str = "agy") -> str:
        return self.tmux("capture-pane", "-p", "-t", name)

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

    def agy_that_waits(self, *words: str) -> None:
        """An `agy WORDS` that does nothing: a shell under its name, which runs a script named as its first word."""
        folder = self.base / "waits"
        folder.mkdir(exist_ok=True)
        (folder / words[0]).write_text("read _\n")
        process = subprocess.Popen(["agy", *words], executable="/bin/sh", cwd=folder, stdin=subprocess.PIPE)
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
        self.assertIn("1 agy session in tmux comes along, once it waits for you.", answer["notes"])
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
        self.assertIn("1 agy session in tmux comes along, once it waits for you.", answer["notes"])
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
        self.assertIn("1 agy session running started on the previous account: restart it to move.", self.answer()["notes"])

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
        self.assertIn("1 agy session running started on the previous account: restart it to move.",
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
