"""Trusted measurement harness. The workflow runs this inside a fresh, offline guest."""

import cProfile
import hashlib
import importlib
import json
from pathlib import Path
import pstats
from statistics import median
import sys
import time
import tracemalloc


def load_function(program, name):
    target = Path(program).resolve()
    root = target.parent
    while (root / "__init__.py").is_file():
        root = root.parent
    sys.path[:0] = [str(root), str(Path.cwd()), str(Path.cwd() / "src")]
    module = importlib.import_module(".".join(target.relative_to(root).with_suffix("").parts))
    if Path(module.__file__).resolve() != target:
        raise ValueError("import resolved to a different program")
    return getattr(module, name)


def verify(function, calls):
    """Include types in the digest, so e.g. a tuple cannot silently turn into a list."""
    before = repr(calls)
    digest = hashlib.sha256()
    for args, kwargs in calls:
        value = function(*args, **kwargs)
        json.dumps(value, allow_nan=False)
        digest.update((repr(value) + "\n").encode())
    if repr(calls) != before:
        raise SystemExit(42)  # input mutation
    return digest.hexdigest()


def measure(function, calls, metric):
    def batch():
        for args, kwargs in calls:
            function(*args, **kwargs)

    batch()  # warm caches before sampling
    if metric == "allocations":
        tracemalloc.start()
        try:
            batch()
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    # A batch can be very short. Amortize clock overhead over >= 20 ms.
    loops = 1
    while True:
        start = time.perf_counter_ns()
        for _ in range(loops):
            batch()
        elapsed = time.perf_counter_ns() - start
        if elapsed >= 20_000_000:
            return elapsed / loops
        loops *= 2


def main():
    job = json.loads(Path(".flywheel-performance.json").read_text(encoding="utf-8"))
    function = load_function(job["program"], job["function"])
    calls = [(row["args"], row["kwargs"]) for row in job["calls"]]
    checks = calls + [(row["args"], row["kwargs"]) for row in job["fuzz"]]
    expected = verify(function, checks)
    # Compile the pinned definition in a separate namespace with the same
    # module imports. The host also checks against an independent seed process.
    namespace = vars(sys.modules[function.__module__]).copy()
    exec(compile("from __future__ import annotations\n" + job["reference"], "<pinned>", "exec"), namespace)
    reference = namespace[job["function"]]
    if verify(reference, checks) != expected:
        raise SystemExit(43)  # output mismatch
    paired = []
    # Alternate order to avoid systematically favoring the warmer arm.
    for i in range(4 if job["metric"] == "time" else 1):
        arms = [reference, function]
        if i % 2:
            arms.reverse()
        samples = [measure(arm, calls, job["metric"]) for arm in arms]
        paired.append(samples[::-1] if i % 2 else samples)
    if verify(function, checks) != expected:
        raise SystemExit(44)  # unstable output
    profile = []
    if job["profile"]:
        profiler = cProfile.Profile()
        profiler.runcall(verify_calls, function, calls)
        stats = pstats.Stats(profiler).stats
        for (_, line, name), (_, n, own, _, _) in sorted(
            stats.items(), key=lambda item: -item[1][2]
        )[:8]:
            profile.append({"function": name, "line": line, "calls": n, "self_ms": round(own * 1000, 4)})
    print(json.dumps({
        "digest": expected, "cost": median(pair[1] for pair in paired),
        "reference": median(pair[0] for pair in paired), "profile": profile,
    }, allow_nan=False))


def verify_calls(function, calls):
    for args, kwargs in calls:
        function(*args, **kwargs)


if __name__ == "__main__":
    main()
