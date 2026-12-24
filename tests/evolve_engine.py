"""Offline search-loop checks; run with python3 tests/evolve_engine.py."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evolve.engine import Engine, Outcome, Proposal, block_of
from evolve.evaluator import Evaluation, EvaluationError, InstrumentError
from evolve.log import open_job, read_jobs
from evolve.spec import Evaluator, Gate, Spec


PROGRAM = "src/program.py"
START = "# EVOLVE-BLOCK-START\n"
END = "# EVOLVE-BLOCK-END\n"
PREFIX = "# Keep this header\n" + START
SUFFIX = END + "# Keep this footer\n"
SEED = "value = 'café'\n"
FIRST = "value = 1\n"
SECOND = "value = 2\n"
CASES = [{"id": "case", "found": 1, "tokens": 2}]


def wrapped(block):
    return "# Discard this header\n" + START + block + END + "# Discard this footer\n"


class MarkerTests(unittest.TestCase):
    def test_extract_exact_block(self):
        text = "\t# EVOLVE-BLOCK-START  \r\n    value = 1\r\n\r\n# EVOLVE-BLOCK-END"
        self.assertEqual(block_of(text), "    value = 1\r\n\r\n")
        self.assertEqual(block_of(START + END), "")
        self.assertEqual(block_of(wrapped(FIRST) + 'label = "EVOLVE-BLOCK-END"\n'), FIRST)

    def test_missing_duplicate_or_reversed_markers(self):
        for text in ("", START, END, START + START + END, START + END + END, END + START):
            with self.subTest(text=text), self.assertRaises(ValueError):
                block_of(text)


class EngineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.checkout = self.root / "checkout"
        self.checkout.mkdir()
        self.database = self.root / "jobs.sqlite"
        self.git("init", "-q")
        program = self.checkout / PROGRAM
        program.parent.mkdir()
        program.write_bytes((PREFIX + SEED + SUFFIX).encode("utf-8"))
        self.git("add", "--", PROGRAM)
        self.git("-c", "user.name=Engine Test", "-c", "user.email=engine@example.invalid",
                 "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
                 "commit", "-qm", "seed")
        self.revision = self.git("rev-parse", "HEAD").strip().decode("ascii")
        program.write_text("uncommitted contents with no markers\n", encoding="utf-8")

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.checkout), *args], check=True, stdout=subprocess.PIPE,
        ).stdout

    def search(self, scores, proposals=(), *, budget=None, **options):
        scores = iter(scores)
        proposals = iter(proposals)
        self.scored = []
        self.proposed = []
        spec = Spec(
            "owner/name", self.revision, PROGRAM,
            Evaluator("registry.example/score@sha256:" + "a" * 64, ["unused"], "utf8_bytes", 10, 3),
            Gate(["unused"], True), "maximize", {"candidates": 3} if budget is None else budget,
        )
        job = open_job(self.database, spec, evaluator_digest="b" * 64)
        self.addCleanup(job.close)

        def evaluate(received_spec, path, *, workdir):
            self.assertIs(received_spec, spec)
            self.assertEqual(path, workdir / PROGRAM)
            self.assertNotEqual(workdir, self.checkout)
            self.scored.append(path.read_bytes().decode("utf-8"))
            score = next(scores)
            if isinstance(score, EvaluationError):
                raise score
            return Evaluation(score, [score + 1, score, score - 1], spec.evaluator.unit, CASES, 0.25)

        def propose(block, *, history):
            self.assertEqual(history, job.rows())
            self.proposed.append((block, tuple(row["status"] for row in history)))
            return next(proposals)

        with patch.object(job, "finish", wraps=job.finish) as finish:
            outcome = Engine(
                spec, base=self.checkout, job=job, evaluate=evaluate, propose=propose, **options,
            ).run()
        finish.assert_called_once_with(outcome.stop_reason)
        saved_job = next(row for row in read_jobs(self.database) if row["id"] == job.id)
        self.assertEqual(saved_job["stop_reason"], outcome.stop_reason)
        rows = job.rows()
        self.assertEqual(outcome.candidates, len(rows))
        winner = job.best()
        self.assertEqual(outcome.best_ordinal, winner["ordinal"] if winner else None)
        return outcome, rows

    def test_candidate_budget_best_parent_and_committed_seed(self):
        # With no wall-clock ceiling, only start and finish need timestamps.
        outcome, rows = self.search(
            [10, 12, 11], [Proposal(wrapped(FIRST), 2, 13, 4), Proposal(wrapped(SECOND), 1, 7, 8)],
            clock=iter((0, 0)).__next__,
        )
        self.assertEqual(outcome, Outcome("budget", 2, 3, 3, 20, 12, 0))
        self.assertEqual(self.scored, [PREFIX + block + SUFFIX for block in (SEED, FIRST, SECOND)])
        self.assertEqual(self.proposed, [(SEED, ("accepted",)), (FIRST, ("accepted", "accepted"))])
        self.assertEqual([row["ordinal"] for row in rows], [1, 2, 3])
        self.assertEqual([row["parent"] for row in rows], [None, 1, 2])
        self.assertEqual([row["score"] for row in rows], [10, 12, 11])
        self.assertEqual([row["status"] for row in rows], ["accepted"] * 3)
        for row, block, program in zip(rows, (SEED, FIRST, SECOND), self.scored):
            self.assertEqual(row["block_hash"], sha256(block.encode("utf-8")).hexdigest())
            self.assertEqual(row["patch_hash"], sha256(program.encode("utf-8")).hexdigest())
        self.assertEqual(json.loads(rows[1]["scores_json"]), [13, 12, 11])
        self.assertEqual(json.loads(rows[1]["cases_json"]), CASES)
        self.assertEqual(rows[1]["wall_seconds"], 0.25)
        self.assertEqual((rows[1]["model_calls"], rows[1]["prompt_tokens"],
                          rows[1]["completion_tokens"]), (2, 13, 4))

    def test_gate_only_checks_improvements(self):
        gated = []

        def gate(path, workdir):
            self.assertEqual(path, workdir / PROGRAM)
            gated.append(path.read_bytes())
            return "failed check" if len(gated) == 1 else None

        outcome, rows = self.search(
            [10, 14, 12, 12], [Proposal(wrapped(b), 1, 2, 3) for b in (FIRST, SECOND, FIRST)],
            budget={"candidates": 4}, gate=gate,
        )
        self.assertEqual(gated, [p.encode() for p in self.scored[1:3]])
        self.assertEqual(outcome.best_ordinal, 3)
        self.assertEqual(rows[2]["parent"], 1)
        self.assertEqual(rows[2]["status"], "accepted")
        failed = rows[1]
        self.assertEqual((failed["status"], failed["note"], failed["score"]), ("gate_failed", "failed check", 14))
        self.assertEqual(json.loads(failed["scores_json"]), [15, 14, 13])
        self.assertEqual(json.loads(failed["cases_json"]), CASES)
        self.assertEqual(failed["block_hash"], sha256(FIRST.encode()).hexdigest())
        self.assertEqual(failed["patch_hash"], sha256(gated[0]).hexdigest())

    def test_out_of_scope_is_logged_but_not_scored(self):
        outcome, rows = self.search([10, 11], [Proposal(FIRST, 1, 2, 3), Proposal(wrapped(SECOND), 1, 4, 5)])
        self.assertEqual(self.scored, [PREFIX + SEED + SUFFIX, PREFIX + SECOND + SUFFIX])
        self.assertEqual(self.proposed[-1], (SEED, ("accepted", "out_of_scope")))
        self.assertEqual(rows[1]["status"], "out_of_scope")
        self.assertIsNone(rows[1]["score"])
        self.assertIn("EVOLVE-BLOCK-START", rows[1]["note"])
        self.assertEqual((outcome.best_ordinal, outcome.prompt_tokens, outcome.completion_tokens), (3, 6, 8))

    def test_evaluation_error_continues(self):
        outcome, rows = self.search(
            [10, EvaluationError("failed score"), 11],
            [Proposal(wrapped(FIRST), 1, 2, 3), Proposal(wrapped(SECOND), 1, 4, 5)],
        )
        self.assertEqual((outcome.stop_reason, outcome.best_ordinal), ("budget", 3))
        self.assertEqual(self.proposed[-1], (SEED, ("accepted", "error")))
        self.assertEqual((rows[1]["status"], rows[1]["score"], rows[1]["note"]), ("error", None, "failed score"))
        self.assertEqual(rows[1]["completion_tokens"], 3)

    def test_instrument_error_stops_with_drift(self):
        outcome, rows = self.search(
            [10, InstrumentError("unit mismatch")], [Proposal(wrapped(FIRST), 1, 2, 3)],
            budget={"candidates": 2},
        )
        self.assertEqual((outcome.stop_reason, outcome.best_ordinal, outcome.model_calls), ("drift", 1, 1))
        self.assertEqual((rows[1]["status"], rows[1]["note"]), ("error", "unit mismatch"))

    def test_seed_evaluation_error_can_recover(self):
        outcome, rows = self.search(
            [EvaluationError("no seed score"), -10], [Proposal(wrapped(FIRST), 1, 2, 3)],
            budget={"candidates": 2},
        )
        self.assertEqual((outcome.stop_reason, outcome.best_ordinal), ("budget", 2))
        self.assertEqual([(row["parent"], row["status"]) for row in rows], [(None, "error"), (1, "accepted")])
        self.assertEqual(self.proposed, [(SEED, ("error",))])

    def test_seed_instrument_error_stops_without_a_best(self):
        outcome, rows = self.search([InstrumentError("bad unit")])
        self.assertEqual((outcome.stop_reason, outcome.best_ordinal), ("drift", None))
        self.assertEqual((rows[0]["ordinal"], rows[0]["parent"], rows[0]["status"]), (1, None, "error"))
        self.assertEqual(self.proposed, [])

    def test_pause_after_first_proposal_takes_precedence_over_budget(self):
        outcome, _ = self.search(
            [10, 11], [Proposal(wrapped(FIRST), 1, 2, 3)], budget={"candidates": 2},
            paused=lambda: bool(self.proposed),
        )
        self.assertEqual(outcome.stop_reason, "pause")
        self.assertEqual(len(self.proposed), 1)

    def test_no_improvement_and_ties_keep_the_earlier_ordinal(self):
        outcome, rows = self.search(
            [10, 11, 11, 10], [Proposal(wrapped(FIRST), 0, 0, 0)] * 3,
            budget={"candidates": 10}, max_no_improvement=2,
        )
        self.assertEqual((outcome.stop_reason, outcome.best_ordinal), ("no_improvement", 2))
        self.assertEqual([row["parent"] for row in rows], [None, 1, 2, 2])

    def test_improvement_resets_streak_and_unscored_attempts_count(self):
        outcome, rows = self.search(
            [10, 11, EvaluationError("failed score")],
            [Proposal(FIRST, 0, 0, 0), Proposal(wrapped(SECOND), 0, 0, 0),
             Proposal(wrapped(FIRST), 0, 0, 0), Proposal(FIRST, 0, 0, 0)],
            budget={"candidates": 10}, max_no_improvement=2,
        )
        self.assertEqual((outcome.stop_reason, outcome.best_ordinal), ("no_improvement", 3))
        self.assertEqual([row["status"] for row in rows],
                         ["accepted", "out_of_scope", "accepted", "error", "out_of_scope"])

    def test_model_call_ceiling_includes_unscored_proposals(self):
        outcome, _ = self.search(
            [10, 11], [Proposal(wrapped(FIRST), 2, 1, 1), Proposal(SECOND, 3, 1, 1)],
            budget={"max_model_calls": 5}, max_no_improvement=1,
        )
        self.assertEqual((outcome.stop_reason, outcome.candidates, outcome.model_calls), ("budget", 3, 5))

    def test_token_ceiling_sums_prompt_and_completion_tokens(self):
        outcome, _ = self.search(
            [10, 11, 12], [Proposal(wrapped(FIRST), 1, 3, 2), Proposal(wrapped(SECOND), 1, 4, 1)],
            budget={"max_total_tokens": 10},
        )
        self.assertEqual(outcome.stop_reason, "budget")
        self.assertEqual((outcome.prompt_tokens, outcome.completion_tokens), (7, 3))

    def test_wall_clock_ceiling(self):
        def clock():
            return 100 + 60 * len(self.proposed)

        outcome, _ = self.search(
            [10, 11], [Proposal(wrapped(FIRST), 1, 2, 3)],
            budget={"wall_clock_minutes": 1}, clock=clock,
        )
        self.assertEqual((outcome.stop_reason, outcome.candidates, outcome.wall_seconds), ("budget", 2, 60))


if __name__ == "__main__":
    unittest.main()
