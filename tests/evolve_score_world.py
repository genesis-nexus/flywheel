"""Offline checks for the market world's scoring command."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from evolve import score_world


FAKE_WORLD = '''
def rules(v):
    return {"hire_senior": 0, "hire_junior": 0, "price": 1.0, "memo": ""}


def run(seed, pace="base", weeks=104, firms=8, decide=rules):
    decision = decide({"seed": seed})
    return {"firms": [{"cash": float(decision["price"]) * 1000.0}], "failures": 0, "events": []}


def score(result):
    return sum(firm["cash"] for firm in result["firms"])
'''

SEED_POLICY = '''
import world


def decide(v):
    return world.rules(v)
'''


class WorldScoreTests(unittest.TestCase):
    """Every test runs the real child process; only the world is swapped for a stub."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.targets = self.root / "targets"
        self.targets.mkdir()
        (self.targets / "world.py").write_text(textwrap.dedent(FAKE_WORLD), encoding="utf-8")
        self.out = self.root / "out"
        self.pidfile = self.root / "pid.txt"
        patcher = patch.multiple(
            score_world, SEARCH_SEEDS=(1, 2, 3), CONFIRM_SEEDS=tuple(range(1, 97)),
            BASELINE=(1000.0, 1000.0, 1000.0),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def program(self, source):
        path = self.root / "program.py"
        path.write_text(textwrap.dedent(source), encoding="utf-8")
        return path

    def run_main(self, source, *args, timeout=10):
        stderr = io.StringIO()
        stdout = io.StringIO()
        with redirect_stderr(stderr), redirect_stdout(stdout):
            code = score_world.main(
                ["--program", str(self.program(source)), "--out", str(self.out), *args],
                targets=self.targets, timeout=timeout,
            )
        return code, stderr.getvalue(), stdout.getvalue()

    def score(self):
        return json.loads((self.out / "score.json").read_text(encoding="utf-8"))

    def test_the_seed_program_scores_zero_gain_and_no_wins(self):
        code, err, _ = self.run_main(SEED_POLICY)
        self.assertEqual(code, 0, err)
        payload = self.score()
        self.assertEqual(payload["unit"], "utf8_bytes")
        self.assertEqual(payload["combined_score"], 0.0)
        self.assertEqual([row["found"] for row in payload["cases"]], [1000, 1000, 1000])
        self.assertEqual([row["id"] for row in payload["cases"]], ["seed-1", "seed-2", "seed-3"])

    def test_a_candidate_ranks_on_its_gain_and_reports_its_wins(self):
        code, err, _ = self.run_main('''
            def decide(v):
                return {"hire_senior": 0, "hire_junior": 0, "price": 1.5 if v["seed"] == 2 else 1.0,
                        "memo": ""}
        ''')
        self.assertEqual(code, 0, err)
        payload = self.score()
        self.assertEqual(payload["combined_score"], 500.0 / 3)  # one seed of +500 over three
        self.assertEqual([row["found"] for row in payload["cases"]], [1000, 1500, 1000])
        for row in payload["cases"]:
            self.assertEqual(set(row), {"id", "found", "tokens"})
            self.assertIs(type(row["found"]), int)
            self.assertIs(type(row["tokens"]), int)

    def test_two_candidates_that_win_every_seed_rank_by_gain(self):
        both = '''
            def decide(v):
                return {"hire_senior": 0, "hire_junior": 0, "price": %s, "memo": ""}
        '''
        code, err, _ = self.run_main(both % "1.5")
        self.assertEqual(code, 0, err)
        low = self.score()
        code, err, _ = self.run_main(both % "1.8")
        self.assertEqual(code, 0, err)
        high = self.score()
        self.assertEqual([row["found"] for row in low["cases"]], [1500, 1500, 1500])
        self.assertEqual([row["found"] for row in high["cases"]], [1800, 1800, 1800])
        self.assertGreater(high["combined_score"], low["combined_score"])

    def test_confirmation_passes_at_sixty_five_and_fails_at_fifty_nine(self):
        wins = '''
            def decide(v):
                return {"hire_senior": 0, "hire_junior": 0,
                        "price": 1.5 if v["seed"] <= %d else 1.0, "memo": ""}
        '''
        code, err, out = self.run_main(wins % 65, "--confirm")
        self.assertEqual(code, 0, err)
        payload = self.score()
        self.assertEqual(payload["combined_score"], 65)
        self.assertTrue(payload["passed"])
        self.assertEqual(sum(row["found"] > 0 for row in payload["cases"]), 65)  # rows show which seeds were won
        self.assertIn("65 of 96 wins, pass", out)

        code, err, out = self.run_main(wins % 59, "--confirm")
        self.assertEqual(code, 0, err)
        payload = self.score()
        self.assertEqual(payload["combined_score"], 59)
        self.assertFalse(payload["passed"])
        self.assertIn("59 of 96 wins, fail", out)

    def test_a_hanging_candidate_is_killed_and_reported(self):
        code, err, _ = self.run_main('''
            import time

            def decide(v):
                time.sleep(30)
                return {"hire_senior": 0, "hire_junior": 0, "price": 1.0}
        ''', timeout=1)
        self.assertEqual(code, 2)
        self.assertIn("timed out", err)
        self.assertFalse((self.out / "score.json").exists())

    def test_a_raising_candidate_reports_the_seed(self):
        code, err, _ = self.run_main('''
            def decide(v):
                if v["seed"] == 2:
                    raise RuntimeError("no thanks")
                return {"hire_senior": 0, "hire_junior": 0, "price": 1.0}
        ''')
        self.assertEqual(code, 2)
        self.assertIn("seed 2", err)
        self.assertFalse((self.out / "score.json").exists())

    def test_a_malformed_decision_fails_that_candidate(self):
        code, err, _ = self.run_main('''
            def decide(v):
                return {"hire_senior": "lots", "hire_junior": 0, "price": 1.0}
        ''')
        self.assertEqual(code, 2)
        self.assertIn("finite number", err)
        self.assertFalse((self.out / "score.json").exists())

    def test_a_decision_missing_a_key_fails_that_candidate(self):
        code, err, _ = self.run_main('''
            def decide(v):
                return {"hire_senior": 0, "hire_junior": 0}
        ''')
        self.assertEqual(code, 2)
        self.assertIn("needs price", err)

    def test_rebinding_a_world_name_fails_the_candidate(self):
        code, err, _ = self.run_main('''
            import world

            world.rules = lambda v: {"hire_senior": 0, "hire_junior": 0, "price": 9.0}


            def decide(v):
                return world.rules(v)
        ''')
        self.assertEqual(code, 2)
        self.assertIn("rebound world.rules", err)

    def test_the_candidate_runs_in_its_own_process_and_writes_nothing_to_out(self):
        with patch.dict(os.environ, {"TMPDIR": str(self.root)}):
            code, err, _ = self.run_main('''
            import os
            from pathlib import Path


            def decide(v):
                Path(os.environ["TMPDIR"], "pid.txt").write_text(str(os.getpid()), encoding="utf-8")
                return {"hire_senior": 0, "hire_junior": 0, "price": 1.0, "memo": ""}
        ''')
        self.assertEqual(code, 0, err)
        recorded = int((self.root / "pid.txt").read_text(encoding="utf-8"))
        self.assertNotEqual(recorded, os.getpid())
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["score.json"])


class RealWorldTests(unittest.TestCase):
    """The supplied world itself: the seed program must reproduce the baseline exactly."""

    def test_the_seed_program_scores_zero_against_the_supplied_world(self):
        targets = ROOT / "evolve/targets"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            program = root / "policy.py"
            program.write_text(textwrap.dedent(SEED_POLICY), encoding="utf-8")
            out = root / "out"
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                code = score_world.main(["--program", str(program), "--out", str(out)], targets=targets)
            self.assertEqual(code, 0, stderr.getvalue())
            payload = json.loads((out / "score.json").read_text(encoding="utf-8"))
        self.assertEqual(payload["combined_score"], 0.0)
        self.assertEqual(len(payload["cases"]), 48)
        self.assertTrue(all(row["found"] > 0 for row in payload["cases"]))


if __name__ == "__main__":
    unittest.main()
