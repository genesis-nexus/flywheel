"""The one-command setup either finishes or stops with one sentence that names the fix.

A stranger unzips an archive with no Python packages, no Rust and no checkout history, so the
script may only use the standard library and the tools already on the machine. These tests use a
stand-in container engine, so they run without Docker or Podman and without network access.
"""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "setup.py"
IGNORE = shutil.ignore_patterns(".git", "target", ".flywheel", "node_modules", "__pycache__", "dist")
ENGINE = """#!/bin/sh
state="$(dirname "$0")/pulled"
case "$1" in
  info) exit 0 ;;
  pull) touch "$state"; exit 0 ;;
  image) [ "$2" = "inspect" ] && { [ -f "$state" ] && exit 0 || exit 1; } ;;
  network) [ "$2" = "inspect" ] && exit 1; exit 0 ;;
esac
exit 0
"""


@unittest.skipIf(sys.version_info < (3, 12), "the setup command needs Python 3.12")
class SetupScriptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.checkout = self.root / "widgets"
        self.checkout.mkdir()
        self.git("init", "-q")
        self.git("-c", "user.email=setup@example.com", "-c", "user.name=Setup", "commit", "-q",
                 "--allow-empty", "-m", "init")
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.engine = self.bin / "docker"
        self.engine.write_text(ENGINE, encoding="utf-8")
        self.engine.chmod(0o755)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.checkout), *args], check=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True).stdout.strip()

    def setup(self, *args, script=SCRIPT, path=None):
        env = dict(os.environ, HOME=str(self.home), PATH=path or f"{self.bin}:{os.environ['PATH']}")
        return subprocess.run([sys.executable, str(script), *args], cwd=script.parent.parent, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=180)

    def endpoint(self):
        return ("--model", "endpoint", "--endpoint-url", "https://api.example.com/v1", "--api-key", "sk-test")

    def test_check_names_every_step_and_changes_nothing(self):
        result = self.setup("--check", "--checkout", str(self.checkout), "--repository", "acme/widgets",
                            *self.endpoint())
        self.assertEqual(result.returncode, 0, result.stdout)
        for step in range(1, 8):
            self.assertIn(f"{step}/7", result.stdout)
        self.assertIn("Drop --check to apply them", result.stdout)
        self.assertFalse((ROOT / ".flywheel" / "hermes-worker.json").exists() and
                         "worker saved" in result.stdout)

    def test_a_missing_container_engine_is_one_sentence(self):
        result = self.setup("--check", "--checkout", str(self.checkout), *self.endpoint(),
                            path="/usr/bin:/bin")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("Install Docker or Podman and start it", result.stdout)
        self.assertNotIn("Traceback", result.stdout)

    def test_a_missing_checkout_is_one_sentence(self):
        result = self.setup("--check", *self.endpoint())
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("Pass --repo owner/repository and Flywheel clones it", result.stdout)
        self.assertNotIn("Traceback", result.stdout)

    def test_check_reports_a_clone_without_making_one(self):
        result = self.setup("--check", "--repo", "acme/widgets", *self.endpoint())
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("would clone acme/widgets", result.stdout)
        self.assertFalse((self.home / "flywheel-projects").exists())

    def test_the_worker_is_written_pinned_to_the_checkout_commit(self):
        copy = self.root / "flywheel"
        shutil.copytree(ROOT, copy, ignore=IGNORE)
        result = self.setup("--checkout", str(self.checkout), "--repository", "acme/widgets",
                            "--no-publish", "--configure-only", *self.endpoint(), script=copy / "scripts" / "setup.py")
        self.assertEqual(result.returncode, 0, result.stdout)
        profile = copy / ".flywheel" / "hermes-worker.json"
        self.assertTrue(profile.is_file(), result.stdout)
        self.assertEqual(profile.stat().st_mode & 0o777, 0o600)
        saved = profile.read_text(encoding="utf-8")
        self.assertIn(self.git("rev-parse", "HEAD"), saved)
        self.assertIn("acme/widgets", saved)
        self.assertNotIn("sk-test", result.stdout)


if __name__ == "__main__":
    unittest.main()
