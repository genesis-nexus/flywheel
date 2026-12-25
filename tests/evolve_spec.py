"""Parser and CLI checks; run with python3 tests/evolve_spec.py."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from evolve.spec import Spec, SpecError, load

START = "EVOLVE-BLOCK-START"
END = "EVOLVE-BLOCK-END"


def valid_spec():
    return {
        "repository": "owner/name",
        "base_revision": "a1" * 20,
        "program": "src/program.py",
        "evaluator": {
            "image": "registry.example/evaluator@sha256:" + "aB" * 32,
            "command": ["score", "--json"],
            "unit": "utf8_bytes",
            "timeout_seconds": 3600,
            "repeats": 5,
        },
        "gate": {"command": ["check"], "required": True},
        "direction": "maximize",
        "budget": {"candidates": 500},
    }


class SpecTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.checkout = Path(tmp.name)
        self.path = self.checkout / "spec.json"
        self.program = self.checkout / valid_spec()["program"]
        self.program.parent.mkdir()

    def cli(self, path, *args):
        return subprocess.run(
            [sys.executable, "-B", "-m", "evolve.spec", str(path), *args],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )

    def assert_refusal(self, result, field):
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stdout, "")
        lines = result.stderr.splitlines()
        self.assertEqual(len(lines), 1, result.stderr)
        self.assertIn(field, lines[0])

    def test_round_trip(self):
        data = valid_spec()
        self.path.write_text(json.dumps(data), encoding="utf-8")
        spec = load(self.path)
        self.assertIsInstance(spec, Spec)
        self.assertEqual(spec.as_dict(), data)
        result = self.cli(self.path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout), data)

    def test_optional_confirmation(self):
        data = valid_spec()
        data["confirm"] = {"command": ["score", "--confirm"], "minimum": 60}
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(load(self.path).as_dict(), data)
        for bad, field in ((None, "confirm"), ({"minimum": 60}, "confirm.command"),
                           ({"command": ["score"]}, "confirm.minimum"),
                           ({"command": ["score"], "minimum": 0}, "confirm.minimum")):
            data["confirm"] = bad
            self.path.write_text(json.dumps(data), encoding="utf-8")
            self.assert_refusal(self.cli(self.path), field)

    def test_second_unit_and_all_budget_fields(self):
        data = valid_spec()
        data["evaluator"]["unit"] = "o200k_base_tokens"
        data["budget"] = {
            "candidates": 1,
            "wall_clock_minutes": 1440,
            "max_model_calls": 10000,
            "max_total_tokens": 50000000,
        }
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(load(self.path).as_dict(), data)

    def test_invalid_fields(self):
        cases = [
            ("repository", "/name"),
            ("repository", "owner/"),
            ("repository", "owner/name/extra"),
            ("base_revision", "A" * 40),
            ("base_revision", "a" * 39),
            ("program", "/src/program.py"),
            ("program", "src/../program.py"),
            ("program", "src/program.txt"),
            ("program", "C:\\src\\program.py"),
            ("evaluator.image", "evaluator:latest"),
            ("evaluator.image", "evaluator@sha256:" + "a" * 65),
            ("evaluator.image", "evaluator@sha256:" + "g" * 64),
            ("evaluator.command", []),
            ("evaluator.command", [""]),
            ("evaluator.command", "score"),
            ("evaluator.unit", "tokens"),
            ("evaluator.timeout_seconds", 3601),
            ("evaluator.timeout_seconds", True),
            ("evaluator.repeats", 0),
            ("evaluator.repeats", 1.0),
            ("gate.command", [1]),
            ("gate.command", []),
            ("gate.required", False),
            ("gate.required", 1),
            ("direction", "minimize"),
            ("budget", {}),
            ("budget.candidates", 501),
            ("budget.wall_clock_minutes", 1441),
            ("budget.max_model_calls", 10001),
            ("budget.max_total_tokens", 50000001),
            ("budget.max_total_tokens", 0),
            ("budget", {"other": 1}),
            ("budget", {"candidates": 1, "other": 1}),
            ("evaluator", []),
            ("gate", None),
        ]
        for index, (field, value) in enumerate(cases):
            with self.subTest(field=field, value=value):
                data = valid_spec()
                group, dot, key = field.partition(".")
                if dot:
                    data[group][key] = value
                else:
                    data[group] = value
                path = self.checkout / f"case-{index}.json"
                path.write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaisesRegex(SpecError, rf"^{field.replace('.', '[.]')}\b"):
                    load(path)

    def test_invalid_spec_file(self):
        with self.assertRaisesRegex(SpecError, "^spec"):
            load(self.path)
        for index, content in enumerate((b"{", b"[]", b"\xff")):
            with self.subTest(content=content):
                path = self.checkout / f"invalid-{index}.json"
                path.write_bytes(content)
                self.assert_refusal(self.cli(path), "spec")

    def test_cli_refusal(self):
        data = valid_spec()
        data["gate"]["required"] = False
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.assert_refusal(self.cli(self.path), "gate.required")

    def test_program_check(self):
        self.path.write_text(json.dumps(valid_spec()), encoding="utf-8")
        args = ("--check-program", str(self.checkout))
        self.assert_refusal(self.cli(self.path, *args), "program")
        pair = f"# {START}\nvalue = 1\n# {END}\n"
        for source in (pair, pair + "\n# Keep this gap\n" + pair):
            with self.subTest(source=source):
                self.program.write_text(source, encoding="utf-8")
                result = self.cli(self.path, *args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, "")
                self.assertEqual(json.loads(result.stdout), valid_spec())

        cases = [
            (f"# {START}\n{pair}# {END}\n", "not nest", 2),
            (f"# {END}\nvalue = 1\n# {START}\n", f"not place {END} without an open {START}", 1),
            (f"{pair}# {END}\n", f"not place {END} without an open {START}", 4),
            (f"{pair}# {START}\nvalue = 2\n", f"close each {START} with {END}", 4),
            (f"value = '{START}'\n", "contain at least one", 1),
            ("", "contain at least one", 1),
        ]
        for source, rule, line in cases:
            with self.subTest(source=source):
                self.program.write_text(source, encoding="utf-8")
                result = self.cli(self.path, *args)
                self.assert_refusal(result, f"program must {rule}")
                self.assertIn(f"(line {line})", result.stderr)

    def test_import_and_cli_are_offline_and_stdlib_only(self):
        self.path.write_text(json.dumps(valid_spec()), encoding="utf-8")
        self.program.write_text(f"# {START}\nvalue = 1\n# {END}\n", encoding="utf-8")
        # Install the guards in a fresh interpreter before loading the package.
        guard = """
import runpy
import sys

class StdlibOnly:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.partition('.')[0] not in sys.stdlib_module_names | {'evolve'}:
            raise AssertionError('non-stdlib import: ' + fullname)


def audit(event, args):
    if event.startswith(('socket.', 'subprocess.')) or event in {
        'os.exec', 'os.fork', 'os.forkpty', 'os.posix_spawn', 'os.spawn', 'os.system',
    }:
        raise AssertionError('forbidden audit event: ' + event)

sys.meta_path.insert(0, StdlibOnly())
sys.addaudithook(audit)
sys.path.append(sys.argv.pop(1))
runpy.run_module('evolve.spec', run_name='__main__', alter_sys=True)
"""
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", "-c", guard,
             str(ROOT), str(self.path), "--check-program", str(self.checkout)],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(json.loads(result.stdout), valid_spec())


if __name__ == "__main__":
    unittest.main()
