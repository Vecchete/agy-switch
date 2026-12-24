"""The service of root that brings back an agy session outside tmux: share/root/remote-keys.py.

A real bash runs the stand-in agy (fake_session.py) as its job in front, on a pseudo-terminal of their own, as the user
4242, and the `agy` its PATH finds is that stand-in too, so the line typed there starts a session again. Each request
goes over a socket, handed to the service as systemd hands it over. Only root with CAP_SYS_ADMIN can put a key in a
terminal that isn't its own, and only CAP_SYS_PTRACE lets it read which files a process of another user holds: the
suite runs as root in a container started with --cap-add SYS_ADMIN --cap-add SYS_PTRACE (tests/run.sh), and is skipped
elsewhere, but for what needs neither.
"""

from __future__ import annotations

import base64
import fcntl
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import termios
import threading
import time
import tty
import unittest
import uuid
from pathlib import Path

from support import ROOT, token_for

sys.path.insert(0, str(ROOT))
from agy_switch import sessions  # noqa: E402

HELPER = ROOT / "share" / "root" / "remote-keys.py"
_CAPABILITIES = int(next(line.split()[1] for line in open("/proc/self/status") if line.startswith("CapEff:")), 16)
CAPABLE = os.geteuid() == 0 and _CAPABILITIES >> 21 & 1 == 1 and _CAPABILITIES >> 19 & 1 == 1
USER, OTHER = 4242, 4243
CLIENT = """
import socket, sys
connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
connection.connect(sys.argv[1])
connection.sendall(sys.argv[2].encode())
print(connection.makefile().readline().strip())
"""
E, D = b"\x05", b"\x04"


def helper():
    spec = importlib.util.spec_from_file_location("remote_keys", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Words(unittest.TestCase):
    """What needs no root: the line it types."""

    def test_it_has_the_words_and_the_options_of_agy_switch(self):
        for name in ("CARRY_ON", "AGAIN", "SHELLS", "WITH_VALUE", "OPENS", "OPENS_ALONE"):
            self.assertEqual(getattr(helper(), name), getattr(sessions, name), name)
        for words in (["--effort", "high", "-c"], ["--conversation", "1", "--sandbox"], ["-r=1", "--add-dir", "/a", "--add-dir=/b"],
                      ["--conversation=1", "-i", "-c", "--model", "pro"], ["--settings"], []):
            self.assertEqual(helper().options_of(["agy", *words]), sessions.options_of(["agy", *words]), words)

    def line(self, *words: str, shell: str = "bash", here: str = "/a", folder: str = "/a") -> str:
        try:
            line = helper().line_of(shell, here, folder, ["agy", *words])
        except Exception as refused:  # noqa: BLE001 - its own class, of a module loaded anew
            return f"refused {refused}"
        self.assertEqual((line[:1], line[-1:]), (b"\x15", b"\r"))
        return line[1:-1].decode()

    def test_the_line_as_each_shell_reads_it(self):
        self.assertEqual(self.line("--model", "Gemini 4 (High)"), "agy --model 'Gemini 4 (High)'")
        self.assertEqual(self.line(folder="/b c"), "(cd '/b c' && agy)")
        for shell in ("fish", "tcsh", "csh"):
            self.assertEqual(self.line("--model", "Gemini 4 (High)", shell=shell), "agy --model 'Gemini 4 (High)'")
            self.assertEqual(self.line(shell=shell, folder="/b"), "refused folder")
            for word in ("a\\b", "wow!"):
                self.assertEqual(self.line("--settings", word, shell=shell), "refused options")
        self.assertEqual(self.line("--settings", "wow!"), "agy --settings 'wow!'")

    def test_no_key_of_a_control_character_and_no_more_than_a_terminal_takes(self):
        for word in ("a\nb", "a\x04b", "\x1b[A", "a\x7fb"):
            self.assertEqual(self.line("--settings", word), "refused options", repr(word))
            self.assertEqual(self.line(folder=f"/{word}"), "refused folder", repr(word))
        self.assertEqual(self.line("--settings", "x" * 4000), "refused options")
        self.assertEqual(self.line(folder="/gone (deleted)"), "refused folder")


@unittest.skipUnless(CAPABLE, "needs root with CAP_SYS_ADMIN and CAP_SYS_PTRACE, as tests/run.sh gives in a container")
class RemoteKeys(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="agy-switch-remote-"))
        self.base.chmod(0o755)
        self.addCleanup(shutil.rmtree, self.base, True)
        self.home, self.fake, self.work = self.base / "home", self.base / "fake", self.base / "work"
        self.other, self.bin = self.base / "other place", self.base / "bin"
        signed_in = self.home / ".gemini" / "antigravity-cli"
        for folder in (self.fake, self.work, self.other, self.bin, signed_in):
            folder.mkdir(parents=True)
        (signed_in / "antigravity-oauth-token").write_text(json.dumps(token_for("ana@example.com")))
        for path in (self.fake, self.home, *self.home.rglob("*")):
            os.chown(path, USER, USER)
        for name in ("agy", "notagy"):
            (self.bin / name).write_text(
                f"#!{sys.executable}\nimport sys\nsys.path.insert(0, {str(ROOT / 'tests')!r})\nimport fake_agy, fake_session\n"
                + ("" if name == "agy" else "fake_session.ctypes.CDLL = lambda _name: type('', (), {'prctl': print})()\n")
                + "sys.exit(fake_agy.main(sys.argv[1:]))\n")
            (self.bin / name).chmod(0o755)
        self.state = self.base / "state"
        self.leaders: list[int] = []
        self.masters: list[int] = []
        self.shown: dict[int, bytearray] = {}
        self.addCleanup(self.close)

    def close(self):
        for leader in self.leaders:
            for entry in Path("/proc").iterdir():
                try:
                    fields = (entry / "stat").read_text().rpartition(")")[2].split()
                    if entry.name.isdigit() and int(fields[3]) == leader:
                        os.kill(int(entry.name), 9)
                except (OSError, ValueError, IndexError):
                    continue
            try:
                os.waitpid(leader, 0)
            except OSError:
                pass
        for master in self.masters:
            os.close(master)

    # Sessions ----------------------------------------------------------------------------------------------------

    def session(self, *words: str, shell: str = "bash", program: str = "agy", owned: bool = True, under_root: bool = False,
                folder: Path | None = None, prompt_command: str = "", path: str | None = None,
                terminal: tuple[int, int] | None = None) -> dict:
        """An agy session with a conversation: by default the job in front of an interactive bash on a terminal of their
        own, in FOLDER where that is another than the shell's. SHELL none runs agy as the terminal's own program, script
        under a bash without job control, loop at a bash that starts it again once it ended, and background behind its
        bash. TERMINAL gives both ends of the terminal to use."""
        conversation = str(uuid.uuid4())
        argv = [str(self.bin / program), *words, f"--conversation={conversation}"]
        command = " ".join(argv)
        if folder:
            command = f"(cd '{folder}' && {command})"
        env = {"PATH": path or f"{self.bin}:/usr/bin:/bin", "HOME": str(self.home), "FAKE_AGY_DIR": str(self.fake),
               "PS1": "$ ", "TERM": "xterm", "HISTFILE": "/dev/null", "LANG": "C.UTF-8",
               "PROMPT_COMMAND": prompt_command}
        runs = {"none": argv, "script": ["bash", "-c", f"{command}; sleep 60"]}.get(
            shell, ["bash", "--norc", "--noprofile", "-i"])
        master, slave = terminal or os.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, b"\x1e\x00\x78\x00\x00\x00\x00\x00")
        if owned:
            os.fchown(slave, USER, -1)
        leader = os.fork()
        if leader == 0:
            try:
                os.setsid()
                fcntl.ioctl(slave, termios.TIOCSCTTY, 0)
                if under_root and os.fork() == 0:
                    time.sleep(60)
                    os._exit(0)
                for fd in (0, 1, 2):
                    os.dup2(slave, fd)
                os.close(slave)
                os.close(master)
                os.chdir(self.work)
                os.setgroups([])
                os.setgid(USER)
                os.setuid(USER)
                os.execve(shutil.which(runs[0]) or runs[0], runs, env)
            finally:
                os._exit(127)
        os.close(slave)
        self.leaders.append(leader)
        self.masters.append(master)
        self.shown[master] = bytearray()
        threading.Thread(target=self.drain, args=(master,), daemon=True).start()
        line = {"loop": f"while :; do {command}; done", "background": f"{command} &"}.get(shell, command)
        count = len(self.starts())
        if shell not in ("none", "script"):
            os.write(master, line.encode() + b"\r")
        self.wait_for(lambda: len(self.starts()) > count)
        pid = self.starts()[-1]["pid"]
        # Drawn once: its terminal is in raw mode, unless it runs behind its shell.
        if shell != "background":
            self.wait_for(lambda: b"? for shortcuts" in self.shown[master])
        start = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[19]
        return {"pid": pid, "start": start, "conversation": conversation, "master": master, "shell": leader}

    def drain(self, master: int) -> None:
        try:
            while True:
                self.shown[master] += os.read(master, 65536)
        except OSError:
            pass

    def wait_for(self, test, seconds: float = 10.0) -> None:
        end = time.monotonic() + seconds
        while not test():
            if time.monotonic() > end:
                self.fail("waited in vain")
            time.sleep(0.05)

    def lines(self, started: bool) -> list[dict]:
        try:
            found = [json.loads(line) for line in (self.fake / "sessions").read_text().splitlines()]
        except FileNotFoundError:
            return []
        return [each for each in found if each.get("started", False) is started]

    def starts(self) -> list[dict]:
        return self.lines(True)

    def came_back(self, session: dict, *options: str, message: str = sessions.CARRY_ON, folder: Path | None = None) -> None:
        """SESSION runs again, at its shell: with OPTIONS, in FOLDER, on its conversation, and with MESSAGE."""
        self.wait_for(lambda: self.lines(False))
        again = self.starts()[1:]
        self.assertEqual([(each["argv"], each["cwd"]) for each in again],
                         [([*options, f"--conversation={session['conversation']}", "-i", message], str(folder or self.work))])
        self.assertEqual([each["message"] for each in self.lines(False)], [message])
        self.assertTrue(self.alive(session["shell"]))

    # The service ---------------------------------------------------------------------------------------------------

    def ask(self, request: str, user: int = USER) -> str:
        """One connection handed to the service, as systemd hands it over: its answer."""
        folder = Path(tempfile.mkdtemp(dir=self.base))
        folder.chmod(0o755)
        path = folder / "socket"
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(path))
        path.chmod(0o666)
        server.listen(1)
        client = subprocess.Popen(["setpriv", f"--reuid={user}", f"--regid={user}", "--clear-groups", sys.executable, "-I",
                                   "-c", CLIENT, str(path), request], stdout=subprocess.PIPE, text=True)
        connection, _ = server.accept()
        subprocess.run([sys.executable, "-I", "-S", str(HELPER)], stdin=connection.fileno(),
                       stdout=connection.fileno(), stderr=subprocess.DEVNULL, timeout=60,
                       env={"RUNTIME_DIRECTORY": str(self.state), "PATH": "/usr/bin:/bin",
                            "AGY_SWITCH_REMOTE_QUIT": "3", "AGY_SWITCH_REMOTE_BACK": "3"})
        connection.close()
        server.close()
        answer, _ = client.communicate(timeout=30)
        return answer.strip()

    def request(self, session: dict, *, words: str = "c", program: str = "agy", conversation: str | None = None,
                start: str | None = None) -> str:
        return (f"resume {session['pid']} {start or session['start']} {conversation or session['conversation']} "
                f"{words} {base64.b64encode(program.encode()).decode()}\n")

    def keys(self, session: dict) -> bytes:
        try:
            return (self.fake / f"keys-{session['pid']}").read_bytes()
        except FileNotFoundError:
            return b""

    @staticmethod
    def alive(pid: int) -> bool:
        try:
            return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] not in ("Z", "X")
        except OSError:
            return False

    # What it does ---------------------------------------------------------------------------------------------------

    def test_it_answers_whether_it_runs(self):
        self.assertEqual(self.ask("ping\n"), "ready")

    def test_it_ends_agy_as_agy_asks_and_types_its_resume_at_the_shell(self):
        session = self.session("--effort", "high", "--model=pro")
        self.assertEqual(self.ask(self.request(session)), "resumed")
        self.assertEqual(self.keys(session), E + D + D)
        self.came_back(session, "--effort", "high", "--model=pro")

    def test_the_message_of_an_account_with_room_again_is_another(self):
        session = self.session()
        self.assertEqual(self.ask(self.request(session, words="a")), "resumed")
        self.came_back(session, message=sessions.AGAIN)

    def test_a_session_of_another_folder_comes_back_there(self):
        session = self.session(folder=self.other)
        self.assertEqual(self.ask(self.request(session)), "resumed")
        self.came_back(session, folder=self.other)
        self.assertEqual(os.readlink(f"/proc/{session['shell']}/cwd"), str(self.work))

    def test_a_shell_that_finds_no_agy_gets_the_program_the_session_runs(self):
        session = self.session(path="/usr/bin:/bin")
        runs = os.readlink(f"/proc/{session['pid']}/exe")
        self.assertEqual(self.ask(self.request(session, program=runs)), "resumed")
        self.wait_for(lambda: f"{runs} --conversation={session['conversation']}".encode() in self.shown[session["master"]])

    def test_the_terminal_of_a_container_is_not_taken_for_one_of_the_same_number(self):
        """A container has pseudo-terminals of its own, numbered from 0 too: here a second /dev/pts, and a terminal of the
        user with the number of the one the session runs on."""
        place = self.base / "pts"
        place.mkdir()
        if subprocess.run(["mount", "-t", "devpts", "-o", "newinstance,ptmxmode=0666", "devpts", str(place)],
                          capture_output=True).returncode:
            self.skipTest("no mount here")
        self.addCleanup(subprocess.run, ["umount", "-l", str(place)])
        master = os.open(place / "ptmx", os.O_RDWR | os.O_NOCTTY)
        # TIOCSPTLCK, which unlocks it, and TIOCGPTN, its number.
        fcntl.ioctl(master, 0x40045431, b"\0\0\0\0")
        number = int.from_bytes(fcntl.ioctl(master, 0x80045430, b"\0\0\0\0"), "little")
        slave = os.open(place / str(number), os.O_RDWR | os.O_NOCTTY)
        same = None
        while same != number:
            other, end = os.openpty()
            self.addCleanup(os.close, other)
            self.addCleanup(os.close, end)
            same = int(os.ttyname(end).rpartition("/")[2])
            self.assertLessEqual(same, number, "no terminal of that number is free")
        os.fchown(end, USER, -1)
        tty.setraw(end)
        session = self.session(terminal=(master, slave))
        self.assertEqual(self.ask(self.request(session)), "resumed")
        self.came_back(session)
        os.set_blocking(end, False)
        with self.assertRaises(BlockingIOError, msg="it got the keys"):
            os.read(end, 100)

    def test_an_agy_that_ends_on_the_first_ctrl_d_leaves_its_shell_alone(self):
        (self.fake / "one-press").touch()
        session = self.session()
        self.assertEqual(self.ask(self.request(session)), "resumed")
        self.assertEqual(self.keys(session), E + D)
        self.came_back(session)

    def lingers(self, session: dict, seconds: float, typed: bytes = b"") -> threading.Thread:
        """SESSION takes SECONDS to end once it gave its terminal back, while its person types TYPED."""
        def go():
            self.wait_for((self.fake / f"ending-{session['pid']}").exists)
            os.write(session["master"], typed)
            time.sleep(seconds)
            (self.fake / "linger").unlink()
            (self.fake / f"go-{session['pid']}").touch()

        waits = threading.Thread(target=go)
        waits.start()
        self.addCleanup(waits.join)
        return waits

    def test_nor_does_one_that_takes_its_time_after_it_get_a_second(self):
        (self.fake / "one-press").touch()
        (self.fake / "linger").touch()
        session = self.session()
        self.lingers(session, 2.0)
        self.assertEqual(self.ask(self.request(session)), "resumed")
        self.came_back(session)

    def test_what_was_typed_at_the_shell_meanwhile_is_emptied_first(self):
        (self.fake / "linger").touch()
        session = self.session()
        self.lingers(session, 0.0, b"echo garbage")
        self.assertEqual(self.ask(self.request(session)), "resumed")
        self.came_back(session)

    def test_a_shell_that_runs_a_command_before_its_prompt_gets_the_line_once_it_waits(self):
        session = self.session(prompt_command="sleep 0.5")
        self.assertEqual(self.ask(self.request(session)), "resumed")
        self.came_back(session)

    def test_a_draft_stays_as_it_is_and_so_does_agy(self):
        session = self.session()
        os.write(session["master"], b"a draft\x01")
        draft = self.fake / f"draft-{session['pid']}"
        self.wait_for(lambda: self.keys(session) == b"a draft\x01")
        self.assertEqual(self.ask(self.request(session)), "later")
        self.assertEqual(self.keys(session), b"a draft\x01" + E + D + D)
        self.assertEqual(draft.read_text(), "a draft")
        self.assertTrue(self.alive(session["pid"]))
        self.assertEqual(len(self.starts()), 1)

    def test_the_same_session_twice_within_20_seconds_is_refused(self):
        session = self.session()
        os.write(session["master"], b"a draft")
        self.wait_for(lambda: self.keys(session) == b"a draft")
        self.assertEqual(self.ask(self.request(session)), "later")
        keys = self.keys(session)
        self.assertEqual(self.ask(self.request(session)), "refused again")
        self.assertEqual(self.keys(session), keys)

    def test_an_agy_its_shell_starts_again_by_itself_gets_nothing_typed(self):
        session = self.session(shell="loop")
        self.assertEqual(self.ask(self.request(session)), "ended")
        again = self.starts()[-1]
        self.assertNotEqual(again["pid"], session["pid"])
        self.assertEqual((self.keys(again), self.lines(False)), (b"", []))

    # What it refuses ------------------------------------------------------------------------------------------------

    def refused(self, request: str, why: str, session: dict, user: int = USER) -> None:
        self.assertEqual(self.ask(request, user=user), f"refused {why}")
        self.assertEqual(self.keys(session), b"", "no key")
        self.assertTrue(self.alive(session["pid"]))
        self.assertEqual(len(self.starts()), 1)

    def test_a_session_of_another_user_is_refused(self):
        session = self.session()
        self.refused(self.request(session), "user", session, user=OTHER)

    def test_a_pid_taken_again_is_refused(self):
        session = self.session()
        self.refused(self.request(session, start="1"), "process", session)

    def test_a_conversation_the_session_does_not_hold_is_refused(self):
        session = self.session()
        self.refused(self.request(session, conversation=str(uuid.uuid4())), "conversation", session)

    def test_a_lock_of_another_user_is_refused(self):
        session = self.session()
        os.chown(self.home / ".gemini/antigravity-cli/presence" / f"{session['conversation']}.lock", OTHER, OTHER)
        self.refused(self.request(session), "conversation", session)

    def test_a_program_that_is_not_agy_is_refused(self):
        session = self.session(program="notagy")
        self.refused(self.request(session), "agy", session)

    def test_a_program_to_type_other_than_agy_or_the_sessions_is_refused(self):
        session = self.session()
        self.refused(self.request(session, program="/usr/bin/env"), "program", session)

    def test_an_agy_that_is_its_terminals_own_program_is_refused(self):
        session = self.session(shell="none")
        self.refused(self.request(session), "shell", session)

    def test_an_agy_under_a_shell_without_job_control_is_refused(self):
        session = self.session(shell="script")
        self.refused(self.request(session), "shell", session)

    def test_an_agy_behind_its_shell_is_refused(self):
        (self.fake / "cooked").touch()
        session = self.session(shell="background")
        self.refused(self.request(session), "foreground", session)

    def test_a_terminal_of_another_user_is_refused(self):
        session = self.session(owned=False)
        self.refused(self.request(session), "terminal", session)

    def test_a_terminal_a_process_of_another_user_is_on_is_refused(self):
        session = self.session(under_root=True)
        self.refused(self.request(session), "others", session)

    def test_a_terminal_that_reads_lines_is_refused(self):
        (self.fake / "cooked").touch()
        session = self.session()
        self.refused(self.request(session), "mode", session)

    def test_a_request_it_cannot_read_is_refused(self):
        session = self.session()
        self.refused("resume this\n", "request", session)
        self.refused(self.request(session)[:-2] + "!\n", "request", session)


if __name__ == "__main__":
    unittest.main()
