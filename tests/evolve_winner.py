"""Offline hand-off checks; run with python3 tests/evolve_winner.py."""

from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evolve import log, winner
from evolve.spec import Evaluator, Gate, Spec
from runner.checks import rubric
from runner.hermes_coding import VERIFY, VERIFY_PATCH


SEED = "# prefix\n# EVOLVE-BLOCK-START\nvalue = 'seed'\n# EVOLVE-BLOCK-END\n# suffix\n"
WINNER = SEED.replace("'seed'", "'café'")
PROGRAM = "src/my program.py"


class WinnerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.base = self.root / "base"
        self.base.mkdir()
        self.git("init", "-q", "--object-format=sha1", "--template=")
        (self.base / PROGRAM).parent.mkdir()
        (self.base / PROGRAM).write_bytes(SEED.encode())
        (self.base / "notes.txt").write_bytes(b"pinned notes\n")
        self.git("add", "-A")
        self.commit("base")
        self.revision = self.git("rev-parse", "HEAD").decode().strip()
        self.tree = self.git("rev-parse", "HEAD^{tree}").decode().strip()
        self.spec = Spec(
            "owner/repo", self.revision, PROGRAM,
            Evaluator("example/evaluator@sha256:" + "a" * 64, ["unused"], "utf8_bytes", 10, 1),
            Gate(["must-not-run-at-handoff"], True), "maximize", {"candidates": 4},
        )
        self.log_path = self.root / "jobs.sqlite"
        self.job = log.open_job(self.log_path, self.spec, evaluator_digest="b" * 64)
        self.addCleanup(self.job.close)
        self.profile = {"container_engine": "podman", "verifier_image": "local-verifier:fixed",
                        "verification": "custom", "check": "/opt/checks/self-build-check.py"}
        self.verify_args = ["-c", VERIFY, "verify", self.tree, self.profile["check"]]
        self.out = self.root / "out"
        self.calls = []
        self.inspect_status = self.verify_status = 0
        self.output = b"All checks passed\nDetails\n"
        stub = patch.object(winner, "_run_container", side_effect=self.container)
        stub.start()
        self.addCleanup(stub.stop)

    def git(self, *args, repo=None):
        return subprocess.check_output(["git", "-C", str(repo or self.base), *args])

    def commit(self, message):
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
                 "commit", "-qm", message)

    def container(self, command, *, stdout, stderr, timeout):
        self.calls.append(command)
        if command[1:3] == ["image", "inspect"]:
            return subprocess.CompletedProcess(command, self.inspect_status)
        self.assertEqual(command[:4], ["podman", "run", "--rm", "--name"])
        volume = command.index("--volume")
        self.assertEqual(command[5:volume], [
            "--network", "none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--pids-limit=128", "--memory=1g", "--cpus=2", "--tmpfs", "/tmp:rw,size=512m,mode=1777",
            "--user", "65532:65532", "--env", "HOME=/tmp", "--log-driver=none", "--pull=never",
        ])
        mount, *args = command[volume + 1:]
        self.assertTrue(mount.endswith(":/inputs:ro"))
        self.assertEqual(args, ["--entrypoint", "sh", self.profile["verifier_image"], *self.verify_args])
        inputs = Path(mount.removesuffix(":/inputs:ro"))
        self.assertEqual(inputs.stat().st_mode & 0o777, 0o555)
        self.assertEqual((inputs / "base.pack").read_bytes()[:4], b"PACK")
        self.assertEqual((inputs / "candidate.patch").read_bytes(), (self.out / "winner.patch").read_bytes())
        brief = (inputs / "issue.md").read_text(encoding="utf-8")
        for value in (self.spec.repository, self.revision, PROGRAM):
            self.assertIn(value, brief)
        self.assertEqual(rubric.scope_paths(brief), {PROGRAM})
        self.assertEqual(stderr, subprocess.STDOUT)
        stdout.write(self.output)
        return subprocess.CompletedProcess(command, self.verify_status)

    def candidate(self, program, score, parent=None, status="accepted"):
        return self.job.candidate(parent=parent, status=status, score=score, patch=program,
                                  block_before="", block_after=program.splitlines(keepends=True)[2])

    def hand_off(self):
        self.job.finish("budget")
        return winner.hand_off(self.spec, base=self.base, job=self.job, profile=self.profile, out_dir=self.out)

    def test_best_row_becomes_applicable_patch_against_pinned_tree(self):
        self.candidate(SEED, 1)
        self.assertEqual(self.candidate(WINNER, 2, parent=1), 2)
        self.candidate(SEED.replace("seed", "failed"), 9, parent=2, status="gate_failed")
        self.candidate(SEED.replace("seed", "worse"), 0, parent=2)
        self.assertEqual(self.job.best()["ordinal"], 2)
        clean = self.root / "clean"
        self.git("worktree", "add", "--detach", str(clean), self.revision)
        (self.base / PROGRAM).write_bytes(b"new head program\n")
        self.git("add", "-A")
        self.commit("move head")
        (self.base / "notes.txt").write_bytes(b"dirty worktree\n")

        # Neither the source nor the reconstruction should inherit Git's index or repo overrides.
        with patch.dict(os.environ, GIT_DIR=str(self.root / "missing.git"),
                        GIT_INDEX_FILE=str(self.root / "foreign.index")):
            result = self.hand_off()
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.verifier_exit, 0)
        self.assertEqual(result.first_line, "All checks passed")
        self.assertEqual(result.verify_path.read_bytes(), b"Independent check\n" + self.output)
        self.git("apply", "--check", str(result.patch_path), repo=clean)
        self.git("apply", str(result.patch_path), repo=clean)
        self.assertEqual(self.git("diff", "--name-only", repo=clean).decode().splitlines(), [PROGRAM])
        self.assertEqual((clean / PROGRAM).read_bytes(), WINNER.encode())
        scores = json.loads(result.scores_path.read_bytes())
        self.assertEqual(scores["job"], log.read_jobs(self.log_path)[0])
        self.assertEqual(scores["candidates"], self.job.rows())
        self.assertTrue(scores["rubric"]["passed"])
        self.assertEqual(scores["verifier_exit"], 0)

    def test_patch_verification_needs_no_check_path(self):
        self.candidate(WINNER, 1)
        del self.profile["check"]
        self.profile["verification"] = "patch"
        self.verify_args = ["-c", VERIFY_PATCH, "verify", self.tree]
        result = self.hand_off()
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.verifier_exit, 0)
        self.assertEqual(result.verify_path.read_bytes(), b"Independent patch check\n" + self.output)

    def test_custom_verification_without_check_starts_no_container(self):
        self.candidate(WINNER, 1)
        del self.profile["check"]
        result = self.hand_off()
        self.assertFalse(result.ok)
        self.assertIn("verification", result.reason)
        self.assertIn("'check'", result.reason)
        self.assertEqual(self.calls, [])

    def test_explicit_patch_column_supplies_exact_program(self):
        self.candidate(SEED, 1)
        row = dict(self.job.best(), patch=WINNER.rstrip("\n"))
        with patch.object(self.job, "best", return_value=row):
            result = self.hand_off()
        self.assertTrue(result.ok, result.reason)
        self.git("apply", str(result.patch_path))
        self.assertEqual((self.base / PROGRAM).read_bytes(), row["patch"].encode())

    def test_refuses_oversized_patch_with_measured_size(self):
        self.candidate(SEED.replace("seed", "x" * 30_000), 1)
        result = self.hand_off()
        self.assertFalse(result.ok)
        self.assertRegex(result.reason, r"Patch is 30,\d{3} bytes; limit is under 24,000 bytes")
        self.assertIsNone(result.patch_path)
        self.assertFalse((self.out / "winner.patch").exists())
        self.assertEqual(self.calls, [])

    def test_nonzero_status_retains_first_bytes_and_reports_tail(self):
        self.candidate(WINNER, 1)
        self.verify_status = 1
        self.output = b"Check failed\n" + "é".encode() * 2000 + b"\nlast diagnostic\n"
        result = self.hand_off()
        self.assertFalse(result.ok)
        self.assertEqual(result.verifier_exit, 1)
        self.assertEqual(result.first_line, "Check failed")
        self.assertIn("exit", result.reason)
        self.assertIn("last diagnostic", result.reason)
        self.assertEqual(result.verify_path.read_bytes(), b"Independent check\n" + self.output[:2000])

    def test_missing_image_never_starts_container(self):
        self.candidate(WINNER, 1)
        self.inspect_status = 1
        result = self.hand_off()
        image = self.profile["verifier_image"]
        self.assertFalse(result.ok)
        self.assertIn(image, result.reason)
        self.assertIsNone(result.verifier_exit)
        self.assertEqual(self.calls, [["podman", "image", "inspect", image]])

    def test_rubric_failure_is_the_reason_even_if_verifier_fails(self):
        self.candidate(WINNER, 1)
        (self.base / "notes.txt").write_bytes(b"outside scope\n")
        self.git("add", "notes.txt")
        outside = self.git("diff", "--cached", "--binary", "--full-index", self.revision, "--")
        reconstruct = winner._reconstruct_patch

        def with_outside_change(*args):
            tree, candidate = reconstruct(*args)
            return tree, candidate + outside

        self.verify_status = 1
        with patch.object(winner, "_reconstruct_patch", side_effect=with_outside_change):
            result = self.hand_off()
        self.assertFalse(result.ok)
        self.assertEqual(result.verifier_exit, 1)
        self.assertEqual(result.reason, 'Outside Files in scope: "notes.txt".')
        self.assertFalse(json.loads(result.scores_path.read_bytes())["rubric"]["passed"])

    def test_legacy_row_must_recover_the_scored_bytes(self):
        self.candidate(WINNER, 1)
        row = dict(self.job.best(), block_after="value = 'unscored'\n")
        with patch.object(self.job, "best", return_value=row):
            result = self.hand_off()
        self.assertFalse(result.ok)
        self.assertIn("exact scored program", result.reason)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
