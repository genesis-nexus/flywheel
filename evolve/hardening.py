"""Search for additive unittest improvements against a frozen mutation corpus.

The host parses edits and picks a parent. Only the isolated runner imports the
target, probes its behaviour, and executes the test suite.
"""

import ast
from difflib import unified_diff
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import random
import shutil
from statistics import median
import subprocess
import tempfile
import tokenize

from .engine import splice, blocks_of
from .proposer import _changed_lines
from .spec import BLOCK_START, _bounded_int
from .workspace import relative


def _path(root, value):
    if (not isinstance(value, str) or not value.endswith(".py") or "\\" in value
            or any(not part.isidentifier() for part in value[:-3].split("/"))):
        raise ValueError("expected a repository-relative Python path")
    path = relative(root, value)
    if not path.is_file():
        raise ValueError(f"expected a regular file in the snapshot: {value}")
    return path


def _function(node, allowed):
    if (not isinstance(node, ast.Attribute) or not isinstance(node.value, ast.Name)
            or node.value.id != "subject" or node.attr not in allowed):
        raise ValueError("call an allowed function on subject")


def _literals(args, keywords):
    for arg in [*args, *(item.value for item in keywords)]:
        if any(isinstance(n, (ast.Call, ast.Attribute, ast.Name, ast.BinOp)) for n in ast.walk(arg)):
            raise ValueError("only literal arguments and expectations are allowed")
        ast.literal_eval(arg)
    if any(item.arg is None or item.arg.startswith("_") for item in keywords):
        raise ValueError("invalid keyword")


def _expression(text, allowed, *, probe=False):
    """Accept a small assertion language. No imports, assignments, arbitrary calls or lookups."""
    if not isinstance(text, str) or len(text.encode()) > 4096:
        raise ValueError("an assertion must be a short Python expression")
    expr = ast.parse(text, mode="eval").body
    if not isinstance(expr, ast.Call):
        raise ValueError("expected a call")
    call = expr
    if not probe:
        if (not isinstance(expr.func, ast.Attribute) or not isinstance(expr.func.value, ast.Name)
                or expr.func.value.id != "self" or len(expr.args) < 2):
            raise ValueError("expected self.assertEqual or self.assertRaises")
        first, second, *rest = expr.args
        if expr.func.attr == "assertRaises":
            if not isinstance(first, ast.Name) or first.id not in (
                "ValueError", "TypeError", "IndexError", "KeyError", "OverflowError",
                "ArithmeticError", "ZeroDivisionError", "RuntimeError", "AssertionError",
            ):
                raise ValueError("unsupported exception type")
            _function(second, allowed)
            _literals(rest, expr.keywords)
            return ast.unparse(expr)
        if expr.func.attr != "assertEqual" or rest or expr.keywords or not isinstance(first, ast.Call):
            raise ValueError("expected self.assertEqual(subject.fn(...), literal)")
        _literals([second], [])
        call = first
    _function(call.func, allowed)
    _literals(call.args, call.keywords)
    return ast.unparse(expr)


def _suite(seed, module, assertions, allowed):
    if not isinstance(assertions, list) or not 1 <= len(assertions) <= 80:
        raise ValueError("expected a nonempty assertion list")
    tests = [_expression(item, allowed) for item in assertions]
    if len(set(tests)) != len(tests):
        raise ValueError("duplicate assertions")
    body = "import unittest as _unittest\n\n\nclass FlywheelGeneratedTests(_unittest.TestCase):\n"
    for index, test in enumerate(tests):
        body += f"    def test_case_{index}(self):\n        import {module} as subject\n        {test}\n\n"
    result = splice(seed, [body])
    if len(result.encode()) - len(seed.encode()) > 24_000:
        raise ValueError("generated block too large")
    ast.parse(result)
    return result


def _marked(original):
    """Place one new region before the main guard without changing the existing tests."""
    tree = ast.parse(original)
    if any(isinstance(n, ast.ClassDef) and n.name == "FlywheelGeneratedTests" for n in tree.body):
        raise ValueError("FlywheelGeneratedTests already exists")
    if any(line.strip().removeprefix("#").strip() == BLOCK_START for line in original.splitlines()):
        if blocks_of(original) != [""]:
            raise ValueError("existing test edit region must be empty")
        return original
    guards = [n.lineno for n in tree.body if isinstance(n, ast.If) and "__name__" in ast.unparse(n.test)]
    lines = original.splitlines(keepends=True)
    index = min(guards) - 1 if guards else len(lines)
    lines.insert(index, "\n# EVOLVE-BLOCK-START\n# EVOLVE-BLOCK-END\n\n")
    return "".join(lines)


_REPLACE = {
    "==": "!=", "!=": "==", ">": ">=", "<": "<=", ">=": ">", "<=": "<",
    "and": "or", "or": "and", "True": "False", "False": "True", "+": "-", "-": "+",
    "not": "", "*": "//", "//": "*", "%": "//", "in": "not in",
}


def _edits(source, lines):
    """Token offsets are character offsets, including in non-ASCII source."""
    for token in tokenize.generate_tokens(StringIO(source).readline):
        (line, start), (end, stop) = token.start, token.end
        if line not in lines or line != end:
            continue
        replacement = _REPLACE.get(token.string)
        if token.type == tokenize.NUMBER and token.string.isdecimal():
            replacement = str(int(token.string) + 1)
        if token.type == tokenize.STRING and token.string.startswith(("'", '"')):
            replacement = "''" if len(token.string) > 2 else "'x'"
        if replacement is not None:
            yield {"line": line, "after": token.line[:start] + replacement + token.line[stop:].rstrip("\r\n")}


def _replace(source, line, after):
    lines = source.splitlines(keepends=True)
    old = lines[line - 1]
    lines[line - 1] = after + old[len(old.rstrip("\r\n")):]
    return "".join(lines)


def _mutant(path, source, edit, allowed_lines, method):
    line, after = edit.get("line"), edit.get("after")
    if (type(line) is not int or line not in allowed_lines or not isinstance(after, str)
            or len(after) > 4096 or len(after.splitlines()) != 1 or "\n" in after or "\r" in after):
        raise ValueError("mutant must change one line within a chosen function")
    before = source.splitlines()[line - 1]
    if before[:len(before) - len(before.lstrip())] != after[:len(after) - len(after.lstrip())]:
        raise ValueError("do not move a mutation out of its block")
    changed = _replace(source, line, after)
    if changed == source:
        raise ValueError("mutation does not change the source")
    tree = ast.parse(changed)
    if method == "model":
        # Do not let a replacement introduce new imports, execution hooks,
        # lookups or callees, even inside the disposable evaluator.
        def capabilities(parsed):
            sensitive = (ast.Import, ast.ImportFrom, ast.Name, ast.Attribute, ast.Global,
                         ast.Nonlocal, ast.FunctionDef, ast.ClassDef)
            return {ast.dump(n.func) if isinstance(n, ast.Call) else
                    (type(n).__name__, n.name) if isinstance(n, (ast.FunctionDef, ast.ClassDef))
                    else ast.dump(n) for n in ast.walk(parsed) if isinstance(n, (*sensitive, ast.Call))}
        if capabilities(tree) - capabilities(ast.parse(source)):
            raise ValueError("mutant introduced a new capability")
    digest = sha256(ast.dump(tree).encode()).hexdigest()
    diff = "".join(unified_diff(source.splitlines(True), changed.splitlines(True),
                               fromfile="a/" + path, tofile="b/" + path))
    return dict(id=digest, path=path, line=line, before=before,
                after=after, source=method, diff=diff)


# This driver runs in the pinned image, not on the host. Repeats use new Python
# processes. An infrastructure error or a collection failure is never a kill.
_TEST = """
import importlib.util, json, os, sys, time, unittest
start = time.monotonic()
# A test file in tests/ often imports a sibling module from tests/. The repository root is the
# working directory, so without this every such file errors and is counted invalid.
here = os.path.dirname(os.path.abspath(sys.argv[1]))
if here not in sys.path:
    # Appended, not prepended: a sibling import works, and a file in tests/ cannot shadow the
    # standard library or the module under test.
    sys.path.append(here)
spec = importlib.util.spec_from_file_location("flywheel_target_tests", sys.argv[1])
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
suite = unittest.defaultTestLoader.loadTestsFromModule(module)
class Observed(unittest.TestResult):
    def startTest(self, test):
        if type(test) is getattr(module, "FlywheelGeneratedTests", None):
            observed.add(test.id())
        super().startTest(test)

observed = set()
result = Observed()
suite.run(result)
if hasattr(module, "FlywheelGeneratedTests"):
    generated = module.FlywheelGeneratedTests
    if len(observed) != len(unittest.defaultTestLoader.getTestCaseNames(generated)):
        sys.exit(1)
print(json.dumps(dict(count=result.testsRun, failures=len(result.failures),
                      errors=len(result.errors) + len(result.unexpectedSuccesses),
                      skipped=len(result.skipped), runtime=time.monotonic()-start)))
"""

_PROBE = """
import json
def observe(call):
    try:
        value = call()
        if isinstance(value, (set, frozenset)):
            value = sorted(map(repr, value))
        return ["value", type(value).__name__, repr(value)[:2048]]
    except Exception as exc:
        return ["exception", type(exc).__name__]
"""

_REPEAT = """
import json, subprocess, sys
rows = []
for _ in range(int(sys.argv[1])):
    result = subprocess.run([sys.executable, "-B", "-c", *sys.argv[2:]], capture_output=True)
    if result.returncode:
        sys.exit(1)
    rows.append(json.loads(result.stdout.splitlines()[-1]))
print(json.dumps(rows))
"""


def _repeat(ctx, root, count, timeout, *argv):
    """The rows the runner printed, and why there are none when there are none."""
    ctx.checkpoint()
    try:
        result = ctx.execute(root, ["python3", "-B", "-c", _REPEAT, str(count), *argv],
                             count * timeout + 5)
        if result.returncode == 0:
            rows = json.loads(result.stdout)
            if isinstance(rows, list) and len(rows) == count:
                return rows, ""
            return [], "the runner printed an unexpected result"
        return [], f"the runner exited {result.returncode}"
    except subprocess.TimeoutExpired:
        return [], "the runner timed out"
    except json.JSONDecodeError:
        return [], "the runner printed unreadable output"


def _corpus(config, ctx, root, source, module, allowed, lines, timeout):
    probes = config.get("probes")
    if not isinstance(probes, list) or not 1 <= len(probes) <= 100:
        raise ValueError("provide 1 to 100 behavioural probes")
    calls = [_expression(item, allowed, probe=True) for item in probes]
    probe = _PROBE + f"import {module} as subject\nprint(json.dumps([\n"
    probe += "".join(f"    observe(lambda: {call}),\n" for call in calls) + "]))\n"
    if len(probe.encode()) > 100_000:
        raise ValueError("behavioural probes exceed the command size limit")
    path = config["module"]
    target = root / path
    baseline, note = _repeat(ctx, root, 2, timeout, probe)
    if not baseline or baseline[0] != baseline[1]:
        raise ValueError(f"behavioural probes failed or are nondeterministic: {note or 'they disagree'}")
    observed = [baseline[0]]
    seen = {sha256(ast.dump(ast.parse(source)).encode()).hexdigest()}
    requested = _bounded_int(config.get("mutant_count", 50), "mutant_count", 500)
    if requested < 2:
        raise ValueError("need mutants for both train and heldout")
    method = config.get("generation", "ast")
    if method not in ("ast", "model"):
        raise ValueError("generation must be ast or model")
    seed = config.get("seed", 0)
    corpus = []
    attempts = 0
    for split, count in (("train", (requested + 1) // 2), ("heldout", requested // 2)):
        rng = random.Random(f"{split}/{seed}")
        if method == "model":
            edits = ctx.model("hardening_mutants", {
                "instruction": "Return {mutants: [{line: one-based integer, after: complete changed line}]}. "
                               f"Produce up to {count * 3} single-line changes inside {sorted(allowed)}. "
                               + ("Change control flow and boundary cases." if split == "train"
                                  else "Introduce independent mistakes in constants and special cases."),
                "module": source, "seed": rng.randrange(2**31),
            }).get("mutants")
            if not isinstance(edits, list):
                raise ValueError("expected a list of model mutants")
        else:
            edits = list(_edits(source, lines))
        rng.shuffle(edits)
        for edit in edits:
            if count == 0 or attempts >= requested * 10:
                break
            if not isinstance(edit, dict):
                continue
            try:
                mutation = _mutant(path, source, edit, lines, method)
            except (SyntaxError, ValueError, RecursionError):
                continue
            if mutation["id"] in seen:
                continue
            seen.add(mutation["id"])
            attempts += 1
            target.write_text(_replace(source, mutation["line"], mutation["after"]), encoding="utf-8")
            rows, _ = _repeat(ctx, root, 2, timeout, probe)
            if not rows or rows[0] != rows[1] or rows[0] in observed:
                continue
            observed.append(rows[0])
            corpus.append(dict(mutation, split=split))
            count -= 1
        target.write_text(source, encoding="utf-8")
    # The incumbent suite defines the corpus. A mutant it already kills says nothing about an
    # added test, and a corpus full of them sits at a ceiling: every arm scores the same and the
    # gain is always zero. Drop the killed and the invalid, and split what survives.
    survivors, rejected = [], []
    for mutation in corpus:
        target.write_text(_replace(source, mutation["line"], mutation["after"]), encoding="utf-8")
        status, _, reason = _outcome(ctx, root, config["program"], 3, timeout, mutant=True)
        if status == "clean":
            survivors.append(mutation)
        else:
            reason = "the incumbent suite already kills it" if status == "killed" else reason
            rejected.append(dict(mutation, status=status, reason=reason))
    target.write_text(source, encoding="utf-8")
    corpus = survivors
    if method == "ast":
        # The AST corpus is one pool of edits, so it needs a split. A model corpus already
        # carries the split it was asked for: control flow for train, constants for held out.
        random.Random(f"reserve/{seed}").shuffle(corpus)
        for index, mutation in enumerate(corpus):
            mutation["split"] = "train" if index % 2 == 0 else "heldout"
    # Written before the corpus check below, so a run that stops for too few survivors still
    # says which mutants were dropped and why.
    (ctx.output / "rejected.json").write_text(json.dumps(rejected, indent=2) + "\n", encoding="utf-8")
    if {m["split"] for m in corpus} != {"train", "heldout"}:
        raise ValueError("need at least two distinguishable mutants that survive the incumbent suite. "
                         "Add probes or choose more functions")
    (ctx.output / "mutants.json").write_text(json.dumps(corpus, indent=2) + "\n", encoding="utf-8")
    return corpus, attempts, rejected


def _outcome(ctx, root, program, count, timeout, *, mutant=False):
    """The suite's verdict on one tree, with the reason when it could not run at all.

    `mutant` says the tree carries a mutation and the same suite already ran clean on the
    source, so an exception raised inside it was caused by the mutation: that is a detection,
    not an invalid result. A run that never finishes stays invalid either way, because it
    cannot be told apart from an infrastructure failure, and says so.
    """
    rows, note = _repeat(ctx, root, count, timeout, _TEST, program)
    if not rows:
        return "invalid", None, f"{note} on this tree; dropped rather than counted"
    for row in rows:
        if not isinstance(row, dict):
            return "invalid", None, "the suite printed no result"
        if type(row.get("runtime")) not in (int, float) or not 0 <= row["runtime"] <= timeout:
            return "invalid", None, "the suite reported an impossible runtime"
        if any(type(row.get(k)) is not int or row[k] < 0 for k in ("count", "skipped", "errors", "failures")):
            return "invalid", None, "the suite reported an impossible count"
        if row["errors"] and not mutant:
            return "invalid", None, "the suite raised instead of asserting"
        if row["skipped"] >= row["count"]:
            return "invalid", None, "every test was skipped"
    times = [row["runtime"] for row in rows]
    # A raise is the suite detecting the mutant, but only when most runs agree: one crash out
    # of three says nothing about the mutant.
    if sum(bool(row["failures"] or row["errors"]) for row in rows) > count // 2:
        return "killed", median(times), ""
    if not any(row["failures"] or row["errors"] for row in rows):
        return "clean", median(times), ""
    return "survived", median(times), "the suite failed in some runs and not others"


def _score(ctx, root, config, corpus, source, timeout):
    module = root / config["module"]
    kills, observations = [], {}
    try:
        for mutation in corpus:
            module.write_text(_replace(source, mutation["line"], mutation["after"]), encoding="utf-8")
            status, _, _ = _outcome(ctx, root, config["program"], 3, timeout, mutant=True)
            observations[mutation["id"]] = status
            if status == "killed":
                kills.append(mutation["id"])
    finally:
        module.write_text(source, encoding="utf-8")
    return kills, observations


def _regressions(ctx, root, config, original, leader, timeout):
    bank = json.loads(ctx.resolve(config["bank"]).read_text(encoding="utf-8"))
    if not isinstance(bank, list):
        raise ValueError("expected a JSON task bank")
    found, checked = [], []
    for task in bank:
        if task["split"] != "heldout" or config["module"] not in task["buggy_files"]:
            continue
        files = task["fixed_files"]
        if not files.keys() == task["buggy_files"].keys() or config["program"] in files:
            raise ValueError("a historical pair must only change the same source files")
        originals = {key: _path(root, key).read_bytes() for key in files}
        try:
            outcomes = []
            for changes in (files, task["buggy_files"]):
                for key, value in changes.items():
                    (root / key).write_text(value, encoding="utf-8")
                for suite in (original, leader):
                    (root / config["program"]).write_text(suite, encoding="utf-8")
                    outcomes.append(_outcome(ctx, root, config["program"], 3, timeout)[0])
            checked.append({"id": task["id"], "outcomes": outcomes})
            if outcomes == ["clean", "clean", "clean", "killed"]:
                found.append(task["id"])
        finally:
            for key, data in originals.items():
                (root / key).write_bytes(data)
    return checked, found


def run(config: dict, ctx) -> dict:
    """Build the mutation bank once, search on train, then compare one sealed leader."""
    program, path = config["program"], config["module"]
    if program == path:
        raise ValueError("test and target module must differ")
    if not isinstance(config.get("bank"), str) or not config["bank"]:
        raise ValueError("provide a bank path for historical confirmation")
    original = _path(ctx.root, program).read_bytes().decode("utf-8")
    seed = _marked(original)
    source = _path(ctx.root, path).read_text(encoding="utf-8")
    module = path[:-3].replace("/", ".")
    allowed = config.get("functions")
    functions = {n.name: n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)}
    if not isinstance(allowed, list) or not allowed or not all(isinstance(n, str) and n in functions for n in allowed):
        raise ValueError("functions must list top-level functions in the module")
    lines = {line for name in allowed for line in range(functions[name].lineno + 1, functions[name].end_lineno + 1)}
    timeout = _bounded_int(config.get("timeout_seconds", 10), "timeout_seconds", 3600)
    budget = _bounded_int(config["budget"]["candidates"], "budget.candidates", 500)
    if budget < 2:
        raise ValueError("need at least two proposals including the blind baseline")
    fixtures = config.get("proposals")
    if fixtures is not None and (not isinstance(fixtures, list) or len(fixtures) < 2):
        raise ValueError("provide at least two recorded proposals")
    with tempfile.TemporaryDirectory(prefix="evolve-tests-") as temporary:
        root = Path(temporary).resolve() / "repo"
        shutil.copytree(ctx.root, root, symlinks=True)
        if _outcome(ctx, root, program, 5, timeout)[0] != "clean":
            raise ValueError("original test suite failed its five-run clean gate")
        corpus, attempted, rejected = _corpus(config, ctx, root, source, module, allowed, lines, timeout)
        train, heldout = ([m for m in corpus if m["split"] == split] for split in ("train", "heldout"))
        initial, observations = _score(ctx, root, config, train, source, timeout)
        parent, best_kills, runtime = seed, initial, float("inf")
        baseline = None
        seen = {seed}
        trace = []
        for index in range(budget if fixtures is None else min(len(fixtures), budget)):
            ctx.checkpoint()
            if fixtures is None:
                reply = ctx.model("hardening_tests", {
                    "instruction": "Write additive unittest tests. Reply with a JSON object with 'assertions' "
                                   "as a list of Python strings. Use self.assertEqual(subject.fn(...), literal) "
                                   "or self.assertRaises(ValueError, subject.fn, ...). Only literal arguments. "
                                   f"Functions: {sorted(allowed)}. Return the complete list, including earlier good "
                                   "assertions. Change at most 80 lines.",
                    "module": source, "program": parent,
                    "score": len(best_kills) / len(train) if index else None,
                    "survivors": [m["diff"] for m in train if m["id"] not in best_kills][:10] if index else [],
                    "survivor_outcomes": [observations[m["id"]] for m in train
                                          if m["id"] not in best_kills][:10] if index else [],
                    "last_failure": trace[-1].get("error") if index else None,
                })
                assertions = reply.get("assertions")
            else:
                assertions = fixtures[index]
            row = {"ordinal": index + 1, "cpu_control": (getattr(ctx, "instrument", None) or {}).get("cpu_control", "none")}
            trace.append(row)
            try:
                candidate = _suite(seed, module, assertions, allowed)
                if candidate in seen or _changed_lines(parent, candidate) > 80:
                    raise ValueError("duplicate or over 80 changed lines")
                seen.add(candidate)
            except (ValueError, SyntaxError, RecursionError) as error:
                row["error"] = str(error)
            else:
                (root / program).write_text(candidate, encoding="utf-8")
                gate, seconds, _ = _outcome(ctx, root, program, 5, timeout)
                if gate != "clean":
                    row["error"] = "failed clean gate"
                else:
                    kills, attempts = _score(ctx, root, config, train, source, timeout)
                    row.update(kills=kills, outcomes=attempts, median_seconds=seconds,
                               digest=sha256(candidate.encode()).hexdigest())
                    if index == 0:
                        baseline = candidate
                    if (len(kills), -seconds) > (len(best_kills), -runtime):
                        parent, best_kills, runtime, observations = candidate, kills, seconds, attempts
            if baseline is None:
                raise ValueError("blind baseline rejected: " + row["error"])
        scores, outcomes, sealed = {}, {}, {}
        for key, suite in (("original", original), ("one_shot", baseline), ("leader", parent)):
            if suite not in sealed:
                (root / program).write_text(suite, encoding="utf-8")
                sealed[suite] = _score(ctx, root, config, heldout, source, timeout)
            scores[key], outcomes[key] = sealed[suite]
        checked, found = _regressions(ctx, root, config, original, parent, timeout)
        delta = (len(scores["leader"]) - len(scores["one_shot"])) / len(heldout)
        broken_history = [
            r["id"] for r in checked
            if r["outcomes"][0] == "clean" and (r["outcomes"][1] != "clean"
                or (r["outcomes"][2] == "killed" and r["outcomes"][3] != "killed"))
        ]
        # The original suite kills none of the survivors by construction, so comparing against
        # it says nothing. Coverage that can be lost is what the blind proposal already caught.
        passed = bool(found and not broken_history and delta >= 0.10
                      and set(scores["one_shot"]) <= set(scores["leader"]))
        return {
            "passed": passed, "winner": parent if passed else None,
            "metrics": {
                "attempted_mutants": attempted, "rejected_mutants": len(rejected),
                "rejected_reasons": sorted({r["reason"] for r in rejected if r["reason"]}),
                "corpus": "survivors of the incumbent suite",
                "train_count": len(train), "heldout_count": len(heldout),
                "original_train_kills": initial, "leader_train_kills": best_kills, "heldout_kills": scores,
                "heldout_outcomes": outcomes, "heldout_gain": delta, "new_regressions": found,
                "regressions": checked,
                "history_regressions": broken_history,
                "heldout_rates": {key: len(kills) / len(heldout) for key, kills in scores.items()},
                "required_gain": 0.10, "proposals": len(trace), "distinct_suites": len(seen) - 1,
                "proposal_source": "recorded" if fixtures is not None else "model",
            },
            "candidates": trace,
            "reason": "Confirmed" if passed else (
                "Need a 10-point gain, a newly detected historical regression and no lost coverage"
            ),
        }
