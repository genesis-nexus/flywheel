"""Inspect an offline operator-granted snapshot, export its graph, or build its index."""
import argparse
import json
from pathlib import Path

from . import parity
from .helix import build_helix
from .graph import export_graph
from .retrieval import build_index, retrieve
from .snapshot import Grant, Snapshot, canonical


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", type=Path, help="Trusted local JSON with mirror and grant")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("export")
    index = commands.add_parser("index")
    index.add_argument("database", type=Path)
    index.add_argument("--backend", choices=("sqlite", "helix"), default="sqlite")
    index.add_argument("--ranking", choices=(parity.LEGACY, parity.RANKING))
    query = commands.add_parser("query")
    query.add_argument("mode", choices=("B", "C", "D"))
    query.add_argument("text")
    query.add_argument("--database", type=Path)
    query.add_argument("--symbol")
    args = parser.parse_args()
    profile = json.loads(args.profile.read_text(encoding="utf-8"))
    grant = Grant(**profile["grant"])
    snap = Snapshot(profile["mirror"], grant, owner=grant.owner, repository=grant.repository, sha=grant.sha)
    if args.command == "export":
        print(canonical(export_graph(snap)))
    elif args.command == "index":
        if args.backend == "helix":
            if args.ranking == parity.LEGACY:
                parser.error("Helix requires the shared parity ranking")
            build_helix(snap, args.database)
        else:
            build_index(snap, args.database, ranking=args.ranking or parity.LEGACY)
        print(snap.key)
    else:
        result = retrieve(snap, args.mode, args.text, symbol=args.symbol, index=args.database)
        print(canonical(result))


if __name__ == "__main__":
    main()
