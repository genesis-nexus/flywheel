"""Command line: build the map, build the index, or serve the map over stdio.

    codecontext map   --repo /srv/acme --rev <sha> --scope paths.txt --request "..." [--budget 600]
    codecontext index --repo /srv/acme --rev <sha> --scope paths.txt [--state DIR]
    codecontext serve --repo /srv/acme --rev <sha> --scope paths.txt [--budget 600]
    codecontext scope --repo /srv/acme --rev <sha> [--all]

`--scope` takes a file with one repository-relative path per line, or repeated
`--path`. With neither, `scope --all` lists what a full scope would be; `map` and
`serve` refuse to guess.
"""
import argparse
import json
from pathlib import Path
import sys

from . import mcp, tokens
from .scope import Scope, Source, discover_paths
from .service import Session


def read_scope(args):
    paths = list(args.path or ())
    if args.scope:
        paths.extend(line.strip() for line in Path(args.scope).read_text(encoding="utf-8").splitlines()
                     if line.strip() and not line.startswith("#"))
    if args.all:
        paths = list(discover_paths(args.repo, args.rev))
    if not paths:
        raise SystemExit("Refusing to guess a scope: pass --scope FILE, --path PATH, or --all")
    return Scope(args.repository or Path(args.repo).name, args.rev, tuple(paths), root=str(Path(args.repo).resolve()))


def session_for(args):
    scope = read_scope(args)
    count, unit = tokens.counter(args.tokenizer_cache)
    session = Session(Source(scope), args.state, budget=args.budget, count_tokens=count,
                      graph_python=args.graph_python)
    return session, unit


def main(argv=None):
    parser = argparse.ArgumentParser(prog="codecontext", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("map", "index", "serve", "scope"):
        command = commands.add_parser(name)
        command.add_argument("--repo", type=Path, required=True)
        command.add_argument("--rev", required=True, help="full 40-character commit SHA")
        command.add_argument("--repository", default=None, help="owner/name recorded in provenance")
        command.add_argument("--scope", type=Path, default=None, help="file with one path per line")
        command.add_argument("--path", action="append", default=[])
        command.add_argument("--all", action="store_true", help="scope every regular text file")
        command.add_argument("--state", type=Path, default=Path.home() / ".cache/codecontext")
        command.add_argument("--budget", type=int, default=600)
        command.add_argument("--tokenizer-cache", type=Path, default=Path.home() / ".cache/codecontext-tokenizer")
        command.add_argument("--graph-python", default=None,
                             help="interpreter holding code-graph-rag==0.7.294; omit for text only")
        if name == "map":
            command.add_argument("--request", required=True)
            command.add_argument("--symbol", action="append", default=[])
            command.add_argument("--phrase", action="append", default=[])
            command.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "scope":
        scope = read_scope(args)
        source = Source(scope)
        print(json.dumps({"repository": scope.repository, "revision": scope.revision,
                          "files": len(source.files), "identity": scope.key}, indent=2, sort_keys=True))
        return 0
    session, unit = session_for(args)
    try:
        if args.command == "index":
            print(json.dumps({"index": str(session.index_path), "unit": unit}, indent=2))
            return 0
        if args.command == "serve":
            return mcp.serve(session, unit)
        result = session.map(args.request, symbols=tuple(args.symbol), phrases=tuple(args.phrase))
        if args.json:
            print(json.dumps({k: v for k, v in result.items() if k != "entries"}, indent=2, sort_keys=True))
        else:
            print(result["packet"])
        return 0
    finally:
        session.close()


def serve_main(argv=None):
    """Console entry point for the MCP server: `codecontext-mcp --repo ... --rev ...`."""
    argv = list(sys.argv[1:] if argv is None else argv)
    return main(["serve", *argv])


if __name__ == "__main__":
    sys.exit(main())
