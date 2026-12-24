"""install.sh in a home of its own: what it puts in place, that a second run changes nothing, that --check tells
what differs, and that --remove leaves the accounts; --root and --remove-root under a system folder of the test's own.
The completion offers the words the command takes."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVICE = ("agy-switch-remote.socket", "agy-switch-remote@.service")


class Install(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="agy-switch-install-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.env = {"HOME": str(self.home), "PATH": f"{self.home}/.local/bin:/usr/bin:/bin", "LANG": "C.UTF-8",
                    "AGY_SWITCH_NO_TIMERS": "1"}

    def install(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", str(ROOT / "install.sh"), *args], capture_output=True, text=True,
                              env=self.env, timeout=120)

    def test_it_installs_and_a_second_run_says_nothing(self):
        first = self.install("--no-packages")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("is installed", first.stdout)
        command = self.home / ".local/bin/agy-switch"
        self.assertTrue(command.is_symlink())
        done = subprocess.run([str(command), "--version"], capture_output=True, text=True, env=self.env)
        self.assertIn("protocol 1", done.stdout)
        protocol = json.loads(subprocess.run([str(command), "protocol", "--json"], capture_output=True, text=True,
                                             env=self.env).stdout)
        self.assertTrue(protocol["tool"]["commit"])
        for unit in ("agy-switch-watch.timer", "agy-switch-refresh.timer"):
            self.assertTrue((self.home / ".config/systemd/user" / unit).is_file())
        second = self.install("--no-packages")
        self.assertEqual((second.returncode, second.stdout, second.stderr), (0, "", ""))
        check = self.install("--check")
        self.assertEqual(check.returncode, 0)

    def test_check_names_what_differs_and_changes_nothing(self):
        self.install()
        cli = self.home / ".local/share/agy-switch/agy_switch/cli.py"
        cli.write_text(cli.read_text() + "\n# changed\n")
        check = self.install("--check")
        self.assertEqual(check.returncode, 1)
        self.assertIn(f"differs: {cli}", check.stdout)
        self.assertTrue(cli.read_text().endswith("# changed\n"))
        self.install()
        self.assertFalse(cli.read_text().endswith("# changed\n"))

    def test_remove_leaves_the_accounts(self):
        self.install()
        # A command that ran left what Python compiled beside its files.
        subprocess.run([str(self.home / ".local/bin/agy-switch"), "--version"], capture_output=True, env=self.env)
        self.assertTrue(list((self.home / ".local/share/agy-switch").rglob("*.pyc")))
        store = self.home / ".agy-accounts" / "accounts"
        store.mkdir(parents=True)
        (store / "kept.json").write_text("{}")
        done = self.install("--remove")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([path for path in self.home.rglob("*agy-switch*")], [])
        self.assertTrue((store / "kept.json").is_file())

    def test_remove_goes_on_where_a_file_is_gone_already(self):
        self.install()
        (self.home / ".config/systemd/user/agy-switch-watch.timer").unlink()
        done = self.install("--remove")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([path for path in self.home.rglob("*agy-switch*")], [])
        self.assertIn("is removed", done.stdout)
        self.assertEqual(self.install("--remove").returncode, 0, "a second time finds nothing")

    def test_a_wrong_option_is_refused(self):
        self.assertEqual(self.install("--everything").returncode, 2)


class Root(unittest.TestCase):
    """The agy-switch-remote service, root's, installed under a system folder of the test's own, with a systemctl that
    writes down what it is asked and answers that the socket runs."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="agy-switch-root-"))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.system = self.base / "system"
        self.script = self.system / "usr/local/libexec/agy-switch/remote-keys.py"
        self.units = self.system / "etc/systemd/system"
        self.log = self.base / "systemctl.log"
        self.no_systemd = self.base / "no-systemd"
        self.stopped = self.base / "stopped"
        bindir = self.base / "bin"
        bindir.mkdir()
        fake = bindir / "systemctl"
        fake.write_text("#!/bin/sh\n"
                        f"printf '%s\\n' \"$*\" >> '{self.log}'\n"
                        f"if [ \"$1\" = show-environment ] && [ -e '{self.no_systemd}' ]; then exit 1; fi\n"
                        f"if [ \"$1\" = is-active ] && [ -e '{self.stopped}' ]; then exit 3; fi\n")
        fake.chmod(0o755)
        self.env = {"HOME": str(self.base / "home"), "PATH": f"{bindir}:/usr/bin:/bin", "LANG": "C.UTF-8",
                    "AGY_SWITCH_NO_TIMERS": "1", "AGY_SWITCH_SYSTEM": str(self.system)}

    def install(self, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", str(ROOT / "install.sh"), *args], capture_output=True, text=True,
                              env=env or self.env, timeout=120)

    def asked(self) -> list[str]:
        try:
            return self.log.read_text().splitlines()
        finally:
            self.log.unlink(missing_ok=True)

    def test_it_puts_the_service_in_place_and_starts_its_socket_and_a_second_run_changes_nothing(self):
        done = self.install("--root")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.script.read_bytes(), (ROOT / "share/root/remote-keys.py").read_bytes())
        self.assertEqual(stat.S_IMODE(self.script.stat().st_mode), 0o755)
        for name in SERVICE:
            self.assertEqual((self.units / name).read_bytes(), (ROOT / "share/root" / name).read_bytes())
            self.assertEqual(stat.S_IMODE((self.units / name).stat().st_mode), 0o644)
        asked = self.asked()
        self.assertIn("daemon-reload", asked)
        self.assertEqual(asked[-1], "enable --now agy-switch-remote.socket")
        again = self.install("--root")
        self.assertEqual((again.returncode, again.stdout),
                         (0, "The agy-switch-remote service is installed as this checkout has it.\n"))
        self.assertEqual(self.asked(), ["show-environment", "enable --now agy-switch-remote.socket"])

    def test_a_new_socket_unit_restarts_the_socket_that_runs(self):
        self.install("--root")
        (self.units / SERVICE[0]).write_text("[Socket]\n")
        self.asked()
        self.install("--root")
        asked = self.asked()
        self.assertLess(asked.index("daemon-reload"), asked.index("restart agy-switch-remote.socket"))

    def test_without_systemd_it_says_so_and_changes_nothing(self):
        self.no_systemd.touch()
        done = self.install("--root")
        self.assertEqual(done.returncode, 1)
        self.assertIn("no systemd runs here", done.stderr)
        self.assertFalse(self.system.exists())

    def test_it_needs_root(self):
        env = {key: value for key, value in self.env.items() if key != "AGY_SWITCH_SYSTEM"}
        if os.geteuid() == 0:
            self.skipTest("runs as root")
        done = self.install("--root", env=env)
        self.assertEqual(done.returncode, 1)
        self.assertIn("--root needs root: sudo ", done.stderr)

    def test_the_users_install_says_when_the_service_differs(self):
        self.install("--root")
        self.script.write_text("# an older service\n")
        done = self.install("--no-packages")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("The agy-switch-remote service differs from this checkout. Update it with: sudo ", done.stdout)
        check = self.install("--check")
        self.assertEqual(check.returncode, 1)
        self.assertIn("differs: the agy-switch-remote service", check.stdout)
        self.install("--root")
        self.assertNotIn("agy-switch-remote", self.install("--no-packages").stdout)

    def test_check_root_says_what_is_missing_and_nothing_once_it_is_installed(self):
        before = self.install("--check-root")
        self.assertEqual(before.returncode, 1)
        self.assertIn(f"missing: {self.script}\n", before.stdout)
        self.assertFalse(self.system.exists(), "a check changes nothing")
        self.install("--root")
        after = self.install("--check-root")
        self.assertEqual((after.returncode, after.stdout, after.stderr), (0, "", ""))

    def test_check_root_names_a_file_that_differs_and_a_socket_that_does_not_run(self):
        self.install("--root")
        self.script.write_text("# an older service\n")
        differs = self.install("--check-root")
        self.assertEqual((differs.returncode, differs.stdout), (1, f"differs: {self.script}\n"))
        self.install("--root")
        self.stopped.touch()
        stopped = self.install("--check-root")
        self.assertEqual((stopped.returncode, stopped.stdout), (1, "stopped: agy-switch-remote.socket\n"))

    def test_check_root_where_no_systemd_runs_says_it_can_not_be(self):
        self.no_systemd.touch()
        done = self.install("--check-root")
        self.assertEqual(done.returncode, 3)
        self.assertIn("systemd runs here", done.stdout)
        self.assertFalse(self.system.exists())

    def test_remove_root_takes_it_out_and_a_second_run_says_so(self):
        self.install("--root")
        self.asked()
        done = self.install("--remove-root")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(self.script.parent.exists())
        for name in SERVICE:
            self.assertFalse((self.units / name).exists())
        self.assertEqual(self.asked(), ["disable --now agy-switch-remote.socket", "daemon-reload"])
        again = self.install("--remove-root")
        self.assertEqual((again.returncode, again.stdout), (0, "The agy-switch-remote service is not installed.\n"))


class Completion(unittest.TestCase):
    def complete(self, line: str, home: Path) -> list[str]:
        script = (f"source {ROOT / 'share/completion.bash'}\n"
                  f"COMP_WORDS=({line}); COMP_CWORD=$((${{#COMP_WORDS[@]}}-1))\n"
                  "[ \"${COMP_LINE: -1}\" = ' ' ] && { COMP_WORDS+=(''); COMP_CWORD=$((COMP_CWORD+1)); }\n"
                  "_agy_switch; printf '%s\\n' \"${COMPREPLY[@]}\"\n")
        done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30,
                              env={"HOME": str(home), "PATH": f"{ROOT / 'bin'}:/usr/bin:/bin", "COMP_LINE": line,
                                   "AGY_SWITCH_NO_TIMERS": "1"})
        return [word for word in done.stdout.split() if word]

    def test_verbs_names_and_options(self):
        home = Path(tempfile.mkdtemp(prefix="agy-switch-completion-"))
        self.addCleanup(shutil.rmtree, home, True)
        accounts = home / ".agy-accounts" / "accounts"
        accounts.mkdir(parents=True)
        (accounts / "0123456789abcdef.json").write_text(json.dumps({"id": "0123456789abcdef", "name": "work",
                                                                     "group": "own", "kind": "login"}))
        self.assertIn("login", self.complete("agy-switch lo", home))
        self.assertIn("work", self.complete("agy-switch w", home))
        self.assertEqual(self.complete("agy-switch use w", home), ["work"])
        self.assertEqual(sorted(self.complete("agy-switch add --method ", home)), ["api-key", "gateway-key"])
        self.assertIn("5-hour", self.complete("agy-switch auto ", home))
        self.assertIn("--refresh", self.complete("agy-switch list --re", home))


if __name__ == "__main__":
    unittest.main()
