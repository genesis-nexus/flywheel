"""Optimize one pure Python function under repository tests and private workload checks."""

import ast
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import random
import secrets
import shutil
from statistics import median
import subprocess
import symtable
import tempfile
import textwrap

from .proposer import _changed_lines
from .spec import _bounded_int, _command, _region_spans
from .workspace import relative


class Rejected(ValueError):
    """A candidate failed a gate. A failed baseline aborts the entire experiment."""


_PURE = set("""
    abs all any ascii bin bool bytearray bytes chr dict divmod enumerate filter float format
    frozenset hex int isinstance len list map max min oct ord pow range repr reversed round
    set slice sorted str sum tuple zip ArithmeticError IndexError KeyError TypeError ValueError
""".split())
_FORBIDDEN = (
    ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal, ast.ClassDef, ast.FunctionDef,
    ast.AsyncFunctionDef, ast.Await, ast.Yield, ast.YieldFrom, ast.Lambda,
)


def _function(source, name):
    functions = [node for node in ast.parse(source).body
                 if isinstance(node, ast.FunctionDef) and node.name == name]
    if len(functions) != 1 or functions[0].decorator_list:
        raise Rejected("expected one undecorated, top-level function")
    return functions[0]


def _fingerprint(source, name):
    fn = _function(source, name)
    if ast.get_docstring(fn) is not None:
        fn.body = fn.body[1:]
    return ast.dump(fn)


@dataclass(frozen=True)
class Target:
    before: str
    body: str
    after: str
    indent: str
    name: str

    @classmethod
    def read(cls, source, name, mark_body):
        fn = _function(source, name)
        defaults = [*fn.args.defaults, *fn.args.kw_defaults]
        for default in defaults:
            if default is not None and any(not isinstance(node, (
                    ast.Constant, ast.Tuple, ast.Load, ast.UnaryOp, ast.USub, ast.UAdd,
            )) for node in ast.walk(default)):
                raise Rejected("use immutable literal defaults to prevent caching")
        lines = source.splitlines(keepends=True)
        first = fn.body[0].lineno - 1
        last = fn.end_lineno
        if first <= fn.lineno - 1:
            raise Rejected("target needs a multiline body")
        if not mark_body:
            spans = _region_spans(lines)
            # Markers may enclose the definition or just its body. Neither form
            # gives a proposal permission to change the signature or a neighbor.
            if not any(start < first and end >= last for start, end in spans):
                if not (ast.get_docstring(fn) is not None and len(fn.body) > 1 and any(
                        fn.body[0].end_lineno <= start < fn.body[1].lineno - 1 and end >= last
                        for start, end in spans)):
                    raise Rejected("mark the complete target function or body")
                first = fn.body[1].lineno - 1
        indent = lines[first][:len(lines[first]) - len(lines[first].lstrip())]
        return cls("".join(lines[:first]), "".join(lines[first:last]),
                   "".join(lines[last:]), indent, name)

    def replace(self, body, parent):
        if not isinstance(body, str) or not body.strip() or len(body.encode()) > 32_768:
            raise Rejected("expected a nonempty function body up to 32 KiB")
        if "EVOLVE-BLOCK-" in body or "\f" in body or "\r" in body:
            raise Rejected("proposal must contain only the body, without markers or control lines")
        proposed = textwrap.indent(textwrap.dedent(body).strip("\n") + "\n", self.indent)
        if _changed_lines(parent, proposed) > 80:
            raise Rejected("change exceeds 80 added plus removed lines")
        source = self.before + proposed + self.after
        try:
            fn = _function(source, self.name)
            table = symtable.symtable(ast.unparse(fn), "<candidate>", "exec").get_children()[0]
        except (SyntaxError, RecursionError, ValueError) as exc:
            raise Rejected("invalid function body") from exc
        # Keep the mutation independent of globals, clocks, imports, caches and
        # reflection. This is a quality gate. The offline guest provides isolation.
        nodes = list(ast.walk(ast.Module(body=fn.body, type_ignores=[])))
        scopes = [table]
        while scopes:
            scope = scopes.pop()
            scopes.extend(scope.get_children())
            if any(symbol.is_global() and symbol.get_name() not in _PURE for symbol in scope.get_symbols()):
                raise Rejected("global reference in pure function")
        for node in nodes:
            if isinstance(node, _FORBIDDEN):
                raise Rejected("forbidden construct in pure function")
            if isinstance(node, ast.Name) and node.id.startswith("__"):
                raise Rejected("global or introspective name in pure function")
            if isinstance(node, ast.Attribute) and (node.attr.startswith("_") or node.attr in ("format", "format_map")):
                raise Rejected("introspection is forbidden")
        return source, proposed


def _argv(config, ctx, name):
    if name + "_file" in config:
        if name in config:
            raise ValueError(f"specify only one of {name} and {name}_file")
        script = ctx.resolve(config[name + "_file"]).read_text(encoding="utf-8")
        return ["python3", "-B", "-c", script]
    return _command(config.get(name), name)


def _execute(ctx, root, command, timeout, label):
    ctx.checkpoint()
    try:
        result = ctx.execute(root, command, timeout)
    except subprocess.TimeoutExpired as exc:
        raise Rejected(f"{label} timed out") from exc
    if result.returncode:
        if label == "measurement" and result.returncode in (42, 43, 44):
            raise Rejected({42: "input mutation", 43: "output mismatch",
                            44: "output changed after warm-up"}[result.returncode])
        raise Rejected(f"{label} exited {result.returncode}")
    return result.stdout


def _workloads(ctx, command, sizes, rng, timeout, seen):
    """Generate inputs only on the original checkout, outside the proposal loop."""
    def generate(size):
        argv = [*command, "--seed", str(rng.getrandbits(63)), "--size", str(size)]
        raw = _execute(ctx, ctx.root, argv, timeout, "benchmark generator")
        if len(raw.encode()) > 1_048_576:
            raise ValueError("workload too large")
        rows = json.loads(raw)
        if not isinstance(rows, list) or not 1 <= len(rows) <= 4096:
            raise ValueError("benchmark must return 1 to 4096 calls")
        unique = []
        for row in rows:
            if (not isinstance(row, dict) or set(row) - {"args", "kwargs"}
                    or not isinstance(row.get("args", []), list)
                    or not isinstance(row.get("kwargs", {}), dict)):
                raise ValueError("calls require args (array) and/or kwargs (object)")
            call = {"args": row.get("args", []), "kwargs": row.get("kwargs", {})}
            key = hashlib.sha256(json.dumps(call, sort_keys=True, allow_nan=False).encode()).digest()
            if key not in seen:
                seen.add(key)
                unique.append(call)
        if not unique:
            raise ValueError("workload generator did not produce fresh inputs")
        return unique

    calls = [call for size in sizes for call in generate(size)]
    fuzz = generate(rng.randint(1, max(sizes) * 2))
    return {"calls": calls, "fuzz": fuzz}


def _sample(ctx, root, config, workload, timeout, repeats, metric, reference, *, profile=False, expected=None):
    probe = Path(__file__).with_name("performance_probe.py").read_text(encoding="utf-8")
    request = dict(workload, program=config["program"], function=config["function"],
                   metric=metric, reference=reference)
    costs, references = [], []
    hotspots = []
    data = root / ".flywheel-performance.json"
    for i in range(repeats):
        with data.open("x", encoding="utf-8") as stream:
            json.dump(dict(request, profile=profile and i == 0), stream)
        try:
            raw = _execute(ctx, root, ["python3", "-I", "-B", "-c", probe], timeout, "measurement")
        finally:
            data.unlink()
        try:
            row = json.loads(raw)
            cost, control, digest = row["cost"], row["reference"], row["digest"]
            if (any(type(n) not in (int, float) or n <= 0 or not math.isfinite(n) for n in (cost, control))
                    or not isinstance(digest, str) or len(digest) != 64):
                raise ValueError
        except (ValueError, TypeError, KeyError, OverflowError) as exc:
            raise Rejected("invalid measurement") from exc
        if expected is None:
            expected = digest
        elif digest != expected:
            raise Rejected("output mismatch or nondeterminism")
        if profile and i == 0:
            hotspots = row["profile"]
        costs.append(cost)
        references.append(control)
    ratios = [control / cost for control, cost in zip(references, costs)]
    center = median(ratios)
    noise = max(abs(center - 1), 2 * median(abs(value - center) for value in ratios))
    return dict(costs=costs, references=references, ratio=center, noise=noise,
                digest=expected, profile=hotspots)


def _ratio(candidate):
    ratio = candidate["ratio"]
    if not math.isfinite(ratio) or ratio > 50:
        raise Rejected("implausible speedup requires manual investigation")
    return ratio


def run(config: dict, ctx) -> dict:
    """Search against fresh training cases, then evaluate the leader once on new cases."""
    # Timings are the measurement here, so a sandbox with no CPU bound cannot produce one. The
    # control is recorded on every row, and a run without one is refused rather than reported
    # as a result.
    instrument = getattr(ctx, "instrument", None)
    if (isinstance(instrument, dict) and instrument.get("cpu_control") == "none"
            and instrument.get("engine") in ("docker", "podman")):
        raise ValueError("Performance runs need a CPU bound; this engine accepted no CPU control")
    target_path = relative(ctx.root, config["program"])
    if target_path.suffix != ".py" or not target_path.is_file():
        raise ValueError("program must be a regular Python file inside the checkout")
    path = target_path.relative_to(ctx.root)
    source = target_path.read_bytes().decode("utf-8")
    target = Target.read(source, config["function"], config.get("mark_body") is True)
    definition = ast.get_source_segment(source, _function(source, target.name))
    tests, benchmark = (_argv(config, ctx, name) for name in ("tests", "benchmark"))
    repeats = _bounded_int(config.get("repeats", 3), "repeats", 5)
    if repeats < 3:
        raise ValueError("use three to five repeats")
    timeout = _bounded_int(config.get("timeout_seconds", 30), "timeout_seconds", 3600)
    limit = _bounded_int(config["budget"]["candidates"], "candidates", 40)
    proposals = config.get("proposals", [])
    use_model = config.get("model_proposals", False)
    if (type(use_model) is not bool or not isinstance(proposals, list)
            or not all(isinstance(p, str) for p in proposals) or not (proposals or use_model)):
        raise ValueError("provide proposal files or enable model_proposals")
    metric = config.get("metric", "time")
    if metric not in ("time", "allocations"):
        raise ValueError("metric must be time or allocations")
    train = config.get("train_sizes", [128, 512])
    confirm = config.get("confirm_sizes", [256, 1024])
    for sizes in (train, confirm):
        if not isinstance(sizes, list) or not 1 <= len(sizes) <= 8:
            raise ValueError("provide one to eight workload sizes per split")
        for size in sizes:
            _bounded_int(size, "size", 10_000_000)
        if len(set(sizes)) != len(sizes):
            raise ValueError("workload sizes must be distinct")
    if set(train) & set(confirm):
        raise ValueError("confirmation sizes must be held out")
    seed = config.get("seed", secrets.randbits(63))
    if type(seed) is not int:
        raise ValueError("seed must be an integer")
    rng, seen = random.Random(seed), set()
    journal = []
    metrics = {"metric": metric, "unit": "ns_per_batch" if metric == "time" else "peak_bytes",
               "seed": seed, "attempts": journal}
    report = {"passed": False, "metrics": metrics, "winner": None}

    with tempfile.TemporaryDirectory(prefix="evolve-perf-") as temp:
        root = shutil.copytree(ctx.root, Path(temp) / "repo", symlinks=True)
        program = root / path

        def measure(text, workload, baseline=None, profile=False):
            program.write_bytes(text.encode())
            return _sample(ctx, root, config, workload, timeout, repeats, metric, definition, profile=profile,
                           expected=baseline["digest"] if baseline else None)

        _execute(ctx, root, tests, timeout, "baseline tests")
        workload = _workloads(ctx, benchmark, train, rng, timeout, seen)
        base = measure(source, workload, profile=True)
        metrics.update(training_baseline=base, training_cases=len(seen))
        leader, parent, best = source, target.body, 1.0
        first_candidate = None
        tried = {_fingerprint(source, target.name)}
        for i in range(limit):
            ctx.checkpoint()
            if i < len(proposals):
                body = ctx.resolve(proposals[i]).read_text(encoding="utf-8")
            elif use_model:
                response = ctx.model("performance", {
                    "instruction": 'Return JSON {"body":"..."} with only the replacement function body. '
                                   'Preserve semantics. No imports, globals, timers or introspection. '
                                   'Change at most 80 added plus removed lines.',
                    "program": ast.get_source_segment(leader, _function(leader, target.name)),
                    "score": best, "metric": metric, "profile": base["profile"],
                    "recent_attempts": journal[-4:],
                })
                body = response.get("body")
            else:
                break
            row = {"ordinal": i + 1, "cpu_control": (getattr(ctx, "instrument", None) or {}).get("cpu_control", "none")}
            journal.append(row)
            try:
                candidate, block = target.replace(body, parent)
                fingerprint = _fingerprint(candidate, target.name)
                if fingerprint in tried:
                    raise Rejected("duplicate proposal")
                tried.add(fingerprint)
                program.write_bytes(candidate.encode())
                _execute(ctx, root, tests, timeout, "candidate tests")
                sample = measure(candidate, workload, base)
                ratio = _ratio(sample)
                row.update(ratio=ratio, costs=sample["costs"], references=sample["references"], status="evaluated")
                if i == 0:
                    first_candidate = candidate
                if ratio > max(best, 1 + base["noise"]):
                    leader, parent, best = candidate, block, ratio
                    metrics["leader_ordinal"] = i + 1
            except Rejected as exc:
                row.update(status="rejected", reason=str(exc))

        one_shot = journal[0].get("ratio")
        metrics.update(candidates=len(journal), distinct_edits=len(tried) - 1, training_ratio=best,
                       one_shot_ratio=one_shot,
                       training_vs_one_shot=best / one_shot if one_shot and leader != source else None)
        if leader == source:
            report["reason"] = "no improvement above training noise"
            return report

        # No more proposals or alternate winners after this point.
        count = len(seen)
        hidden = _workloads(ctx, benchmark, confirm, rng, timeout, seen)
        reference = measure(source, hidden)
        metrics.update(confirmation_baseline=reference, confirmation_cases=len(seen) - count)
        try:
            sample = measure(leader, hidden, reference)
            speedup = _ratio(sample)
        except Rejected as exc:
            report["reason"] = f"confirmation failed: {exc}"
            return report
        threshold = 1.2 + max(base["noise"], reference["noise"])
        metrics.update(confirmation_ratio=speedup, confirmation_costs=sample["costs"],
                       confirmation_references=sample["references"], threshold=threshold)
        # The first attempt is a predeclared comparator. It cannot change the
        # selected winner, trigger a retry or feed any information to the proposer.
        if first_candidate is not None:
            try:
                first = sample if first_candidate == leader else measure(first_candidate, hidden, reference)
                first_ratio = _ratio(first)
                metrics.update(confirmation_one_shot_ratio=first_ratio,
                               confirmation_vs_one_shot=speedup / first_ratio)
            except Rejected as exc:
                metrics["confirmation_one_shot_failure"] = str(exc)
        if speedup >= threshold:
            report.update(passed=True, winner=leader)
        else:
            report["reason"] = "held-out ratio below 1.2 plus measured noise"
        return report
