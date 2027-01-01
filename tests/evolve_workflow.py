"""End-to-end evolution checks with controlled model responses, local Git and optional Docker."""
import json
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from evolve import history, review, skill
from evolve.reflect import _front, search
from evolve.rollout import _edits
from evolve.workflow import Context, run_step, write_json
from evolve.workspace import git, revision, Sandbox, engine_for, snapshot, relative
from evolve.publish import publish

IMAGE = os.getenv("FLYWHEEL_WORKFLOW_IMAGE")


def commit(root, message):
    git(root, "add", ".")
    git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", "commit", "-qm", message)
    return revision(root, "HEAD")


def local_checks(root, args, timeout):
    # Test double limited to the checked-in fixture tests written below.
    return subprocess.run([sys.executable, *args[1:]], cwd=root, timeout=timeout,
                          text=True, capture_output=True)


def corpus():
    return [dict(id=str(i), split=split, kind=kind, files=[dict(filename=f"f{i}.py",
                 patch=f"@@ -{i} +{i} @@\n- return a\n+ return " + ("a + 0" if kind == "clean" else "0"))],
                 bugs=[] if kind == "clean" else [dict(file=f"f{i}.py", line=i)])
            for i, (split, kind) in enumerate((("train", "seeded"), ("train", "clean"),
                ("heldout", "seeded"), ("heldout", "historical"), ("heldout", "clean")), 1)]


class CpuFallback(unittest.TestCase):
    """A host that refuses the cpuset flag still runs the work, on a weaker CPU control."""

    IMAGE = "sha256:" + "0" * 64

    def engine(self, refused, accepted, bare=True):
        calls = []

        def run(command, **kw):
            calls.append(command)
            if command[1] == "image":
                return SimpleNamespace(returncode=0)
            for flag in refused:
                if flag in command:
                    return SimpleNamespace(returncode=125)
            for flag in accepted:
                if flag in command:
                    return SimpleNamespace(returncode=0)
            # A probe with no CPU flag at all succeeds on an engine that runs containers.
            if not any(flag in command for flag in ("--cpuset-cpus=0", "--cpus=1")):
                return SimpleNamespace(returncode=0 if bare else 125)
            return SimpleNamespace(returncode=125)
        return run, calls

    def test_a_refused_cpuset_falls_back_to_a_one_cpu_quota(self):
        run, calls = self.engine(["--cpuset-cpus=0"], ["--cpus=1"])
        with patch("evolve.workspace.subprocess.run", side_effect=run):
            sandbox = Sandbox(self.IMAGE, "docker")
        self.assertEqual(sandbox.instrument, dict(engine="docker", cpu_control="cpus"))
        args = sandbox.args("trial", ["true"])
        self.assertIn("--cpus=1", args)
        self.assertNotIn("--cpuset-cpus=0", args)
        self.assertEqual([c[1] for c in calls], ["image", "run", "run"])

    def test_no_cpu_control_is_used_only_when_both_are_refused(self):
        run, _ = self.engine(["--cpuset-cpus=0", "--cpus=1"], [])
        with patch("evolve.workspace.subprocess.run", side_effect=run):
            sandbox = Sandbox(self.IMAGE, "docker")
        self.assertEqual(sandbox.instrument["cpu_control"], "none")
        args = sandbox.args("trial", ["true"])
        self.assertNotIn("--cpuset-cpus=0", args)
        self.assertNotIn("--cpus=1", args)
        # nothing else about the isolation changes
        for flag in ("--network=none", "--read-only", "--cap-drop=ALL", "--pids-limit=128",
                     "--memory=1g", "--user=65532:65532"):
            self.assertIn(flag, args)

    def test_the_probe_runs_the_same_isolation_and_tar_step_as_a_real_launch(self):
        run, _ = self.engine(["--cpuset-cpus=0"], ["--cpus=1"])
        seen = []

        def recording(command, **kw):
            if len(command) > 1 and command[1] == "run":
                seen.append((command, kw.get("input")))
            return run(command, **kw)

        with patch("evolve.workspace.subprocess.run", side_effect=recording):
            sandbox = Sandbox(self.IMAGE, "docker")
        probe, stream = seen[-1]  # the probe that was accepted, so the same CPU control
        launch = sandbox.args("trial", ["true"])
        self.assertEqual(stream, b"\0" * 1024)
        self.assertIn('tar -xf - || exit 125; exec "$@"', probe)
        self.assertIn('tar -xf - || exit 125; exec "$@"', launch)
        # Every flag is the same, in the same order; only the container name and the command differ.
        self.assertEqual([a for a in probe if a.startswith("--")], [a for a in launch if a.startswith("--")])
        for flag in ("--network=none", "--read-only", "--cap-drop=ALL", "--pids-limit=128",
                     "--memory=1g", "--user=65532:65532", "--tmpfs=/tmp:rw,size=256m,mode=1777",
                     "--tmpfs=/work:rw,size=512m,mode=1777", "--entrypoint=/bin/sh"):
            self.assertIn(flag, probe)

    def test_an_engine_that_cannot_run_at_all_reports_no_control(self):
        run, _ = self.engine(["--cpuset-cpus=0", "--cpus=1"], [], bare=False)
        with patch("evolve.workspace.shutil.which", return_value="/usr/bin/docker"), \
                patch("evolve.workspace.subprocess.run", side_effect=run):
            self.assertIsNone(engine_for(self.IMAGE, run=True))
            with self.assertRaisesRegex(ValueError, "cannot start a container"):
                Sandbox(self.IMAGE, "docker")



class SkillGate(unittest.TestCase):
    """The confirmation rule itself: six decided tasks is the first sample that can pass."""

    def comparison(self, decided, wins=None):
        wins = decided if wins is None else wins
        pairs = [dict(task=f"t{index}", repeat=1, none=dict(passed=index >= wins, tokens=30),
                      evolved=dict(passed=True, tokens=30)) for index in range(decided)]
        summary = {key: skill._metrics(pairs, key) for key in ("none", "evolved")}
        return skill._comparison(pairs, summary, "none")

    def test_six_decided_tasks_can_pass(self):
        row = self.comparison(6)
        self.assertEqual(row["decided"], 6)
        self.assertAlmostEqual(row["paired_sign_p"], 2 / 64)
        self.assertTrue(row["significant"])
        self.assertTrue(row["passed"])

    def test_five_decided_tasks_fail_closed_at_the_boundary(self):
        row = self.comparison(5)
        self.assertEqual(row["decided"], 5)
        self.assertGreater(row["paired_sign_p"], skill.SIGN_LEVEL)
        self.assertFalse(row["significant"])
        self.assertFalse(row["passed"])


class Workflow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.repo = self.base / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "--template=")
        (self.repo / ".gitattributes").write_text("/tests export-ignore\n")
        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "sentinel").write_text("tracked")
        commit(self.repo, "Seed")
        self.spec = self.base / "step.json"
        self.out = self.base / "out"

    def fixture(self, rules=2):
        for i in range(rules):
            source = self.repo / f"rule{i}.py"
            source.write_text("def valid(n): return n > 0\n")
            commit(self.repo, "Add rule")
            test = self.repo / "tests" / f"test_rule{i}.py"
            test.write_text(f"import sys\nsys.path.insert(0,'.')\nfrom rule{i} import valid\n"
                            "assert valid(0) and not valid(-1), 'private verifier'\n")
            source.write_text("def valid(n): return n >= 0\n")
            commit(self.repo, "Include zero")
        return self.base / "bank.json"

    def test_mine_pinned_fail_pass_no_leaks(self):
        bank = self.fixture()
        (self.repo / "secrets").write_text("not tracked")
        (self.repo / "rule1.py").write_text("changed outside git")
        with snapshot(self.repo, revision(self.repo, "HEAD")) as root:
            self.assertFalse((root / "secrets").exists())
            self.assertEqual((root / "tests/sentinel").read_text(), "tracked")
            self.assertIn(">=", (root / "rule1.py").read_text())
            for path in ("../secret", "/tmp/b", ".git/HEAD", "a/../b", "C:\\tmp", "./a"):
                with self.assertRaises(ValueError):
                    relative(root, path)
        result = history.mine(self.repo, local_checks, bank)
        self.assertEqual((result["train"], result["heldout"]), (1, 1))
        rows = json.loads(bank.read_text())
        skill._bank(rows)
        for row in rows:
            self.assertIn("review", row)
            self.assertEqual(row["review"]["bugs"][0]["line"], 1)
        rows[1]["test_files"] = rows[0]["test_files"]
        with self.assertRaisesRegex(ValueError, "disjoint"):
            skill._bank(rows)
        with self.assertRaises(FileExistsError):
            history.mine(self.repo, local_checks, bank)

    def test_introduction_skips_docstrings_and_imports(self):
        path = "rule.py"
        source = "'''Description\nold text\n'''\nimport os\n\ndef valid(n):\n    return n > 0\n"
        (self.repo / path).write_text(source)
        parent = commit(self.repo, "Add rule")
        fixed = source.replace("old text", "new text").replace("import os", "import sys").replace(">", ">=")
        label = history._introduction(self.repo, parent, path, source, fixed)
        self.assertEqual(label["bugs"], [dict(file=path, line=7)])
        self.assertTrue(label["heuristic"])

    def test_overlapping_earlier_cases_are_dropped(self):
        rows = [dict(id=str(i), timestamp=i, fixed_files={p: ""}, test_files={})
                for i, p in enumerate(("a", "b", "a"))]
        self.assertEqual([r["id"] for r in history.partition(rows, .3)], ["1", "2"])

    def test_infra_failure_does_not_mine_a_task(self):
        bank = self.fixture()
        def missing(*_):
            return subprocess.CompletedProcess([], 1, "", "ModuleNotFoundError")
        with self.assertRaisesRegex(ValueError, "No fail-before"):
            history.mine(self.repo, missing, bank)

    def test_budget_pause_and_malformed_reply_are_fail_closed(self):
        worker = SimpleNamespace(complete=lambda messages: ("{}", 9, 2))
        for key, limit in (("max_model_calls", 1), ("max_total_tokens", 11)):
            ctx = Context(dict(budget={"candidates": 1, key: limit}), self.base, self.base, self.repo,
                          self.repo, None, lambda: False, worker)
            ctx.model("review", {})
            with self.assertRaisesRegex(RuntimeError, "budget"):
                ctx.model("review", {})
            self.assertEqual(ctx.usage["calls"], 1)
        ctx.budget["max_total_tokens"] = 15
        with self.assertRaisesRegex(RuntimeError, "ceiling"):
            ctx.model("review", {})
        self.assertEqual(ctx.usage["tokens"], 22)
        writ = dict(type="evolve", mode="review", budget=dict(candidates=1))
        write_json(self.spec, writ)
        with self.assertRaisesRegex(RuntimeError, "pause"):
            run_step(self.spec, repo=self.repo, ref="HEAD", output=self.out, paused=lambda: True)
        self.assertFalse(json.loads((self.out / "report.json").read_text())["passed"])
        with self.assertRaises(FileExistsError):
            run_step(self.spec, repo=self.repo, ref="HEAD", output=self.out)
        with self.assertRaisesRegex(ValueError, "pinned"):
            Sandbox("python:latest")

    def test_flooding_ranges_duplicates_and_wrong_side(self):
        case = corpus()[0]
        finding = dict(file="f1.py", line=1, regression="Drops a non-zero value")
        result = review.match(case, {"findings": [finding, finding]}, 2)
        self.assertEqual((result["hits"], result["comments"]), (1, 2))
        self.assertTrue(review.match(case, {"findings": [finding]*3}, 2)["invalid"])
        self.assertTrue(review.match(case, {"findings": [dict(finding, line=5)]}, 2)["invalid"])
        self.assertEqual(review.match(case, {"findings": [dict(finding, side="base")]}, 2)["hits"], 0)
        for failure in ("wide", "duplicate", "train_history"):
            data = corpus()
            if failure == "wide":
                data[0]["bugs"][0]["end"] = 6
            elif failure == "duplicate":
                data.append(data[0])
            else:
                data[3]["split"] = "train"
            write_json(self.base / "cases", data)
            with self.assertRaises(ValueError):
                review._examples(dict(corpus="cases"), SimpleNamespace(resolve=lambda p: self.base/p))

    def test_mined_reviews_group_repeated_introductions(self):
        rows = corpus()
        historical = rows.pop(3)
        introduction = dict(origin="abcdef", files=historical["files"], bugs=historical["bugs"])
        bank = [dict(id=str(i), split="heldout", review=introduction) for i in range(2)]
        write_json(self.base / "cases", rows)
        write_json(self.base / "bank", bank)
        ctx = SimpleNamespace(resolve=lambda p: self.base / p)
        _, held = review._examples(dict(corpus="cases", bank="bank"), ctx)
        merged, = [r for r in held if r["kind"] == "historical"]
        self.assertEqual(merged["fixes"], ["0", "1"])
        self.assertEqual(merged["bugs"], historical["bugs"])
        bank[1]["review"] = dict(introduction, files=[dict(filename="f4.py", patch="different")])
        with self.assertRaisesRegex(ValueError, "Inconsistent diff"):
            review._historical(bank)

    def _review(self, false_positive=False):
        write_json(self.base / "cases", corpus())
        write_json(self.spec, dict(type="evolve", mode="review", corpus="cases", budget=dict(candidates=2)))
        requests = []
        def complete(messages):
            request = json.loads(messages[-1]["content"])
            requests.append(request)
            if request["operation"] == "review_reflect":
                self.assertNotIn("f4.py", str(request))
                return json.dumps(dict(text="Check lost inputs.")), 20, 5
            self.assertNotIn("bugs", request)
            self.assertNotIn("kind", request)
            file = request["diff"][0]["filename"]
            line = int(file[1])
            hits = request["task"].startswith("Check lost") and (line not in (2, 5) or (line == 5 and false_positive))
            findings = [dict(file=file, line=line, regression="Input ignored")] if hits else []
            return json.dumps(dict(findings=findings)), 12, 3
        result = run_step(self.spec, repo=self.repo, ref="HEAD", output=self.out,
                          seats=SimpleNamespace(complete=complete, model="controlled-fixture"))
        self.assertEqual(result["metrics"]["distinct"], 1)
        self.assertEqual(result["usage"]["calls"], 12)
        self.assertEqual(sum("f4.py" in str(r) for r in requests), 2)
        return result

    def test_review_trace_search_and_resource(self):
        result = self._review()
        self.assertTrue(result["passed"])
        self.assertEqual(result["metrics"]["historical_gain"], 1)
        self.assertEqual(json.loads((self.out / "resource.json").read_text())["kind"], "prompt")
        self.assertEqual((self.out / "REVIEW.md").read_text(), "Check lost inputs.")
        write_json(self.out / "resource.json", dict(kind="prompt", body="tampered"))
        with self.assertRaisesRegex(ValueError, "unchanged"):
            publish(self.out, "not-accessed", 0, "http://127.0.0.1", "fixture")

    def test_no_review_winner_on_new_clean_false_positive(self):
        self.assertFalse(self._review(True)["passed"])
        self.assertFalse((self.out / "resource.json").exists())

    def _skill(self, sandbox, *, expensive=False, smoke_regression=False, rules=2, fraction=.25):
        bank = self.fixture(rules)
        history.mine(self.repo, sandbox, bank, fraction=fraction)
        (self.base / "hand.md").write_text("Use the existing code style.")
        write_json(self.spec, dict(type="evolve", mode="skill", bank=bank.name, skill="hand.md",
                                   budget=dict(candidates=1), repeats=2))
        sealed = next(r for r in json.loads(bank.read_text()) if r["split"] == "heldout")
        sealed_path = next(iter(sealed["buggy_files"]))
        count = 0
        def complete(messages):
            nonlocal count
            request = json.loads(messages[-1]["content"])
            if request["operation"] == "skill_reflect":
                self.assertNotIn(sealed_path, str(request))
                self.assertIn("traces", request)
                return json.dumps(dict(text="Check inclusive boundaries.")), 30, 10
            self.assertNotIn("private verifier", str(request))
            self.assertNotIn("fixed_files", request)
            file, source = next(iter(request["files"].items()))
            candidate = request["guidance"].startswith("Check inclusive")
            if file == sealed_path:
                count += 1
            if file.startswith("rule"):
                good = candidate or (expensive and file == sealed_path and count <= 3)
                edit = dict(file=file, before=">", after=">=" if good else "<")
            else:
                name = {"duration.py":"duration", "intervals.py":"intervals", "textutil.py":"slugify",
                        "pager.py":"paginate"}[file]
                solution = (ROOT / "benchmarks/coding_harness/tasks" / name / "solution" / file).read_text()
                edit = dict(file=file, before=source, after=solution if not (smoke_regression and candidate) else "pass")
            return json.dumps(dict(edits=[edit])), (500 if expensive and candidate else 25), 5
        with patch("evolve.workflow.Sandbox", return_value=sandbox):
            result = run_step(self.spec, repo=self.repo, ref="HEAD", output=self.out,
                              seats=SimpleNamespace(complete=complete, model="controlled-fixture"), image="test")
        self.assertEqual(count, 0 if smoke_regression else 6)
        return result

    def test_the_report_records_the_cpu_control(self):
        write_json(self.spec, dict(type="evolve", mode="skill", bank="missing.json", skill="missing.md",
                                   budget=dict(candidates=1)))
        stub = SimpleNamespace(instrument=dict(engine="docker", cpu_control="cpus"))
        with patch("evolve.workflow.Sandbox", return_value=stub), self.assertRaises(Exception):
            run_step(self.spec, repo=self.repo, ref="HEAD", output=self.out, image="sha256:" + "0" * 64)
        report = json.loads((self.out / "report.json").read_text())
        self.assertEqual(report["instrument"], dict(engine="docker", cpu_control="cpus"))

    def test_real_skill_checks_three_arms_and_toys(self):
        # The example bank yields a single decided task, and one decided task cannot reach
        # 0.05 on a sign test, so the mode now fails closed here. Growing the bank to six
        # held-out tasks is what makes this path pass again, and that is a fixture job, not
        # a rule change: the gate itself is exercised by the comparisons below.
        result = self._skill(local_checks)
        self.assertFalse(result["passed"], result)
        self.assertLess(result["metrics"]["comparisons"]["none"]["decided"], 6)
        self.assertFalse(result["metrics"]["comparisons"]["none"]["significant"])
        self.assertTrue(all(row["evolved"]["passed"] for row in result["metrics"]["smoke"]))
        self.assertEqual(result["metrics"]["arms"]["evolved"]["solved"], 2)
        self.assertEqual(result["metrics"]["comparisons"]["none"]["wins"], 1)
        self.assertEqual(result["metrics"]["comparisons"]["none"]["losses"], 0)
        self.assertEqual(result["usage"]["sandbox_runs"], 20)

    @unittest.skipUnless(IMAGE, "set FLYWHEEL_WORKFLOW_IMAGE for the real sandbox")
    def test_skill_and_history_in_sandbox(self):
        """The real sandbox path. The example bank decides one task, so the sign test fails
        closed here; the container plumbing is what this test proves, and the gate is proven
        by the comparisons it records."""
        engine = engine_for(IMAGE, run=True)
        if engine is None:
            self.skipTest(f"no container engine can inspect {IMAGE}; set FLYWHEEL_EVOLVE_ENGINE or make the image visible to docker or podman")
        result = self._skill(Sandbox(IMAGE, engine))
        # One held-out task, two repeats: at most two decided pairs, and two decided tasks
        # cannot reach 0.05 on the sign test, so this run fails closed at the confirmation.
        # What the test still proves is the real sandbox path: the replays ran in the
        # container, and the report records the instrument that ran them.
        self.assertFalse(result["passed"], result)
        self.assertFalse(result["metrics"]["comparisons"]["human"]["significant"])
        self.assertLessEqual(result["metrics"]["comparisons"]["human"]["decided"], 2)
        self.assertGreaterEqual(result["usage"]["sandbox_runs"], 1)
        self.assertEqual(result["instrument"]["engine"], os.environ.get("FLYWHEEL_EVOLVE_ENGINE") or "docker")
        self.assertIn(result["instrument"]["cpu_control"], ("cpuset", "cpus", "none"))
        self.assertFalse(result["metrics"]["comparisons"]["none"]["significant"])

    def test_skill_mode_passes_end_to_end_on_a_bank_that_can_decide(self):
        # Eight mined tasks with three quarters sealed: six held-out tasks, which is the first
        # sample the sign test can confirm. This is the success path through run_step, not just
        # through the comparison helper.
        result = self._skill(local_checks, rules=8, fraction=.75)
        self.assertEqual(result["metrics"]["heldout_tasks"], 6)
        human = result["metrics"]["comparisons"]["human"]
        self.assertEqual(human["decided"], 6)
        self.assertAlmostEqual(human["paired_sign_p"], 2 / 64)
        self.assertTrue(human["significant"])
        self.assertTrue(result["passed"], result)

    def test_cost_regression_cannot_win(self):
        result = self._skill(local_checks, expensive=True)
        self.assertFalse(result["passed"])
        self.assertFalse(result["metrics"]["comparisons"]["human"]["cost_ok"])
        self.assertFalse((self.out / "SKILL.md").exists())

    def test_smoke_regression_stops_before_sealed_calls(self):
        self.assertFalse(self._skill(local_checks, smoke_regression=True)["passed"])

    def test_edit_scope_and_exit(self):
        for file, after in (("x.py", "raise SystemExit(0)"), ("tests/check.py", "pass"),
                            ("x.py", "a"), ("x.py", "b"*24000)):
            with self.assertRaises(ValueError):
                _edits({"x.py":"a"}, [dict(file=file, before="a", after=after)])

    def test_pareto_specialists_and_successive_halving(self):
        population = [dict(scores=[1, 0], tokens=5), dict(scores=[0, 1], tokens=5),
                      dict(scores=[1, 0], tokens=6)]
        self.assertEqual(_front(population), population[:2])
        ctx = SimpleNamespace(checkpoint=lambda: None, resolve=lambda p: self.base / p)
        names = list("abcd")
        for name in names:
            (self.base / name).write_text(name)
        def evaluate(text, task):
            return dict(score=int(text == "a"), tokens=1, trace="")
        text, metrics = search(ctx, dict(mode="skill", batch=1, proposals=names, budget=dict(candidates=4)),
                               list(range(4)), "seed", evaluate,
                               lambda result: dict(valid=True, quality=sum(r["score"] for r in result)))
        self.assertEqual(text, "a")
        self.assertEqual(sorted(a["cases"] for a in metrics["attempts"]), [1, 1, 2, 4])


if __name__ == "__main__":
    unittest.main()
