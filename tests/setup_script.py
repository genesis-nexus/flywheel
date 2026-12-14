"""The one-command setup either finishes or stops with one sentence that names the fix.

A stranger unzips an archive with no Python packages, no Rust and no checkout history, so the
script may only use the standard library and the tools already on the machine. These tests use a
stand-in container engine, so they run without Docker or Podman and without network access.
"""
import argparse
import importlib.util
import json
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


def load_setup():
    spec = importlib.util.spec_from_file_location("flywheel_setup", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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

    def test_a_ca_bundle_is_trusted_by_every_client(self):
        module = load_setup()
        bundle = self.root / "corp-root.pem"
        bundle.write_text("-----BEGIN CERTIFICATE-----\n", encoding="ascii")
        saved = {name: os.environ.get(name) for name in module.CA_VARIABLES}
        try:
            module.use_ca_bundle(str(bundle))
            for name in module.CA_VARIABLES:
                self.assertEqual(os.environ.get(name), str(bundle))
        finally:
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

    def test_a_missing_ca_bundle_is_one_sentence(self):
        result = self.setup("--check", "--checkout", str(self.checkout), *self.endpoint(),
                            "--ca-bundle", str(self.root / "absent.pem"))
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("is not a file", result.stdout)
        self.assertIn("--ca-bundle", result.stdout)
        self.assertNotIn("Traceback", result.stdout)

    def test_a_plan_connection_writes_an_offline_worker(self):
        module = load_setup()
        module.STATE = self.root / "state"
        args = argparse.Namespace(model="copilot", endpoint_url=None, api_key=None, model_id=None)
        settings = module.write_profile(args, "docker", self.checkout, "acme/widgets", "a" * 40,
                                        {"provider": "copilot-cli", "owner": "developer"}, "fusion")
        self.assertEqual(settings["network"], "none")
        self.assertEqual(settings["base_url"], "subscription://copilot-cli")
        self.assertNotIn("key_env", settings)
        saved = json.loads((module.STATE / "hermes-worker.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["network"], "none")

    def test_a_model_server_still_gets_its_network(self):
        module = load_setup()
        module.STATE = self.root / "state"
        args = argparse.Namespace(model="endpoint", endpoint_url="https://api.example.com/v1",
                                  api_key="sk-test", model_id="gpt")
        settings = module.write_profile(args, "docker", self.checkout, "acme/widgets", "a" * 40, None, "gpt")
        self.assertEqual(settings["network"], "flywheel-model")

    def test_a_failed_clone_shows_what_git_said(self):
        failing = self.bin / "git"
        failing.write_text("#!/bin/sh\n"
                           "echo \"fatal: Authentication failed for 'https://github.com/acme/widgets.git/'\" >&2\n"
                           "exit 128\n", encoding="utf-8")
        failing.chmod(0o755)
        result = self.setup("--repo", "acme/widgets", "--github-token", "tok", "--no-publish", *self.endpoint())
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("Authentication failed", result.stdout)
        self.assertIn("--checkout", result.stdout)
        self.assertNotIn("Traceback", result.stdout)

    def test_a_folder_left_by_an_interrupted_clone_is_named(self):
        partial = self.home / "flywheel-projects" / "widgets"
        partial.mkdir(parents=True)
        (partial / "README.md").write_text("half a clone", encoding="utf-8")
        result = self.setup("--repo", "acme/widgets", "--github-token", "tok", "--no-publish", *self.endpoint())
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("already exists and is not a git checkout", result.stdout)
        self.assertIn(str(partial), result.stdout)

    def test_a_clone_that_never_finishes_is_stopped(self):
        module = load_setup()
        slow = self.bin / "git"
        slow.write_text("#!/bin/sh\nsleep 30\n", encoding="utf-8")
        slow.chmod(0o755)
        saved = dict(os.environ)
        os.environ["PATH"] = f"{self.bin}:{saved['PATH']}"
        os.environ["HOME"] = str(self.home)
        module.CLONE_TIMEOUT = 1
        try:
            with self.assertRaises(module.SetupError) as caught:
                module.clone_repository("acme/widgets", "tok")
        finally:
            os.environ.clear()
            os.environ.update(saved)
        message = str(caught.exception)
        self.assertIn("did not finish", message)
        self.assertIn("--checkout", message)

    def test_copilot_without_the_cli_is_one_sentence(self):
        result = self.setup("--check", "--checkout", str(self.checkout), "--model", "copilot",
                            path=f"{self.bin}:/usr/bin:/bin")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("Install GitHub Copilot CLI with npm install -g @github/copilot", result.stdout)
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


@unittest.skipIf(sys.version_info < (3, 12), "the setup command needs Python 3.12")
class CopilotModelTests(unittest.TestCase):
    def test_the_model_is_the_one_the_bridge_reports(self):
        setup = load_setup()
        lines = ["Copilot CLI connected \u00b7 gpt-5.3-codex", "ready"]
        self.assertEqual(setup.connected_model(lines), "gpt-5.3-codex")
        self.assertEqual(setup.connected_model(["Run copilot login, then start Flywheel again with --copilot-cli."]), "")

    def test_the_offered_list_comes_from_either_sentence_copilot_prints(self):
        setup = load_setup()
        self.assertEqual(setup.offered_models(["Pass --copilot-cli MODEL. Available models: auto, fusion"]),
                         ["auto", "fusion"])
        self.assertEqual(setup.offered_models(["The selected model is unavailable. Choose one of: auto, Fusion, claude-opus-5.5"]),
                         ["auto", "Fusion", "claude-opus-5.5"])
        self.assertEqual(setup.offered_models(["ready"]), [])

    def test_a_model_name_is_matched_without_case(self):
        setup = load_setup()
        self.assertEqual(setup.pick_model(["auto", "Fusion", "claude-opus-5.5"], "fusion"), "Fusion")
        self.assertEqual(setup.pick_model(["auto", "Fusion"], "FUSION"), "Fusion")

    def test_a_name_the_account_lacks_stops_with_copilots_own_list(self):
        setup = load_setup()
        with self.assertRaises(setup.SetupError) as caught:
            setup.pick_model(["auto", "fusion"], "gpt-9")
        self.assertIn("does not offer gpt-9", str(caught.exception))
        self.assertIn("auto, fusion", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
