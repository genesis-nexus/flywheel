"""Exercise publisher profile preflight against local Git refs."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from urllib.error import URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runner.publisher import publisher_profile, check_pin
from runner.sessions import Conflict


class PublisherPreflight(unittest.TestCase):
    ref = "refs/remotes/origin/main"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.checkout = root / "checkout"
        self.checkout.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("commit", "--allow-empty", "-qm", "pinned")
        self.revision = self.git("rev-parse", "HEAD")
        self.git("commit", "--allow-empty", "-qm", "ahead")
        self.tip = self.git("rev-parse", "HEAD")
        self.coding = dict(checkout=str(self.checkout), repository="acme/example", revision=self.revision)
        (root / "token").write_text("test-token", encoding="utf-8")
        self.profile = root / "publisher.json"
        self.profile.write_text(json.dumps(dict(auth_method="pat", token_file="token", base_branch="main")),
                                encoding="utf-8")

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgsign=false", *args], cwd=self.checkout, text=True).strip()

    def test_matching_remote_tip_passes(self):
        self.git("update-ref", self.ref, self.revision)
        cfg = publisher_profile(self.profile, self.coding)
        self.assertEqual(cfg["base_branch"], "main")
        self.assertNotIn("revision_lag", cfg)
        check_pin(self.coding, cfg)

    def test_behind_remote_tip_warns_and_still_loads(self):
        self.git("update-ref", self.ref, self.tip)
        with self.assertLogs("runner.publisher", level="WARNING") as logs:
            cfg = publisher_profile(self.profile, self.coding)
        self.assertEqual(cfg["revision_lag"]["revision"], self.revision)
        self.assertEqual(cfg["revision_lag"]["tip"], self.tip)
        self.assertTrue(any("behind the tip of main" in line for line in logs.output), logs.output)

    def test_behind_remote_tip_refuses_publication(self):
        self.git("update-ref", self.ref, self.tip)
        cfg = publisher_profile(self.profile, self.coding)
        with self.assertRaises(Conflict) as error:
            check_pin(self.coding, cfg)
        for text in (self.revision, self.tip, "main", "Re-pin the coding profile"):
            self.assertIn(text, str(error.exception))

    def test_missing_remote_ref_does_not_block(self):
        cfg = publisher_profile(self.profile, self.coding)
        self.assertNotIn("revision_lag", cfg)
        check_pin(self.coding, cfg)


class PublisherConnectionMessage(unittest.TestCase):
    """A connection that never completes must name the error and the call, not just "try again"."""

    def test_a_connection_failure_names_the_error_and_the_call(self):
        from runner import publisher
        saved = publisher.GitHub

        class Unreachable(publisher.GitHub):
            def request(self, method, path, body=None, token=None):
                self.last_request = method + " https://api.github.com" + path
                raise URLError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")

        publisher.GitHub = Unreachable
        try:
            with self.assertRaises(ValueError) as caught:
                publisher.discover_publisher("acme/example", {"auth_method": "pat", "pat": "t" * 40}, {})
        finally:
            publisher.GitHub = saved
        message = str(caught.exception)
        self.assertIn("URLError", message)
        self.assertIn("while asking GET https://api.github.com/repos/acme/example", message)
        self.assertIn("proxy", message)


if __name__ == "__main__":
    unittest.main()
