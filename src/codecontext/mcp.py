"""A private, read-only MCP server over stdio.

Newline-delimited JSON-RPC, no dependency, no network. Seven deterministic tools;
nothing that needs a model, nothing that writes, nothing that accepts a path or a
repository root from the caller. The scope is fixed when the process starts.

    codecontext serve --repo ... --rev ... --scope paths.txt
"""
import json
import sys

from . import generator
from .index import readonly

TOOLS = [
    {"name": "scope_info", "description": "The repository, revision, file count and default budget this server serves.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "context_map", "description": "A short, task-specific map of where to start, with provenance and excerpts.",
     "inputSchema": {"type": "object", "properties": {
         "request": {"type": "string", "description": "The task or question in plain words."},
         "budget_tokens": {"type": "integer", "description": "Ceiling for the whole packet (default: server budget)."},
         "symbols": {"type": "array", "items": {"type": "string"}},
         "phrases": {"type": "array", "items": {"type": "string"}}},
         "required": ["request"]}},
    {"name": "definition", "description": "Where a symbol is defined.",
     "inputSchema": {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]}},
    {"name": "callers", "description": "Direct callers of a symbol.",
     "inputSchema": {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]}},
    {"name": "callees", "description": "Direct callees of a symbol.",
     "inputSchema": {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]}},
    {"name": "tests_reaching", "description": "Tests that reference a symbol.",
     "inputSchema": {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]}},
    {"name": "files", "description": "The scoped files at this revision.",
     "inputSchema": {"type": "object", "properties": {"prefix": {"type": "string"}}}},
]


def _nodes(session, symbol, edge_kind=None):
    """Locations from the native index for one symbol."""
    source = session.source
    rows = []
    with readonly(session.index_path) as db:
        ident = db.execute("SELECT id,name,path,start,end FROM node WHERE name=? OR name LIKE ? "
                           "ORDER BY (kind='function') DESC,id LIMIT 1",
                           (symbol, "%." + symbol)).fetchone()
        if not ident:
            return rows
        if edge_kind == "definition":
            rows.append(dict(path=ident[2], line=ident[3], name=ident[1], role="definition"))
            return rows
        if edge_kind == "callers":
            for path, line in db.execute("SELECT path,line FROM edge WHERE dst=? AND kind='calls' "
                                         "ORDER BY path,line LIMIT 20", (ident[0],)):
                rows.append(dict(path=path, line=line, name=ident[1], role="caller"))
        elif edge_kind == "callees":
            for path, start, name in db.execute(
                    "SELECT n.path,n.start,n.name FROM edge e JOIN node n ON n.id=e.dst "
                    "WHERE e.src=? AND e.kind='calls' ORDER BY e.line,n.id LIMIT 20", (ident[0],)):
                rows.append(dict(path=path, line=start, name=name, role="callee"))
    return [row for row in rows if row["path"] in source.files]


ALLOWED = {"scope_info": set(), "files": {"prefix"}, "context_map": {"request", "budget_tokens",
                                                                     "symbols", "phrases"},
           "definition": {"symbol"}, "callers": {"symbol"}, "callees": {"symbol"},
           "tests_reaching": {"symbol"}}


def call_tool(session, unit, name, arguments):
    if name not in ALLOWED:
        raise ValueError(f"unknown tool {name}")
    extra = set(arguments) - ALLOWED[name]
    if extra:
        raise ValueError(f"{name} does not accept {sorted(extra)}")
    if name == "scope_info":
        report = session.scope_report or {}
        return {"repository": session.source.scope.repository, "revision": session.source.scope.revision,
                "files": len(session.source.files), "budget_tokens": session.budget, "unit": unit,
                "truncated": bool(report.get("truncated")), "scope": report or None,
                "graph": "available" if session.graph() else f"unavailable: {session.graph_error}"}
    if name == "files":
        prefix = arguments.get("prefix", "")
        return {"files": [path for path in sorted(session.source.files) if path.startswith(prefix)][:500]}
    if name == "context_map":
        budget = min(int(arguments.get("budget_tokens") or session.budget), 2000)
        result = session.map(arguments["request"], budget=budget,
                             symbols=tuple(arguments.get("symbols") or ()),
                             phrases=tuple(arguments.get("phrases") or ()))
        return {"packet": result["packet"],
                "citations": [{k: e[k] for k in ("path", "start", "end", "role", "reason")}
                              for e in result["entries"]],
                "tokens": result["tokens"], "unit": unit, "truncated": result["truncated"],
                "fallbacks": result.get("fallbacks", []),
                "provenance": f"{session.source.scope.repository}@{session.source.scope.revision}"}
    if name in ("definition", "callers", "callees"):
        return {"locations": _nodes(session, arguments["symbol"], name)}
    if name == "tests_reaching":
        return {"locations": generator.tests_for(session.source, arguments["symbol"]) and [
            dict(path=path, line=line, role="test") for path, line in
            generator.tests_for(session.source, arguments["symbol"])]}
    raise ValueError(f"unknown tool {name}")


def serve(session, unit, stream_in=None, stream_out=None):
    stream_in = stream_in or sys.stdin
    stream_out = stream_out or sys.stdout

    def send(payload):
        stream_out.write(json.dumps(payload) + "\n")
        stream_out.flush()

    for line in stream_in:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        method, identifier = message.get("method"), message.get("id")
        if identifier is None:
            continue  # notifications, including initialized
        if method == "initialize":
            send({"jsonrpc": "2.0", "id": identifier, "result": {
                "protocolVersion": "2024-11-05", "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "codecontext", "version": "0.1.0"}}})
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": identifier, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            params = message.get("params") or {}
            try:
                payload = call_tool(session, unit, params.get("name"), params.get("arguments") or {})
                send({"jsonrpc": "2.0", "id": identifier, "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, sort_keys=True)}],
                    "isError": False}})
            except Exception as error:  # a refusal is an answer, not a crash
                send({"jsonrpc": "2.0", "id": identifier, "result": {
                    "content": [{"type": "text", "text": json.dumps({"error": str(error)[:400]})}],
                    "isError": True}})
        else:
            send({"jsonrpc": "2.0", "id": identifier,
                  "error": {"code": -32601, "message": f"unknown method {method}"}})
    return 0
