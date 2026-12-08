"""Exercise the installed verifier layout without building an image."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = Path(".github/ISSUE_TEMPLATE/flywheel-brief.md")
SUITES = ("brief_template.py", "build_capacity.py", "build_contract.py",
          "repository_context_benchmark.py", "hermes_coding.py")


class SelfBuildVerifierTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        checks = root / "opt/checks"
        self.installed = checks / "tests"
        self.installed.mkdir(parents=True)
        self.check = checks / "self-build-check.py"
        shutil.copyfile(ROOT / "runner/images" / self.check.name, self.check)
        for name in SUITES:
            shutil.copyfile(ROOT / "tests" / name, self.installed / name)

        self.candidate = root / "candidate"
        self.template = self.candidate / TEMPLATE
        self.template.parent.mkdir(parents=True)
        shutil.copyfile(ROOT / TEMPLATE, self.template)
        for path in ("benchmarks/repository_context", "contracts/build-v1", "infra/fargate",
                     "intake", "runner", "runtime"):
            shutil.copytree(ROOT / path, self.candidate / path,
                            ignore=shutil.ignore_patterns("__pycache__", "images"))
        shutil.copyfile(ROOT / "benchmarks/__init__.py", self.candidate / "benchmarks/__init__.py")

    def verify(self):
        return subprocess.run([sys.executable, "-I", str(self.check)], cwd=self.candidate,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=135)

    def test_good_tree_and_two_failures_with_candidate_test_shadow(self):
        candidate_tests = self.candidate / "tests"
        candidate_tests.mkdir()
        marker = self.candidate / "candidate-test-ran"
        (candidate_tests / "brief_template.py").write_text(
            f"from pathlib import Path\nPath({str(marker)!r}).touch()\n")
        passed = self.verify()
        self.assertEqual(passed.returncode, 0, passed.stdout)
        self.assertIn(b"Self-build tests passed", passed.stdout)
        self.assertIn(b"Ran: " + ", ".join(SUITES).encode(), passed.stdout)
        self.assertFalse(marker.exists())

        # Both assertions fail, and the duplicate headings make the first
        # assertion's traceback long enough to crowd out the second case.
        template = self.template.read_text(encoding="utf-8")
        broken = template.replace("## Why", "## Background", 1) + "\n\n## What to change\nDuplicate.\n" * 80
        self.template.write_text(broken, encoding="utf-8")
        failed = self.verify()
        self.assertNotEqual(failed.returncode, 0, failed.stdout)
        evidence = failed.stdout[:2000]
        self.assertTrue(evidence.startswith(b"Self-build tests failed"), evidence)
        summary, separator, _ = evidence.partition(b"\n\n")
        self.assertTrue(separator, evidence)
        self.assertIn(b"Failed brief_template.py:", summary)
        self.assertIn(b"test_commented_real_name_is_fine", summary)
        self.assertIn(b"test_required_sections", summary)
        self.assertFalse(marker.exists())

    def test_missing_installed_test_fails(self):
        (self.installed / "brief_template.py").unlink()
        result = self.verify()
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(b"missing installed tests: brief_template.py", result.stdout)


if __name__ == "__main__":
    unittest.main()
