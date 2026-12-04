"""Read tools for the operator's coding agent on one admitted Git snapshot."""

import argparse
import json
import sqlite3
from pathlib import Path

from memory import metrics
from benchmarks.repository_context import parity
from benchmarks.repository_context.retrieval import build_index, render, retrieve
from benchmarks.repository_context.snapshot import Grant, Snapshot, canonical


def function(name, description, properties, required):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


TEXT = {"type": "string"}
POSITIVE = {"type": "integer", "minimum": 1}
COMMON = (
    function("list_files", "List admitted paths in order. Pass after to continue.", {"after": TEXT}, []),
    function(
        "search",
        "Find literal text in pinned source, optionally in one file. Returns numbered matches.",
        {"text": TEXT, "path": TEXT, "after_path": TEXT, "after_line": POSITIVE},
        ["text"],
    ),
    function(
        "read_lines",
        "Read lines from a known file. Follow next for a truncated range.",
        {"path": TEXT, "start": POSITIVE, "end": POSITIVE, "column": POSITIVE},
        ["path", "start", "end"],
    ),
)
GRAPH = function(
    "relationships",
    "Find static callers, definitions and wiring for a qualified Python symbol.",
    {"symbol": TEXT, "query": TEXT},
    ["symbol"],
)


class RepositoryTools:
    def __init__(self, snapshot, *, sqlite_cache=None):
        self.snapshot = snapshot
        self.index = (
            Path(sqlite_cache) / (snapshot.key + ".term-v1.sqlite") if sqlite_cache is not None else None
        )

    @property
    def definitions(self):
        return [*COMMON, GRAPH] if self.index is not None else list(COMMON)

    def initial_map(self):
        with metrics.retrieval(self.snapshot.identity["owner"],"text","context_map") as m:
            packet, _, truncated = render(self.snapshot, [], 2000, lambda text: len(text.encode()))
            m.update(context_bytes=len(packet.encode()),truncated=int(truncated))
            return packet

    def call(self, name, args):
        specs = {spec["function"]["name"]: spec["function"]["parameters"] for spec in self.definitions}
        if name not in specs or not isinstance(args, dict):
            raise ValueError("Unknown tool or invalid arguments")
        spec = specs[name]
        if set(args) - spec["properties"].keys() or set(spec["required"]) - args.keys():
            raise ValueError("Unexpected or missing tool argument")
        for key, value in args.items():
            if spec["properties"][key]["type"] == "integer":
                if type(value) is not int or value < 1:
                    raise ValueError("Expected a positive integer")
            elif not isinstance(value, str) or not 0 < len(value) <= 1024:
                raise ValueError("Expected a nonempty string of up to 1024 characters")
        if name=="relationships" or not metrics.configured():
            return getattr(self,name)(**args)
        with metrics.retrieval(self.snapshot.identity["owner"],"text",name) as m:
            result = getattr(self,name)(**args)
            count = len(result[{"search":"matches","read_lines":"lines","list_files":"paths"}[name]])
            m.update(items=count,hits=int(count>0),context_bytes=len(canonical(result).encode()),
                     truncated=int(bool(result.get("next") or result.get("after"))))
            return result

    def list_files(self, after=""):
        names = [p for p in sorted(self.snapshot.files) if p > after]
        page = names[:40]
        return {"paths": page, "after": page[-1] if len(names) > len(page) else None}

    def search(self, text, path=None, after_path=None, after_line=None):
        if (after_path is None) != (after_line is None):
            raise ValueError("Provide both search cursor fields")
        if after_path is not None and (
            after_path not in self.snapshot.files or (path and path != after_path)
        ):
            raise ValueError("Invalid search cursor")
        results = []
        # Compare literal source text, so reported columns also refer to the original line.
        for name in [path] if path is not None else sorted(self.snapshot.files):
            if after_path and name < after_path:
                continue
            for n, line in enumerate(self.snapshot.lines(name), 1):
                if name == after_path and n <= after_line:
                    continue
                offset = line.find(text)
                if offset < 0:
                    continue
                if len(results) == 12:
                    return {
                        "matches": results,
                        "next": {"after_path": results[-1]["path"], "after_line": results[-1]["line"]},
                    }
                start = max(0, offset - 60)
                results.append(
                    {"path": name, "line": n, "column": offset + 1, "text": line[start : start + 240]}
                )
        return {"matches": results, "next": None}

    def read_lines(self, path, start, end, column=1):
        lines = self.snapshot.lines(path)
        if not lines and start == 1 and column == 1:
            return {"path": path, "lines": [], "next": None}
        if start > end or start > len(lines) or column > len(lines[start - 1]) + 1:
            raise ValueError("Range outside the file")
        end = min(end, len(lines))
        # Bound characters as well as lines, including generated single-line source.
        remaining = 2000
        result = []
        for n in range(start, min(end, start + 39) + 1):
            col = column if n == start else 1
            source = lines[n - 1][col - 1 :]
            excerpt = source[:remaining]
            result.append({"line": n, "column": col, "text": excerpt})
            remaining -= len(excerpt)
            if len(excerpt) < len(source):
                return {"path": path, "lines": result, "next": {"start": n, "column": col + len(excerpt)}}
            if not remaining:
                break
        return {"path": path, "lines": result, "next": {"start": n + 1, "column": 1} if n < end else None}

    def relationships(self, symbol, query=""):
        if self.index is None:
            raise PermissionError("Relationship lookup is disabled")
        try:
            with metrics.index_access(self.snapshot,"sqlite","index_build"):
                build_index(self.snapshot, self.index, ranking=parity.RANKING)
            packet = retrieve(self.snapshot, "C", query or symbol, symbol=symbol, index=self.index)
        except (OSError, sqlite3.Error):
            return {"error": "SQLite unavailable. Use search or read_lines."}
        if packet["used"] != "C":
            return {"error": "SQLite unavailable. Use search or read_lines."}
        return {
            "sha": self.snapshot.sha,
            "excerpts": json.loads(packet["content"])["excerpts"],
            "truncated": packet["truncated"],
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", type=Path, help="Operator-owned mirror and source grant")
    parser.add_argument(
        "--sqlite-cache", type=Path, help="Enable on-demand graph lookup in this private cache"
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("map")
    sub.add_parser("definitions")
    invoke = sub.add_parser("call")
    invoke.add_argument("name")
    invoke.add_argument("arguments", help="JSON object")
    args = parser.parse_args()
    profile = json.loads(args.profile.read_text(encoding="utf-8"))
    grant = Grant(**profile["grant"])
    snapshot = Snapshot(
        profile["mirror"], grant, owner=grant.owner, repository=grant.repository, sha=grant.sha
    )
    tools = RepositoryTools(snapshot, sqlite_cache=args.sqlite_cache)
    if args.cmd == "map":
        print(tools.initial_map())
    elif args.cmd == "definitions":
        print(canonical(tools.definitions))
    else:
        print(canonical(tools.call(args.name, json.loads(args.arguments))))


if __name__ == "__main__":
    main()
