"""Stable, snapshot-scoped graph and lexical records shared by storage adapters."""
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


def export_graph(snapshot):
    nodes, edges, lexical = {}, set(), []
    functions, modules = [], {}

    def record(path, name, kind, start, end):
        ident = key(path, name)
        nodes[ident] = dict(id=ident, kind=kind, path=path, name=name,
                            start=start, end=end)
        return ident

    def edge(src, relation, dst, path, line):
        edges.add((src, relation, dst, path, line))

    defs = (ast.FunctionDef, ast.AsyncFunctionDef)
    for path in sorted(snapshot.files):
        lines = snapshot.lines(path)
        if not lines:
            continue
        file_id = record(path, "", "file", 1, len(lines))
        lexical.extend(dict(path=path, line=n, text=s) for n, s in enumerate(lines, 1) if s.strip())
        if not path.endswith(".py"):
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

    return {"identity": dict(snapshot.identity), "generation": snapshot.key,
            "files": [{"path": p, "blob": snapshot.files[p][0]} for p in sorted(snapshot.files)
                      if key(p) in nodes],
            "nodes": [nodes[n] for n in sorted(nodes)],
            "edges": [dict(zip(("src", "kind", "dst", "path", "line"), e)) for e in sorted(edges)],
            "lexical": lexical}
