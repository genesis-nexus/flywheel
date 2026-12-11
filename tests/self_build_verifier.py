"""Exercise the image check without building a container or starting a hub."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class SelfBuildVerifierTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.checks = root / "opt/checks"
        (self.checks / "tests").mkdir(parents=True)
        self.check = self.checks / "self-build-check.py"
        shutil.copyfile(ROOT / "runner/images" / self.check.name, self.check)
        self.candidate = root / "candidate"
        (self.candidate / "tests").mkdir(parents=True)

    def run_check(self):
        return subprocess.run([sys.executable, "-IB", str(self.check)], cwd=self.candidate,
                              text=True, capture_output=True, timeout=15)

    def test_fixture_passes_and_regression_fails(self):
        shutil.copyfile(ROOT / "tests/brief_template.py", self.checks / "tests/brief_template.py")
        template = Path(".github/ISSUE_TEMPLATE/flywheel-brief.md")
        good = (ROOT / template).read_text(encoding="utf-8")
        target = self.candidate / template
        target.parent.mkdir(parents=True)
        # A same-named candidate test must neither break a good run nor mask a regression.
        candidate_test = self.candidate / "tests/brief_template.py"
        candidate_test.write_text("raise AssertionError('candidate test was executed')\n", encoding="utf-8")
        target.write_text(good, encoding="utf-8")
        result = self.run_check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("tests/brief_template.py: PASS", result.stdout)
        self.assertIn("Self-build tests: PASS (1/1 files passed)", result.stdout)

        candidate_test.write_text("pass\n", encoding="utf-8")
        target.write_text(good.replace("## Why", "## Motivation"), encoding="utf-8")
        result = self.run_check()
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("tests/brief_template.py: FAIL", result.stdout)
        self.assertIn("Self-build tests: FAIL (0/1 files passed)", result.stdout)
        self.assertIn("test_required_sections", result.stdout)

    def test_all_installed_files_run_from_the_image(self):
        suites = self.checks / "tests"
        (suites / "broken.py").write_text("raise AssertionError('deliberate failure')\n", encoding="utf-8")
        (suites / "working.py").write_text(
            "from pathlib import Path\n"
            "assert Path.cwd() == Path(__file__).resolve().parents[2]\n",
            encoding="utf-8",
        )
        result = self.run_check()
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("tests/broken.py: FAIL", result.stdout)
        self.assertIn("tests/working.py: PASS", result.stdout)
        self.assertIn("Self-build tests: FAIL (1/2 files passed)", result.stdout)

    def test_missing_installed_tests_fail(self):
        result = self.run_check()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no test files installed", result.stdout)


if __name__ == "__main__":
    unittest.main()
