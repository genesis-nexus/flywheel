"""Command line: build the map, build the index, or serve the map over stdio.

    codecontext map   --request "..." [--repo .] [--rev HEAD] [--budget 600]
    codecontext index [--repo .] [--rev HEAD] [--state DIR]
    codecontext serve [--repo .] [--rev HEAD] [--budget 600]
    codecontext scope [--repo .] [--rev HEAD]

The scope defaults to every tracked text file at that revision, with generated and
vendored paths left out. `--scope FILE` or repeated `--path` narrows or replaces it.
`--rev` defaults to HEAD, resolved to a full commit SHA.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

from . import mcp, tokens
from .scope import Scope, Source, discover_scope
from .service import Session


def resolve_revision(repo, revision):
    """HEAD means the commit checked out now; anything else must already be a full SHA."""
    if revision and revision != "HEAD":
        return revision
    return subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()


def read_scope(args):
    """The scope, and the report of what the ceilings cut when we discovered it."""
    repo = Path(args.repo).resolve()
    revision = resolve_revision(repo, args.rev)
    limit = int(args.max_total_mb * 1024 * 1024)
    paths = list(args.path or ())
    report = None
    if args.scope:
        paths.extend(line.strip() for line in Path(args.scope).read_text(encoding="utf-8").splitlines()
                     if line.strip() and not line.startswith("#"))
    if not paths:
        paths, report = discover_scope(repo, revision, max_files=args.max_files, max_total=limit)
        if not paths:
            raise SystemExit("No tracked text files at that revision; pass --scope or --path")
    return Scope(args.repository or repo.name, revision, tuple(paths), root=str(repo),
                 max_total=limit), report


def warn_truncation(report):
    """Say it on stderr, because a silently partial scope is a wrong answer."""
    if not report or not report.get("truncated"):
        return
    ceiling = (f"{report['max_total'] // (1024 * 1024)} MB" if report["cut_by"] == "bytes"
               else f"{report['max_files']:,} files")
    print(f"codecontext: warning: the default scope stopped at the {ceiling} ceiling and covers "
          f"{report['files']:,} of {report['tracked_files']:,} tracked files. Raise it with "
          f"--max-total-mb or --max-files, or narrow the scope with --scope.", file=sys.stderr)


def session_for(args):
    scope, report = read_scope(args)
    warn_truncation(report)
    count, unit = tokens.counter(args.tokenizer_cache)
    session = Session(Source(scope), args.state, budget=args.budget, count_tokens=count,
                      graph_python=args.graph_python, scope_report=report)
    return session, unit


def main(argv=None):
    parser = argparse.ArgumentParser(prog="codecontext", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("map", "index", "serve", "scope"):
        command = commands.add_parser(name)
        command.add_argument("--repo", type=Path, default=Path("."))
        command.add_argument("--rev", default="HEAD", help="commit SHA, or HEAD (the default)")
        command.add_argument("--repository", default=None, help="owner/name recorded in provenance")
        command.add_argument("--scope", type=Path, default=None, help="file with one path per line")
        command.add_argument("--path", action="append", default=[])

        command.add_argument("--max-files", type=int, default=4000,
                             help="ceiling on the files the default scope may keep")
        command.add_argument("--max-total-mb", type=float, default=8.0,
                             help="ceiling on the megabytes the default scope may keep")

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
        scope, report = read_scope(args)
        source = Source(scope)
        warn_truncation(report)
        print(json.dumps({"repository": scope.repository, "revision": scope.revision,
                          "files": len(source.files), "identity": scope.key,
                          "truncated": bool(report and report["truncated"]), "scope": report},
                         indent=2, sort_keys=True))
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
            payload = {k: v for k, v in result.items() if k != "entries"}
            payload["scope"] = session.scope_report
            payload["scope_truncated"] = bool(session.scope_report and session.scope_report["truncated"])
            print(json.dumps(payload, indent=2, sort_keys=True))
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
