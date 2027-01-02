"""Offline hand-off checks; run with python3 tests/evolve_winner.py."""

from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from dataclasses import replace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evolve import log, winner
from evolve.engine import editable
from evolve.evaluator import Evaluation, EvaluationError
from evolve.spec import Confirm, Evaluator, Gate, Spec
from runner.checks import rubric
from runner.hermes_coding import VERIFY, VERIFY_PATCH


SEED = (
    "# prefix\n# EVOLVE-BLOCK-START\nvalue = 'seed'\n# EVOLVE-BLOCK-END\n"
    "# gap\n# EVOLVE-BLOCK-START\nother = 0\n# EVOLVE-BLOCK-END\n# suffix"
)
WINNER = SEED.replace("'seed'", "'café'").replace("other = 0", "other = 1")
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
            "--pids-limit=128", "--memory=1g", "--cpus=2", "--tmpfs", "/tmp:rw,exec,size=512m,mode=1777",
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

    def candidate(self, program, score, parent=None, status="accepted", *, found=None):
        before = self.job.rows()[parent - 1]["block_after"] if parent is not None else ""
        return self.job.candidate(parent=parent, status=status, score=score, patch=program,
                                  block_before=before, block_after=editable(program),
                                  cases=[{"id": case_id, "found": count, "tokens": 100}
                                         for case_id, count in (found or {}).items()])

    def scored_winner(self, program=WINNER, *, found=None):
        # c25 has five labels, c04 has four, and c01 has two.
        before = {"c25": 2, "c04": 0, "c01": 2}
        after = {"c01": 2, "c04": 4, "c25": 1} if found is None else found
        self.candidate(SEED, sum(before.values()), found=before)
        return self.candidate(program, sum(after.values()), parent=1, found=after)

    def hand_off(self):
        self.job.finish("budget")
        return winner.hand_off(self.spec, base=self.base, job=self.job, profile=self.profile, out_dir=self.out)

    def test_best_row_becomes_applicable_patch_against_pinned_tree(self):
        self.assertEqual(self.scored_winner(), 2)
        self.candidate(SEED.replace("seed", "failed"), 12, parent=2, status="gate_failed")
        self.candidate(SEED.replace("seed", "worse"), 0, parent=2)
        self.assertEqual(self.job.best()["ordinal"], 2)
        clean = self.root / "clean"
        self.git("worktree", "add", "--detach", str(clean), self.revision)
        (self.base / PROGRAM).write_bytes(b"new head program\n")
        self.git("add", "-A")
        self.commit("move head")
        (self.base / "notes.txt").write_bytes(b"dirty worktree\n")

        # Neither the source nor the reconstruction should inherit Git's index or repo overrides.
        with patch.dict(
            os.environ, GIT_DIR=str(self.root / "missing.git"),
            GIT_INDEX_FILE=str(self.root / "foreign.index"),
        ):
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
        self.assertEqual(scores["case_deltas"], {
            "c01": {"before": 2, "after": 2, "delta": 0},
            "c04": {"before": 0, "after": 4, "delta": 4},
            "c25": {"before": 2, "after": 1, "delta": -1},
        })

    def refused_before_patch(self):
        with patch.object(winner, "_reconstruct_patch") as reconstruct:
            result = self.hand_off()
        reconstruct.assert_not_called()
        self.assertEqual(self.calls, [])
        self.assertFalse(result.ok)
        self.assertIsNone(result.patch_path)
        self.assertFalse((self.out / "winner.patch").exists())
        self.assertIsNone(result.verifier_exit)
        return result, json.loads(result.scores_path.read_bytes())["case_deltas"]

    def test_two_label_case_cannot_lose_a_location(self):
        self.scored_winner(found={"c25": 2, "c04": 4, "c01": 1})
        result, deltas = self.refused_before_patch()
        self.assertRegex(result.reason, r"c01.*2 labels.*delta -1")
        self.assertEqual(deltas, {
            "c01": {"before": 2, "after": 1, "delta": -1},
            "c04": {"before": 0, "after": 4, "delta": 4},
            "c25": {"before": 2, "after": 2, "delta": 0},
        })

    def test_deep_case_cannot_lose_two_locations(self):
        before = {"c25": 5, "c04": 0, "c03": 0}
        after = {"c25": 3, "c04": 4, "c03": 1}
        self.candidate(SEED, 5, found=before)
        self.candidate(WINNER, 8, parent=1, found=after)
        result, _ = self.refused_before_patch()
        self.assertRegex(result.reason, r"c25.*5 labels.*delta -2")

    def test_margin_equal_to_noise_floor_is_refused(self):
        self.scored_winner(found={"c25": 1, "c04": 3, "c01": 2})
        result, deltas = self.refused_before_patch()
        self.assertIn("margin +2", result.reason)
        self.assertIn("noise floor", result.reason)
        self.assertEqual(deltas["c25"]["delta"], -1)

    def confirmed(self, outcome, *, score=12.5):
        """Hand off a winner that lost a case the code-context rules know nothing about."""
        self.spec = replace(self.spec, confirm=Confirm(["score", "--confirm"]))
        self.job = log.open_job(self.log_path, self.spec, evaluator_digest="b" * 64)
        self.addCleanup(self.job.close)
        self.candidate(SEED, 0.0, found={"seed-1": 2700, "seed-2": 2600})
        self.candidate(WINNER, score, parent=1, found={"seed-1": 2300, "seed-2": 3025})

        def evaluate(spec, program, *, workdir, runner):
            self.assertEqual((spec.evaluator.command, spec.evaluator.repeats), (["score", "--confirm"], 1))
            self.assertEqual(Path(program).read_bytes(), WINNER.encode())
            self.assertIs(runner, in_image.return_value)
            if isinstance(outcome, Exception):
                raise outcome
            rows = [{"id": "seed-49", "found": 7, "tokens": 0}]
            return Evaluation(outcome, [outcome], "utf8_bytes", rows, 0, passed=outcome >= 60)

        with patch.object(winner, "_in_image") as in_image, patch.object(winner, "evaluate", side_effect=evaluate):
            result = self.hand_off()
        return result, json.loads(result.scores_path.read_bytes())

    def test_confirmation_replaces_the_code_context_rules(self):
        result, scores = self.confirmed(60)
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(scores["case_deltas"]["seed-1"]["delta"], -400)
        self.assertEqual(scores["confirmation"], {
            "score": 60, "passed": True, "cases": [{"id": "seed-49", "found": 7, "tokens": 0}],
        })

    def test_unconfirmed_winner_gets_no_patch(self):
        for outcome, reason in ((59, "failed its confirmation with a score of 59"),
                                (EvaluationError("evaluator exited with status 2"), "Could not confirm the winner")):
            with self.subTest(outcome=outcome):
                self.setUp()
                result, _ = self.confirmed(outcome)
                self.assertFalse(result.ok)
                self.assertIn(reason, result.reason)
                self.assertIsNone(result.patch_path)
                self.assertFalse((self.out / "winner.patch").exists())
                self.assertEqual(self.calls, [])

    def test_confirmation_needs_a_gain_over_the_seed(self):
        result, scores = self.confirmed(96, score=0.0)
        self.assertFalse(result.ok)
        self.assertNotIn("confirmation", scores)

    def test_a_spec_changed_after_the_search_is_refused(self):
        self.scored_winner()
        self.job.finish("budget")
        for changed in (
            replace(self.spec, confirm=Confirm(["true"])),
            replace(self.spec, evaluator=replace(self.spec.evaluator, command=["other"])),
            replace(self.spec, program="notes.py"),
        ):
            with patch.object(winner, "_reconstruct_patch") as reconstruct:
                result = winner.hand_off(
                    changed, base=self.base, job=self.job, profile=self.profile, out_dir=self.out,
                )
            reconstruct.assert_not_called()
            self.assertIn("does not match the spec logged for this job", result.reason)

    def test_different_case_ids_are_refused(self):
        self.scored_winner(found={"c25": 2, "c04": 4, "c03": 1})
        result, deltas = self.refused_before_patch()
        self.assertIn("c01", result.reason)
        self.assertIn("c03", result.reason)
        self.assertEqual(deltas, {
            "c01": {"before": 2, "after": None, "delta": None},
            "c03": {"before": None, "after": 1, "delta": None},
            "c04": {"before": 0, "after": 4, "delta": 4},
            "c25": {"before": 2, "after": 2, "delta": 0},
        })

    def test_patch_verification_needs_no_check_path(self):
        self.scored_winner()
        del self.profile["check"]
        self.profile["verification"] = 'patch'
        self.verify_args = ["-c", VERIFY_PATCH, "verify", self.tree]
        result = self.hand_off()
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.verifier_exit, 0)
        self.assertEqual(result.verify_path.read_bytes(), b"Independent patch check\n" + self.output)

    def test_custom_verification_without_check_starts_no_container(self):
        self.scored_winner()
        del self.profile["check"]
        result = self.hand_off()
        self.assertFalse(result.ok)
        self.assertIn("verification", result.reason)
        self.assertIn("'check'", result.reason)
        self.assertEqual(self.calls, [])

    def test_refuses_regions_that_do_not_match_the_scored_program(self):
        ordinal = self.scored_winner()
        with self.job._db:
            self.job._db.execute(
                "UPDATE evolve_candidates SET block_after = ? WHERE job = ? AND ordinal = ?",
                (editable(SEED), self.job.id, ordinal),
            )
        result = self.hand_off()
        self.assertFalse(result.ok)
        self.assertIn(f"Winner row {ordinal}", result.reason)
        self.assertIn("patch_hash", result.reason)
        self.assertIsNone(result.patch_path)
        self.assertFalse((self.out / "winner.patch").exists())
        self.assertIsNone(result.verifier_exit)
        self.assertEqual(self.calls, [])

    def test_refuses_oversized_patch_with_measured_size(self):
        self.scored_winner(SEED.replace("seed", "x" * 30_000))
        result = self.hand_off()
        self.assertFalse(result.ok)
        self.assertRegex(result.reason, r"Patch is 30,\d{3} bytes; limit is under 24,000 bytes")
        self.assertIsNone(result.patch_path)
        self.assertFalse((self.out / "winner.patch").exists())
        self.assertEqual(self.calls, [])

    def test_nonzero_status_retains_first_bytes_and_reports_tail(self):
        self.scored_winner()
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
        self.scored_winner()
        self.inspect_status = 1
        result = self.hand_off()
        image = self.profile["verifier_image"]
        self.assertFalse(result.ok)
        self.assertIn(image, result.reason)
        self.assertIsNone(result.verifier_exit)
        self.assertEqual(self.calls, [["podman", "image", "inspect", image]])

    def test_rubric_failure_is_the_reason_even_if_verifier_fails(self):
        self.scored_winner()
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

    def test_rebuilds_seed_and_two_region_winner_byte_for_byte(self):
        self.candidate(SEED, 4)
        seed = SEED.encode("utf-8")
        self.assertEqual(winner._program_bytes(seed, self.job.best()), seed)

        self.candidate(WINNER, 7, parent=1)
        self.assertEqual(winner._program_bytes(seed, self.job.best()), WINNER.encode("utf-8"))


if __name__ == "__main__":
    unittest.main()
