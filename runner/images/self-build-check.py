#!/usr/bin/env -S python3 -I
"""Independent check for Flywheel self-build candidates.

Installed in the self-build verifier image as /opt/checks/self-build-check.py next to a pinned copy of the
repository's tests in /opt/checks/tests/. The runner starts it with no arguments and the current directory
at the reconstructed candidate tree.

The tests find the repository root from their own file location, so they cannot run from /opt directly: they
would import the image's copy instead of the candidate. The check copies the candidate tree into a temporary
directory, replaces its tests/ with the pinned tests, and runs each selected test file there. The tests are
pinned; the source under test always comes from the candidate.

After the tests it runs the pinned docs_refs and scope_diff checks (/opt/checks/checks/) on the candidate patch
and the brief the runner mounts at /inputs/candidate.patch and /inputs/issue.md. A failure in either fails the check.

Optional arguments name test files to run instead of the default suite (used by tests/self_build_verifier.py).
Exits 0 when every selected file passes, 1 on any failure, 2 when the check itself cannot run.
"""
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

CHECKS = Path(__file__).resolve().parent
PINNED = CHECKS / "tests"
PINNED_CHECKS = CHECKS / "checks"  # pinned copies of runner/checks/docs_refs.py and scope_diff.py
INPUTS = Path(os.environ.get("FLYWHEEL_VERIFY_INPUTS", "/inputs"))  # the runner's read-only mount

# Unit tests that pass on a clean tree with plain python3 and git: no network, no Rust hub or built
# flywheel binary, no container engine, no Chromium or Playwright, no third-party packages.
SUITE = (
    "brief_template.py",
    "build_contract.py",
    "build_capacity.py",
    "build_fixture.py",
    "build_delivery.py",
    "repository_context_benchmark.py",
    "memory_metrics.py",
    "roadmap_workflows.py",
    "hermes_coding.py",
    "hermes_extensions.py",
    "subscriptions.py",
    "mini_swe_agent.py",
    "account_pool.py",
    "coding_phase2.py",
)

FILE_SECONDS = 60     # per test file
TOTAL_SECONDS = 150   # the runner stops the verifier container at 180 seconds
OUTPUT_BYTES = 1900   # the runner keeps the first 2000 bytes
NAMES_BYTES = 900     # failing test names come first and get most of the room
DETAIL_BYTES = 700     # detail gets what is left, up to this

FAILURE = re.compile(r"^(FAIL|ERROR): (\S+) \(([^)\s]*)\)(.*)$")
RAN = re.compile(r"^Ran (\d+) tests? in ")
SKIPPED = re.compile(r"skipped=(\d+)")
POSIX = os.name != "nt"  # Windows has no process groups or SIGKILL; tests patch this to cover both branches


def ignore_candidate(root):
    def ignore(directory, names):
        skip = {n for n in names if n in (".git", "__pycache__")}
        if Path(directory) == root and "tests" in names:
            skip.add("tests")  # replaced by the pinned tests
        return skip
    return ignore


def prepare(candidate, work):
    tree = work / "tree"
    shutil.copytree(candidate, tree, symlinks=True, ignore=ignore_candidate(candidate))
    shutil.copytree(PINNED, tree / "tests", symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
    return tree


def kill_tree(proc):
    """Hard-stop the test's process group with SIGKILL. Windows ends the process itself."""
    if POSIX:
        os.killpg(proc.pid, signal.SIGKILL)
    else:
        proc.kill()


def run_file(tree, name, home, seconds):
    env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"), "HOME": str(home),
           "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}
    if os.environ.get("TMPDIR"):
        env["TMPDIR"] = os.environ["TMPDIR"]
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen([sys.executable, "-B", str(Path("tests") / name)], cwd=tree, env=env,
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True)
        try:
            rc = proc.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            rc = None
        try:  # also stop servers or helpers the test left behind
            kill_tree(proc)
        except (ProcessLookupError, PermissionError):
            pass
        proc.wait()
        log.seek(0)
        return rc, log.read().decode("utf-8", "replace")


def summarize(name, rc, output):
    """Return (status, test count, skipped, failing case names, short detail lines)."""
    lines = output.splitlines()
    ran = next((int(m.group(1)) for m in map(RAN.match, lines) if m), None)
    skipped = sum(int(n) for n in SKIPPED.findall(lines[-1])) if lines and "skipped=" in lines[-1] else 0
    failing, detail, current = [], [], None
    for line in lines:
        m = FAILURE.match(line)
        if m:
            case = m.group(3).removeprefix("__main__.") or m.group(2)
            current = case + m.group(4)
            if current not in failing:
                failing.append(current)
        elif current and line.strip() and not line.startswith((" ", "-----", "=====", "Traceback")):
            # The first unindented line after a traceback is the exception, e.g. "AssertionError: 1 != 2".
            detail.append(f"{current}: {line.strip()[:120]}")
            current = None
    if rc is None:
        return "timeout", ran, skipped, failing or [f"{name} (timed out)"], detail
    if rc == 0:
        return "ok", ran, skipped, [], []
    if not failing:
        failing = [f"{name} (exit {rc})"]
        tail = [l.strip() for l in lines if l.strip()][-3:]
        detail = [f"{name}: {l}" for l in tail]
    return "FAILED", ran, skipped, failing, detail


def load_pinned(name):
    spec = importlib.util.spec_from_file_location("pinned_" + name, PINNED_CHECKS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def patch_checks(patch, brief):
    """Run docs_refs and scope_diff on the patch. Return [(name, ok, failing names, table text)]."""
    out = []
    try:
        docs = load_pinned("docs_refs")
        buf, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            rc = docs.main([str(patch)])
        text = buf.getvalue().strip()
        failing = [l[2:] for l in text.splitlines() if l.startswith("- ")] if rc else []
        if rc and not failing:
            failing = [err.getvalue().strip() or "docs_refs failed"]
        out.append(("docs_refs", rc == 0, failing, text))
    except Exception as e:  # a check that cannot run must not pass
        out.append(("docs_refs", False, [f"docs_refs could not run: {e}"], ""))
    try:
        scope = load_pinned("scope_diff")
        rc, report = scope.check_scope(patch.read_text(encoding="utf-8", errors="surrogateescape"),
                                       brief.read_text(encoding="utf-8", errors="surrogateescape")
                                       if brief.is_file() else "")
        failing = [l for l in report.splitlines() if l.startswith(("Forbidden", "Out of scope", "Error"))]
        out.append(("scope_diff", rc == 0, failing or ([] if rc == 0 else ["scope_diff failed"]), report))
    except Exception as e:
        out.append(("scope_diff", False, [f"scope_diff could not run: {e}"], ""))
    return out


def capped(items, budget, sep="; "):
    text, shown = "", 0
    for item in items:
        piece = (sep if shown else "") + item
        more = f"{sep}(+{len(items) - shown} more)"
        if len(text.encode()) + len(piece.encode()) + len(more.encode()) > budget and shown < len(items):
            return text + (more if shown else more.lstrip(sep))
        text += piece
        shown += 1
    return text


def main(argv):
    selected = tuple(argv) or SUITE
    candidate = Path.cwd().resolve()
    if CHECKS == candidate or candidate in CHECKS.parents or CHECKS in candidate.parents:
        print("Self-build check error: the check must run from its image directory, not from the candidate tree")
        return 2
    missing = [n for n in selected if not re.fullmatch(r"[A-Za-z0-9_]+\.py", n) or not (PINNED / n).is_file()]
    if missing:
        print("Self-build check error: pinned test files missing: " + ", ".join(missing))
        return 2
    patch = INPUTS / "candidate.patch"
    if not patch.is_file() or not PINNED_CHECKS.is_dir():
        print(f"Self-build check error: need {patch} and the pinned checks in {PINNED_CHECKS}")
        return 2
    deadline = time.monotonic() + TOTAL_SECONDS
    results = []
    with tempfile.TemporaryDirectory(prefix="self-build-check-") as tmp:
        work = Path(tmp)
        try:
            tree = prepare(candidate, work)
        except OSError as e:
            print(f"Self-build check error: could not prepare the candidate tree: {e}")
            return 2
        for name in selected:
            remaining = deadline - time.monotonic()
            if remaining < 1:
                results.append((name, "not run", None, 0, [f"{name} (not run, time budget spent)"], []))
                continue
            home = Path(tempfile.mkdtemp(dir=work, prefix="home-"))
            rc, output = run_file(tree, name, home, min(FILE_SECONDS, remaining))
            results.append((name, *summarize(name, rc, output)))
    checks = patch_checks(patch, INPUTS / "issue.md")
    failed = [r for r in results if r[1] != "ok"]
    bad_checks = [c for c in checks if not c[1]]
    tests = sum(r[2] or 0 for r in results)
    names = [case if case.startswith(r[0]) else f"{r[0]}: {case}" for r in failed for case in r[4]]
    names += [f"{c[0]}: {n}" for c in bad_checks for n in c[2]]
    lines = [f"Self-build check {'passed' if not (failed or bad_checks) else 'FAILED'}: "
             f"{len(results) - len(failed)} of {len(results)} test files passed, {tests} tests"
             + (f", {len(names)} failing" if names else "")]
    if names:
        lines.append("Failing: " + capped(names, NAMES_BYTES))
    ran = []
    for name, status, count, skipped, _, _ in results:
        extra = f" {count}" if count is not None else ""
        extra += f", {skipped} skipped" if skipped else ""
        ran.append(f"{name} {status}{' (' + extra.strip() + ')' if extra else ''}")
    lines.append("Ran: " + ", ".join(ran))
    lines.append("Checks: " + ", ".join(f"{n} {'ok' if ok else 'FAILED'}" for n, ok, _, _ in checks))
    if failed:
        detail = [d for r in failed for d in r[5]]
        room = min(DETAIL_BYTES, OUTPUT_BYTES - len("\n".join(lines).encode()) - len("\nDetail: "))
        if detail and room > 40:
            lines.append("Detail: " + capped(detail, room, sep=" | "))
    room = OUTPUT_BYTES - len("\n".join(lines).encode()) - len("\nTables: ")
    tables = [f"{n}: {t}".replace("\n", " / ") for n, _, _, t in checks if t]
    if tables and room > 40:
        lines.append("Tables: " + capped(tables, room, sep=" | "))
    text = "\n".join(lines)
    if len(text.encode()) > OUTPUT_BYTES:
        text = text.encode()[:OUTPUT_BYTES].decode("utf-8", "ignore") + "…"
    print(text)
    return 1 if failed or bad_checks else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
