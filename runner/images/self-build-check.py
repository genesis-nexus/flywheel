#!/usr/local/bin/python3 -IB
"""Run image-owned test files against the reconstructed checkout passed as cwd."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile


# Mixed suites run only these offline cases, not their container, HTTP or CLI fixtures.
OFFLINE_CASES = {
    "hermes_coding.py": (
        "CodingTests.test_idempotent_lease_survives_retry_and_reopen",
        "CodingTests.test_profile_pins_source_and_forbids_host_network",
        "CodingTests.test_patch_reconstruction",
    ),
    "repository_context_benchmark.py": ("UsageTests",),
}


def main():
    candidate = Path.cwd()
    checks = Path(__file__).resolve().parent
    # The check and its test entry points live in the image, not the candidate.
    os.chdir(checks.parent)
    suites = sorted((checks / "tests").glob("*.py"))
    if not suites:
        print("Self-build tests: FAIL (no test files installed)")
        return 1

    env = dict(os.environ, FLYWHEEL_TEST_ROOT=str(candidate))
    # Keep the capacity and intake tests on SQLite even if run from a configured host.
    env.pop("FLYWHEEL_TEST_PG_DSN", None)
    env.pop("FLYWHEEL_ORCHESTRATION_DSN", None)
    failures = []
    for suite in suites:
        name = f"tests/{suite.name}"
        command = [sys.executable, "-IB", str(suite), *OFFLINE_CASES.get(suite.name, ())]
        with tempfile.TemporaryFile() as output:
            result = subprocess.run(command, env=env, stdout=output, stderr=subprocess.STDOUT)
            if result.returncode:
                output.seek(0)
                failures.append((name, output.read(800).decode("utf-8", "replace")))
        status = f"FAIL (exit {result.returncode})" if result.returncode else "PASS"
        print(f"{name}: {status}", flush=True)

    status = "FAIL" if failures else "PASS"
    print(f"Self-build tests: {status} ({len(suites) - len(failures)}/{len(suites)} files passed)")
    # The runner keeps only the first 2,000 bytes for PR evidence. Put details last.
    for name, detail in failures:
        if detail:
            print(f"\n{name} output:\n{detail.rstrip()}")
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
