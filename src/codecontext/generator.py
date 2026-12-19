"""Build the first-turn task map: find starting points, expand narrowly, verify, pack.

Everything here is deterministic and offline. There is no model, no embedding and
no network. Starting points come from literal text, the native SQLite index and,
when an adapter is supplied, the pinned graph's allowlisted tools. Expansion keeps
the native Python wiring (dispatch, parameter binding, default callback) and uses
the graph only for relationships the native index cannot see. Every excerpt is
re-read through the admitted snapshot before it is packed, so a path outside the
grant cannot be delivered even if an index names it.
"""
from dataclasses import dataclass
import hashlib
import re

from .index import check_generation, readonly
from .scope import EXCLUDED_MARKERS, EXCLUDED_PATHS, LOW_PRIORITY_PATHS, matches

STOPWORDS = frozenset("""a an and are as at be been but by can could did do does for from had has
have how if in into is it its of on or should so that the their them then there these they this
to was were what when where which while who why will with would you your""".split())
# One definition table per language, because no single pattern describes them all.
# Go spells it `func`, Rust `fn`, Java puts a modifier and a return type in front of a
# method, and Python and JavaScript share almost nothing. Each entry is (language,
# pattern); the first pattern that matches a line names the definition on it.
JAVA_MODIFIERS = r"(?:(?:public|protected|private|static|final|abstract|sealed|non-sealed|synchronized|native|default|strictfp)\s+)+"
TS_MODIFIERS = r"(?:(?:public|private|protected|static|async|readonly|override|abstract|declare)\s+)*"
KEYWORDS = frozenset("""if for while switch catch return else try do with using throw new delete typeof
instanceof await yield case default break continue import export package require function class struct
enum interface trait impl fn func def var let const type namespace module""".split())

DEFINITION_PATTERNS = (
    # Python
    ("python", False, re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)")),
    ("python", False, re.compile(r"^\s*class\s+([A-Za-z_]\w*)")),
    # Rust
    ("rust", False, re.compile(r"^\s*(?:pub(?:\s*\([^)]*\))?\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?"
                        r"(?:extern\s+\"[^\"]*\"\s+)?fn\s+([A-Za-z_]\w*)")),
    ("rust", False, re.compile(r"^\s*(?:pub(?:\s*\([^)]*\))?\s+)?(?:unsafe\s+)?impl\b[^{]*?\bfor\s+([A-Za-z_]\w*)")),
    ("rust", False, re.compile(r"^\s*(?:pub(?:\s*\([^)]*\))?\s+)?(?:unsafe\s+)?impl\s*(?:<[^>]*>)?\s*([A-Za-z_]\w*)")),
    ("rust", False, re.compile(r"^\s*(?:pub(?:\s*\([^)]*\))?\s+)?(?:unsafe\s+)?(?:trait|struct|enum|union)\s+([A-Za-z_]\w*)")),
    # Go
    ("go", False, re.compile(r"^func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)")),
    ("go", False, re.compile(r"^type\s+([A-Za-z_]\w*)\s+(?:struct|interface)\b")),
    # Java
    ("java", False, re.compile(r"^\s*" + JAVA_MODIFIERS + r"?(?:class|interface|enum|record|@interface)\s+([A-Za-z_$]\w*)")),
    ("java", True, re.compile(r"^\s*" + JAVA_MODIFIERS + r"(?:<[^>]+>\s+)?(?:[\w$<>\[\],.?]+\s+)?"
                        r"([A-Za-z_$][\w$]*)\s*\([^;{}]*\)?[^;{}]*[{;]\s*$")),
    # JavaScript and TypeScript
    ("javascript", False, re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)")),
    ("javascript", False, re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)")),
    ("javascript", False, re.compile(r"^\s*(?:export\s+)?(?:declare\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*"
                              r"(?::[^=]+)?=(?!=)")),
    ("javascript", True, re.compile(r"^\s*" + TS_MODIFIERS + r"(?:get\s+|set\s+)?([A-Za-z_$][\w$]*)\s*\([^()]*\)"
                              r"\s*(?::\s*[^{;]+)?\{\s*$")),
)

# Kept for callers that imported them; both now resolve through DEFINITION_PATTERNS.
DEFINITION = DEFINITION_PATTERNS[0][2]
TS_DEFINITION = DEFINITION_PATTERNS[11][2]
# How far below a definition a nested condition may sit and still be carried with it.
CONDITION_REACH = 16
CONDITION = re.compile(r"^\s*(?:if|elif|else if|switch|case|when|match|guard|unless)\b")

SPAN = {"definition": 3, "handler": 3, "selector": 2, "chart_interval": 2, "test": 1, "caller": 0,
        "import": 0, "re_export": 0, "route": 1, "contract": 0, "config": 0, "reader": 1,
        "branch": 1, "validation": 2, "backend_validation": 2, "invocation": 1, "binding": 0,
        "default_definition": 2, "requested_path": 2, "phrase": 1, "term": 1, "symbol": 2,
        "graph": 2, "legacy_route": 1, "route_table": 3, "callee": 1, "enclosing": 3}


ROLE_WEIGHT = {"requested_path": 100, "definition": 90, "phrase": 80, "enclosing": 70, "test": 55,
               "invocation": 50, "binding": 50, "default_definition": 50, "caller": 45, "callee": 45,
               "route": 45, "import": 45, "re_export": 45, "contract": 45, "config": 60, "reader": 45,
               "validation": 50, "backend_validation": 50, "chart_interval": 50, "selector": 50,
               "branch": 45, "legacy_route": 45, "route_table": 45, "graph": 20, "term": 10,
               "symbol": 60, "handler": 90}


@dataclass(frozen=True)
class Candidate:
    corpus: str
    path: str
    line: int
    role: str
    priority: int
    coverage: int = 0
    reason: str = ""


def excluded(path, line=""):
    """Generated or vendored: never delivered, because it is not the real implementation."""
    if matches(path, EXCLUDED_PATHS):
        return True
    folded = line.casefold()
    return any(marker in folded for marker in EXCLUDED_MARKERS)


def low_priority(path):
    return matches(path, LOW_PRIORITY_PATHS)


def words(text):
    # Two-letter tokens matter: a region, a unit or a flag is often spelled that way
    # ("in the EU"), and dropping them loses the only distinctive word in the request.
    found = [w for w in re.findall(r"[A-Za-z_][\w.]*", text) if len(w) > 1 and w.casefold() not in STOPWORDS]
    found.extend(re.findall(r"\b\d{2,}\b", text))
    return found


def identifiers(text):
    """Names worth resolving: dotted, CamelCase, snake_case or backticked."""
    names = re.findall(r"`([A-Za-z_$][\w.$]*)`", text)
    names.extend(re.findall(r"\b([A-Za-z_$][\w$]*\.[A-Za-z_$][\w$]*)\b", text))
    names.extend(re.findall(r"\b([a-z]+_[a-z_0-9]+)\b", text))
    names.extend(re.findall(r"\b([a-z]+[A-Z][A-Za-z0-9]*)\b", text))
    # A type named the way Go, TypeScript and Java name types: upper camel case with
    # no backticks and no dot. Without this a request that names such a symbol
    # resolves nothing and the map comes back empty.
    names.extend(re.findall(r"\b([A-Z][a-z0-9]+(?:[A-Z][a-z0-9]*)+)\b", text))
    return sorted({name for name in names if name.casefold() not in STOPWORDS})


def explicit_paths(request, snapshots):
    found = []
    for token in re.findall(r"[\w./-]+\.(?:py|ts|tsx|js|jsx|json|md|yml|yaml|rs)\b", request):
        for key, snapshot in snapshots.items():
            if token in snapshot.files:
                found.append((key, token))
    return sorted(set(found))


def compound_phrases(request):
    """Multiword concepts as they are actually spelled in code."""
    found = []
    tokens = re.findall(r"[A-Za-z][A-Za-z0-9]*", request)
    for first, second in zip(tokens, tokens[1:]):
        if first.casefold() in STOPWORDS or second.casefold() in STOPWORDS:
            continue
        camel = first + second[0].upper() + second[1:]
        snake = f"{first.casefold()}_{second.casefold()}"
        found.extend([camel, snake])
    return sorted(set(found))


def explicit_line(request):
    match = re.search(r"[\w./-]+\.(?:py|ts|tsx|js|jsx|json|md):(\d+)", request)
    return int(match.group(1)) if match else None


def symbol_lines(snapshot, symbol):
    name = symbol.split(".")[-1]
    definitions, references = [], []
    for path in sorted(snapshot.files):
        for number, text in enumerate(snapshot.lines(path), 1):
            if is_definition(text) == name:
                definitions.append((path, number))
            elif name in text:
                references.append((path, number))
    return definitions, references


def is_doc_path(path):
    return (path.startswith(("docs/", "doc/", "examples/", "example/", "samples/"))
            or path.casefold().endswith((".md", ".rst", ".txt")))


def is_test_path(path):
    name = path.rsplit("/", 1)[-1]
    return ("tests/" in path or path.startswith("test_") or "/test_" in path
            or name.startswith("test_") or ".test." in name or "_test." in name
            or name.endswith("_test.py"))


def is_definition(text):
    """The name a line defines, in whichever language it is written.

    The method forms (Java, JavaScript, TypeScript) only count when the line opens a
    block or ends a declaration, and never when the name is a keyword, so a call and
    a control statement are not mistaken for a definition.
    """
    stripped = text.strip()
    if not stripped or stripped.startswith(("#", "//", "*", "/*", "--")):
        return None
    for language, method, pattern in DEFINITION_PATTERNS:
        match = pattern.match(text)
        if not match:
            continue
        name = match.group(1)
        if name in KEYWORDS:
            return None
        if method and text == text.lstrip():
            # A method is indented inside its type. At column 0 the same shape is a
            # statement or a call, not a declaration.
            continue
        return name
    return None


def enclosing(snapshot, path, line):
    """The nearest definition at or above a line, for languages with no native graph."""
    lines = snapshot.lines(path)
    for number in range(line, 0, -1):
        name = is_definition(lines[number - 1])
        if name:
            return number, name
    return None, None


def phrase_hits(snapshot, phrase):
    exact = [(p, n) for p in sorted(snapshot.files)
             for n, text in enumerate(snapshot.lines(p), 1) if phrase in text]
    if exact:
        return exact
    folded = phrase.casefold()
    return [(p, n) for p in sorted(snapshot.files)
            for n, text in enumerate(snapshot.lines(p), 1) if folded in text.casefold()]


def term_hits(snapshot, terms, limit=16, per_file=3):
    """Literal term coverage, spread across files so one long file cannot fill it."""
    scored = []
    for path in sorted(snapshot.files):
        for number, text in enumerate(snapshot.lines(path), 1):
            folded = text.casefold()
            hits = sum(term.casefold() in folded for term in terms)
            if hits:
                scored.append((-hits, path, number))
    scored.sort()
    picked, counts = [], {}
    for hits, path, number in scored:
        if counts.get(path, 0) >= per_file:
            continue
        counts[path] = counts.get(path, 0) + 1
        picked.append((path, number, -hits))
        if len(picked) == limit:
            break
    return picked


def index_hits(snapshot, index, terms, fallbacks):
    """Lexical hits and Python nodes from the native index."""
    rows = []
    if not index:
        return rows, {}
    with readonly(index) as db:
        try:
            check_generation(db, snapshot)
        except ValueError:
            fallbacks.append("stale_index")
            return rows, {}
        match = " OR ".join('"' + term.casefold() + '"' for term in terms[:8])
        if match:
            try:
                for path, line in db.execute(
                        "SELECT path,line FROM lexical WHERE lexical MATCH ? "
                        "ORDER BY rank,path,CAST(line AS INTEGER) LIMIT 10", (match,)).fetchall():
                    rows.append((path, int(line), "term", "index lexical hit"))
            except Exception:
                pass
        nodes = {}
        for ident, kind, name, path, start, end in db.execute(
                "SELECT id,kind,name,path,start,end FROM node WHERE kind IN ('function','class')"):
            nodes.setdefault((path, name), (ident, start, end))
    return rows, nodes


def qualified_node(db_path, snapshot, symbol, fallbacks):
    """The native index names a method 'Class.method'; resolve it directly."""
    with readonly(db_path) as db:
        try:
            check_generation(db, snapshot)
        except ValueError:
            fallbacks.append("stale_index")
            return None
        row = db.execute("SELECT id,name,path,start FROM node WHERE name=? OR name LIKE ? "
                         "ORDER BY (kind='function') DESC,id LIMIT 1",
                         (symbol, "%." + symbol)).fetchone()
        return row


def node_at(db_path, snapshot, path, line, fallbacks):
    with readonly(db_path) as db:
        try:
            check_generation(db, snapshot)
        except ValueError:
            fallbacks.append("stale_index")
            return None
        row = db.execute("SELECT id,name,start,end FROM node WHERE path=? AND kind IN ('function','class') "
                         "AND start<=? AND end>=? ORDER BY (end-start),id LIMIT 1", (path, line, line)).fetchone()
        return row


def wiring(db_path, snapshot, ident, fallbacks):
    """Native Python evidence: dispatch, parameter binding, default function, callers."""
    rows = []
    with readonly(db_path) as db:
        try:
            check_generation(db, snapshot)
        except ValueError:
            fallbacks.append("stale_index")
            return rows
        for ap, al, bp, bl, cp, cl, dp, dl in db.execute("""
                SELECT a.path,a.line,b.path,b.line,c.path,c.line,d.path,d.start
                FROM edge a JOIN edge b ON b.src=a.dst AND b.kind='binds_parameter'
                JOIN edge c ON c.src=b.dst AND c.kind='defaults_to' JOIN node d ON d.id=c.dst
                WHERE a.src=? AND a.kind='invokes_field'
                ORDER BY a.path,a.line,b.line,c.line,d.id LIMIT 4""", (ident,)):
            rows.extend(((ap, al, "invocation"), (bp, bl, "binding"), (cp, cl, "binding"), (dp, dl, "default_definition")))
        for path, line in db.execute(
                "SELECT path,line FROM edge WHERE dst=? AND kind='calls' ORDER BY path,line LIMIT 6", (ident,)):
            rows.append((path, line, "caller"))
        for path, start in db.execute(
                "SELECT n.path,n.start FROM edge e JOIN node n ON n.id=e.dst "
                "WHERE e.src=? AND e.kind='calls' ORDER BY e.line,n.id LIMIT 6", (ident,)):
            rows.append((path, start, "callee"))
    return rows


def tests_for(snapshot, name):
    rows = []
    for path in sorted(snapshot.files):
        if not (path.startswith("tests/") or "/tests/" in path or "test_" in path.rsplit("/", 1)[-1]
                or ".test." in path or "_test." in path):
            continue
        for number, text in enumerate(snapshot.lines(path), 1):
            if name and name in text:
                rows.append((path, number))
    return rows[:3]


def graph_rows(server, symbols, request, budget, fallbacks):
    rows = []
    if server is None:
        return rows
    for symbol in symbols:
        try:
            for hit in server.call("resolve", {"target": symbol}) or []:
                rows.append((hit["path"], int(hit["start_line"]), "definition", f"graph resolve {symbol}"))
                qualified = hit.get("qualified_name")
                if qualified:
                    for caller in (server.call("callers", {"qualified_name": qualified}) or {}).get("callers", [])[:4]:
                        rows.append((caller["path"], int(caller["start_line"]), "caller",
                                     f"graph caller {qualified}"))
        except Exception:
            fallbacks.append("graph_refused")
    try:
        slice_ = server.call("context", {"target": request, "budget_tokens": min(budget, 600)}) or {}
    except Exception:
        fallbacks.append("graph_refused")
        slice_ = {}
    for piece in slice_.get("pieces", [])[:5]:
        span = piece.get("span") or [1, 1]
        rows.append((piece["file"], int(span[0]), "graph", f"graph context {piece.get('why_included')}"))
        rows = rows
    return rows


def file_starting_points(key, snapshot, path, line=None):
    """An explicit path names a file; its definitions are the starting points."""
    if line:
        return [Candidate(key, path, line, "requested_path", 0, reason="explicit path and line")]
    lines = snapshot.lines(path)
    found = []
    for number, text in enumerate(lines, 1):
        if is_definition(text):
            found.append(Candidate(key, path, number, "definition", 0, reason=f"definition in {path}"))
        if len(found) == 3:
            break
    if not found:
        found.append(Candidate(key, path, 1, "requested_path", 0, reason="explicit path"))
    return found


def collect(request, snapshots, *, index_paths=None, server=None, symbols=(), phrases=(), paths=(),
            fallbacks=None):
    index_paths = index_paths or {}
    fallbacks = fallbacks if fallbacks is not None else []
    terms = words(request)
    wants_test = any(term.casefold() in ("test", "tests", "asserts", "assert", "spec", "specs")
                     for term in terms)
    wants_docs = any(term.casefold() in ("doc", "docs", "documented", "documentation", "readme", "example",
                                         "examples", "guide")
                     for term in terms)
    # "Which code calls X?" is a question about call sites, not about the definition:
    # the definition is context, the callers are the answer.
    # The question words are stopwords, so intent is read from the request itself.
    asked = set(re.findall(r"[a-z]+", request.casefold()))
    wants_callers = ("caller" in asked or "callers" in asked
                     or (asked & {"which", "who", "what"}
                         and asked & {"call", "calls", "called", "invoke", "invokes", "invoked", "uses"}))
    names = tuple(sorted(set(symbols) | set(identifiers(request))))
    candidates = []
    nodes_by_corpus = {}
    explicit = explicit_paths(request, snapshots)
    wanted_line = explicit_line(request)
    for key, snapshot in sorted(snapshots.items()):
        for _, path in [(k, p) for k, p in explicit if k == key]:
            candidates.extend(file_starting_points(key, snapshot, path, wanted_line))
        for path in paths:
            if path in snapshot.files:
                candidates.extend(file_starting_points(key, snapshot, path, wanted_line))
        for name in names:
            index = index_paths.get(key)
            if index:
                node = qualified_node(index, snapshot, name, fallbacks)
                if node and node[2] in snapshot.files:
                    candidates.append(Candidate(key, node[2], node[3], "definition", 1,
                                                reason=f"index definition {node[1]}"))
                    for path, line, role in wiring(index, snapshot, node[0], fallbacks):
                        if path in snapshot.files:
                            candidates.append(Candidate(key, path, line, role, 3,
                                                        reason=f"native wiring for {node[1]}"))
            definitions, references = symbol_lines(snapshot, name)
            for path, line in definitions[:3]:
                candidates.append(Candidate(key, path, line, "definition", 1, reason=f"definition of {name}"))
            for path, line in references[:3]:
                candidates.append(Candidate(key, path, line, "caller", 3, reason=f"reference to {name}"))
        for phrase in tuple(phrases) + tuple(compound_phrases(request)):
            for path, line in phrase_hits(snapshot, phrase)[:3]:
                candidates.append(Candidate(key, path, line, "phrase", 2, reason=f"phrase {phrase!r}"))
        rows, nodes = index_hits(snapshot, index_paths.get(key), terms, fallbacks)
        nodes_by_corpus[key] = nodes
        for path, line, role, reason in rows:
            if path in snapshot.files:
                candidates.append(Candidate(key, path, line, role, 3, reason=reason))
        # wants_test is decided once per request, above.
        def components(name):
            return {part.casefold() for part in re.split(r"[_\W]+|(?<=[a-z])(?=[A-Z])", name) if part}

        for path in sorted(snapshot.files):
            for number, text in enumerate(snapshot.lines(path), 1):
                name = is_definition(text)
                if not name:
                    continue
                parts = components(name)
                if name.casefold() in {term.casefold() for term in terms} or \
                        parts & {term.casefold() for term in terms}:
                    candidates.append(Candidate(key, path, number, "definition", 1, coverage=2,
                                                reason=f"definition named in the request ({name})"))
        if wants_test:
            for path in sorted(snapshot.files):
                if not ("tests/" in path or ".test." in path or "test_" in path.rsplit("/", 1)[-1]):
                    continue
                for number, text in enumerate(snapshot.lines(path), 1):
                    if "assert" in text.casefold():
                        candidates.append(Candidate(key, path, number, "test", 2,
                                                    reason="assertion in a test file"))
        for path, line, coverage in term_hits(snapshot, terms):
            is_test = ("tests/" in path or ".test." in path or "test_" in path.rsplit("/", 1)[-1])
            priority = 2 if (wants_test and is_test) else 4
            candidates.append(Candidate(key, path, line, "term", priority, coverage=coverage,
                                        reason="term coverage"))
    for path, line, role, reason in graph_rows(server, names, request, 600, fallbacks):
        for key, snapshot in sorted(snapshots.items()):
            if path in snapshot.files:
                candidates.append(Candidate(key, path, int(line), role, 3, reason=reason))

    # Expand narrowly from the strongest few seeds: enclosing definition, native
    # Python wiring, tests that reach the name, and direct relationships.
    def strong(candidate):
        return ROLE_WEIGHT.get(candidate.role, 0) >= 45 or candidate.coverage >= 2

    strongest = sorted((c for c in candidates if strong(c)),
                       key=lambda c: (c.priority, -c.coverage, c.corpus, c.path, c.line))[:10]
    expansions = []
    for seed in strongest:
        snapshot = snapshots[seed.corpus]
        nodes = nodes_by_corpus.get(seed.corpus, {})
        start, name = enclosing(snapshot, seed.path, seed.line)
        if start and start != seed.line:
            expansions.append(Candidate(seed.corpus, seed.path, start, "enclosing", 2,
                                        reason=f"enclosing definition of {name}"))
        if name:
            for path, line in tests_for(snapshot, name):
                expansions.append(Candidate(seed.corpus, path, line, "test", 3, reason=f"test reaching {name}"))
        index = index_paths.get(seed.corpus)
        if index:
            node = node_at(index, snapshot, seed.path, seed.line, fallbacks)
            if node:
                ident, node_name, node_start = node[0], node[1], node[2]
                if node_start != seed.line:
                    expansions.append(Candidate(seed.corpus, seed.path, node_start, "definition", 2,
                                                reason=f"index definition {node_name}"))
                for path, line, role in wiring(index, snapshot, ident, fallbacks):
                    if path in snapshot.files:
                        expansions.append(Candidate(seed.corpus, path, line, role, 3,
                                                    reason=f"native wiring for {node_name}"))
                for path, line in tests_for(snapshot, node_name):
                    expansions.append(Candidate(seed.corpus, path, line, "test", 3,
                                                reason=f"test reaching {node_name}"))
    candidates.extend(expansions)
    unique = {}
    for candidate in candidates:
        unique.setdefault((candidate.corpus, candidate.path, candidate.line, candidate.role), candidate)
    scored = []
    for candidate in unique.values():
        snapshot = snapshots[candidate.corpus]
        line = snapshot.lines(candidate.path)[candidate.line - 1] if candidate.line <= len(
            snapshot.lines(candidate.path)) else ""
        folded = line.casefold()
        coverage = sum(term.casefold() in folded for term in terms)
        stem = candidate.path.rsplit("/", 1)[-1].split(".")[0].casefold()
        named = 5 if stem and stem in request.casefold() else 0
        weight = ROLE_WEIGHT.get(candidate.role, 10)
        if candidate.role == "term":
            weight += 10 * coverage
        if excluded(candidate.path, line):
            weight -= 400
        elif low_priority(candidate.path):
            weight -= 40
        if not wants_test and is_test_path(candidate.path):
            # A test proves a behaviour; it is not where the behaviour lives.
            weight -= 35
        if not wants_docs and is_doc_path(candidate.path):
            # Documentation and examples describe behaviour; the source implements it.
            weight -= 35
        if wants_callers:
            if candidate.role == "caller":
                weight += 45
            elif candidate.role in ("definition", "enclosing"):
                weight -= 25
        score = weight + 2 * coverage + named
        scored.append(((-score, candidate.corpus, candidate.path, candidate.line, candidate.role), candidate))
    return [candidate for _, candidate in sorted(scored, key=lambda pair: pair[0])]


def window(line, terms, span=180):
    """A readable slice of one very long line, centred on the first match."""
    if len(line) <= span:
        return line
    folded = line.casefold()
    positions = [folded.find(term.casefold()) for term in terms if folded.find(term.casefold()) >= 0]
    centre = min(positions) if positions else 0
    start = max(0, centre - span // 3)
    end = min(len(line), start + span)
    return ("…" if start else "") + line[start:end] + ("…" if end < len(line) else "")


def render(snapshots, candidates, budget, count_tokens, ambiguity=(), terms=()):
    """Pack the strongest candidates into one packet that fits the budget."""
    header = [f"{snapshot.repository}@{snapshot.sha}" for _, snapshot in sorted(snapshots.items())]
    entries, used, truncated, seen = [], [], False, set()

    def text():
        body = list(header)
        for entry in entries:
            body.append(f"{entry['role']} {entry['path']}:{entry['start']} {entry['text'].splitlines()[0]}")
            body.extend(entry["text"].splitlines()[1:])
        body.extend(ambiguity)
        return "\n".join(body)

    if count_tokens(text()) > budget:
        raise ValueError("Budget too small for the provenance header")

    def pack(per_file, lexical_cap=None, allow_excluded=False):
        """First pass spreads across files; the second fills what is left."""
        nonlocal truncated
        lexical = 0
        counts = {}
        for entry in entries:
            counts[(entry["corpus"], entry["path"])] = counts.get((entry["corpus"], entry["path"]), 0) + 1
        for candidate in candidates:
            snapshot = snapshots[candidate.corpus]
            if (candidate.path, candidate.line) in seen:
                continue
            lines = snapshot.lines(candidate.path)  # raises for a path outside the grant
            if not 1 <= candidate.line <= len(lines):
                continue
            if per_file and counts.get((candidate.corpus, candidate.path), 0) >= per_file:
                continue
            if lexical_cap is not None and candidate.role == "term" and lexical >= lexical_cap:
                continue
            if not allow_excluded and excluded(candidate.path, lines[candidate.line - 1]
                                               if candidate.line <= len(lines) else ""):
                continue
            seen.add((candidate.path, candidate.line))
            span = SPAN.get(candidate.role, 1)
            if candidate.role in ("definition", "enclosing") and terms:
                # A branch or a value the request names can sit inside the body. Reach the
                # first line below the signature that matches a term, and then keep going to
                # the deepest condition that also matches one: when the answer is a rule
                # nested three levels down, the chain of conditions is the answer, and
                # stopping at the outer match hides it.
                for offset in range(1, 21):
                    if candidate.line + offset > len(lines):
                        break
                    body = lines[candidate.line + offset - 1].casefold()
                    if any(term.casefold() in body for term in terms):
                        span = max(span, offset)
                        break
                for offset in range(1, CONDITION_REACH):
                    if candidate.line + offset > len(lines):
                        break
                    body = lines[candidate.line + offset - 1]
                    if CONDITION.match(body) and any(term.casefold() in body.casefold() for term in terms):
                        span = max(span, offset)
            candidates_text = []
            for extra in range(span, -1, -1):
                end = min(candidate.line + extra, len(lines))
                candidates_text.append("\n".join(lines[candidate.line - 1:end]))
            # A minified or very long line still has to be delivered: keep a window
            # around the first term that matched rather than dropping the evidence.
            candidates_text.append(window(lines[candidate.line - 1], terms))
            for body in candidates_text:
                entry = dict(corpus=candidate.corpus, path=candidate.path, start=candidate.line,
                             end=min(candidate.line + span, len(lines)),
                             role=candidate.role, reason=candidate.reason, text=body)
                entries.append(entry)
                if count_tokens(text()) <= budget:
                    used.append(entry)
                    counts[(candidate.corpus, candidate.path)] = counts.get(
                        (candidate.corpus, candidate.path), 0) + 1
                    if candidate.role == "term":
                        lexical += 1
                    break
                entries.pop()
            else:
                truncated = True

    pack(2, lexical_cap=6)
    pack(4)
    pack(None)

    return text(), used, truncated


def build(request, snapshots, *, budget=600, count_tokens=None, index_paths=None,
          server=None, symbols=(), phrases=(), paths=(), ambiguity=()):
    counter = count_tokens or (lambda text: len(text.encode("utf-8")))
    fallbacks = []
    candidates = collect(request, snapshots, index_paths=index_paths, server=server, symbols=symbols,
                         phrases=phrases, paths=paths, fallbacks=fallbacks)
    if not candidates:
        return {"packet": "", "entries": [], "tokens": 0, "bytes": 0, "truncated": False,
                "candidates": 0, "fallbacks": sorted(set(fallbacks)), "packet_sha256": None}
    strong = any(ROLE_WEIGHT.get(candidate.role, 0) >= 45 or candidate.coverage >= 2
                 for candidate in candidates)
    if not strong:
        return {"packet": "", "entries": [], "tokens": 0, "bytes": 0, "truncated": False,
                "candidates": len(candidates), "fallbacks": sorted(set(fallbacks)),
                "packet_sha256": None, "skipped": "no evidence above the weak-match floor"}
    packet, entries, truncated = render(snapshots, candidates, budget, counter, ambiguity,
                                        terms=tuple(words(request)))
    return {"packet": packet, "entries": entries, "tokens": counter(packet),
            "bytes": len(packet.encode("utf-8")), "truncated": truncated, "candidates": len(candidates),
            "fallbacks": sorted(set(fallbacks)),
            "packet_sha256": hashlib.sha256(packet.encode()).hexdigest()}


def build_map(request, source, *, budget=600, count_tokens=None, index=None, graph=None,
              symbols=(), phrases=(), paths=(), ambiguity=()):
    """The public entry point: one request, one scope, one packet."""
    result = build(request, {source.scope.repository: source}, budget=budget, count_tokens=count_tokens,
                   index_paths={source.scope.repository: index} if index else None, server=graph,
                   symbols=symbols, phrases=phrases, paths=paths, ambiguity=ambiguity)
    result["unit"] = "o200k_base_tokens" if count_tokens is not None else "utf8_bytes"
    return result
