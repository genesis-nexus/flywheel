"""Extract a native release archive and run the README's first review using its launcher."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile

from smoke import api, port, wait


def check_metrics(root, journal, hub, local, keys):
    def check_counts(developer_calls):
        for console, base in (("hub", hub), ("local", local)):
            for role, expected in (("developer", developer_calls), ("reviewer", 0)):
                report = api(base, "/api/metrics?hours=24", keys[role])
                assert report["collector"] == "available", (console, role, "collector unavailable")
                assert type(report["agent"]["requests"]) is int, (console, role, "invalid agent requests")
                assert isinstance(report["operations"], list), (console, role, "invalid operations")
                counts = [row["calls"] for row in report["operations"]
                          if row["backend"] == "text" and row["operation"] == "search"]
                assert all(type(count) is int and count >= 0 for count in counts), (console, role, counts)
                assert sum(counts) == expected, (console, role, "search calls", sum(counts), "expected", expected)

    check_counts(0)
    # Exercise the trusted producer from the extracted archive against one pinned source file.
    with tempfile.TemporaryDirectory(prefix="Flywheel metrics source ") as temp:
        mirror = Path(temp) / "mirror"
        python = [sys.executable, "-E", "-S", "-B"]
        fixture = json.loads(subprocess.check_output(
            [*python, "tests/fixtures/repository-builds/fixture.py", str(mirror)], cwd=root, timeout=30))
        profile = Path(temp) / "profile.json"
        grant = dict(owner="developer", repository=fixture["repository"], sha=fixture["base_sha"],
                     paths=["business_days.py"])
        profile.write_text(json.dumps(dict(mirror=str(mirror), grant=grant)), encoding="utf-8")
        result = json.loads(subprocess.check_output(
            [*python, "-m", "runtime.repository_tools", str(profile), "call", "search",
             json.dumps({"text": "start.weekday()"})], cwd=root, timeout=30,
            env={**os.environ, "FLYWHEEL_CONTEXT_METRICS_DB": str(journal)}))
        assert [m["path"] for m in result["matches"]] == ["business_days.py"], result
    check_counts(1)


@contextmanager
def consoles(root, hub_port, local_port):
    windows = os.name == "nt"
    cmd = ["cmd.exe", "/d", "/c", "run.cmd"] if windows else ["./run.sh"]
    cmd += ["--hub-port", str(hub_port), "--local-port", str(local_port)]
    env = os.environ.copy()
    env.pop("FLYWHEEL_CONTEXT_METRICS_DB", None)  # Always exercise the fresh package workspace.
    proc = subprocess.Popen(cmd, cwd=root, env=env, stdout=subprocess.DEVNULL, start_new_session=not windows)
    hub = f"http://127.0.0.1:{hub_port}"
    local = f"http://127.0.0.1:{local_port}"
    try:
        def ready():
            if proc.poll() is not None:
                raise AssertionError(f"Launcher exited with status {proc.returncode}")
            keys = json.loads((root / ".flywheel/dev-credentials.json").read_text())
            api(local, "/api/state", keys["developer"])
            api(hub, "/api/state", keys["reviewer"])
            return keys

        yield hub, local, wait(ready)
    finally:
        if windows:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif proc.poll() is None:
            os.killpg(proc.pid, signal.SIGINT)
        proc.wait(timeout=20)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dist", type=Path)
    dist = parser.parse_args().dist
    checksum, = dist.glob("*.sha256")
    expected, name = checksum.read_text(encoding="ascii").split()
    archive = dist / name
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == expected, "Archive checksum mismatch"
    with tempfile.TemporaryDirectory(prefix="Flywheel package ") as temp:
        shutil.unpack_archive(str(archive), temp)
        root, = Path(temp).iterdir()
        assert (root / "bin" / ("flywheel.exe" if os.name == "nt" else "flywheel")).is_file()
        assert not (root / ".flywheel").exists(), "Packaged local state"
        for path in ("tests", ".github", "docs/plans", "Cargo.toml", "benchmarks/workflows.py"):
            assert not (root / path).exists(), f"Packaged development file: {path}"
        for path in ("docs/Workspace-Setup.md", "intake/github_repositories.py",
                     "runner/hermes_observer.py", "benchmarks/repository_context/retrieval.py"):
            assert (root / path).is_file(), f"Missing release file: {path}"
        hub_port, local_port = port(), port()
        while hub_port == local_port:
            local_port = port()
        with consoles(root, hub_port, local_port) as (hub, local, keys):
            check_metrics(root, root / ".flywheel/context-metrics.sqlite", hub, local, keys)
            run = api(local, "/api/runs", keys["developer"], dict(template_id="delivery", target="local",
                      brief="Prepare a release evidence brief", reviewer="reviewer"))
            path = "/api/runs/" + run["id"]
            for attempt, decision in [(1, "revise"), (2, "approve")]:
                def at_review():
                    current = api(local, path, keys["developer"])
                    return current if current["status"] == "review" and current["attempt"] == attempt else None
                current = wait(at_review)
                api(hub, path + "/decision", keys["reviewer"], dict(attempt=attempt, cursor=current["cursor"],
                    decision=decision, note="Include the acceptance evidence"))
            assert api(local, path, keys["developer"])["status"] == "completed"
        with consoles(root, hub_port, local_port) as (_, local, keys):
            assert api(local, path, keys["developer"])["status"] == "completed"
    print("Package passed checksum, launch, scoped Metrics, revision, approval and restart checks.")


if __name__ == "__main__":
    main()
