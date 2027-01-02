"""Run offline with python3 tests/evolve_hardening.py. Set FLYWHEEL_HARDENING_IMAGE for Docker."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from evolve import hardening as h
from evolve.workspace import Sandbox, engine_for, revision, snapshot


SOURCE = """def fare(n):
    if n < 6:
        return 0
    return 10
"""
SEED = """import unittest
class Fares(unittest.TestCase):
    def test_smoke(self):
        self.assertTrue(True)
if __name__ == "__main__":
    unittest.main()
"""
SIMPLE = "self.assertEqual(subject.fare(20), 10)"
HARD = "self.assertEqual(subject.fare(5), 0)"


class HardeningTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        out = Path(temporary.name).resolve()
        self.ctx = SimpleNamespace(root=out / "repo", output=out, checkpoint=Mock(), model=Mock(),
                                   resolve=lambda name: out / name)
        self.ctx.root.mkdir()
        (self.ctx.root / "fares.py").write_text(SOURCE)
        (self.ctx.root / "test_fares.py").write_text(SEED)
        self.config = dict(module="fares.py", program="test_fares.py", functions=["fare"],
                           probes=["subject.fare(5)", "subject.fare(6)"], mutant_count=2,
                           generation="model", budget={"candidates": 3}, bank="bank.json")
        self.bank = [dict(id="past", split="heldout", fixed_files={"fares.py": SOURCE},
                          buggy_files={"fares.py": SOURCE.replace("< 6", "< 5")})]
        self.ctx.resolve("bank.json").write_text(json.dumps(self.bank))
        self.replies = [
            {"mutants": [{"line": 3, "after": "        return 1"}]},
            {"mutants": [{"line": 2, "after": "    if n < 4:"}]},
            {"assertions": [SIMPLE]}, {"assertions": [SIMPLE]}, {"assertions": [SIMPLE, HARD]},
        ]
        self.ctx.model.side_effect = self.replies
        self.ctx.execute = Mock(side_effect=self.simulate)

    @staticmethod
    def simulate(root, argv, timeout):
        """A deterministic process double for policy tests. The Docker case runs the actual suites."""
        count = int(argv[4])
        source = (root / "fares.py").read_text()
        if argv[5] == h._TEST:
            suite = (root / "test_fares.py").read_text()
            failed = (HARD in suite and source != SOURCE)
            row = dict(count=1, runtime=.01, skipped=0, errors=0, failures=int(failed))
        else:
            row = [source]
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps([row] * count))

    def test_blind_baseline_sealed_confirmation_and_real_regression(self):
        result = h.run(self.config, self.ctx)
        self.assertTrue(result["passed"])
        self.assertIn(HARD, result["winner"])
        self.assertEqual(result["metrics"]["heldout_gain"], 1.0)
        self.assertEqual(result["metrics"]["new_regressions"], ["past"])
        self.assertEqual(result["metrics"]["distinct_suites"], 2)
        self.assertIn("duplicate", result["candidates"][1]["error"])
        self.assertEqual((self.ctx.root / "test_fares.py").read_text(), SEED)
        self.assertEqual((self.ctx.root / "fares.py").read_text(), SOURCE)
        calls = self.ctx.model.call_args_list
        self.assertEqual([call.args[0] for call in calls], ["hardening_mutants"] * 2 + ["hardening_tests"] * 3)
        self.assertNotEqual(calls[0].args[1]["seed"], calls[1].args[1]["seed"])
        self.assertIsNone(calls[2].args[1]["score"])
        self.assertEqual(calls[2].args[1]["survivors"], [])
        rows = json.loads(self.ctx.resolve("mutants.json").read_text())
        self.assertEqual(calls[3].args[1]["survivors"], [rows[0]["diff"]])
        self.assertNotIn(rows[1]["diff"], str(calls[3:]))
        self.assertEqual([r["split"] for r in rows], ["train", "heldout"])
        self.assertEqual([c.args[1][4] for c in self.ctx.execute.call_args_list].count("5"), 3)

    def test_confirmation_requires_a_new_historical_failure(self):
        for split, buggy in (("train", self.bank[0]["buggy_files"]), ("heldout", {"fares.py": SOURCE})):
            with self.subTest(split=split):
                self.ctx.model.side_effect = self.replies
                bank = [dict(self.bank[0], split=split, buggy_files=buggy)]
                self.ctx.resolve("bank.json").write_text(json.dumps(bank))
                result = h.run(self.config, self.ctx)
                self.assertFalse(result["passed"])
                self.assertIsNone(result["winner"])

    def test_cannot_claim_gain_when_blind_baseline_has_same_kills(self):
        self.ctx.model.side_effect = [*self.replies[:2], {"assertions": [HARD]}, *self.replies[3:]]
        result = h.run(self.config, self.ctx)
        self.assertFalse(result["passed"])
        self.assertEqual(result["metrics"]["heldout_gain"], 0)

    def test_filter_equivalent_and_duplicate_mutants(self):
        self.ctx.model.side_effect = [self.replies[0], self.replies[0]]
        with self.assertRaisesRegex(ValueError, "distinguishable"):
            h.run(self.config, self.ctx)
        self.ctx.model.side_effect = self.replies
        self.ctx.execute.side_effect = lambda _, argv, t: self.simulate(self.ctx.root, argv, t)
        with self.assertRaisesRegex(ValueError, "distinguishable"):
            h.run(self.config, self.ctx)

    def test_test_scope_is_additive_and_inputs_are_literals(self):
        good = h._suite(h._marked(SEED), "fares", [SIMPLE, HARD], ["fare"])
        self.assertIn("self.assertTrue(True)", good)
        self.assertLess(good.index("class FlywheelGeneratedTests"), good.index("unittest.main()"))
        for value in ("self.assertTrue(True)", "patch('fares.fare')",
                      "self.assertEqual(subject.fare(open('mutants.json')), 10)",
                      "self.assertEqual(subject.fare(os.environ['x']), 10)",
                      "self.assertEqual(subject.fare(3).__class__, 10)",
                      "self.assertEqual(subject.__dict__(), 10)",
                      "self.assertRaises(ValueError, getattr, subject, 'fare')",
                      "self.assertEqual(subject.other(1), 1)", "self.assertEqual(subject.fare(1), __file__)",
                      "self.assertRaises(ValueError, subject.fare, **{})"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                h._expression(value, ["fare"])

    def test_empty_region_reuse_and_edit_budget(self):
        marked = h._marked(SEED)
        self.assertEqual(h._marked(marked), marked)
        with self.assertRaisesRegex(ValueError, "empty"):
            h._marked(marked.replace("# EVOLVE-BLOCK-END", "x = 2\n# EVOLVE-BLOCK-END"))
        large = [f"self.assertEqual(subject.fare({i}), 10)" for i in range(50, 72)]
        self.ctx.model.side_effect = [*self.replies[:3], {"assertions": large}, self.replies[4]]
        result = h.run(self.config, self.ctx)
        self.assertIn("over 80", result["candidates"][1]["error"])
        self.assertTrue(result["passed"])

    def test_leader_must_keep_historical_fixed_versions_green(self):
        extra = dict(self.bank[0], id="second", fixed_files={"fares.py": SOURCE + "# variant"})
        self.ctx.resolve("bank.json").write_text(json.dumps([*self.bank, extra]))
        result = h.run(self.config, self.ctx)
        self.assertFalse(result["passed"])
        self.assertEqual(result["metrics"]["history_regressions"], ["second"])

    def test_path_and_mutation_escapes_blocked(self):
        (self.ctx.root / "linked.py").symlink_to(self.ctx.resolve("bank.json"))
        for path in ("../escape.py", "linked.py", "/tmp/bad.py", "bad.py/../file.py"):
            with self.assertRaises(ValueError):
                h._path(self.ctx.root, path)
        for edit in ({"line": 1, "after": "def other(n):"}, {"line": 2, "after": "    if open('x'):"},
                     {"line": 2, "after": "    import os\n    if n < 1:"}):
            with self.assertRaises(ValueError):
                h._mutant("fares.py", SOURCE, edit, {2, 3, 4}, "model")

    def test_timeout_collection_failure_and_flaky_clean_runs(self):
        self.ctx.execute.side_effect = subprocess.TimeoutExpired("test", 1)
        self.assertEqual(h._outcome(self.ctx, self.ctx.root, "test_fares.py", 3, 1)[0], "invalid")
        self.ctx.execute.side_effect = None
        self.ctx.execute.return_value = subprocess.CompletedProcess([], 1, stdout="FAIL")
        self.assertEqual(h._outcome(self.ctx, self.ctx.root, "test_fares.py", 3, 1)[0], "invalid")
        ok = dict(count=2, runtime=.1, errors=0, skipped=0, failures=0)
        for problem in (dict(errors=1), dict(failures=1), dict(runtime=15), dict(skipped=2)):
            rows = [ok] * 4 + [dict(ok, **problem)]
            self.ctx.execute.return_value = subprocess.CompletedProcess([], 0, stdout=json.dumps(rows))
            with self.assertRaisesRegex(ValueError, "five-run"):
                h.run(self.config, self.ctx)
        self.ctx.model.assert_not_called()

    def test_three_repeat_median_never_counts_single_failure(self):
        ok = dict(count=1, runtime=.1, errors=0, skipped=0, failures=0)
        failure = dict(ok, failures=1)
        self.ctx.execute.side_effect = None
        for rows, outcome in (([failure, ok, ok], "survived"), ([failure, ok, failure], "killed")):
            self.ctx.execute.return_value = subprocess.CompletedProcess([], 0, stdout=json.dumps(rows))
            self.assertEqual(h._outcome(self.ctx, self.ctx.root, "test_fares.py", 3, 1)[0], outcome)

    def test_seeded_ast_generation_filters_duplicates_and_reserves_small_holdout(self):
        path = self.config["module"]
        config = dict(self.config, generation="ast", mutant_count=50)
        corpus, _, rejected = h._corpus(config, self.ctx, self.ctx.root, SOURCE, "fares", ["fare"], {2, 3, 4}, 2)
        self.assertEqual({row["split"] for row in corpus}, {"train", "heldout"})
        self.assertEqual(len({row["id"] for row in corpus}), len(corpus))
        self.assertEqual((self.ctx.root / path).read_text(), SOURCE)
        self.ctx.model.assert_not_called()

    def test_the_corpus_is_built_from_survivors_and_records_why(self):
        # The incumbent suite already catches one mutation. It must not enter the corpus, or
        # every arm scores against mutants that are already dead and the gain is always zero.
        self.config["mutant_count"] = 4
        train = {"mutants": [{"line": 3, "after": "        return 11"},
                             {"line": 2, "after": "    if n < 4:"}]}
        heldout = {"mutants": [{"line": 3, "after": "        return 2"},
                               {"line": 2, "after": "    if n < 7:"}]}
        self.ctx.model.side_effect = [train, heldout, {"assertions": [SIMPLE]},
                                      {"assertions": [SIMPLE]}, {"assertions": [SIMPLE, HARD]}]

        def simulate(root, argv, timeout):
            count = int(argv[4])
            source = (root / "fares.py").read_text()
            if argv[5] == h._TEST:
                row = dict(count=1, runtime=.01, skipped=0, errors=0, failures=int("< 4" in source))
            else:
                row = [source]
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps([row] * count))

        self.ctx.execute.side_effect = simulate
        result = h.run(self.config, self.ctx)
        kept = json.loads(self.ctx.resolve("mutants.json").read_text())
        rejected = json.loads(self.ctx.resolve("rejected.json").read_text())
        self.assertEqual(len(kept), 3)
        self.assertNotIn("    if n < 4:", [m["after"] for m in kept])
        self.assertEqual([(r["after"], r["status"], r["reason"]) for r in rejected],
                         [("    if n < 4:", "killed", "the incumbent suite already kills it")])
        self.assertEqual(result["metrics"]["rejected_mutants"], 1)
        self.assertEqual(result["metrics"]["corpus"], "survivors of the incumbent suite")

    def mutant_run(self, row_for):
        """Run the mode with a suite double whose per-run rows come from row_for(source)."""
        self.config["mutant_count"] = 4
        train = {"mutants": [{"line": 3, "after": "        return 11"},
                             {"line": 2, "after": "    if n < 4:"}]}
        heldout = {"mutants": [{"line": 3, "after": "        return 2"},
                               {"line": 2, "after": "    if n < 7:"}]}
        self.ctx.model.side_effect = [train, heldout, {"assertions": [SIMPLE]},
                                      {"assertions": [SIMPLE]}, {"assertions": [SIMPLE, HARD]}]

        def simulate(root, argv, timeout):
            count = int(argv[4])
            source = (root / "fares.py").read_text()
            if argv[5] == h._TEST:
                rows = row_for(source, count)
                if rows is None:
                    return subprocess.CompletedProcess(argv, 1, stdout="")
            else:
                rows = [[source]] * count
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(rows))

        self.ctx.execute.side_effect = simulate
        result = h.run(self.config, self.ctx)
        return result, json.loads(self.ctx.resolve("rejected.json").read_text())

    def test_a_mutant_that_makes_the_suite_raise_is_a_kill_not_an_invalid(self):
        # The same suite ran clean on the source, so an exception on the mutant is a detection.
        def rows(source, count):
            raised = int("return 11" in source)
            return [dict(count=1, runtime=.01, skipped=0, errors=raised, failures=0)] * count

        result, rejected = self.mutant_run(rows)
        self.assertEqual([(r["status"], r["reason"]) for r in rejected],
                         [("killed", "the incumbent suite already kills it")])
        self.assertEqual(result["metrics"]["rejected_reasons"], ["the incumbent suite already kills it"])

    def test_an_invalid_mutant_records_its_reason(self):
        def rows(source, count):
            skipped = 1 if "return 11" in source else 0
            return [dict(count=1, runtime=.01, skipped=skipped, errors=0, failures=0)] * count

        result, rejected = self.mutant_run(rows)
        self.assertEqual([(r["status"], r["reason"]) for r in rejected],
                         [("invalid", "every test was skipped")])
        self.assertIn("every test was skipped", result["metrics"]["rejected_reasons"])

    def test_a_flaky_mutant_records_why_it_was_dropped(self):
        def rows(source, count):
            flaky = "return 11" in source
            failed = dict(count=1, runtime=.01, skipped=0, errors=0, failures=1)
            clean = dict(count=1, runtime=.01, skipped=0, errors=0, failures=0)
            return ([failed] + [clean] * (count - 1)) if flaky else [clean] * count

        result, rejected = self.mutant_run(rows)
        self.assertEqual([(r["status"], r["reason"]) for r in rejected],
                         [("survived", "the suite failed in some runs and not others")])
        self.assertIn("the suite failed in some runs and not others", result["metrics"]["rejected_reasons"])

    def test_a_raise_counts_only_when_most_runs_agree(self):
        def rows(source, count):
            raised = "return 11" in source
            bad = dict(count=1, runtime=.01, skipped=0, errors=1, failures=0)
            clean = dict(count=1, runtime=.01, skipped=0, errors=0, failures=0)
            if not raised:
                return [clean] * count
            # Two of three raise: a detection. One of three is flakiness, not a detection.
            return [bad, bad, clean] if count == 3 else [bad] * count

        result, rejected = self.mutant_run(rows)
        self.assertEqual([(r["status"], r["reason"]) for r in rejected],
                         [("killed", "the incumbent suite already kills it")])

        def one_of_three(source, count):
            raised = "return 11" in source
            bad = dict(count=1, runtime=.01, skipped=0, errors=1, failures=0)
            clean = dict(count=1, runtime=.01, skipped=0, errors=0, failures=0)
            if not raised:
                return [clean] * count
            return [bad, clean, clean] if count == 3 else [clean] * count

        result, rejected = self.mutant_run(one_of_three)
        self.assertEqual([(r["status"], r["reason"]) for r in rejected],
                         [("survived", "the suite failed in some runs and not others")])

    def test_a_tree_whose_runner_fails_says_which_failure_it_was(self):
        def rows(source, count):
            return None if "return 11" in source else [
                dict(count=1, runtime=.01, skipped=0, errors=0, failures=0)] * count

        result, rejected = self.mutant_run(rows)
        self.assertEqual([(r["status"], r["reason"]) for r in rejected],
                         [("invalid", "the runner exited 1 on this tree; dropped rather than counted")])
        self.assertIn("the runner exited 1 on this tree; dropped rather than counted",
                      result["metrics"]["rejected_reasons"])

    def test_a_leader_that_drops_a_blind_kill_fails_even_with_a_gain(self):
        # Retention is the only thing that can fail here: the gain is 25 points, and the leader
        # loses the one held-out mutant the blind proposal caught.
        self.config["mutant_count"] = 8
        self.config["proposals"] = [
            [SIMPLE, "self.assertEqual(subject.fare(2), 0)"],
            [SIMPLE, "self.assertEqual(subject.fare(11), 0)", "self.assertEqual(subject.fare(3), 0)",
             "self.assertEqual(subject.fare(4), 0)", "self.assertEqual(subject.fare(5), 0)"],
        ]
        train = {"mutants": [{"line": 3, "after": "        return 11"},
                             {"line": 3, "after": "        return 12"},
                             {"line": 2, "after": "    if n < 4:"},
                             {"line": 2, "after": "    if n < 7:"}]}
        heldout = {"mutants": [{"line": 3, "after": "        return 2"},
                               {"line": 3, "after": "        return 3"},
                               {"line": 3, "after": "        return 4"},
                               {"line": 2, "after": "    if n < 8:"}]}
        self.ctx.model.side_effect = [train, heldout]

        def simulate(root, argv, timeout):
            count = int(argv[4])
            source = (root / "fares.py").read_text()
            if argv[5] == h._TEST:
                suite = (root / "test_fares.py").read_text()
                killed = any(
                    marker in suite and text in source for marker, text in (
                        ("fare(2), 0", "return 2"), ("fare(3), 0", "return 3"),
                        ("fare(11), 0", "return 11"),
                        ("fare(4), 0", "return 4"), ("fare(5), 0", "if n < 5"))
                )
                row = dict(count=1, runtime=.01, skipped=0, errors=0, failures=int(killed))
            else:
                row = [source]
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps([row] * count))

        self.ctx.execute.side_effect = simulate
        result = h.run(self.config, self.ctx)
        kills = result["metrics"]["heldout_kills"]
        self.assertEqual(len(kills["one_shot"]), 1)
        self.assertGreaterEqual(result["metrics"]["heldout_gain"], 0.10)
        self.assertTrue(set(kills["one_shot"]) - set(kills["leader"]))
        self.assertEqual(result["metrics"]["new_regressions"], ["past"])
        self.assertFalse(result["passed"])
        self.assertIsNone(result["winner"])

    def test_a_mutation_that_does_not_change_the_source_is_refused(self):
        with self.assertRaisesRegex(ValueError, "does not change the source"):
            h._mutant("fares.py", SOURCE, {"line": 3, "after": "        return 0"}, {2, 3, 4}, "model")
        self.assertEqual(h._mutant("fares.py", SOURCE, {"line": 3, "after": "        return 1"},
                                   {2, 3, 4}, "model")["after"], "        return 1")

    def test_the_driver_can_run_a_test_file_that_imports_its_sibling(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "tests").mkdir()
            (root / "tests" / "helper.py").write_text("VALUE = 7\n")
            (root / "tests" / "test_sibling.py").write_text(
                "import unittest\nfrom helper import VALUE\n\n\n"
                "class T(unittest.TestCase):\n    def test_value(self):\n"
                "        self.assertEqual(VALUE, 7)\n")
            result = subprocess.run([sys.executable, "-B", "-c", h._TEST,
                                     str(root / "tests" / "test_sibling.py")],
                                    cwd=str(root), capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            row = json.loads(result.stdout.splitlines()[-1])
            self.assertEqual((row["count"], row["errors"], row["failures"]), (1, 0, 0))

    @unittest.skipUnless(os.getenv("FLYWHEEL_HARDENING_IMAGE"), "set FLYWHEEL_HARDENING_IMAGE to run Docker replay")
    def test_real_lesson_regression_in_pinned_guest(self):
        demo = self.ctx.output / "demo"
        subprocess.run([sys.executable, ROOT / "examples/evolve/hardening/prepare.py", demo], check=True)
        repo = demo / "repo"
        with snapshot(repo, revision(repo, "HEAD")) as root:
            self.ctx.root = root
            self.ctx.resolve = lambda name: demo / name
            image = os.environ["FLYWHEEL_HARDENING_IMAGE"]
            engine = engine_for(image, run=True)
            if engine is None:
                self.skipTest(f"no container engine can inspect {image}; set FLYWHEEL_EVOLVE_ENGINE or make the image visible to docker or podman")
            self.ctx.execute = Sandbox(image, engine)
            result = h.run(json.loads((demo / "step.json").read_text()), self.ctx)
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["metrics"]["new_regressions"], ["345e44b6471bdbbf1f5a1b24946ba531e18fd06b"])
        self.ctx.model.assert_not_called()


if __name__ == "__main__":
    unittest.main()
