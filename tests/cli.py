"""The flywheel command runs the install it sits in, from any directory.

These tests build a small stand-in install: the cli package, the version file, and the two scripts
the command hands work to. Nothing here needs Docker, network access or a real repository, so the
command can be checked on any machine with Python.
"""
from contextlib import closing, redirect_stderr, redirect_stdout
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
MODULES = ("__init__.py", "__main__.py", "main.py", "commands.py", "context.py", "install.py", "status.py")
ECHO = """import json, sys
print(json.dumps(sys.argv[1:]))
"""
RECORD = """import json, os, pathlib, sys
here = pathlib.Path(__file__)
here.with_name("argv.json").write_text(json.dumps(sys.argv[1:]))
here.with_name("env.json").write_text(json.dumps(os.environ.get("GITHUB_TOKEN")))
"""
ENGINE = """#!/bin/sh
exit 0
"""
NODE = """#!/bin/sh
echo v20.19.0
"""


def build_install(destination):
    (destination / "cli").mkdir(parents=True)
    for name in MODULES:
        shutil.copy(ROOT / "cli" / name, destination / "cli" / name)
    shutil.copy(ROOT / "VERSION", destination / "VERSION")
    shutil.copy(ROOT / "flywheel", destination / "flywheel")
    (destination / "flywheel").chmod(0o755)
    (destination / "scripts").mkdir()
    return destination


def write_executable(path, body):
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.install = build_install(self.folder / "install")
        self.home = self.folder / "home"
        self.home.mkdir()
        self.state = self.install / ".flywheel"

    def run_command(self, *arguments, path=None, cwd=None, answers=None):
        environment = dict(os.environ, HOME=str(self.home), PYTHONPATH=str(self.install))
        # The caller's own token must not leak into the install under test, or a test that
        # asserts nothing was set would pass or fail on whatever this shell happens to hold.
        for name in ("GITHUB_TOKEN", "GH_TOKEN"):
            environment.pop(name, None)
        if path is not None:
            environment["PATH"] = str(path)
        return subprocess.run([sys.executable, "-m", "cli", *arguments], cwd=str(cwd or self.install),
                              env=environment, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              input=answers)

    def configure(self, **overrides):
        self.state.mkdir(mode=0o700, exist_ok=True)
        worker = {"repository": "genesis-nexus/flywheel", "revision": "247b5057aa11bb22cc33dd44ee55ff66",
                  "model": "gpt-5.2", "container_engine": "docker", "hermes_image": "image:1",
                  "subscription": {"provider": "chatgpt", "account": "main"}}
        worker.update(overrides)
        (self.state / "hermes-worker.json").write_text(json.dumps(worker), encoding="utf-8")
        (self.state / "hub.json").write_text(json.dumps({"users": [
            {"id": "developer", "role": "editor", "token": "d" * 24},
            {"id": "reviewer", "role": "reviewer", "token": "r" * 24},
        ]}), encoding="utf-8")
        (self.state / "intake-credentials.json").write_text(json.dumps({"github-a-b": {"provider": "github"}}),
                                                            encoding="utf-8")
        publishers = self.home / ".flywheel" / "publishers"
        publishers.mkdir(parents=True, exist_ok=True)
        (publishers / "workspace.json").write_text(json.dumps({"base_branch": "release/2"}), encoding="utf-8")

    def test_version_file_matches_the_cargo_workspace(self):
        cargo = ROOT / "Cargo.toml"
        if not cargo.is_file():
            self.skipTest("an extracted archive carries no Cargo.toml")
        text = cargo.read_text(encoding="utf-8")
        workspace = text.split("[workspace.package]", 1)[1]
        declared = next(line.split("=", 1)[1].strip().strip('"')
                        for line in workspace.splitlines() if line.strip().startswith("version"))
        self.assertEqual((ROOT / "VERSION").read_text(encoding="utf-8").strip(), declared)

    def test_the_archive_ships_the_command(self):
        spec = importlib.util.spec_from_file_location("package_release", ROOT / "scripts" / "package_release.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for path in ("cli", "VERSION", "flywheel", "flywheel.cmd"):
            self.assertIn(path, module.PACKAGE_PATHS)

    def test_bare_command_lists_every_command(self):
        result = self.run_command()
        self.assertEqual(result.returncode, 0, result.stdout)
        for command in ("setup", "start", "status", "doctor", "pause", "resume", "version", "evolve"):
            self.assertIn(command, result.stdout)

    def test_evolve_requires_a_saved_worker_profile(self):
        result = self.run_command("evolve", "run", "missing.json", cwd=self.home)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("flywheel setup", result.stdout)
        self.assertEqual(len(result.stdout.splitlines()), 1)

    def test_version_reports_the_install(self):
        result = self.run_command("version")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("flywheel " + (ROOT / "VERSION").read_text(encoding="utf-8").strip(), result.stdout)
        self.assertIn(str(self.install), result.stdout)

    def test_setup_hands_every_option_to_the_setup_script(self):
        write_executable(self.install / "scripts" / "setup.py", ECHO)
        result = self.run_command("setup", "--repo", "owner/repository", "--check", "--model", "endpoint")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(json.loads(result.stdout), ["--repo", "owner/repository", "--check", "--model", "endpoint"])

    def recorded_setup(self):
        return json.loads((self.install / "scripts" / "argv.json").read_text(encoding="utf-8"))

    def recorded_token(self):
        return json.loads((self.install / "scripts" / "env.json").read_text(encoding="utf-8"))

    def test_setup_without_options_asks_for_a_first_run(self):
        write_executable(self.install / "scripts" / "setup.py", RECORD)
        binaries = self.folder / "bin"
        binaries.mkdir()
        write_executable(binaries / "docker", ENGINE)
        write_executable(binaries / "podman", ENGINE)
        token = "ghp_notechoed0123456789"
        result = self.run_command("setup", path=binaries,
                                  answers=f"owner/repository\n{token}\nchatgpt\ndocker\n")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.recorded_setup(), ["--repo", "owner/repository",
                                                 "--model", "chatgpt", "--engine", "docker"])
        # The token is handed over in the environment, so it is in neither argv nor the process list.
        self.assertNotIn(token, self.recorded_setup())
        self.assertEqual(self.recorded_token(), token)
        self.assertIn("Repository (owner/repository)", result.stdout)
        self.assertIn("Container engine [docker/podman]", result.stdout)
        self.assertNotIn(token, result.stdout)

    def test_setup_questions_fall_back_to_defaults(self):
        write_executable(self.install / "scripts" / "setup.py", RECORD)
        binaries = self.folder / "bin"
        binaries.mkdir()
        write_executable(binaries / "docker", ENGINE)
        result = self.run_command("setup", path=binaries, answers="owner/repository\n\n\n")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.recorded_setup(), ["--repo", "owner/repository", "--model", "chatgpt"])
        self.assertIsNone(self.recorded_token())
        self.assertNotIn("Container engine", result.stdout)

    def test_start_hands_every_option_to_the_launcher(self):
        write_executable(self.install / "scripts" / "dev.py", ECHO)
        result = self.run_command("start", "--local-port", "7501", "--runtime", "hermes")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(json.loads(result.stdout), ["--local-port", "7501", "--runtime", "hermes"])

    def test_a_missing_script_names_the_install(self):
        result = self.run_command("setup")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Extract the archive again", result.stdout)
        # The questions are not asked when there is nothing to hand the answers to.
        self.assertNotIn("Repository (owner/repository)", result.stdout)

    def test_status_describes_a_fresh_install(self):
        result = self.run_command("status", "--json", "--local-port", "7491", "--hub-port", "7492")
        self.assertEqual(result.returncode, 0, result.stdout)
        facts = json.loads(result.stdout)
        self.assertEqual(facts["version"], (ROOT / "VERSION").read_text(encoding="utf-8").strip())
        self.assertFalse(facts["state"]["present"])
        self.assertIsNone(facts["worker"])
        self.assertEqual(facts["runs"], {})
        self.assertFalse(facts["consoles"]["local"]["running"])

    def test_status_reads_a_configured_workspace(self):
        self.configure()
        result = self.run_command("status", "--json", "--local-port", "7491", "--hub-port", "7492")
        facts = json.loads(result.stdout)
        self.assertEqual(facts["worker"]["repository"], "genesis-nexus/flywheel")
        self.assertEqual(len(facts["users"]), 2)
        self.assertEqual(facts["intake"], ["github-a-b"])
        self.assertEqual(len(facts["publishers"]), 1)
        self.assertEqual(facts["base_branch"], "release/2")

    def test_status_prints_the_readable_summary(self):
        self.configure()
        result = self.run_command("status", "--local-port", "7491", "--hub-port", "7492")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("genesis-nexus/flywheel", result.stdout)
        self.assertIn("chatgpt plan", result.stdout)
        self.assertIn("not running", result.stdout)

    def test_links_are_only_printed_when_asked_for(self):
        self.configure()
        quiet = self.run_command("status", "--local-port", "7491", "--hub-port", "7492")
        self.assertNotIn("#token=", quiet.stdout)
        loud = self.run_command("status", "--links", "--local-port", "7491", "--hub-port", "7492")
        self.assertIn("http://127.0.0.1:7491/#token=" + "d" * 24, loud.stdout)
        self.assertIn("http://127.0.0.1:7492/#token=" + "r" * 24, loud.stdout)

    def test_pause_and_resume_flip_the_switch(self):
        paused = self.run_command("pause")
        self.assertEqual(paused.returncode, 0, paused.stdout)
        self.assertTrue((self.state / "PAUSE").is_file())
        facts = json.loads(self.run_command("status", "--json", "--local-port", "7491", "--hub-port", "7492").stdout)
        self.assertTrue(facts["state"]["paused"])
        self.run_command("resume")
        self.assertFalse((self.state / "PAUSE").exists())
        again = self.run_command("resume")
        self.assertIn("already allowed", again.stdout)

    def test_doctor_stops_on_a_missing_container_engine(self):
        empty = self.folder / "empty"
        empty.mkdir()
        result = self.run_command("doctor", "--local-port", "7491", "--hub-port", "7492", path=empty)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("no container engine found", result.stdout)

    @unittest.skipIf(sys.version_info < (3, 12), "doctor fails an older interpreter by design")
    def test_doctor_is_ready_when_everything_is_in_place(self):
        binaries = self.folder / "bin"
        binaries.mkdir()
        write_executable(binaries / "docker", ENGINE)
        write_executable(binaries / "node", NODE)
        write_executable(binaries / "git", ENGINE)
        self.configure()
        result = self.run_command("doctor", "--local-port", "7491", "--hub-port", "7492", path=binaries)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("Ready.", result.stdout)


class EvolveCommandTests(unittest.TestCase):
    def setUp(self):
        from cli import commands

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / "install" / ".flywheel"
        self.state.mkdir(parents=True)
        self.checkout = Path(folder.name) / "checkout"
        self.checkout.mkdir()
        self.profile = {
            "repository": "owner/program", "checkout": str(self.checkout), "revision": "a" * 40,
            "container_engine": "podman", "verifier_image": "worker:stable", "check": "/opt/verify",
            "model": "coder", "subscription": {"accounts": ["coder-a", "coder-b"]},
        }
        (self.state / "hermes-worker.json").write_text(json.dumps(self.profile), encoding="utf-8")
        context = patch.object(commands, "state", return_value=self.state)
        context.start()
        self.addCleanup(context.stop)

    @classmethod
    def setUpClass(cls):
        source_path = patch.object(sys, "path", [str(ROOT), *sys.path])
        source_path.start()
        cls.addClassCleanup(source_path.stop)

    def run_spec(self, *options, **overrides):
        from cli.main import main

        path = self.state.parent / "job.json"
        spec = {
            "repository": self.profile["repository"], "base_revision": self.profile["revision"],
            "program": "example.py", "direction": "maximize", "budget": {"candidates": 2},
            "evaluator": {"image": "example/evaluator@sha256:" + "b" * 64, "command": ["evaluate"],
                          "unit": "utf8_bytes", "timeout_seconds": 2, "repeats": 1},
            "gate": {"command": ["check"], "required": True},
        }
        path.write_text(json.dumps(spec | overrides), encoding="utf-8")
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            code = main(["evolve", "run", str(path), *options])
        return code, output.getvalue()

    def test_evolve_refuses_repository_and_revision_mismatches_before_running(self):
        for field, requested, saved in (("repository", "other/program", self.profile["repository"]),
                                        ("base_revision", "c" * 40, self.profile["revision"])):
            with self.subTest(field=field), patch("evolve.run.run") as run:
                code, output = self.run_spec(**{field: requested})
                self.assertEqual(code, 1, output)
                self.assertIn(field, output)
                self.assertIn(requested, output)
                self.assertIn(saved, output)
                run.assert_not_called()

    def test_evolve_requires_saved_coder_accounts(self):
        self.profile["subscription"] = {"account": "main"}
        (self.state / "hermes-worker.json").write_text(json.dumps(self.profile), encoding="utf-8")
        with patch("evolve.run.run") as run:
            code, output = self.run_spec()
        self.assertEqual(code, 1, output)
        self.assertIn("subscription.accounts", output)
        run.assert_not_called()
        self.assertFalse((self.state / "evolve").exists())

    def test_evolve_runs_and_hands_off_the_logged_winner(self):
        from evolve import log
        from evolve.engine import Outcome
        from evolve.winner import HandOff

        def fake_run(spec, *, base, log_path, profile, paused):
            self.assertEqual(base, self.checkout)
            self.assertEqual(log_path, expected_log)
            self.assertEqual(profile, self.profile)
            self.assertFalse(paused())
            with closing(log.open_job(log_path, spec, evaluator_digest="test-digest", job_id="test-job")) as job:
                ordinal = job.candidate(parent=None, status="accepted", score=12.5,
                                        block_before="", block_after="pass", patch="pass")
                job.finish("budget")
            return Outcome("budget", ordinal, 1, 0, 0, 0, 0.0)

        def fake_hand_off(spec, *, base, job, profile, out_dir):
            self.assertEqual(spec.repository, self.profile["repository"])
            self.assertEqual(spec.base_revision, self.profile["revision"])
            self.assertEqual(base, self.checkout)
            self.assertEqual(job.id, "test-job")
            self.assertEqual(profile, self.profile)
            self.assertEqual(out_dir, expected_out)
            return HandOff(True, None, out_dir / "winner.patch", out_dir / "verify.txt",
                           out_dir / "scores.json", 0, "verifier passed")

        default = self.state / "evolve"
        custom = self.checkout / "custom"
        for options, expected_log, expected_out in (
            ([], default / "jobs.sqlite", default / "test-job"),
            (["--log", str(custom / "log.sqlite"), "--out", str(custom / "out")],
             custom / "log.sqlite", custom / "out"),
        ):
            with self.subTest(options=options), patch("evolve.run.run", side_effect=fake_run) as run, \
                    patch("evolve.winner.hand_off", side_effect=fake_hand_off) as hand_off:
                code, output = self.run_spec(*options)
                self.assertEqual(code, 0, output)
                run.assert_called_once()
                hand_off.assert_called_once()
                self.assertEqual(output.splitlines(), [
                    "Stop reason: budget", "Candidates: 1", "Best: " + "#" + str(1) + " (score: 12.5)",
                    f"Patch: {expected_out / 'winner.patch'}", f"Verification: {expected_out / 'verify.txt'}",
                    f"Scores: {expected_out / 'scores.json'}", "Verifier: verifier passed",
                ])


class InterpreterDiscoveryTests(unittest.TestCase):
    """A newer Python must be found even when `python3` is old, missing, or a stub.

    macOS answers `python3` with an Apple build that can be older than what the user installed,
    or with a stub that exits asking for the command line tools, while the Python they actually
    use is only on PATH as `python3.13` or `python3.15`.
    """

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.install = build_install(self.folder / "install")
        self.home = self.folder / "home"
        self.home.mkdir()
        self.bin = self.folder / "bin"
        self.bin.mkdir()

    def run_shim(self):
        environment = dict(os.environ, HOME=str(self.home), PATH=str(self.bin))
        environment.pop("PYTHONPATH", None)
        environment.pop("FLYWHEEL_PYTHON", None)
        return subprocess.run([str(self.install / "flywheel"), "version"], cwd=str(self.install),
                              env=environment, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    @unittest.skipIf(sys.version_info < (3, 12), "needs a 3.12 interpreter to point at")
    def test_a_versioned_name_alone_is_enough(self):
        os.symlink(sys.executable, self.bin / "python3.13")
        result = self.run_shim()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("flywheel", result.stdout)

    @unittest.skipIf(sys.version_info < (3, 12), "needs a 3.12 interpreter to point at")
    def test_a_broken_python3_does_not_hide_a_working_one(self):
        stub = self.bin / "python3"
        stub.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        stub.chmod(0o755)
        os.symlink(sys.executable, self.bin / "python3.13")
        result = self.run_shim()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("flywheel", result.stdout)

    @unittest.skipIf(sys.version_info < (3, 12), "needs a 3.12 interpreter to point at")
    def test_the_newest_suitable_interpreter_wins(self):
        os.symlink(sys.executable, self.bin / "python3.13")
        os.symlink(sys.executable, self.bin / "python3.12")
        result = self.run_shim()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_an_old_interpreter_is_named_in_the_refusal(self):
        old = self.bin / "python3"
        old.write_text('#!/bin/sh\nif [ "$1" = "-c" ]; then echo "3 10"; exit 0; fi\nexit 1\n', encoding="utf-8")
        old.chmod(0o755)
        result = self.run_shim()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("3.10", result.stdout)
        self.assertIn("3.12 or newer", result.stdout)


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.install = build_install(self.folder / "install")
        self.home = self.folder / "home"
        self.home.mkdir()
        self.bin = self.folder / "bin"

    def run_command(self, *arguments):
        environment = dict(os.environ, HOME=str(self.home), PYTHONPATH=str(self.install))
        return subprocess.run([sys.executable, "-m", "cli", *arguments], cwd=str(self.install),
                              env=environment, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def test_install_writes_a_launcher_that_runs_this_install(self):
        result = self.run_command("install", "--dir", str(self.bin))
        self.assertEqual(result.returncode, 0, result.stdout)
        launcher = self.bin / "flywheel"
        self.assertTrue(launcher.is_file())
        self.assertTrue(os.access(launcher, os.X_OK))
        ran = subprocess.run([str(launcher), "version"], text=True, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, cwd=str(self.home))
        self.assertEqual(ran.returncode, 0, ran.stdout)
        self.assertIn(str(self.install), ran.stdout)

    def test_install_refuses_to_replace_a_launcher_without_force(self):
        self.run_command("install", "--dir", str(self.bin))
        again = self.run_command("install", "--dir", str(self.bin))
        self.assertEqual(again.returncode, 1, again.stdout)
        self.assertIn("--force", again.stdout)


class InstallerTests(unittest.TestCase):
    """The parts of upgrade that do not need GitHub."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT))
        import cli.install as module
        cls.installer = module

    def test_checksum_is_read_for_the_named_asset(self):
        text = "abc123  flywheel-0.2.0-linux-x64.tar.gz\nfff999  other.tar.gz\n"
        self.assertEqual(self.installer.expected_checksum(text, "flywheel-0.2.0-linux-x64.tar.gz"), "abc123")
        with self.assertRaises(self.installer.CommandError):
            self.installer.expected_checksum(text, "missing.tar.gz")

    def test_platform_tag_names_this_machine(self):
        if (sys.platform, os.uname().machine) not in (("darwin", "arm64"), ("darwin", "x86_64"), ("linux", "x86_64")):
            self.skipTest("no published archive for this platform")
        self.assertIn(self.installer.platform_tag(), ("macos-arm64", "macos-x64", "linux-x64"))

    def test_workspace_moves_once(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        old, new = folder / "old", folder / "new"
        (old / ".flywheel").mkdir(parents=True)
        (old / ".flywheel" / "hub.json").write_text("{}", encoding="utf-8")
        new.mkdir()
        moved = self.installer.carry_workspace(old, new)
        self.assertEqual(moved, new / ".flywheel")
        self.assertTrue((new / ".flywheel" / "hub.json").is_file())
        self.assertIsNone(self.installer.carry_workspace(old, new))


if __name__ == "__main__":
    unittest.main(verbosity=2)
