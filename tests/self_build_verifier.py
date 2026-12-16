"""The self-build verifier check, run on fixture trees. Builds no image."""
from pathlib import Path
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "runner/images/self-build-check.py"
DOCKERFILE = ROOT / "runner/images/self-build-verifier.Dockerfile"

PRELUDE = """\
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pkg.value import VALUE
"""
GOOD = PRELUDE + """
class Good(unittest.TestCase):
    def test_value(self):
        self.assertEqual(VALUE, 2)
    def test_type(self):
        self.assertIsInstance(VALUE, int)

if __name__ == "__main__":
    unittest.main()
"""
# Two failures behind a lot of output: both names must survive the runner's 2000-byte cut.
BROKEN = PRELUDE + """
class Broken(unittest.TestCase):
    def test_first_deliberately_broken(self):
        print("noise " * 400)
        self.assertEqual(VALUE, 3, "x" * 600)
    def test_second_deliberately_broken(self):
        raise RuntimeError("y" * 600)
    def test_still_fine(self):
        self.assertEqual(VALUE, 2)

if __name__ == "__main__":
    unittest.main()
"""

BRIEF = "# Brief\n\n## Files in scope\n\n- docs/a.md\n"
PATCH_OK = "diff --git a/docs/a.md b/docs/a.md\n--- a/docs/a.md\n+++ b/docs/a.md\n@@ -1 +1,2 @@\n x\n+See PR #5\n"


def load_check():
    spec = importlib.util.spec_from_file_location("self_build_check", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SelfBuildCheck(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        # Image layout: /opt/checks/self-build-check.py and /opt/checks/tests/.
        self.checks = self.root / "opt/checks"
        (self.checks / "tests").mkdir(parents=True)
        shutil.copy2(SCRIPT, self.checks / "self-build-check.py")
        (self.checks / "checks").mkdir()
        for name in ("docs_refs.py", "scope_diff.py"):
            shutil.copy2(ROOT / "runner/checks" / name, self.checks / "checks" / name)
        # The runner mounts the candidate patch and the brief read-only at /inputs.
        self.inputs = self.root / "inputs"
        self.inputs.mkdir()
        self.set_inputs(PATCH_OK, BRIEF)
        (self.checks / "tests/good_check.py").write_text(GOOD)
        (self.checks / "tests/broken_check.py").write_text(BROKEN)
        self.candidate = self.candidate_tree(value=2)

    def set_inputs(self, patch, brief):
        (self.inputs / "candidate.patch").write_text(patch)
        (self.inputs / "issue.md").write_text(brief)

    def candidate_tree(self, value, name="candidate"):
        tree = self.root / name
        (tree / "pkg").mkdir(parents=True)
        (tree / "pkg/__init__.py").write_text("")
        (tree / "pkg/value.py").write_text(f"VALUE = {value}\n")
        # A candidate's own tests are never run: the pinned copy replaces them.
        (tree / "tests").mkdir()
        (tree / "tests/good_check.py").write_text("import sys\nprint('candidate test ran')\nsys.exit(0)\n")
        return tree

    def check(self, *names, cwd=None, script=None):
        done = subprocess.run([sys.executable, "-I", str(script or self.checks / "self-build-check.py"), *names],
                              cwd=cwd or self.candidate, capture_output=True, text=True, timeout=120,
                              env={**os.environ, "FLYWHEEL_VERIFY_INPUTS": str(self.inputs)})
        self.assertEqual(done.stderr, "")
        return done.returncode, done.stdout

    def test_good_tree_passes_and_lists_test_files(self):
        rc, out = self.check("good_check.py")
        self.assertEqual(rc, 0, out)
        self.assertTrue(out.startswith("Self-build check passed: 1 of 1 test files passed, 2 tests"), out)
        self.assertIn("Ran: good_check.py ok (2)", out)
        self.assertNotIn("candidate test ran", out)
        self.assertLessEqual(len(out.encode()), 2000)

    def test_broken_test_fails_with_every_failing_name_up_front(self):
        rc, out = self.check("good_check.py", "broken_check.py")
        self.assertEqual(rc, 1, out)
        first, failing, ran = out.splitlines()[:3]
        self.assertEqual(first, "Self-build check FAILED: 1 of 2 test files passed, 5 tests, 2 failing")
        self.assertIn("broken_check.py: Broken.test_first_deliberately_broken", failing)
        self.assertIn("broken_check.py: Broken.test_second_deliberately_broken", failing)
        self.assertNotIn("test_still_fine", failing)
        self.assertEqual(ran, "Ran: good_check.py ok (2), broken_check.py FAILED (3)")
        self.assertIn("AssertionError", out)
        self.assertIn("RuntimeError", out)
        self.assertLessEqual(len(out.encode()), 2000)
        # The runner keeps 2000 bytes; both names are inside them.
        kept = out.encode()[:2000].decode("utf-8", "ignore")
        self.assertIn("test_second_deliberately_broken", kept)

    def test_pinned_tests_run_against_candidate_source(self):
        bad = self.candidate_tree(value=7, name="bad")
        rc, out = self.check("good_check.py", cwd=bad)
        self.assertEqual(rc, 1, out)
        self.assertIn("good_check.py: Good.test_value", out)
        self.assertIn("7 != 2", out)
        self.assertNotIn("candidate test ran", out)
        # The candidate tree itself is left untouched.
        self.assertEqual((bad / "tests/good_check.py").read_text().count("candidate test ran"), 1)
        self.assertEqual(sorted(p.name for p in bad.rglob("__pycache__")), [])

    def test_crash_is_a_failure_and_missing_file_an_error(self):
        (self.checks / "tests/crash_check.py").write_text("import sys\nprint('boom')\nsys.exit(3)\n")
        rc, out = self.check("crash_check.py")
        self.assertEqual(rc, 1, out)
        self.assertIn("Failing: crash_check.py (exit 3)", out)
        (self.checks / "tests/missing_check.py").unlink(missing_ok=True)
        rc, out = self.check("missing_check.py")
        self.assertEqual(rc, 2, out)
        self.assertIn("missing_check.py", out)

    def test_refuses_to_run_from_the_candidate_tree(self):
        inside = self.candidate / "opt/checks"
        shutil.copytree(self.checks, inside)
        rc, out = self.check("good_check.py", script=inside / "self-build-check.py")
        self.assertEqual(rc, 2, out)
        self.assertIn("not from the candidate tree", out)

    def test_patch_checks_print_tables_and_pass(self):
        rc, out = self.check("good_check.py")
        self.assertEqual(rc, 0, out)
        self.assertIn("Checks: docs_refs ok, scope_diff ok", out)
        self.assertIn("| #5 | docs/a.md | unverified |", out)

    def test_out_of_scope_patch_fails_with_name_up_front(self):
        self.set_inputs(PATCH_OK.replace("docs/a.md", "docs/b.md"), BRIEF)
        rc, out = self.check("good_check.py")
        self.assertEqual(rc, 1, out)
        first, failing = out.splitlines()[:2]
        self.assertEqual(first, "Self-build check FAILED: 1 of 1 test files passed, 2 tests, 1 failing")
        self.assertIn("scope_diff: Out of scope: 'docs/b.md'", failing)
        self.assertIn("Checks: docs_refs ok, scope_diff FAILED", out)

    def test_mismatched_doc_link_fails(self):
        self.set_inputs(PATCH_OK.replace("See PR #5", "[#5](https://github.com/o/r/pull/6)"), BRIEF)
        rc, out = self.check("good_check.py")
        self.assertEqual(rc, 1, out)
        self.assertIn("docs_refs: docs/a.md: link text #5 does not match URL #6", out)
        self.assertIn("scope_diff ok", out)

    def test_missing_patch_is_an_error(self):
        (self.inputs / "candidate.patch").unlink()
        rc, out = self.check("good_check.py")
        self.assertEqual(rc, 2, out)

    def test_suite_and_image_recipe(self):
        check = load_check()
        self.assertTrue(check.SUITE)
        for name in check.SUITE:
            self.assertTrue((ROOT / "tests" / name).is_file(), name)
        self.assertNotIn("self_build_verifier.py", check.SUITE)
        recipe = DOCKERFILE.read_text()
        self.assertRegex(recipe, r"(?m)^FROM python:3\.12-slim-bookworm$")
        self.assertIn("COPY tests/ /opt/checks/tests/", recipe)
        self.assertIn("COPY runner/checks/docs_refs.py runner/checks/scope_diff.py /opt/checks/checks/", recipe)
        self.assertIn("COPY runner/images/self-build-check.py /opt/checks/self-build-check.py", recipe)
        self.assertTrue(SCRIPT.read_text().startswith("#!"))
        self.assertTrue(re.search(r"\"check\": \"/opt/checks/self-build-check\.py\"",
                                  (ROOT / "docs/Self-Build.md").read_text()))


class KillTree(unittest.TestCase):
    """The leftover-process stop: SIGKILL to the group on POSIX, kill() on Windows. Both branches run on any host."""

    def test_posix_kills_the_group(self):
        check = load_check()
        proc = unittest.mock.Mock(pid=4321)
        with unittest.mock.patch.object(check, "POSIX", True), \
                unittest.mock.patch.object(check.os, "killpg", create=True) as killpg:
            check.kill_tree(proc)
        killpg.assert_called_once_with(4321, check.signal.SIGKILL)
        proc.kill.assert_not_called()

    def test_windows_kills_the_process_without_sigkill(self):
        check = load_check()
        proc = unittest.mock.Mock(pid=4321)
        with unittest.mock.patch.object(check, "POSIX", False), \
                unittest.mock.patch.object(check.os, "killpg", create=True) as killpg, \
                unittest.mock.patch.object(check, "signal", unittest.mock.Mock(spec=[])):
            check.kill_tree(proc)
        proc.kill.assert_called_once_with()
        killpg.assert_not_called()


if __name__ == "__main__":
    unittest.main()
