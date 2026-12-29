"""Offline run wiring checks; run with python3 tests/evolve_run.py."""

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
import json
import fcntl
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import evolve.run as wiring
from evolve.engine import Engine, Outcome, Proposal
from evolve.evaluator import Evaluation, EvaluationError, InstrumentError, integrity
from evolve.log import Job, read_jobs
from evolve.proposer import ProposalError, Proposer
from evolve.spec import Evaluator, Gate, Spec, SpecError


class RunTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.workdir = self.root / "work"
        self.workdir.mkdir()
        self.program = self.workdir / "candidate.py"
        self.program.write_text("# candidate\n", encoding="utf-8")
        self.log_path = self.root / "jobs.sqlite"
        self.profile = {"subscription": {"accounts": ["coder1", "coder2"]}, "model": "test-model"}
        self.outcome = Outcome("budget", 1, 1, 0, 0, 0, 0.0)
        self.seats = self.replace_component("Seats")
        self.proposer = self.replace_component("Proposer")
        self.engine = self.replace_component("Engine")
        self.in_image = self.replace_component("_in_image")

    def replace_component(self, name):
        replacement = patch.object(wiring, name, autospec=True)
        self.addCleanup(replacement.stop)
        return replacement.start()

    def spec(self, body="pass", *, timeout=5):
        script = self.root / "gate.py"
        script.write_text(textwrap.dedent(body), encoding="utf-8")
        return Spec(
            "owner/name", "a" * 40, self.program.name,
            Evaluator("example/evaluator@sha256:" + "b" * 64, [str(self.program)], "utf8_bytes", timeout, 1),
            Gate([sys.executable, "-I", str(script)], True), "maximize", {"candidates": 1},
        )

    def run_job(self, spec, **kwargs):
        return wiring.run(spec, base=self.root, log_path=self.log_path, profile=self.profile, **kwargs)

    def run_gate(self, spec):
        def run():
            nonlocal result
            kwargs = self.engine.call_args.kwargs
            result = kwargs["gate"](self.program, self.workdir)
            kwargs["job"].finish("budget")
            return self.outcome

        result = None
        self.engine.return_value.run.side_effect = run
        self.assertIs(self.run_job(spec), self.outcome)
        return result

    def test_wires_job_and_components_with_stable_population_path(self):
        spec = self.spec()

        def paused():
            return True

        def run():
            kwargs = self.engine.call_args.kwargs
            self.assertIs(kwargs["paused"], paused)
            run_evaluation = kwargs["evaluate"]
            with patch.object(wiring, "evaluate", return_value=Evaluation(35, [35], "utf8_bytes", [], 0)) as evaluate:
                self.assertIs(run_evaluation(spec, self.program, workdir=self.workdir), evaluate.return_value)
                evaluate.assert_called_once_with(
                    spec, self.program, workdir=self.workdir, runner=self.in_image.return_value,
                )
            self.assertIs(kwargs["propose"], self.proposer.return_value.propose)
            self.seats.assert_called_with(["coder1", "coder2"], "test-model", lease=kwargs["job"].id)
            kwargs["job"].finish("budget")
            return self.outcome

        self.engine.return_value.run.side_effect = run
        for _ in range(2):
            self.assertIs(self.run_job(spec, paused=paused), self.outcome)
            self.assertEqual(self.engine.call_args.args, (spec,))
            self.assertEqual(self.engine.call_args.kwargs["base"], self.root)
            self.proposer.assert_called_with(
                spec, base=self.root, seats=self.seats.return_value,
                db_path=self.root / "jobs.sqlite.program-db",
            )
        jobs = read_jobs(self.log_path)
        self.assertEqual(len(jobs), 2)
        for row in jobs:
            self.assertEqual(row["evaluator_digest"], integrity(spec))
            self.assertEqual(row["stop_reason"], "budget")

    def run_with_seed(self, scores):
        seed = b"# EVOLVE-BLOCK-START\nvalue = 1\n# EVOLVE-BLOCK-END\n"
        self.engine.side_effect = Engine
        # An unchanged proposal reaches evaluation without running the gate.
        self.proposer.return_value.propose.return_value = Proposal(seed.decode(), 1, 1, 1)
        spec = self.spec()
        spec = replace(spec, evaluator=replace(spec.evaluator, repeats=3), budget={"candidates": 2})
        git = subprocess.CompletedProcess(["git", "show"], 0, stdout=seed)
        with patch("evolve.engine.subprocess.run", return_value=git), patch.object(
            wiring, "evaluate", side_effect=[
                Evaluation(35, scores, "utf8_bytes", [], 0),
                Evaluation(35, [35, 30, 35], "utf8_bytes", [], 0),
            ],
        ):
            return self.run_job(spec)

    def test_stable_seed_runs_and_does_not_check_candidate_spread(self):
        outcome = self.run_with_seed([35, 34, 35])
        self.assertEqual((outcome.stop_reason, outcome.candidates), ("budget", 2))
        self.proposer.return_value.propose.assert_called_once()

    def test_unstable_seed_errors_before_proposing(self):
        with self.assertRaisesRegex(ProposalError, r"Unstable seed: repeat scores \[35, 33, 35\]"):
            self.run_with_seed([35, 33, 35])
        row, = read_jobs(self.log_path)
        self.assertEqual(row["stop_reason"], "error")
        self.proposer.return_value.propose.assert_not_called()

    def test_failed_seed_stops_before_proposing(self):
        self.engine.side_effect = Engine
        git = subprocess.CompletedProcess(["git", "show"], 0, stdout=b"# EVOLVE-BLOCK-START\n# EVOLVE-BLOCK-END\n")
        with patch("evolve.engine.subprocess.run", return_value=git), patch.object(
            wiring, "evaluate", side_effect=EvaluationError("evaluator exited with status 2"),
        ), self.assertRaisesRegex(ProposalError, "Seed could not be scored: evaluator exited with status 2"):
            self.run_job(replace(self.spec(), budget={"candidates": 3}))
        self.assertEqual(read_jobs(self.log_path)[0]["stop_reason"], "error")
        self.proposer.return_value.propose.assert_not_called()

    def test_missing_openevolve_reports_install_command(self):
        self.proposer.side_effect = Proposer
        seed = subprocess.CompletedProcess(["git", "show"], 0, stdout=b"# seed\n")
        with patch("evolve.proposer.subprocess.run", return_value=seed), patch(
            "evolve.proposer._library", side_effect=ModuleNotFoundError("No module named 'openevolve'"),
        ), self.assertRaisesRegex(ProposalError, r"pip install -r evolve/requirements\.txt"):
            self.run_job(self.spec())
        self.assertEqual(read_jobs(self.log_path)[0]["stop_reason"], "error")
        self.engine.assert_not_called()

    def test_unpinned_image_never_opens_job(self):
        spec = self.spec()
        spec = replace(spec, evaluator=replace(spec.evaluator, image="example/evaluator:latest"))
        with patch.object(wiring.log, "open_job") as open_job:
            with self.assertRaisesRegex(SpecError, "pinned by digest"):
                self.run_job(spec)
            open_job.assert_not_called()
        self.assertFalse(self.log_path.exists())

    def test_engine_failure_finishes_job_and_reraises(self):
        failure = RuntimeError("engine broke")
        self.engine.return_value.run.side_effect = failure
        with self.assertRaises(RuntimeError) as caught:
            self.run_job(self.spec())
        self.assertIs(caught.exception, failure)
        self.assertEqual(read_jobs(self.log_path)[0]["stop_reason"], "error")

    def test_engine_failure_does_not_finish_completed_job_again(self):
        failure = RuntimeError("engine broke after finishing")

        def run():
            self.engine.call_args.kwargs["job"].finish("pause")
            raise failure

        self.engine.return_value.run.side_effect = run
        with patch.object(Job, "finish", autospec=True, side_effect=Job.finish) as finish:
            with self.assertRaises(RuntimeError) as caught:
                self.run_job(self.spec())
            self.assertIs(caught.exception, failure)
            finish.assert_called_once_with(self.engine.call_args.kwargs["job"], "pause")
        self.assertEqual(read_jobs(self.log_path)[0]["stop_reason"], "pause")

    def test_gate_success_uses_workdir_and_fresh_scrubbed_environment(self):
        spec = self.spec("""
            import os
            from pathlib import Path

            assert Path('candidate.py').is_file()
            Path('seat-token').write_text(os.environ.get('SEAT_TOKEN', ''))
            assert sorted(os.environ) == ['HOME', 'LANG', 'PATH', 'TMPDIR']
            home = Path.home()
            assert home == Path(os.environ['TMPDIR'])
            assert not list(home.iterdir())
            Path('home').write_text(str(home))
        """)
        with patch.dict(os.environ, {"SEAT_TOKEN": "secret", "PATH": "/parent-only"}):
            self.assertIsNone(self.run_gate(spec))
            home = Path((self.workdir / "home").read_text())
            self.assertFalse(home.exists())
            self.assertIsNone(self.run_gate(spec))
        self.assertEqual((self.workdir / "seat-token").read_text(), "")
        next_home = Path((self.workdir / "home").read_text())
        self.assertNotEqual(home, next_home)
        self.assertFalse(next_home.exists())

    def test_gate_failure_reports_status_and_only_last_2000_bytes_on_one_line(self):
        spec = self.spec("""
            import os
            import sys

            os.write(1, b'discard-' + b'x' * 1992)
            os.write(2, 'é\\nlast\\n'.encode('utf-8'))
            sys.exit(3)
        """)
        self.assertEqual(self.run_gate(spec), "gate exited with status 3: " + "x" * 1992 + "é last")

    def test_gate_timeout_reaps_child_and_kills_process_group(self):
        spec = self.spec("""
            import fcntl
            import os
            from pathlib import Path
            import subprocess
            import sys
            import time

            with Path('descendant.lock').open('w') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'],
                                 pass_fds=(lock.fileno(),))
                Path('pid').write_text(str(os.getpid()))
                print('waiting', flush=True)
                time.sleep(15)
        """, timeout=1)
        self.assertRegex(self.run_gate(spec), r"timed out.*1 seconds.*waiting")
        pid = int((self.workdir / "pid").read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        # The descendant inherits the lock, so it cannot still be running
        # when a separately opened handle can take it.
        with (self.workdir / "descendant.lock").open("r+") as lock:
            deadline = time.monotonic() + 1
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        self.fail("gate descendant still holds its lock")
                    time.sleep(0.01)


class InImageTests(unittest.TestCase):
    image = "evaluator:tag@sha256:" + "b" * 64
    command = ["python3", "/opt/score.py", "--program", "/work/p.py", "--out", "/work/out"]

    def make(self, *codes):
        found = [subprocess.CompletedProcess([], code) for code in codes]
        with patch.object(wiring.subprocess, "run", side_effect=found):
            return wiring._in_image(self.image)

    def test_runs_the_command_in_an_isolated_container(self):
        runner = self.make(1, 0)  # Only the bare image ID resolves, as for a local build.
        with patch.object(wiring, "_run") as run:
            runner(self.command, cwd="/work", env={}, timeout=9)
        wrapped, = run.call_args.args
        image = wrapped.index("sha256:" + "b" * 64)
        self.assertEqual(wrapped[image + 1:], ["python3", "/opt/score.py", "--program", "/candidate/program.py",
                                               "--out", "/out"])
        for option in ("--network=none", "--read-only", "--cap-drop=ALL", "--pull=never", "--memory=1g"):
            self.assertIn(option, wrapped[:image])
        self.assertIn("/work/p.py:/candidate/program.py:ro", wrapped)
        self.assertEqual(run.call_args.kwargs["timeout"], 9)

    def test_rootless_podman_keeps_the_caller_id(self):
        for engine, uid, expected in (("podman", 1000, True), ("podman", 0, False), ("docker", 1000, False)):
            found = subprocess.CompletedProcess([], 0)
            with patch.object(wiring.subprocess, "run", return_value=found), patch.object(
                wiring.os, "getuid", return_value=uid,
            ), patch.object(wiring, "_run") as run:
                wiring._in_image(self.image, engine)(self.command, cwd="/work", env={}, timeout=9)
            self.assertEqual("--userns=keep-id" in run.call_args.args[0], expected, (engine, uid))

    @unittest.skipUnless(os.environ.get("FLYWHEEL_EVOLVE_IMAGE"), "set FLYWHEEL_EVOLVE_IMAGE to a built <tag>@sha256:<id>")
    def test_real_container_scores_the_seed_policy(self):
        """Preflight on the worker: FLYWHEEL_EVOLVE_ENGINE picks docker (the default) or podman."""
        policy = Path(__file__).resolve().parents[1] / "evolve/targets/world_policy.py"
        spec = Spec(
            "owner/name", "a" * 40, "policy.py",
            Evaluator(os.environ["FLYWHEEL_EVOLVE_IMAGE"], ["python3", "/opt/evolve/score_world.py"], "utf8_bytes", 300, 1),
            Gate(["true"], True), "maximize", {"candidates": 1},
        )
        runner = wiring._in_image(spec.evaluator.image, os.environ.get("FLYWHEEL_EVOLVE_ENGINE", "docker"))
        with tempfile.TemporaryDirectory() as directory:
            program = Path(directory) / spec.program
            program.write_bytes(policy.read_bytes())
            result = wiring.evaluate(spec, program, workdir=Path(directory), runner=runner)
        self.assertEqual(result.combined_score, 0)

    def test_missing_image_is_refused(self):
        with self.assertRaisesRegex(ValueError, "not on this machine"):
            self.make(1, 1)

    def test_timeout_kills_the_container(self):
        runner = self.make(0)
        with patch.object(wiring, "_run", side_effect=subprocess.TimeoutExpired("docker", 9)), patch.object(
            wiring.subprocess, "run",
        ) as kill, self.assertRaises(subprocess.TimeoutExpired):
            runner(self.command, cwd="/work", env={}, timeout=9)
        self.assertEqual(kill.call_args.args[0][:2], ["docker", "kill"])


class CommandTests(unittest.TestCase):
    """The evolve run command reports an unstable seed as one line, not a traceback."""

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

    def run_spec(self):
        from cli.main import main

        path = self.state.parent / "job.json"
        path.write_text(json.dumps({
            "repository": self.profile["repository"], "base_revision": self.profile["revision"],
            "program": "example.py", "direction": "maximize", "budget": {"candidates": 2},
            "evaluator": {"image": "example/evaluator@sha256:" + "b" * 64, "command": ["evaluate"],
                          "unit": "utf8_bytes", "timeout_seconds": 2, "repeats": 1},
            "gate": {"command": ["check"], "required": True},
        }), encoding="utf-8")
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            code = main(["evolve", "run", str(path)])
        return code, output.getvalue()

    def test_unit_drift_is_one_error_line_without_a_traceback(self):
        with patch("evolve.run.run", side_effect=InstrumentError("unstable seed")) as run, \
                patch("evolve.winner.hand_off") as hand_off:
            code, output = self.run_spec()
        run.assert_called_once()
        hand_off.assert_not_called()
        self.assertEqual(code, 1, output)
        self.assertNotIn("Traceback", output)
        self.assertEqual(len(output.splitlines()), 1, output)
        self.assertTrue(output.startswith("flywheel: "), output)
        self.assertIn("different unit", output)
        self.assertIn("unstable", output)
        self.assertIn("Re-run the same seed", output)


if __name__ == "__main__":
    unittest.main()
