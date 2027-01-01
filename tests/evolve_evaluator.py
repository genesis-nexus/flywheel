"""Local evaluator contract checks; run with python3 tests/evolve_evaluator.py."""

from dataclasses import replace
import fcntl
import json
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
from evolve.evaluator import EvaluationError, InstrumentError, evaluate, integrity
from evolve.spec import Evaluator, Gate, Spec


UNIT = "o200k_base_tokens"
IMAGE = "registry.example/evaluator@sha256:" + "a" * 64
SCRIPT_HEADER = """\
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

parser = argparse.ArgumentParser()
parser.add_argument('--program', type=Path, required=True)
parser.add_argument('--out', type=Path, required=True)
args = parser.parse_args()
score_file = args.out / 'score.json'
"""


class EvaluatorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.program = self.root / "candidate.py"
        self.program.write_text("# candidate\n", encoding="utf-8")
        self.script = self.root / "score.py"

    def spec(self, body, *, timeout=5, repeats=1):
        self.script.write_text(SCRIPT_HEADER + textwrap.dedent(body), encoding="utf-8")
        return Spec(
            "owner/name", "a" * 40, self.program.name,
            Evaluator(IMAGE, [sys.executable, str(self.script)], UNIT, timeout, repeats),
            Gate(["check"], True), "maximize", {"candidates": 1},
        )

    def test_passed_is_reported_only_when_the_score_says_true(self):
        for field, expected in (("'passed': True", True), ("'passed': False", False), ("'passed': 1", False), ("", False)):
            spec = self.spec(f"""
                score_file.write_text(json.dumps({{
                    'unit': 'o200k_base_tokens', 'combined_score': 96, 'cases': [], {field}
                }}))
            """)
            self.assertIs(evaluate(spec, self.program, workdir=self.root).passed, expected, field)

    def test_repeats_keep_order_and_median_rows(self):
        spec = self.spec("""
            assert args.program.read_text() == '# candidate\\n'
            assert not list(args.out.iterdir())
            assert os.environ['HOME'] == os.environ['TMPDIR']
            assert not list(Path.home().iterdir())
            assert args.out != Path.home()
            log = Path('runs.jsonl')
            index = len(log.read_text().splitlines()) if log.exists() else 0
            with log.open('a') as stream:
                stream.write(json.dumps([str(args.out), str(Path.home())]) + '\\n')
            score = [1, 5, 3][index]
            score_file.write_text(json.dumps({
                'unit': 'o200k_base_tokens', 'combined_score': score,
                'cases': [{'id': 'repeat-' + str(index), 'found': score, 'tokens': 12},
                          {'id': 'extra', 'found': 0, 'tokens': 8}],
            }))
        """, repeats=3)
        result = evaluate(spec, self.program, workdir=self.root)
        self.assertEqual(result.combined_score, 3)
        self.assertEqual(result.scores, [1, 5, 3])
        self.assertEqual(result.unit, UNIT)
        self.assertEqual(result.cases, [
            {"id": "repeat-2", "found": 3, "tokens": 12},
            {"id": "extra", "found": 0, "tokens": 8},
        ])
        self.assertGreater(result.wall_seconds, 0)
        paths = [path for line in (self.root / "runs.jsonl").read_text().splitlines()
                 for path in json.loads(line)]
        self.assertEqual(len(set(paths)), 6)
        self.assertTrue(all(not Path(path).exists() for path in paths))

    def test_child_environment(self):
        spec = self.spec("""
            score_file.write_text(json.dumps({
                'unit': 'o200k_base_tokens', 'combined_score': 0,
                'cases': [{'id': os.environ.get('SEAT_TOKEN', ''), 'found': 0, 'tokens': 1}],
                'env': sorted(os.environ),
            }))
            # Apple's Python launcher can insert this entry after exec.
            import sys
            extra = {'__CF_USER_TEXT_ENCODING'} if sys.platform == 'darwin' else set()
            assert sorted(set(os.environ) - extra) == ['HOME', 'LANG', 'PATH', 'TMPDIR']
        """)
        with patch.dict(os.environ, {"SEAT_TOKEN": "secret", "GITHUB_TOKEN": "secret"}):
            result = evaluate(spec, self.program, workdir=self.root)
        self.assertEqual(result.cases, [{"id": "", "found": 0, "tokens": 1}])
        self.assertEqual(result.combined_score, 0)

    def test_unit_mismatch_stops_repeats(self):
        spec = self.spec("""
            with Path('calls').open('a') as stream:
                stream.write('run\\n')
            score_file.write_text(json.dumps({
                'unit': 'utf8_bytes', 'combined_score': 4, 'cases': [],
            }))
        """, repeats=3)
        with self.assertRaisesRegex(InstrumentError, "utf8_bytes.*o200k_base_tokens"):
            evaluate(spec, self.program, workdir=self.root)
        self.assertEqual((self.root / "calls").read_text(), "run\n")

    def test_execution_and_score_errors_keep_stderr_tail(self):
        valid = {"unit": UNIT, "combined_score": 2.5, "cases": []}
        payloads = [
            (json.dumps(valid), 7, "status 7"),
            (None, 0, r"score\.json"),
            ("{", 0, r"score\.json"),
            (json.dumps(valid)[:-1] + ', "combined_score": 0}', 0, "duplicate JSON field"),
            (json.dumps(dict(valid, combined_score=True)), 0, "finite number"),
            (json.dumps(valid).replace("2.5", "1e999"), 0, "finite number"),
            (json.dumps(dict(valid, cases=[{"id": "x", "tokens": 2}])), 0, r"cases\[0\]"),
        ]
        payloads.extend(
            (json.dumps({k: v for k, v in valid.items() if k != field}), 0, "requires")
            for field in valid
        )
        for payload, status, message in payloads:
            with self.subTest(payload=payload, status=status):
                body = "sys.stderr.buffer.write(b'discard' + b'x' * 1996 + 'é!\\n'.encode())\n"
                if payload is not None:
                    body += f"score_file.write_text({payload!r}, encoding='utf-8')\n"
                body += f"sys.exit({status})\n"
                with self.assertRaisesRegex(EvaluationError, message) as caught:
                    evaluate(self.spec(body), self.program, workdir=self.root)
                self.assertNotIsInstance(caught.exception, InstrumentError)
                self.assertEqual(caught.exception.stderr_tail, "x" * 1996 + "é!\n")

    def test_timeout_kills_process_group_and_reaps_evaluator(self):
        spec = self.spec("""
            Path('pid').write_text(str(os.getpid()))
            print('waiting', file=sys.stderr, flush=True)
            with Path('descendant.lock').open('w') as lock:
                # The descendant retains this file descriptor after the parent closes it.
                # The lock therefore remains held unless the descendant also dies.
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX)
                subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'],
                                 pass_fds=(lock.fileno(),))
            time.sleep(15)
        """, timeout=1)
        start = time.monotonic()
        with self.assertRaisesRegex(EvaluationError, "timeout: 1 seconds") as caught:
            evaluate(spec, self.program, workdir=self.root)
        self.assertLess(time.monotonic() - start, 2.5)
        self.assertIn("waiting", caught.exception.stderr_tail)
        pid = int((self.root / "pid").read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        with (self.root / "descendant.lock").open("r+") as lock:
            deadline = time.monotonic() + 0.5
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        self.fail("evaluator descendant still holds its lock")
                    time.sleep(0.01)

    def test_injected_runner_and_even_repeats(self):
        spec = self.spec("raise AssertionError('must not be started')", repeats=2)
        scores = iter((7, 2))

        def runner(command, *, cwd, env, timeout):
            self.assertEqual(command[:-4], spec.evaluator.command)
            self.assertEqual(command[-4:-1], ["--program", str(self.program), "--out"])
            self.assertEqual(cwd, self.root.resolve())
            self.assertEqual(timeout, 5)
            self.assertEqual(set(env), {"PATH", "HOME", "TMPDIR", "LANG"})
            score = next(scores)
            (Path(command[-1]) / "score.json").write_text(json.dumps({
                "unit": UNIT, "combined_score": score,
                "cases": [{"id": str(score), "found": score, "tokens": 10}],
            }))
            return subprocess.CompletedProcess(command, 0, stderr=b"")

        result = evaluate(spec, self.program, workdir=self.root, runner=runner)
        self.assertEqual(result.scores, [7, 2])
        self.assertEqual(result.combined_score, 4.5)
        self.assertEqual(result.cases, [{"id": "2", "found": 2, "tokens": 10}])

    def test_integrity_hashes_image_and_first_command_file(self):
        spec = self.spec("""
            score_file.write_text(json.dumps({
                'unit': 'o200k_base_tokens', 'combined_score': 1, 'cases': [],
            }))
        """)
        self.script.write_text(f"#!{sys.executable}\n" + self.script.read_text(), encoding="utf-8")
        self.script.chmod(0o700)
        spec = replace(spec, evaluator=replace(spec.evaluator, command=[str(self.script)]))
        original = integrity(spec)
        self.assertRegex(original, r"^[0-9a-f]{64}$")
        evaluate(spec, self.program, workdir=self.root)
        self.assertEqual(integrity(spec), original)
        other_image = replace(spec, evaluator=replace(spec.evaluator, image=IMAGE.replace("a" * 64, "b" * 64)))
        self.assertNotEqual(integrity(other_image), original)
        with self.script.open("a", encoding="utf-8") as stream:
            stream.write("\n# changed\n")
        self.assertNotEqual(integrity(spec), original)

    def test_command_start_failure_refuses(self):
        spec = self.spec("")
        spec = replace(spec, evaluator=replace(spec.evaluator, command=[str(self.root / "absent")]))
        with self.assertRaisesRegex(EvaluationError, "could not run evaluator"):
            evaluate(spec, self.program, workdir=self.root)


if __name__ == "__main__":
    unittest.main()
