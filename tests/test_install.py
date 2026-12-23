"""install.sh in a home of its own: what it puts in place, that a second run changes nothing, that --check tells
what differs, and that --remove leaves the accounts. The completion offers the words the command takes."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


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
