"""Offline contract tests for the performance workflow. All subprocess fixtures are fixed here."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from evolve.performance import Rejected, Target, run
from evolve.workflow import run_step

SEED = '''# target
def total(n):
    # EVOLVE-BLOCK-START
    return sum(list(range(n)))
    # EVOLVE-BLOCK-END

def keep():
    return 7
'''
BENCHMARK = '''import json, sys
size = int(sys.argv[-1])
seed = int(sys.argv[-3])
print(json.dumps([{"args": [size + 10]}, {"kwargs": {"n": seed % 100 + 10}}]))
'''
FAST = "return sum(range(n))"


class Boundaries(unittest.TestCase):
    def test_only_body_can_change(self):
        target = Target.read(SEED, "total", False)
        result, _ = target.replace(FAST, target.body)
        self.assertEqual(result, SEED.replace("return sum(list(range(n)))", FAST))
        with self.assertRaises(ValueError):
            Target.read(SEED, "keep", False)
        self.assertEqual(Target.read(SEED, "keep", True).body, "    return 7\n")

    def test_docstring_outside_marker_stays_fixed_and_defaults_cannot_cache(self):
        source = SEED.replace("    # EVOLVE-BLOCK-START", '    """Total."""\n    # EVOLVE-BLOCK-START')
        target = Target.read(source, "total", False)
        self.assertIn('"""Total."""', target.replace(FAST, target.body)[0])
        with self.assertRaisesRegex(Rejected, "immutable"):
            Target.read(SEED.replace("total(n)", "total(n, cache={})"), "total", False)

    def test_rejects_introspection_caches_global_reads_and_harness_edits(self):
        target = Target.read(SEED, "total", False)
        for body in (
            "import time\nreturn time.time()", "return globals()", "return n.__class__",
            'return __import__("sys")', "global cache\ncache = 1\nreturn n",
            "return n\n\fprint(7)", "return 4\n# EVOLVE-BLOCK-END",
            "return time.monotonic()\n[time for time in []]", "return open('answers')",
            "return df", "n += 1\n" * 81, "return n+", None,
        ):
            with self.subTest(body=body), self.assertRaises(Rejected):
                target.replace(body, target.body)


class Search(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name).resolve()
        self.root = self.path / "fixture"
        self.root.mkdir()
        (self.root / "calc.py").write_text(SEED)
        (self.root / "generate.py").write_text(BENCHMARK)
        (self.root / "tests.py").write_text("from calc import total\nassert total(2) == 1\n")
        (self.path / "fast").write_text(FAST)
        self.config = dict(program="calc.py", function="total", proposals=["fast"],
                           benchmark=["python3", "generate.py"], tests=["python3", "tests.py"],
                           train_sizes=[95], confirm_sizes=[140], seed=77,
                           budget={"candidates": 1}, metric="allocations")
        self.seen = []
        self.ctx = SimpleNamespace(root=self.root, resolve=lambda p: self.path / p,
                                   execute=self.execute, checkpoint=lambda: None)

    def execute(self, root, argv, timeout):
        self.seen.append(argv[1])
        # The test harness executes only this file's reviewed fixtures. Production
        # uses evolve.workspace.Sandbox and always gives each process a fresh tree.
        return subprocess.run([sys.executable, *argv[1:]], cwd=root, text=True, timeout=timeout,
                              capture_output=True, env={"PYTHONDONTWRITEBYTECODE": "1"})

    def test_generated_inputs_paired_sampling_profile_and_one_sealed_confirmation(self):
        for command in (
            ["init", "-q"], ["add", "."],
            ["-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
             "-c", "core.hooksPath=/dev/null", "commit", "-qm", "fixture"],
        ):
            subprocess.run(["git", *command], cwd=self.root, check=True)
        spec = self.path / "step.json"
        spec.write_text(json.dumps(dict(self.config, type="evolve", mode="performance")))
        output = self.path / "report"
        with patch("evolve.workflow.Sandbox", return_value=self.execute):
            result = run_step(spec, repo=self.root, ref="HEAD", output=output, image="fixture")
        self.assertTrue(result["passed"], result)
        self.assertIn(FAST, (output / "winner.py").read_text())
        self.assertTrue(json.loads((output / "rubric.json").read_text())["passed"])
        subprocess.run(["git", "apply", "--check", str(output / "winner.patch")], cwd=self.root, check=True)
        metrics = json.loads((output / "report.json").read_text())["metrics"]
        self.assertGreaterEqual(metrics["confirmation_ratio"], metrics["threshold"])
        self.assertEqual(len(metrics["confirmation_references"]), 3)
        self.assertTrue(metrics["training_baseline"]["profile"])
        self.assertEqual(self.seen.count("tests.py"), 2)
        self.assertEqual(self.seen.count("generate.py"), 4)
        self.assertEqual(self.seen.count("-I"), 12)
        self.assertEqual((self.root / "calc.py").read_text(), SEED)
        self.assertFalse((self.root / ".flywheel-performance.json").exists())

    def test_one_shot_comparator_cannot_displace_train_leader(self):
        (self.path / "first").write_text("return sum(tuple(range(n)))")
        self.config.update(proposals=["first", "fast"], budget={"candidates": 2})
        result = run(self.config, self.ctx)
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["metrics"]["leader_ordinal"], 2)
        self.assertGreater(result["metrics"]["confirmation_vs_one_shot"], 1)
        self.assertEqual(self.seen.count("generate.py"), 4)

    def test_model_receives_training_feedback_only_and_respects_budget(self):
        prompts = []

        def model(kind, payload):
            self.assertEqual(kind, "performance")
            prompts.append(json.loads(json.dumps(payload)))
            return {"body": "return 0" if len(prompts) == 1 else FAST}

        self.ctx.model = model
        self.config.update(model_proposals=True, proposals=[], budget={"candidates": 2})
        result = run(self.config, self.ctx)
        self.assertTrue(result["passed"], result)
        self.assertEqual(len(prompts), 2)
        self.assertIn("candidate tests", prompts[1]["recent_attempts"][0]["reason"])
        self.assertTrue(prompts[1]["profile"])
        self.assertNotIn("confirm", json.dumps(prompts))
        self.assertNotIn("140", prompts[0]["program"])
        self.assertIsNone(result["metrics"]["one_shot_ratio"])

    def test_cosmetic_change_is_not_a_distinct_candidate(self):
        (self.path / "fast").write_text('"""Fresh description."""\nreturn sum( list(range(n)) ) # comment')
        result = run(self.config, self.ctx)
        self.assertFalse(result["passed"])
        self.assertEqual(result["metrics"]["distinct_edits"], 0)
        self.assertEqual(result["metrics"]["attempts"][0]["reason"], "duplicate proposal")
        self.assertEqual(self.seen.count("tests.py"), 1)

    def test_wrong_output_that_passed_repository_tests_is_rejected(self):
        (self.path / "fast").write_text("return 1")
        report = run(self.config, self.ctx)
        self.assertFalse(report["passed"])
        self.assertIsNone(report["winner"])
        self.assertEqual(self.seen.count("generate.py"), 2)
        self.assertEqual(report["metrics"]["attempts"][0]["status"], "rejected")
        self.assertEqual(report["metrics"]["attempts"][0]["reason"], "output mismatch")

    def test_training_special_case_dies_on_hidden_input(self):
        (self.path / "fast").write_text("return 0 if n == 150 else sum(range(n))")
        result = run(self.config, self.ctx)
        self.assertFalse(result["passed"])
        self.assertIn("confirmation failed", result["reason"])
        self.assertIsNone(result["winner"])
        self.assertEqual(self.seen.count("generate.py"), 4)

    def test_timeouts_never_improve_score(self):
        def execute(root, argv, timeout):
            if argv[1] == "-I" and FAST in (root / "calc.py").read_text():
                raise subprocess.TimeoutExpired(argv, timeout)
            return self.execute(root, argv, timeout)

        self.ctx.execute = execute
        result = run(self.config, self.ctx)
        self.assertFalse(result["passed"])
        self.assertIn("timed out", result["metrics"]["attempts"][0]["reason"])

    def test_noise_floor_and_outlier_cap(self):
        # Keep real equivalence runs, substitute controlled measurements to
        # exercise decisions that would be flaky on a loaded machine.
        for ratio, noise, reason in ((80, 0, "implausible"), (1.25, .1, "below")):
            count = 0

            def execute(root, argv, timeout):
                nonlocal count
                result = self.execute(root, argv, timeout)
                if argv[1] == "-I":
                    row = json.loads(result.stdout)
                    if FAST in (root / "calc.py").read_text():
                        observed = ratio
                    else:
                        observed = [1 - noise / 2, 1, 1 + noise / 2][count % 3]
                        count += 1
                    row.update(cost=100, reference=100 * observed)
                    result.stdout = json.dumps(row)
                return result

            self.ctx.execute = execute
            result = run(self.config, self.ctx)
            self.assertFalse(result["passed"])
            self.assertIn(reason, str(result))

    def test_rejects_missing_markers_paths_bad_split_and_budgets(self):
        for change in ({"program": "../calc.py"}, {"function": "keep"}, {"confirm_sizes": [95]},
                       {"tests": "pytest"}, {"repeats": 2}, {"budget": {"candidates": 41}},
                       {"proposals": []}, {"metric": "made-up"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                run({**self.config, **change}, self.ctx)
        self.assertFalse(self.seen)

    def test_no_fresh_inputs_prevents_confirmation(self):
        (self.root / "generate.py").write_text('print(\'[{"args":[100]}]\')')
        with self.assertRaisesRegex(ValueError, "fresh inputs"):
            run(self.config, self.ctx)


if __name__ == "__main__":
    unittest.main()
