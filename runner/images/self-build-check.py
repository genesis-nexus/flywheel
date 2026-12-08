#!/usr/local/bin/python3 -I
"""Run image-installed tests against the candidate passed as the initial cwd."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


# No candidate test discovery. The benchmark CLI runs a separate fixture test;
# use only its in-process metering cases. Omit the Hermes HTTP and Docker cases.
SUITES = {
    "brief_template.py": (),
    "build_capacity.py": (),
    "build_contract.py": (),
    "repository_context_benchmark.py": ("UsageTests",),
    "hermes_coding.py": (
        "CodingTests.test_idempotent_lease_survives_retry_and_reopen",
        "CodingTests.test_profile_pins_source_and_forbids_host_network",
        "CodingTests.test_local_worker_setup_stages_settings_and_keeps_the_model_key_private",
        "CodingTests.test_quick_setup_detects_git_defaults_and_prepares_the_worker_once",
        "CodingTests.test_a_failed_download_does_not_save_the_worker_profile",
        "CodingTests.test_worker_uses_explicit_commit_when_checkout_head_is_unborn",
        "CodingTests.test_patch_reconstruction",
    ),
}
FAILURE = re.compile(rb"^(?:FAIL|ERROR): ([\w.]+)")


def run_suite(test, cases, env):
    # Spool instead of streaming to the PR body. An early traceback can be large;
    # scan the full log for case names before taking a small excerpt.
    with tempfile.TemporaryFile() as log:
        try:
            result = subprocess.run([sys.executable, "-IB", str(test), "-q", *cases],
                                    env=env, stdout=log, stderr=subprocess.STDOUT, timeout=25)
            if result.returncode == 0:
                return None
            reason = f"exit {result.returncode}"
        except subprocess.TimeoutExpired:
            reason = "timed out"
        log.seek(0)
        names = dict.fromkeys(match[1].decode() for line in log if (match := FAILURE.match(line)))
        log.seek(0)
        detail = log.read(800).decode("utf-8", "replace").strip()
    return ", ".join(names) or reason, detail


def main():
    env = dict(os.environ, FLYWHEEL_TEST_ROOT=str(Path.cwd()))
    env.pop("FLYWHEEL_TEST_PG_DSN", None)
    env.pop("FLYWHEEL_ORCHESTRATION_DSN", None)
    checks = Path(__file__).resolve().parent
    os.chdir(checks)
    tests = checks / "tests"
    missing = [name for name in SUITES if not (tests / name).is_file()]
    if missing:
        print("Self-build tests failed: missing installed tests: " + ", ".join(missing))
        return 1

    failures = {}
    for name, cases in SUITES.items():
        failure = run_suite(tests / name, cases, env)
        if failure is not None:
            failures[name] = failure

    status = "failed" if failures else "passed"
    print(f"Self-build tests {status} ({len(SUITES) - len(failures)}/{len(SUITES)} suites passed).")
    # The runner keeps only the first 2,000 bytes. Put all case names ahead of details.
    for name, (summary, _) in failures.items():
        print(f"Failed {name}: {summary}")
    print("Ran: " + ", ".join(SUITES))
    for name, (_, detail) in failures.items():
        if detail:
            print(f"\n{name} (output excerpt):\n{detail}")
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
