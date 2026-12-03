"""Prepare a Codex coding brief or grade its patch on real Flywheel source.

From the repository root, sign in to the Business workspace with the official
Codex CLI. Start an interactive session with

    codex "$(python3 scripts/issue21_trial.py brief)"

After reviewing the patch, run both checks

    python3 scripts/issue21_trial.py check
    python3 tests/repository_context_retrieval.py -v

At the starting checkpoint the first command reports two missing callers and
the existing eight retrieval tests pass. Record the model, elapsed time, any
human corrections, and the session's reported token usage alongside the patch.
This is a supervised repository-tool trial. Flywheel's Hermes worker, GitHub
intake and publication are outside the scope of this run.
"""

import argparse
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from benchmarks.repository_context.snapshot import Grant, Snapshot
from runtime.repository_tools import RepositoryTools


BASE = "d67d9411b9839b063a228085654bc3a888d7e37f"
PACKAGE = "benchmarks/repository_context/"
PATHS = (
    "AGENTS.md",
    "runtime/repository_tools.py",
    "tests/repository_context_retrieval.py",
    *(PACKAGE + name for name in ("__init__.py", "graph.py", "helix.py", "parity.py",
                                 "retrieval.py", "snapshot.py")),
)
GRANT = Grant("local-issue21-trial", "genesis-nexus/flywheel", BASE, PATHS)
PROFILE = Path(".flywheel/issue21/profile.json")


def brief(snapshot):
    profile = ROOT / PROFILE
    profile.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    profile.write_text(json.dumps({"mirror": str(ROOT), "grant": vars(GRANT)}), encoding="utf-8")
    print(f"""Implement one case from Flywheel issue #21 on this experiment branch.
When Flywheel asks SQLite for callers of ranked_hits, source search can find
real call sites that the relationship lookup does not label as callers. Make
the extractor recognize unambiguous package-relative module imports of the
form 'from . import module' and their aliases. Keep shadowed names and paths
outside the source grant out of the graph. Preserve cache-generation
correctness if the extractor's behavior changes.

Start by reproducing the observation with these Flywheel tools:
python3 -m runtime.repository_tools {PROFILE} call search '{{"text":"parity.ranked_hits("}}'
python3 -m runtime.repository_tools {PROFILE} --sqlite-cache .flywheel/issue21/cache call relationships '{{"symbol":"ranked_hits"}}'

These commands read the pinned starting source. The independent check uses
your working copy's code with a fresh index over that same source. Add focused
regression coverage, run the two commands below, and leave your patch for human
review. Keep the trial script and the grading conditions intact.

python3 scripts/issue21_trial.py check
python3 tests/repository_context_retrieval.py -v

Flywheel's starting map for {BASE}:
{RepositoryTools(snapshot).initial_map()}""")


def check(snapshot):
    # These two lines are call sites in the immutable source under test.
    expected = {(PACKAGE + "helix.py", 130), (PACKAGE + "retrieval.py", 99)}
    with tempfile.TemporaryDirectory() as cache:
        packet = RepositoryTools(snapshot, sqlite_cache=cache).call(
            "relationships", {"symbol": "ranked_hits"}
        )
    if "error" in packet:
        raise SystemExit(packet["error"])
    callers = {(e["path"], e["start"]) for e in packet["excerpts"] if e["relation"] == "caller"}
    for path, line in sorted(expected):
        result = "found" if (path, line) in callers else "missing"
        print(f"{result} caller {path}:{line}")
    return 0 if expected <= callers else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("brief", "check"))
    args = parser.parse_args()
    snapshot = Snapshot(ROOT, GRANT, owner=GRANT.owner, repository=GRANT.repository, sha=BASE)
    if args.action == "check":
        return check(snapshot)
    brief(snapshot)
    return 0


if __name__ == "__main__":
    sys.exit(main())
