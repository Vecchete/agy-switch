"""agy-switch against the real agy binary, when the test container has it as agy-real (tests/run.sh mounts the one
AGY_REAL names). The sign-in test reaches Google's servers and ends with a cancel: nobody pastes a code."""

from __future__ import annotations

import shutil
import time
import unittest

from support import Rig

REAL = shutil.which("agy-real")


@unittest.skipUnless(REAL, "the real agy is not here (agy-real)")
class RealAgy(Rig):
    def setUp(self):
        super().setUp()
        (self.base / "bin" / "agy").unlink()
        (self.base / "bin" / "agy").symlink_to(REAL)

    def test_the_google_page_agy_prints_is_read(self):
        flow = self.call("login", "start")["flow"]
        end = time.time() + 90
        state = flow
        while time.time() < end and state["state"] in ("starting", "working"):
            time.sleep(0.5)
            state = self.call("login", "state", flow["id"])["flow"]
        self.call("login", "cancel", flow["id"])
        self.assertEqual(state["state"], "enter-code", state)
        self.assertTrue(state["url"].startswith("https://accounts.google.com/o/oauth2/"), state["url"])
        self.assertIsNone(self.token(), "the sign-in never wrote agy's own token file")


if __name__ == "__main__":
    unittest.main()
