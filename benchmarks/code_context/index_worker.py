"""Index one filtered source root into a private embedded graph, offline.

Run this file with the interpreter that holds the pinned CGR package:

    python -m benchmarks.code_context.index_worker --root ROOT --project NAME --state DIR

Only the embedded SQLite backend is used. No embeddings are computed, no provider
credential is read and no network call is made; CGR skips both when told to.

One upstream step is adjusted. After a successful sync CGR prunes Resources that
no code anchors any more with a single statement that chains eight one-hop
expansions (codebase_rag/services/resource_cleanup.py, `_FLOW_COMPONENT_DEPTH`).
The embedded SQLite engine cannot nest that many stages and raises
"VIEWs and/or subqueries nested too deep", after which the sync is marked as
having failed part way and every read tool refuses to answer. Upstream's own
comment says real flow chains are one or two hops, so the depth is lowered to
two here. Nothing else about extraction, parsing or the graph is changed.
"""
import argparse
import json
import os
from pathlib import Path
import sys

PACKAGE = "code-graph-rag"
VERSION = "0.7.294"
FLOW_DEPTH = 2


def install_prune_workaround():
    from codebase_rag.services import resource_cleanup as cleanup
    cleanup._FLOW_COMPONENT_DEPTH = FLOW_DEPTH
    cleanup.CYPHER_DELETE_UNANCHORED_RESOURCES = (
        "MATCH (m:Resource)--(x) WHERE NOT x:Resource WITH DISTINCT m "
        + cleanup._SPREAD_ONE_FLOW * FLOW_DEPTH
        + "WITH collect(m) AS live MATCH (r:Resource) WITH live, collect(r) AS resources "
          "UNWIND live + resources AS r WITH r, count(*) AS seen WHERE seen = 1 DETACH DELETE r"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--identity", type=Path, required=True)
    args = parser.parse_args(argv)

    from importlib import metadata
    installed = metadata.version(PACKAGE)
    if installed != VERSION:
        raise SystemExit(f"Expected {PACKAGE}=={VERSION}, found {installed}")

    state = args.state.resolve()
    state.mkdir(parents=True, exist_ok=True)
    os.environ.update(
        GRAPH_BACKEND="sqlite",
        CGR_SKIP_EMBEDDINGS="1",
        SQLITE_GRAPH_PATH=str(state / "graph.sqlite"),
        TARGET_REPO_PATH=str(args.root.resolve()),
        HOME=str(state / "home"),
        XDG_STATE_HOME=str(state / "xdg"),
        XDG_CACHE_HOME=str(state / "cache"),
    )
    Path(os.environ["HOME"]).mkdir(parents=True, exist_ok=True)

    install_prune_workaround()
    from codebase_rag.cli import app

    try:
        app(["start", "--repo-path", str(args.root.resolve()), "--project-name", args.project,
             "--update-graph", "--no-embeddings"])
        status = 0
    except SystemExit as exit_:  # typer exits on success as well as on failure
        status = int(exit_.code or 0)
    identity = {
        "package": PACKAGE,
        "version": installed,
        "backend": "sqlite",
        "embeddings": "off",
        "flow_component_depth": FLOW_DEPTH,
        "project": args.project,
        "root": str(args.root.resolve()),
        "graph": str(state / "graph.sqlite"),
        "exit": int(status or 0),
    }
    args.identity.write_text(json.dumps(identity, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return identity["exit"]


if __name__ == "__main__":
    sys.exit(main())
