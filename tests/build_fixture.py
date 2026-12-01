"""Exercise the complete offline FW03 fixture with the system Git and Python."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/repository-builds"
sys.path[:0] = [str(FIXTURES), str(ROOT)]
from fixture import HostedGit, ProviderUsage, create_repository, git, jira_pages, jira_profile
from intake.providers import jira


class BuildFixtureTests(unittest.TestCase):
    def test_jira_duplicate_and_revision_through_intake(self):
        profile = jira_profile()
        items = []
        for page in jira_pages():
            rows = list(jira(profile["connection"], profile["selection"], "fixture",
                             lambda *args: page))
            self.assertEqual(len(rows), 1)
            items.extend(rows)
        first, duplicate, changed = items
        self.assertEqual(first, duplicate)
        self.assertEqual(first["key"], changed["key"])
        self.assertNotEqual(first["revision"], changed["revision"])
        self.assertNotEqual(first["body"], changed["body"])
        self.assertTrue(all(i["ready"] and i["valid"] for i in items))
        self.assertEqual(len(set(profile["repository_users"])), 2)
        self.assertNotIn(profile["assigned_reviewer"], profile["repository_users"])

    def test_fixed_git_history_and_identical_regression(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp) / "source"
            ids = create_repository(repo)
            self.assertEqual(ids, create_repository(Path(temp) / "replica"))
            self.assertEqual(ids["base_sha"], "82b9b359447ae91fcb87c8f6ea19080f2dffb2bc")
            self.assertEqual(ids["fixed_sha"], "6aec65b70b0013597aea29deb55eb27bc9896e7e")
            self.assertEqual(git(repo, "rev-parse", "HEAD"), ids["base_sha"])
            self.assertEqual(git(repo, "diff", "--name-only", ids["base_sha"], ids["fixed_sha"]), "business_days.py")
            for name, expected_exit in (("base_sha", 1), ("fixed_sha", 0)):
                tree = Path(temp) / name
                git(repo, "worktree", "add", "--detach", str(tree), ids[name])
                git(tree, "apply", str(FIXTURES / "regression.patch"))
                result = subprocess.run([sys.executable, "-E", "-s", "-B", "test_weekend.py"],
                                        cwd=tree, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, expected_exit, result.stderr)
                self.assertIn("Ran 1 test", result.stderr)
                if expected_exit:
                    self.assertIn("AssertionError: 2 != 1 : Weekend days are excluded", result.stderr)
                else:
                    self.assertIn("OK", result.stderr)
            with self.assertRaisesRegex(ValueError, "empty"):
                create_repository(repo)

    def test_lost_responses_and_conflicting_head(self):
        base, fixed, other = "a" * 40, "b" * 40, "c" * 40
        repo = "fixture/calendar"
        branch = "refs/heads/flywheel/op-17-r1"
        host = HostedGit(base, drop_once=["branch_push", "draft_pr"])
        with self.assertRaisesRegex(TimeoutError, "branch_push"):
            host.push(repo, branch, None, fixed)
        self.assertEqual(host.observe_branch(repo, branch), fixed)
        self.assertEqual(host.push(repo, branch, None, fixed)["status"], "confirmed")
        self.assertEqual(host.pushes, 1)
        pr = (repo, "op-17-r1", "refs/heads/main", base, branch, fixed)
        self.assertIsNone(host.lookup_pr(*pr))
        with self.assertRaisesRegex(TimeoutError, "draft_pr"):
            host.create_draft(*pr)
        observed = host.lookup_pr(*pr)
        self.assertTrue(observed["draft"])
        self.assertEqual(observed["number"], 1)
        self.assertEqual(host.create_draft(*pr), observed)
        self.assertEqual(len(host.pulls), 1)
        self.assertEqual(host.lookup_pr(repo, "foreign", *pr[2:])["status"], "conflict")
        host.inject_conflicting_head(branch, other)
        self.assertEqual(host.lookup_pr(*pr)["status"], "conflict")
        self.assertEqual(host.push(repo, branch, None, fixed)["status"], "conflict")
        self.assertEqual(host.observe_branch(repo, branch), other)
        self.assertEqual(host.pushes, 1)
        with self.assertRaisesRegex(ValueError, "repository"):
            host.observe_branch("fixture/other", branch)

    def test_delayed_receipts_and_usage(self):
        host = HostedGit("base", delay=["branch_push", "draft_pr"])
        repo, ref = host.repository, "refs/heads/flywheel/op"
        self.assertIsNone(host.push(repo, ref, None, "head"))
        self.assertIsNone(host.create_draft(repo, "op", "refs/heads/main", "base", ref, "head"))
        self.assertEqual([r["effect"] for r in host.release()], ["branch_push", "draft_pr"])
        self.assertEqual(host.release(), [])
        usage = ProviderUsage("op", total_cents=17)
        self.assertIsNone(usage.lookup("op"))
        usage.available = True
        observed = usage.lookup("op")
        self.assertEqual(observed["total_cents"], 17)
        self.assertEqual(usage.lookup("op"), observed)
        self.assertIsNone(usage.lookup("another-operation"))


if __name__ == "__main__":
    unittest.main()
