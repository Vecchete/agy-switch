"""agy-switch end to end: each test runs the command in a home of its own, as a person or a program would."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
import unittest
from pathlib import Path

from support import Rig, family, token_for

PROFILE = "# my own profile\nexport PATH=$HOME/bin:$PATH\n"


def gemini_key(which: str) -> str:
    """A made-up Gemini API key."""
    return "AIza" + which * 35


def team(which: str) -> str:
    """A made-up gateway key of team *which*."""
    return f"team-{which}-key-" + "0" * 7


class Adoption(Rig):
    def test_the_sign_in_agy_has_is_kept_at_the_first_run(self):
        self.set_token(token_for("ana@example.com"))
        listed = self.call("list")
        account = listed["accounts"][0]
        self.assertEqual((account["name"], account["kind"], account["detail"], account["logo"]),
                         ("ana", "login", "ana@example.com", "gemini"))
        self.assertTrue(account["active"])
        self.assertIn("kept as ana", " ".join(listed["notes"]))
        self.assertEqual(self.call("list")["notes"], [])

    def test_a_key_in_the_switchs_block_is_what_agy_uses(self):
        self.set_token(token_for("ana@example.com"))
        (self.home / ".bashrc").write_text(PROFILE + "\n# >>> agy-switch >>>\nexport GEMINI_API_KEY='"
                                           + team("a") + "'\nexport GOOGLE_GEMINI_BASE_URL='https://gw.example.com'\n"
                                           "# <<< agy-switch <<<\n")
        listed = self.accounts()
        self.assertEqual(listed["gateway"]["kind"], "gateway-key")
        self.assertTrue(listed["gateway"]["active"])
        self.assertFalse(listed["ana"]["active"])


class Switching(Rig):
    def setUp(self):
        super().setUp()
        (self.home / ".bashrc").write_text(PROFILE)
        (self.home / ".profile").write_text(PROFILE)
        (self.agy_dir / "settings.json").write_text(json.dumps({"theme": "dark"}, indent=2))
        self.set_token(token_for("ana@example.com"))
        self.call("list")
        self.set_token(token_for("bob@example.com"))
        self.call("list")

    def test_use_writes_the_token_file_in_place(self):
        inode = self.token_path.stat().st_ino
        self.assertTrue(self.call("use", "ana")["changed"])
        self.assertEqual(self.token()["id_token_email"], "ana@example.com")
        self.assertEqual(self.token_path.stat().st_ino, inode, "agy's file is written in place")
        self.assertEqual(stat.S_IMODE(self.token_path.stat().st_mode), 0o600)
        self.assertFalse(self.call("use", "ana")["changed"])

    def test_a_key_goes_to_the_profiles_and_a_sign_in_takes_it_away(self):
        self.call("add", "--method", "api-key", "--name", "ci", "--switch", stdin=gemini_key("k") + "\n")
        for profile in (".bashrc", ".profile"):
            text = (self.home / profile).read_text()
            self.assertTrue(text.startswith(PROFILE))
            self.assertIn(f"export GEMINI_API_KEY={gemini_key('k')}\n", text)
            self.assertNotIn("GOOGLE_GEMINI_BASE_URL", text)
        self.assertEqual(self.settings(), {"theme": "dark", "modelProvider": "gemini"})
        self.assertEqual(self.token()["id_token_email"], "bob@example.com", "the token file stays")
        self.call("use", "ana")
        for profile in (".bashrc", ".profile"):
            self.assertEqual((self.home / profile).read_text(), PROFILE, "the profile is as it was, byte for byte")
        self.assertEqual(self.settings(), {"theme": "dark"})

    def test_a_proxy_key_leaves_the_model_provider_to_its_owner(self):
        self.vendor.budgets[team("p")] = {"spend": 1, "max_budget": None}
        self.call("add", "--method", "gateway-key", "--name", "proxy-a", "--group", "proxy", "--field",
                  f"base_url={self.vendor.url}", stdin=team("p") + "\n")
        self.call("group", "use", "proxy")
        self.assertIn("GOOGLE_GEMINI_BASE_URL=", (self.home / ".bashrc").read_text())
        self.assertEqual(self.settings(), {"theme": "dark"})

    def test_a_profile_behind_a_link_stays_a_link(self):
        real = self.base / "dotfiles" / "bashrc"
        real.parent.mkdir()
        real.write_text(PROFILE)
        (self.home / ".bashrc").unlink()
        (self.home / ".bashrc").symlink_to(real)
        self.call("add", "--method", "api-key", "--name", "ci", "--switch", stdin=gemini_key("k") + "\n")
        self.assertTrue((self.home / ".bashrc").is_symlink())
        self.assertIn("GEMINI_API_KEY", real.read_text())

    def test_an_unknown_account_is_refused_and_nothing_changes(self):
        before = self.token_path.read_bytes()
        self.assertEqual(self.call("use", "carol", status=1)["error"]["code"], "not-found")
        self.assertEqual(self.token_path.read_bytes(), before)

    def test_delete_refuses_the_account_in_use_and_forgets_another(self):
        self.assertEqual(self.call("delete", "bob", status=1)["error"]["code"], "active")
        self.call("delete", "ana")
        self.assertEqual(sorted(self.accounts()), ["bob"])

    def test_another_switch_running_answers_busy(self):
        self.hold(self.store / ".lock")
        self.assertEqual(self.call("use", "ana", status=75, env={"AGY_SWITCH_LOCK_WAIT": "0.5"})["error"]["code"],
                         "busy")

    def test_a_running_agy_is_told_about(self):
        session = subprocess.Popen(["agy", "60"], executable="/bin/sleep")
        self.addCleanup(session.wait)
        self.addCleanup(session.kill)
        answer = self.call("use", "ana")
        self.assertIn("1 agy session", " ".join(answer["notes"]))


class Keys(Rig):
    def test_a_gemini_key_is_checked_with_the_vendor(self):
        self.call("add", "--method", "api-key", "--name", "ci", stdin=gemini_key("k") + "\n")
        self.assertIn(("GET", "/v1beta/models", gemini_key("k")), self.vendor.requests)

    def test_a_refused_key_is_not_kept(self):
        self.vendor.bad_keys.add(gemini_key("x"))
        self.assertEqual(self.call("add", "--method", "api-key", stdin=gemini_key("x") + "\n", status=1)
                         ["error"]["code"], "refused")
        self.assertEqual(self.call("list")["accounts"], [])

    def test_a_key_that_does_not_look_right_is_refused(self):
        for bad in ("not-a-gemini-key-" + "0" * 20, "AIzashort", "AIza with space 000000000000000000000"):
            self.assertEqual(self.call("add", "--method", "api-key", stdin=bad + "\n", status=1)["error"]["code"],
                             "invalid")

    def test_a_key_kept_already_names_its_account(self):
        first = self.call("add", "--method", "api-key", "--name", "ci", stdin=gemini_key("k") + "\n")
        answer = self.call("add", "--method", "api-key", stdin=gemini_key("k") + "\n", status=1)
        self.assertEqual((answer["error"]["code"], answer["error"]["account"]), ("exists", first["account"]))
        self.assertEqual(len([r for r in self.vendor.requests if r[1].endswith("/models")]), 1)

    def test_a_gateway_key_shows_its_budget(self):
        self.vendor.budgets[team("b")] = {"spend": 12.5, "max_budget": 50}
        self.call("add", "--method", "gateway-key", "--name", "team-b", "--field", f"base_url={self.vendor.url}",
                  stdin=team("b") + "\n")
        self.assertEqual(self.accounts("--refresh")["team-b"]["budget"]["spent"], 12.5)

    def test_renew_gives_the_key_account_its_new_key(self):
        self.call("add", "--method", "api-key", "--name", "ci", "--switch", stdin=gemini_key("k") + "\n")
        self.call("renew", "ci", stdin=gemini_key("n") + "\n")
        self.assertIn(gemini_key("n"), (self.home / ".bashrc").read_text())
        self.assertNotIn(gemini_key("k"), (self.home / ".bashrc").read_text())


class Usage(Rig):
    def setUp(self):
        super().setUp()
        self.set_token(token_for("ana@example.com"))
        self.call("list")
        self.set_token(token_for("bob@example.com"))
        self.call("list")

    def test_each_account_is_read_in_its_own_home_and_its_renewal_kept(self):
        self.usage("ana@example.com", family("Gemini Models", 0.9, 0.5))
        self.usage("bob@example.com", family("Gemini Models", 0.2, 0.4))
        live = self.token_path.read_bytes()
        listed = self.accounts("--refresh")
        self.assertEqual([limit["used"] for limit in listed["ana"]["limits"]], [10.0, 50.0])
        self.assertEqual(listed["ana"]["limits"][0]["label"], "Gemini · 5-hour limit")
        self.assertEqual([limit["used"] for limit in listed["bob"]["limits"]], [80.0, 60.0])
        homes = {call["home"] for call in self.calls() if call["argv"] == ["usage", "--json"]}
        self.assertEqual(homes, {str(self.home), str(self.store / ".homes" / self.kept("ana")["id"])})
        self.assertNotEqual(self.token_path.read_bytes(), live, "agy renewed bob's in place")
        self.assertEqual(self.kept("ana")["auth"]["token"]["access_token"], "ya29.access-ana-2")
        self.assertEqual(self.token()["id_token_email"], "bob@example.com")

    def test_agy_reads_without_the_shells_key_or_keyring(self):
        self.usage("bob@example.com", family("Gemini Models", 0.9, 0.9))
        self.call("list", "--refresh")
        reads = [call for call in self.calls() if call["argv"] == ["usage", "--json"]]
        self.assertTrue(reads)
        self.assertTrue(all(call["key"] is None and call["dbus"] is None for call in reads))

    def test_a_family_used_up_moves_rotation_on(self):
        self.usage("bob@example.com", family("Gemini Models", 0.5, 0.5), family("Claude and GPT Models", 0.5, 0.5))
        self.usage("ana@example.com", family("Gemini Models", 0.9, 0.9), family("Claude and GPT Models", 0.9, 0.9))
        self.call("auto", "on")
        self.assertEqual(self.token()["id_token_email"], "bob@example.com")
        self.usage("bob@example.com", family("Gemini Models", 0.5, 0.5), family("Claude and GPT Models", None, 0.5))
        answer = self.call("watch", env=self.later())
        self.assertTrue(answer["changed"], answer)
        self.assertEqual(self.token()["id_token_email"], "ana@example.com")
        listed = self.accounts()
        self.assertEqual(listed["bob"]["state"], "no-room")
        self.assertEqual(listed["bob"]["words"], "Claude and GPT · 5-hour limit reached")

    def test_without_the_5_hour_limit_only_the_week_counts(self):
        self.usage("bob@example.com", family("Gemini Models", 0.9, 0.9))
        self.usage("ana@example.com", family("Gemini Models", 0.9, 0.9))
        self.call("auto", "on")
        self.call("auto", "5-hour", "off")
        self.usage("bob@example.com", family("Gemini Models", None, 0.5))
        self.assertFalse(self.call("watch", env=self.later())["changed"])
        self.usage("bob@example.com", family("Gemini Models", None, None))
        self.assertTrue(self.call("watch", env=self.later(140))["changed"])

    def test_rotation_never_leaves_an_account_with_room(self):
        self.call("order", "ana", "bob")
        self.call("auto", "on")
        self.usage("bob@example.com", family("Gemini Models", 0.9, 0.9))
        self.usage("ana@example.com", family("Gemini Models", 0.9, 0.9))
        self.assertFalse(self.call("watch", env=self.later())["changed"])
        self.assertEqual(self.token()["id_token_email"], "bob@example.com")

    def with_room(self, *emails: str) -> None:
        for email in emails:
            self.usage(email, family("Gemini Models", 0.9, 0.9))
        self.call("auto", "on")

    def test_a_refusal_a_program_met_moves_rotation_at_once(self):
        """The limits agy lists lag behind what it refuses, and the timer looks every 5 minutes."""
        self.with_room("ana@example.com", "bob@example.com")
        until = int(time.time()) + 7200
        answer = self.call("watch", "--refused", "limit", "--until", str(until))
        self.assertTrue(answer["changed"], answer)
        self.assertEqual(answer["message"], "bob has no room left: agy uses ana from its next session.")
        self.assertEqual(self.token()["id_token_email"], "ana@example.com")
        bob = self.accounts()["bob"]
        self.assertEqual((bob["room"], bob["state"], bob["until"]), (False, "refused", until))
        self.call("use", "bob")
        self.assertFalse(self.call("watch", env=self.later(7300))["changed"], "it has room again at that moment")

    def test_a_refusal_without_a_moment_holds_for_a_while(self):
        self.usage("ana@example.com", family("Gemini Models", None, None))
        self.with_room("bob@example.com")
        for kind, seconds in (("limit", 900), ("budget", 3600)):
            with self.subTest(kind=kind):
                self.assertFalse(self.call("watch", "--refused", kind)["changed"], "no other account has room")
                self.assertAlmostEqual(self.accounts()["bob"]["until"], time.time() + seconds, delta=30)
        self.set_token(token_for("bob@example.com", 7))
        self.assertEqual(self.accounts()["bob"]["state"], "refused", "a sign-in agy renewed lifts no limit")

    def test_a_refusal_is_noted_with_rotation_off_too(self):
        self.usage("bob@example.com", family("Gemini Models", 0.9, 0.9))
        self.assertFalse(self.call("watch", "--refused", "limit")["changed"])
        self.assertEqual(self.accounts()["bob"]["state"], "refused")
        self.assertEqual(self.token()["id_token_email"], "bob@example.com")

    def test_a_refusal_nobody_knows_is_a_wrong_call(self):
        for arguments in (("--refused", "weather"), ("--until", "12"), ("--refused", "limit", "--until", "soon")):
            with self.subTest(arguments=arguments):
                self.assertEqual(self.call("watch", *arguments, status=2)["error"]["code"], "usage")

    def test_a_refused_sign_in_waits_for_a_new_one(self):
        self.with_room("ana@example.com", "bob@example.com")
        answer = self.call("watch", "--refused", "sign-in")
        self.assertEqual(answer["message"], "bob is signed out: agy uses ana from its next session.")
        bob = self.accounts()["bob"]
        self.assertEqual((bob["state"], bob["words"], bob["until"]), ("signed-out", "Signed out: sign in again", None))
        # agy still renews and reads an account Google wants verified first.
        self.set_token(token_for("bob@example.com", 7))
        self.call("list", "--refresh", env=self.later())
        bob = self.accounts()["bob"]
        self.assertEqual((bob["reading"]["error"], bob["state"]), (None, "signed-out"))
        self.assertGreater(bob["reading"]["at"], time.time() + 30, "read again since")
        again = token_for("bob@example.com", 8)
        again["token"]["refresh_token"] = "1//refresh-bob-again"
        self.set_token(again)
        self.assertEqual(self.accounts()["bob"]["state"], "ok", "signed in again")

    def test_an_ended_sign_in_is_no_room_while_google_answers_another_account(self):
        self.with_room("ana@example.com", "bob@example.com")
        (self.fake / "asks-to-sign-in").write_text("bob@example.com\n")
        answer = self.call("watch", env=self.later())
        self.assertEqual(answer["message"], "bob is signed out: agy uses ana from its next session.")
        self.assertEqual(self.accounts()["bob"]["reading"]["error"], "agy asks to sign in")
        (self.fake / "asks-to-sign-in").write_text("")
        self.assertEqual(self.accounts("--refresh")["bob"]["state"], "signed-out", "not read again yet")
        listed = {account["name"]: account for account in self.call("list", "--refresh", env=self.later(500))["accounts"]}
        self.assertEqual(listed["bob"]["state"], "ok", "agy read it: it is signed in")

    def test_google_that_does_not_answer_signs_nobody_out(self):
        self.with_room("ana@example.com", "bob@example.com")
        (self.fake / "asks-to-sign-in").write_text("ana@example.com\nbob@example.com\n")
        self.assertFalse(self.call("watch", env=self.later())["changed"])
        self.assertEqual({account["state"] for account in self.accounts().values()}, {"ok"})

    def test_a_failed_reading_says_so_and_keeps_the_last(self):
        listed = self.accounts("--refresh")
        self.assertEqual(listed["ana"]["reading"]["error"], "quota unavailable")


class SignIn(Rig):
    def state(self, flow_id: str) -> dict:
        return self.call("login", "state", flow_id)["flow"]

    def wait_state(self, flow_id: str, wanted: str) -> dict:
        return self.wait_for(lambda: (lambda s: s if s["state"] == wanted else None)(self.state(flow_id)))

    def test_a_google_sign_in_takes_the_pasted_code_and_leaves_agy_alone(self):
        self.set_token(token_for("bob@example.com"))
        self.call("list")
        before = self.token_path.read_bytes()
        (self.fake / "email").write_text("ana@example.com")
        flow = self.call("login", "start", "--name", "work")["flow"]
        shown = self.wait_state(flow["id"], "enter-code")
        self.assertTrue(shown["url"].startswith("https://accounts.google.com/o/oauth2/auth?"))
        self.call("login", "input", flow["id"], stdin="WRONG\n")
        retry = self.wait_for(lambda: (lambda s: s if s["state"] == "enter-code" and "did not take" in s["words"]
                                       else None)(self.state(flow["id"])))
        self.assertTrue(retry["url"])
        self.call("login", "input", flow["id"], stdin="GOOD-CODE\n")
        done = self.wait_state(flow["id"], "done")
        self.assertEqual(done["account"], self.kept("work")["id"])
        self.assertEqual(self.token_path.read_bytes(), before, "the sign-in in use is never touched")
        homes = {call["home"] for call in self.calls() if call["argv"] == []}
        self.assertNotIn(str(self.home), homes)
        self.wait_for(lambda: not any((self.store / ".flows").glob("*/home")))

    def start_for(self, email: str = "ana@example.com", *args: str) -> dict:
        (self.fake / "email").write_text(email)
        flow = self.call("login", "start", *args)["flow"]
        self.wait_state(flow["id"], "enter-code")
        return flow

    def test_the_sign_in_runs_agy_login_without_a_browser(self):
        flow = self.start_for()
        self.call("login", "input", flow["id"], stdin="GOOD-CODE\n")
        done = self.wait_state(flow["id"], "done")
        self.assertFalse((self.fake / "plan-chosen").exists(), done["words"])
        argvs = [call["argv"] for call in self.calls()]
        self.assertIn(["login", "--no-browser"], argvs)
        self.assertNotIn([], argvs)

    def test_agy_asks_for_a_plan_and_the_accounts_own_is_chosen(self):
        (self.fake / "plans").write_text("Other billing options\nConnect a Google Cloud project\n"
                                         "Google AI Pro\nGoogle AI Ultra\n")
        (self.fake / "plan-format").write_text("{n}) {label}")
        flow = self.start_for()
        self.call("login", "input", flow["id"], stdin="GOOD-CODE\n")
        done = self.wait_state(flow["id"], "done")
        self.assertEqual((self.fake / "plan-chosen").read_text(), "3")
        self.assertIn("(plan: Google AI Pro)", done["words"])
        self.assertEqual(self.kept("ana")["email"], "ana@example.com")

    def test_the_only_plan_offered_is_chosen_whatever_its_label(self):
        (self.fake / "plans").write_text("Google Cloud project\n")
        (self.fake / "plan-format").write_text("[{n}] {label}")
        flow = self.start_for()
        self.call("login", "input", flow["id"], stdin="GOOD-CODE\n")
        done = self.wait_state(flow["id"], "done")
        self.assertEqual((self.fake / "plan-chosen").read_text(), "1")
        self.assertIn("(plan: Google Cloud project)", done["words"])

    def test_with_only_cloud_plans_nothing_is_chosen_and_the_sign_in_fails(self):
        (self.fake / "plans").write_text("Other billing options\nConnect a Google Cloud project\n")
        flow = self.start_for()
        self.call("login", "input", flow["id"], stdin="GOOD-CODE\n")
        failed = self.wait_state(flow["id"], "failed")
        self.assertIn("agy offers no plan of the account itself here: Other billing options; "
                      "Connect a Google Cloud project. Choose one in agy itself.", failed["words"])
        self.assertFalse((self.fake / "plan-chosen").exists())
        self.assertIsNone(self.token())
        self.assertEqual(list(self.accounts()), [])

    def test_a_code_that_ends_agy_says_google_did_not_take_it(self):
        (self.fake / "bad-code").write_text("exit")
        flow = self.start_for()
        self.call("login", "input", flow["id"], stdin="WRONG\n")
        failed = self.wait_state(flow["id"], "failed")
        self.assertEqual(failed["words"], "Google did not take that code. Start again for a new page.")
        self.assertTrue(any("token exchange failed" in line for line in failed["detail"]), failed["detail"])

    def test_a_screen_after_the_code_with_a_refusal_word_is_no_refusal(self):
        (self.fake / "plans").write_text("Google AI Pro\n")
        flow = self.start_for()
        self.call("login", "input", flow["id"], stdin="GOOD-CODE\n")
        self.wait_state(flow["id"], "done")

    def test_a_token_file_written_after_the_signed_in_line_still_ends_done(self):
        (self.fake / "late-token").write_text("2")
        flow = self.start_for()
        self.call("login", "input", flow["id"], stdin="GOOD-CODE\n")
        self.wait_state(flow["id"], "done")
        self.assertEqual(self.kept("ana")["email"], "ana@example.com")

    def test_the_sign_in_is_found_under_each_name_agy_has_used(self):
        for name in (UNI, NEW, NEW_TOP, OLD):
            with self.subTest(name=name):
                (self.fake / "token-name").write_text(name)
                flow = self.start_for()
                self.call("login", "input", flow["id"], stdin="GOOD-CODE\n")
                self.wait_state(flow["id"], "done")
                self.assertEqual(self.kept("ana")["auth_name"], UNI if name == UNI else OLD)

    def test_agys_unified_sign_in_is_kept_with_its_companion_title_and_onboarding(self):
        (self.fake / "as-line").write_text("")
        flow = self.start_for()
        self.call("login", "input", flow["id"], stdin="GOOD-CODE\n")
        done = self.wait_state(flow["id"], "done")
        self.assertEqual(done["words"], "Signed in as ana@example.com, kept as ana (plan: Google AI Pro).")
        account = self.kept("ana")
        self.assertEqual(account["auth_name"], UNI)
        self.assertEqual(account["auth_extra"], {UNI + "-session": ""})
        self.assertEqual(account["title"], "Google AI Pro")
        self.assertEqual(account["onboarding"], {"consumerOnboardingComplete": True,
                                                 "enterpriseOnboardingComplete": False, "onboardingComplete": True})

    def test_a_flat_sign_in_is_kept(self):
        (self.fake / "token-shape").write_text("flat")
        (self.fake / "token-name").write_text(NEW)
        flow = self.start_for()
        self.call("login", "input", flow["id"], stdin="GOOD-CODE\n")
        self.wait_state(flow["id"], "done")
        account = self.kept("ana")
        self.assertEqual(account["email"], "ana@example.com")
        self.assertEqual(account["auth"]["refresh_token"], "1//refresh-ana")

    def test_with_the_unified_pair_and_a_stale_old_file_the_unified_one_is_what_agy_signed_in(self):
        (self.fake / "also-old").write_text("")
        flow = self.start_for()
        self.call("login", "input", flow["id"], stdin="GOOD-CODE\n")
        self.wait_state(flow["id"], "done")
        self.assertEqual(list(self.accounts()), ["ana"])

    def test_agy_that_signs_in_without_a_plan_prompt_names_its_plan(self):
        (self.fake / "as-line").write_text("")
        flow = self.start_for()
        self.call("login", "input", flow["id"], stdin="GOOD-CODE\n")
        done = self.wait_state(flow["id"], "done")
        self.assertIn("(plan: Google AI Pro)", done["words"])
        self.assertFalse((self.fake / "plan-chosen").exists())

    def test_a_sign_in_saved_where_nobody_looks_keeps_agys_files_for_a_look(self):
        (self.fake / "token-name").write_text("somewhere/else-token")
        (self.fake / "as-line").write_text("")
        flow = self.start_for()
        self.call("login", "input", flow["id"], stdin="GOOD-CODE\n")
        failed = self.wait_state(flow["id"], "failed")
        self.assertEqual(failed["words"], "agy signed in as ana@example.com, but agy-switch couldn't find the sign-in "
                                          "it saved, so nothing was added. agy's files are kept so this can be fixed.")
        self.assertTrue(any(line.startswith(".gemini/somewhere/else-token (") for line in failed["detail"]),
                        failed["detail"])
        kept = self.store / ".flows" / flow["id"] / "kept-home"
        self.assertEqual(stat.S_IMODE(kept.stat().st_mode), 0o700)
        self.assertTrue((kept / ".gemini" / "somewhere" / "else-token").exists())
        self.assertFalse((self.store / ".flows" / flow["id"] / "home").exists())
        self.assertNotIn("ya29", json.dumps(failed))
        self.assertEqual(list(self.accounts()), [])

    def test_the_failure_names_no_email_when_agys_line_gives_none(self):
        (self.fake / "token-name").write_text("somewhere/else-token")
        (self.fake / "no-email-line").write_text("")
        flow = self.start_for()
        self.call("login", "input", flow["id"], stdin="GOOD-CODE\n")
        failed = self.wait_state(flow["id"], "failed")
        self.assertEqual(failed["words"], "agy signed in, but agy-switch couldn't find the sign-in it saved, so "
                                          "nothing was added. agy's files are kept so this can be fixed.")

    def agy_rewrites_its_file(self) -> None:
        """What agy does when `remote-control serve` starts: the same sign-in, without its plan."""
        subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "fake_agy.py"), "remote-control", "serve"],
                       env=self.env, check=True, capture_output=True)

    def test_a_plan_read_once_stays_when_agy_rewrites_its_file_without_it(self):
        (self.fake / "as-line").write_text("")
        flow = self.start_for()
        self.call("login", "input", flow["id"], stdin="GOOD-CODE\n")
        self.wait_state(flow["id"], "done")
        self.assertEqual(self.kept("ana")["title"], "Google AI Pro")
        self.call("use", "ana")
        self.assertIn("tier_display_name", self.token())
        self.agy_rewrites_its_file()
        self.assertNotIn("tier_display_name", self.token())
        self.call("list")
        account = self.kept("ana")
        self.assertEqual(account["title"], "Google AI Pro")
        self.assertEqual(account["auth"], self.token(), "the token is saved all the same")

    def test_a_sync_from_a_token_naming_another_plan_changes_the_title(self):
        (self.fake / "as-line").write_text("")
        flow = self.start_for()
        self.call("login", "input", flow["id"], stdin="GOOD-CODE\n")
        self.wait_state(flow["id"], "done")
        self.call("use", "ana")
        path = self.home / ".gemini" / UNI
        token = json.loads(path.read_text())
        token["tier_display_name"] = "Google AI Ultra"
        path.write_text(json.dumps(token))
        self.call("list")
        self.assertEqual(self.kept("ana")["title"], "Google AI Ultra")

    def test_an_account_adopted_from_a_token_naming_no_plan_starts_as_a_google_account(self):
        path = self.home / ".gemini" / UNI
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(token_for("ana@example.com")))
        path.with_name(path.name + "-session").write_bytes(b"")
        self.call("list")
        self.assertEqual(self.kept("ana")["title"], "Google account")

    def test_an_agy_before_login_still_signs_in_through_its_menu(self):
        (self.fake / "old").write_text("")
        flow = self.start_for()
        self.call("login", "input", flow["id"], stdin="WRONG\n")
        self.wait_for(lambda: (lambda s: s if s["state"] == "enter-code" and "did not take" in s["words"]
                               else None)(self.state(flow["id"])))
        self.call("login", "input", flow["id"], stdin="GOOD-CODE\n")
        self.wait_state(flow["id"], "done")
        argvs = [call["argv"] for call in self.calls()]
        self.assertIn([], argvs)
        self.assertNotIn(["login", "--no-browser"], argvs)

    def test_with_switch_the_new_account_is_used(self):
        (self.fake / "email").write_text("ana@example.com")
        flow = self.call("login", "start", "--switch")["flow"]
        self.wait_state(flow["id"], "enter-code")
        self.call("login", "input", flow["id"], stdin="GOOD-CODE\n")
        self.wait_state(flow["id"], "done")
        self.assertEqual(self.token()["id_token_email"], "ana@example.com")

    def test_a_code_is_refused_when_none_is_asked(self):
        (self.fake / "email").write_text("ana@example.com")
        flow = self.call("login", "start")["flow"]
        self.wait_state(flow["id"], "enter-code")
        self.call("login", "cancel", flow["id"])
        self.assertEqual(self.call("login", "input", flow["id"], stdin="GOOD-CODE\n", status=1)["error"]["code"],
                         "invalid")

    def test_one_sign_in_at_a_time(self):
        flow = self.call("login", "start")["flow"]
        self.assertEqual(self.call("login", "start", status=1)["error"]["code"], "in-progress")
        self.call("login", "cancel", flow["id"])
        self.call("login", "start")

    def test_a_renewal_must_be_the_same_account(self):
        self.set_token(token_for("ana@example.com"))
        self.call("list")
        (self.fake / "email").write_text("bob@example.com")
        flow = self.call("login", "start", "--renew", "ana")["flow"]
        self.wait_state(flow["id"], "enter-code")
        self.call("login", "input", flow["id"], stdin="GOOD-CODE\n")
        failed = self.wait_state(flow["id"], "failed")
        self.assertIn("bob@example.com", failed["words"])

    def test_a_sign_in_ends_when_its_time_is_up(self):
        flow = self.call("login", "start")["flow"]
        expired = self.call("login", "state", flow["id"], env={"AGY_SWITCH_NOW": str(time.time() + 16 * 60)})
        self.assertEqual(expired["flow"]["state"], "expired")


UNI = "antigravity-cli/antigravity-oauth-token-unified"
ONBOARDING = "antigravity-cli/cache/onboarding.json"
NEW = "antigravity-cli/jetski-standalone-oauth-token"
NEW_TOP = "jetski-standalone-oauth-token"
OLD = "antigravity-cli/antigravity-oauth-token"


class AgyFileNames(Rig):
    """agy 1.5.32 saves its sign-in as jetski-standalone-oauth-token; an older agy under the old name."""

    def place(self, name: str, email: str, companion: bool = False) -> Path:
        path = self.home / ".gemini" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(token_for(email)))
        path.chmod(0o600)
        if companion:
            path.with_name(path.name + "-session").write_bytes(b"")
        return path

    def two_unified(self) -> None:
        """ana kept from the unified file and its companion, bob from the old name, bob in use."""
        self.place(UNI, "ana@example.com", companion=True)
        self.call("list")
        for name in (UNI, UNI + "-session"):
            (self.home / ".gemini" / name).unlink()
        self.place(OLD, "bob@example.com")
        self.call("list")

    def give(self, name: str, **fields) -> None:
        account = self.kept(name)
        account.update(fields)
        (self.store / "accounts" / f"{account['id']}.json").write_text(json.dumps(account))

    def test_the_unified_file_and_its_companion_go_and_come_together(self):
        self.two_unified()
        self.assertEqual(self.kept("ana")["auth_extra"], {UNI + "-session": ""})
        self.assertTrue(self.call("use", "ana")["changed"])
        gemini = self.home / ".gemini"
        self.assertEqual(json.loads((gemini / UNI).read_text())["id_token_email"], "ana@example.com")
        self.assertEqual((gemini / (UNI + "-session")).read_bytes(), b"")
        self.assertEqual(stat.S_IMODE((gemini / (UNI + "-session")).stat().st_mode), 0o600)
        self.assertFalse((gemini / OLD).exists())
        self.assertTrue((gemini / (OLD + ".agy-switch-away")).exists())
        self.assertTrue(self.call("use", "bob")["changed"])
        self.assertEqual(json.loads((gemini / OLD).read_text())["id_token_email"], "bob@example.com")
        for name in (UNI, UNI + "-session"):
            self.assertFalse((gemini / name).exists(), name)
            self.assertTrue((gemini / (name + ".agy-switch-away")).exists(), name)

    def test_with_the_unified_file_and_the_old_one_the_unified_one_wins(self):
        self.place(OLD, "bob@example.com")
        self.place(UNI, "ana@example.com", companion=True)
        self.assertEqual(list(self.accounts()), ["ana"])
        self.assertEqual(self.kept("ana")["auth_name"], UNI)

    def test_usage_is_read_with_the_unified_pair(self):
        self.two_unified()
        self.usage("ana@example.com", family("Gemini Models", 0.9, 0.5))
        self.accounts("--refresh")
        home = self.store / ".homes" / self.kept("ana")["id"] / ".gemini"
        self.assertTrue((home / UNI).exists())
        self.assertTrue((home / (UNI + "-session")).exists())
        self.assertFalse((home / OLD).exists())

    def test_the_onboarding_state_is_written_into_a_home_without_one(self):
        self.two_unified()
        state = {"consumerOnboardingComplete": True, "onboardingComplete": True}
        self.give("ana", onboarding=state)
        self.call("use", "ana")
        self.assertEqual(json.loads((self.home / ".gemini" / ONBOARDING).read_text()), state)

    def test_the_onboarding_state_is_merged_never_turning_a_flag_off(self):
        self.two_unified()
        self.give("ana", onboarding={"consumerOnboardingComplete": True, "enterpriseOnboardingComplete": False,
                                     "onboardingComplete": True})
        path = self.home / ".gemini" / ONBOARDING
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"consumerOnboardingComplete": False, "enterpriseOnboardingComplete": True,
                                    "extra": 7}))
        self.call("use", "ana")
        self.assertEqual(json.loads(path.read_text()), {"consumerOnboardingComplete": True,
                                                        "enterpriseOnboardingComplete": True, "extra": 7,
                                                        "onboardingComplete": True})

    def two_accounts(self) -> None:
        """ana kept from the new name, bob from the old one, bob in use."""
        self.place(NEW, "ana@example.com")
        self.call("list")
        (self.home / ".gemini" / NEW).unlink()
        self.place(OLD, "bob@example.com")
        self.call("list")

    def test_an_account_found_under_a_jetski_name_is_written_back_under_the_legacy_name(self):
        self.two_accounts()
        self.assertEqual(self.kept("ana")["auth_name"], OLD, "agy 1.5.32 never opens the jetski names")
        self.assertTrue(self.call("use", "ana")["changed"])
        gemini = self.home / ".gemini"
        self.assertEqual(json.loads((gemini / OLD).read_text())["id_token_email"], "ana@example.com")
        self.assertFalse((gemini / NEW).exists())

    def test_a_stray_jetski_file_never_wins_over_the_legacy_one(self):
        self.place(OLD, "bob@example.com")
        self.place(NEW, "ana@example.com")
        listed = self.accounts()
        self.assertEqual(list(listed), ["bob"])
        self.assertTrue(listed["bob"]["active"])

    def test_the_name_at_the_top_of_gemini_is_found_and_kept_under_the_legacy_name(self):
        self.place(NEW_TOP, "ana@example.com")
        self.accounts()
        self.assertEqual(self.kept("ana")["auth_name"], OLD)

    def test_an_account_kept_before_names_were_told_is_written_under_the_legacy_name(self):
        self.place(OLD, "bob@example.com")
        self.call("list")
        account = self.kept("bob")
        account.pop("auth_name")
        (self.store / "accounts" / f"{account['id']}.json").write_text(json.dumps(account))
        self.place(UNI, "ana@example.com", companion=True)
        self.call("list")
        self.call("use", "bob")
        gemini = self.home / ".gemini"
        self.assertEqual(json.loads((gemini / OLD).read_text())["id_token_email"], "bob@example.com")
        self.assertFalse((gemini / UNI).exists())
        self.assertFalse((gemini / (UNI + "-session")).exists(), "agy would read the missing unified file")

    def test_the_unified_file_without_its_companion_is_not_the_sign_in(self):
        self.place(UNI, "ana@example.com")
        self.place(OLD, "bob@example.com")
        self.assertEqual(list(self.accounts()), ["bob"])

    def test_a_companion_alone_is_no_sign_in(self):
        (self.home / ".gemini" / (UNI + "-session")).write_bytes(b"")
        self.assertEqual(self.accounts(), {})

    def test_usage_is_read_with_the_legacy_name_for_an_account_found_under_jetski(self):
        self.two_accounts()
        self.usage("ana@example.com", family("Gemini Models", 0.9, 0.5))
        listed = self.accounts("--refresh")
        self.assertEqual([limit["used"] for limit in listed["ana"]["limits"]], [10.0, 50.0])
        home = self.store / ".homes" / self.kept("ana")["id"] / ".gemini"
        self.assertTrue((home / OLD).exists())
        self.assertFalse((home / NEW).exists())
        self.assertEqual(self.kept("ana")["auth"]["token"]["access_token"], "ya29.access-ana-2")


class Groups(Rig):
    def setUp(self):
        super().setUp()
        self.set_token(token_for("ana@example.com"))
        self.call("list")
        self.vendor.budgets[team("p")] = {"spend": 1, "max_budget": None}
        self.call("add", "--method", "gateway-key", "--name", "proxy-a", "--group", "proxy", "--field",
                  f"base_url={self.vendor.url}", stdin=team("p") + "\n")

    def test_group_use_switches_to_the_group_and_back(self):
        self.call("group", "use", "proxy")
        self.assertIn(team("p"), (self.home / ".bashrc").read_text())
        self.call("group", "use", "own")
        self.assertNotIn(team("p"), (self.home / ".bashrc").read_text())
        self.assertFalse(self.call("group", "use", "own")["changed"])

    def test_with_rotation_on_it_takes_the_account_with_room(self):
        self.vendor.budgets[team("q")] = {"spend": 1, "max_budget": 9}
        self.call("add", "--method", "gateway-key", "--name", "proxy-b", "--group", "proxy", "--field",
                  f"base_url={self.vendor.url}", stdin=team("q") + "\n")
        self.call("auto", "on", "--group", "proxy")
        self.vendor.budgets[team("p")] = {"spend": 9, "max_budget": 9}
        self.call("list", "--group", "proxy", "--refresh", env=self.later())
        self.assertEqual(self.call("group", "use", "proxy")["message"], "Group proxy is active, on proxy-b.")

    def test_an_empty_group_is_refused(self):
        self.assertEqual(self.call("group", "use", "spare", status=1)["error"]["code"], "empty")


class Envelope(Rig):
    def test_protocol(self):
        answer = self.call("protocol")
        self.assertEqual((answer["versions"], answer["tool"]["harness"]), ([1], "agy"))
        self.assertEqual({method["flow"] for method in answer["methods"]}, {"code", "secret"})

    def test_a_wrong_call_exits_2(self):
        for args in (("list", "extra"), ("--nonsense",), ("use",), ("auto", "maybe")):
            self.assertEqual(self.call(*args, status=2)["error"]["code"], "usage")

    def test_a_person_reads_a_list(self):
        self.set_token(token_for("ana@example.com"))
        done = self.run_switch()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("* ana", done.stdout)


if __name__ == "__main__":
    unittest.main()
