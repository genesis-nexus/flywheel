from contextlib import closing
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
import tempfile
import time

from .definitions import is_definition, kind_of
from .scope import canonical

RANKING = "fts5-bm25-v2"


def readonly(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro&immutable=1", uri=True)


def check_generation(db, source):
    row = db.execute("SELECT * FROM generation").fetchone()
    if not row or row[0] != source.key:
        raise ValueError("Index generation does not match the scoped revision")
    return RANKING


def build_index(source, destination):
    """Publish one immutable database for one scoped revision."""
    destination = Path(destination)
    if destination.exists():
        with closing(readonly(destination)) as db:
            check_generation(db, source)
        return destination
    facts = export_graph(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=destination.parent, prefix=".codecontext-")
    os.close(fd)
    try:
        with closing(sqlite3.connect(temp)) as db:
            db.executescript("""
                CREATE TABLE generation(identity TEXT NOT NULL, ranking TEXT NOT NULL);
                CREATE TABLE node(id TEXT PRIMARY KEY, kind TEXT, name TEXT, path TEXT, start INT, end INT);
                CREATE INDEX by_name ON node(name);
                CREATE INDEX enclosing ON node(path,start);
                CREATE TABLE edge(src TEXT, kind TEXT, dst TEXT, path TEXT, line INT);
                CREATE INDEX outgoing ON edge(src,kind);
                CREATE INDEX incoming ON edge(dst,kind);
                CREATE VIRTUAL TABLE lexical USING fts5(path UNINDEXED, line UNINDEXED, text UNINDEXED);
            """)
            db.execute("INSERT INTO generation VALUES (?,?)", (source.key, RANKING))
            db.executemany("INSERT INTO node VALUES (:id,:kind,:name,:path,:start,:end)", facts["nodes"])
            db.executemany("INSERT INTO edge VALUES (:src,:kind,:dst,:path,:line)", facts["edges"])
            db.executemany("INSERT INTO lexical VALUES (:path,:line,:text)", facts["lexical"])
            db.commit()
        os.link(temp, destination)
    finally:
        os.unlink(temp)
    return destination


"""A native graph and a lexical index for the scoped files, in one SQLite database.

Python is parsed with `ast`: definitions, calls, imports, field dispatch, parameter
binding and the default callback it resolves to. Every other language contributes
a file node and its lexical lines; the optional graph adapter covers relationships
for those languages.
"""
import ast
from pathlib import PurePosixPath
from urllib.parse import quote


def key(path, name=""):
    return quote(path, safe="/") + "#" + name


def local_walk(function):
    """Visit this body only. Nested definitions and lambdas have separate scopes."""
    stack = list(reversed(function.body))
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        yield node
        stack.extend(reversed(list(ast.iter_child_nodes(node))))


def imported_file(path, module, level, available):
    if not module:
        return None
    package = PurePosixPath(path).parent
    mod = PurePosixPath(*module.split("."))
    bases = [PurePosixPath(), package]
    if level:
        for _ in range(level - 1):
            if package == PurePosixPath("."):
                return None
            package = package.parent
        bases = [package]
    matches = {str(p) for base in bases for p in
               ((base / mod).with_suffix(".py"), base / mod / "__init__.py") if str(p) in available}
    return next(iter(matches)) if len(matches) == 1 else None


CALL_TOKEN = __import__("re").compile(r"\b([A-Za-z_$][\w$]*)\s*\(")


def export_graph(source):
    nodes, edges, lexical = {}, set(), []
    functions, modules = [], {}
    foreign = []  # (path, ident, start, end) for every definition outside Python

    def record(path, name, kind, start, end):
        ident = key(path, name)
        nodes[ident] = dict(id=ident, kind=kind, path=path, name=name,
                            start=start, end=end)
        return ident

    def edge(src, relation, dst, path, line):
        edges.add((src, relation, dst, path, line))

    defs = (ast.FunctionDef, ast.AsyncFunctionDef)
    for path in sorted(source.files):
        lines = source.lines(path)
        if not lines:
            continue
        file_id = record(path, "", "file", 1, len(lines))
        lexical.extend(dict(path=path, line=n, text=s) for n, s in enumerate(lines, 1) if s.strip())
        if not path.endswith(".py"):
            # Every language contributes its definitions, so the node table is not a
            # Python-only view of a mixed repository. The block ends where the next
            # definition at the same or a shallower indent begins, or at the closing brace.
            for number, text in enumerate(lines, 1):
                name = is_definition(text)
                if not name:
                    continue
                indent = len(text) - len(text.lstrip())
                end = number
                depth = text.count("{") - text.count("}")
                for following in range(number + 1, min(number + 200, len(lines) + 1)):
                    body = lines[following - 1]
                    if body.strip():
                        body_indent = len(body) - len(body.lstrip())
                        if is_definition(body) and body_indent <= indent:
                            break
                        if depth <= 0 and body_indent <= indent and not body.lstrip().startswith(
                                ("}", ")", "]", ".", "else", "catch", "finally")):
                            break
                    depth += body.count("{") - body.count("}")
                    end = following
                    if depth <= 0 and body.strip() and body.rstrip().endswith(("}", ";")):
                        break
                ident = record(path, name, kind_of(text), number, end)
                edge(file_id, "defines", ident, path, number)
                foreign.append((path, ident, number, end))
            continue
        try:
            tree = ast.parse("\n".join(lines))
        except (SyntaxError, ValueError, RecursionError):
            continue  # The file remains available for lexical retrieval.
        modules[path] = tree
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                cls = record(path, node.name, "class", node.lineno, node.end_lineno)
                edge(file_id, "defines", cls, path, node.lineno)
                members = [(node.name, n) for n in node.body if isinstance(n, defs)]
            else:
                members = [("", node)] if isinstance(node, defs) else []
            for parent, func in members:
                name = ".".join(filter(None, (parent, func.name)))
                ident = record(path, name, "function", func.lineno, func.end_lineno)
                edge(key(path, parent), "defines", ident, path, func.lineno)
                functions.append((path, parent, ident, func))

    aliases = {p: {} for p in modules}
    module_aliases = {p: {} for p in modules}
    for path, tree in modules.items():
        for stmt in tree.body:
            if isinstance(stmt, ast.Import):
                for item in stmt.names:
                    target = imported_file(path, item.name, 0, modules)
                    if target:
                        edge(key(path), "imports", key(target), path, stmt.lineno)
                        module_aliases[path][item.asname or item.name] = target
            elif isinstance(stmt, ast.ImportFrom):
                target = imported_file(path, stmt.module, stmt.level, modules)
                if target:
                    edge(key(path), "imports", key(target), path, stmt.lineno)
                    for item in stmt.names:
                        dest = key(target, item.name)
                        if dest in nodes:
                            aliases[path][item.asname or item.name] = dest

    def resolve(path, name):
        return aliases[path].get(name, key(path, name))

    for path, cls, ident, func in functions:
        if not cls or func.name != "__init__":
            continue
        arguments = func.args
        pairs = list(zip(reversed(arguments.posonlyargs + arguments.args), reversed(arguments.defaults)))
        for arg, default in pairs + list(zip(arguments.kwonlyargs, arguments.kw_defaults)):
            if not isinstance(default, ast.Name) or resolve(path, default.id) not in nodes:
                continue
            param = record(path, cls + ".__init__:" + arg.arg, "parameter", default.lineno, default.lineno)
            edge(param, "defaults_to", resolve(path, default.id), path, default.lineno)
            for stmt in local_walk(func):
                if not isinstance(stmt, ast.Assign) or not isinstance(stmt.value, ast.Name) or stmt.value.id != arg.arg:
                    continue
                for lhs in stmt.targets:
                    if isinstance(lhs, ast.Attribute) and isinstance(lhs.value, ast.Name) and lhs.value.id == "self":
                        field = record(path, cls + ".@" + lhs.attr, "field", stmt.lineno, stmt.lineno)
                        edge(field, "binds_parameter", param, path, stmt.lineno)

    for path, cls, ident, func in functions:
        args = func.args
        shadowed = {a.arg for a in args.posonlyargs + args.args + args.kwonlyargs}
        shadowed.update(a.arg for a in (args.vararg, args.kwarg) if a is not None)
        shadowed.update(n.id for n in local_walk(func) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store))
        for call in local_walk(func):
            if not isinstance(call, ast.Call):
                continue
            f = call.func
            if isinstance(f, ast.Name) and f.id not in shadowed:
                dst = resolve(path, f.id)
            elif cls and isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "self":
                field = key(path, cls + ".@" + f.attr)
                if field in nodes:
                    edge(ident, "invokes_field", field, path, call.lineno)
                    continue
                dst = key(path, cls + "." + f.attr)
            elif isinstance(f, ast.Attribute):
                module = ast.unparse(f.value)
                target = module_aliases[path].get(module)
                if not target or module.split(".")[0] in shadowed:
                    continue
                dst = key(target, f.attr)
            else:
                continue
            if dst in nodes:
                edge(ident, "calls", dst, path, call.lineno)

    # Calls outside Python come from the text: a name that the index already knows,
    # used with an opening paren inside a recorded body, is a call to it. It is a
    # lexical edge, so a same-named method on another type can be attributed wrongly;
    # it is still the difference between "callers" answering and answering nothing.
    by_name = {}
    for ident, node in nodes.items():
        if node["kind"] in ("function", "class") and node["name"]:
            by_name.setdefault(node["name"], []).append(ident)
    for path, ident, start, end in foreign:
        lines = source.lines(path)
        added = 0
        for number in range(start, min(end, len(lines)) + 1):
            if added >= 40:
                break
            for token in CALL_TOKEN.findall(lines[number - 1]):
                if token == nodes[ident]["name"]:
                    continue
                for dst in by_name.get(token, ())[:2]:
                    edge(ident, "calls", dst, path, number)
                    added += 1
    return {"identity": dict(source.identity), "generation": source.key,
            "files": [{"path": p, "blob": source.files[p][0]} for p in sorted(source.files)
                      if key(p) in nodes],
            "nodes": [nodes[n] for n in sorted(nodes)],
            "edges": [dict(zip(("src", "kind", "dst", "path", "line"), e)) for e in sorted(edges)],
            "lexical": lexical}
