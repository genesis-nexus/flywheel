"""Offline tests for the evolve spec parser and validation CLI."""

import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from evolve.spec import Spec, SpecError, load


def valid_spec():
    return {
        "repository": "owner/name",
        "base_revision": "a0" * 20,
        "program": "src/program.py",
        "evaluator": {
            "image": "registry.example/evaluator@sha256:" + "a1" * 32,
            "command": ["evaluate", "src/program.py"],
            "unit": "o200k_base_tokens",
            "timeout_seconds": 3600,
            "repeats": 1,
        },
        "gate": {"command": ["check"], "required": True},
        "direction": "maximize",
        "budget": {"candidates": 500, "wall_clock_minutes": 1},
    }


class SpecTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(TemporaryDirectory()))

    def write_spec(self, values, name="spec.json"):
        path = self.work / name
        path.write_text(json.dumps(values), encoding="utf-8")
        return path

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", "-m", "evolve.spec", *args],
            cwd=ROOT, capture_output=True, text=True, timeout=10,
        )

    def assert_refusal(self, result, field):
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertEqual(len(result.stderr.splitlines()), 1, result.stderr)
        self.assertIn(field, result.stderr)

    def test_round_trip(self):
        values = valid_spec()
        parsed = load(self.write_spec(values))
        self.assertIsInstance(parsed, Spec)
        self.assertEqual(parsed.program, values["program"])
        self.assertEqual(parsed.as_dict(), values)
        parsed.as_dict()["evaluator"]["command"].clear()
        self.assertEqual(parsed.as_dict(), values)

    def test_alternative_unit_and_single_budget_limits(self):
        for index, (field, maximum) in enumerate((
            ("candidates", 500), ("wall_clock_minutes", 1440),
            ("max_model_calls", 10000), ("max_total_tokens", 50000000),
        )):
            with self.subTest(field=field):
                values = valid_spec()
                values["evaluator"]["unit"] = "utf8_bytes"
                values["evaluator"]["timeout_seconds"] = 1
                values["evaluator"]["repeats"] = 5
                values["budget"] = {field: maximum}
                self.assertEqual(load(self.write_spec(values, f"valid-{index}.json")).as_dict(), values)

    def test_field_refusals(self):
        cases = (
            ("repository", "/name"),
            ("repository", "owner/"),
            ("repository", "a/b/c"),
            ("base_revision", "A" * 40),
            ("base_revision", "a" * 39),
            ("program", "/src/program.py"),
            ("program", "src/../program.py"),
            ("program", "src/program.txt"),
            ("program", r"C:\src\program.py"),
            ("evaluator", []),
            ("evaluator.image", "evaluator:latest"),
            ("evaluator.image", "evaluator@sha256:" + "a" * 63),
            ("evaluator.image", "evaluator@sha256:" + "g" * 64),
            ("evaluator.command", "evaluate"),
            ("evaluator.command", []),
            ("evaluator.command", [""]),
            ("evaluator.command", [42]),
            ("evaluator.unit", "tokens"),
            ("evaluator.timeout_seconds", 0),
            ("evaluator.timeout_seconds", 3601),
            ("evaluator.timeout_seconds", True),
            ("evaluator.repeats", 0),
            ("evaluator.repeats", 6),
            ("evaluator.repeats", 1.0),
            ("gate", None),
            ("gate.command", []),
            ("gate.command", [""]),
            ("gate.required", False),
            ("gate.required", 1),
            ("direction", "minimize"),
            ("budget", []),
            ("budget", {}),
            ("budget", {"unknown": 1}),
            ("budget.candidates", 501),
            ("budget.wall_clock_minutes", 1441),
            ("budget.max_model_calls", 10001),
            ("budget.max_total_tokens", 50000001),
            ("budget.max_total_tokens", False),
        )
        for index, (field, value) in enumerate(cases):
            with self.subTest(field=field, value=value):
                values = valid_spec()
                section, dot, key = field.partition(".")
                target = values[section] if dot else values
                target[key if dot else section] = value
                path = self.write_spec(values, f"invalid-{index}.json")
                with self.assertRaisesRegex(SpecError, "^" + re.escape(field) + r"\b"):
                    load(path)

    def test_unreadable_or_invalid_json(self):
        malformed = self.work / "malformed.json"
        malformed.write_text("{\n", encoding="utf-8")
        non_object = self.write_spec([], "array.json")
        for path in (self.work / "missing.json", malformed, non_object):
            with self.subTest(path=path.name), self.assertRaisesRegex(SpecError, "^spec "):
                load(path)

    def test_cli_success_and_refusal(self):
        values = valid_spec()
        path = self.write_spec(values)
        accepted = self.cli(path)
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertEqual(accepted.stderr, "")
        self.assertEqual(json.loads(accepted.stdout), values)

        values["evaluator"]["image"] = "evaluator:latest"
        self.assert_refusal(self.cli(self.write_spec(values)), "evaluator.image")

    def test_program_markers(self):
        values = valid_spec()
        path = self.write_spec(values)
        program = self.work / values["program"]
        program.parent.mkdir()
        args = (path, "--check-program", self.work)
        self.assert_refusal(self.cli(*args), "program")

        start = "    # EVOLVE-BLOCK-START\n"
        end = "    # EVOLVE-BLOCK-END\n"
        source = "def candidate():\n" + start + "    return 1\n" + end
        program.write_text(source, encoding="utf-8")
        accepted = self.cli(*args)
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertEqual(accepted.stderr, "")
        self.assertEqual(json.loads(accepted.stdout), values)

        for content, field in (
            (source.replace(start, ""), "EVOLVE-BLOCK-START"),
            (source.replace(end, ""), "EVOLVE-BLOCK-END"),
            (source.replace(start, start * 2), "EVOLVE-BLOCK-START"),
            (source.replace(end, end * 2), "EVOLVE-BLOCK-END"),
            (end + start, "EVOLVE-BLOCK-START"),
            ('print("EVOLVE-BLOCK-START")\n' + end, "EVOLVE-BLOCK-START"),
        ):
            with self.subTest(content=content):
                program.write_text(content, encoding="utf-8")
                self.assert_refusal(self.cli(*args), field)

    def test_cli_has_no_network_processes_or_third_party_imports(self):
        values = valid_spec()
        path = self.write_spec(values)
        program = self.work / values["program"]
        program.parent.mkdir()
        program.write_text("# EVOLVE-BLOCK-START\npass\n# EVOLVE-BLOCK-END\n", encoding="utf-8")
        # Use a fresh interpreter so cached imports cannot hide dependencies.
        probe = """
import runpy
import sys

violations = []
allowed = sys.stdlib_module_names | {'evolve'}

def forbid(action):
    violations.append(action)
    raise AssertionError(f'Unexpected action: {action}')

class StdlibOnly:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] not in allowed:
            forbid(f'import {fullname}')
        return None

def audit(event, args):
    if event.startswith('socket.') or event in {
        'subprocess.Popen', 'os.system', 'os.fork', 'os.forkpty',
        'os.posix_spawn', 'os.exec', 'os.spawn', 'os.startfile',
    }:
        forbid(event)

sys.argv = ['evolve.spec', *sys.argv[1:]]
sys.meta_path.insert(0, StdlibOnly())
sys.addaudithook(audit)
try:
    runpy.run_module('evolve.spec', run_name='__main__', alter_sys=True)
finally:
    assert not violations, violations
"""
        result = subprocess.run(
            [sys.executable, "-B", "-S", "-c", probe, path, "--check-program", self.work],
            cwd=ROOT, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout), values)


if __name__ == "__main__":
    unittest.main()
