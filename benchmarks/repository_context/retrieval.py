"""Offline scoped retrieval and immutable SQLite generations for an admitted snapshot."""
from contextlib import closing, contextmanager, ExitStack
from hashlib import sha256
import heapq
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
from memory import metrics

from . import parity
from .graph import export_graph
from .snapshot import canonical


def readonly(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro&immutable=1", uri=True)


def check_generation(db, snapshot):
    row = db.execute("SELECT * FROM generation").fetchone()
    if not row or row[0] != canonical(snapshot.identity):
        raise ValueError("Index generation does not match admitted snapshot")
    # RC02 databases have only the identity column.
    ranking = row[1] if len(row) == 2 else parity.LEGACY
    if ranking not in (parity.LEGACY, parity.RANKING):
        raise ValueError("Unknown SQLite ranking")
    return ranking


def build_index(snapshot, destination, *, ranking=parity.LEGACY):
    """Publish a complete database by exclusive link. Concurrent builds converge."""
    if ranking not in (parity.LEGACY, parity.RANKING):
        raise ValueError("Unknown SQLite ranking")

    def verify_existing():
        with closing(readonly(destination)) as db:
            if check_generation(db, snapshot) != ranking:
                raise ValueError("SQLite generation uses a different ranking")

    started = time.perf_counter_ns()
    destination = Path(destination)
    if destination.exists():
        verify_existing()
        metrics.index_observed(snapshot,"sqlite",destination,started,built=False)
        return
    facts = export_graph(snapshot)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=destination.parent, prefix=".context-")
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
            """)
            db.execute("INSERT INTO generation VALUES (?,?)", (canonical(snapshot.identity), ranking))
            db.executemany("INSERT INTO node VALUES (:id,:kind,:name,:path,:start,:end)", facts["nodes"])
            db.executemany("INSERT INTO edge VALUES (:src,:kind,:dst,:path,:line)", facts["edges"])
            if ranking == parity.RANKING:
                db.execute("CREATE VIRTUAL TABLE lexical USING fts5(path UNINDEXED, line UNINDEXED, "
                           "text UNINDEXED, terms, tokenize='ascii')")
                db.executemany("INSERT INTO lexical VALUES (?,?,?,?)", (
                    (r["path"], r["line"], r["text"], " ".join(map(parity.fts_token, parity.tokens(r["text"]))))
                    for r in facts["lexical"]))
            else:
                db.execute("CREATE VIRTUAL TABLE lexical USING fts5(path UNINDEXED, line UNINDEXED, text)")
                db.executemany("INSERT INTO lexical VALUES (:path,:line,:text)", facts["lexical"])
            db.commit()
        try:
            os.link(temp, destination)
            built = True
        except FileExistsError:
            verify_existing()
            built = False
        metrics.index_observed(snapshot,"sqlite",destination,started,built=built,counts=metrics.graph_counts(facts))
    finally:
        os.unlink(temp)


def words(query):
    return list(dict.fromkeys(w.casefold() for w in re.findall(r"\w+", query[:512])))[:12]


def text_hits(snapshot, terms):
    def matches():
        for path in sorted(snapshot.files):
            for line, text in enumerate(snapshot.lines(path), 1):
                folded = text.casefold()
                hits = sum(w in folded for w in terms)
                if hits:
                    yield -hits, path, line
    return [(p, n, "text") for _, p, n in heapq.nsmallest(32, matches())]


def sql_hits(db, terms, symbol, ranking=parity.LEGACY):
    lexical = []
    if ranking == parity.RANKING:
        lexical = parity.ranked_hits(
            db.execute("SELECT path,line FROM lexical WHERE lexical MATCH ?", (parity.fts_token(t),))
            for t in terms)
    elif terms:
        match = " OR ".join('"' + t + '"' for t in terms)
        lexical = db.execute("""
            SELECT path,line,'text' FROM lexical WHERE lexical MATCH ?
            ORDER BY rank,path,CAST(line AS INTEGER) LIMIT 32
        """, (match,)).fetchall()
    if symbol:
        anchors = db.execute("SELECT id,path,start FROM node WHERE name=? ORDER BY id LIMIT 4", (symbol,))
    elif lexical:
        path, line, _ = lexical[0]
        anchors = db.execute("""
            SELECT id,path,start FROM node WHERE path=? AND kind IN ('function','class') AND start<=? AND end>=?
            ORDER BY (end-start),id LIMIT 1
        """, (path, line, line))
    else:
        anchors = []
    rows = []
    for ident, path, line in anchors:
        # Preserve the three witnesses of a conditional default callback.
        chains = db.execute("""
            SELECT a.path,a.line,b.path,b.line,c.path,c.line,d.path,d.start
            FROM edge a JOIN edge b ON b.src=a.dst AND b.kind='binds_parameter'
            JOIN edge c ON c.src=b.dst AND c.kind='defaults_to' JOIN node d ON d.id=c.dst
            WHERE a.src=? AND a.kind='invokes_field'
            ORDER BY a.path,a.line,b.line,c.line,d.id,b.path,c.path LIMIT 4
        """, (ident,))
        for ap, al, bp, bl, cp, cl, dp, dl in chains:
            rows.extend(((ap, al, "invokes_field"), (bp, bl, "binds_parameter"),
                         (cp, cl, "defaults_to"), (dp, dl, "default_definition")))
        rows.append((path, line, "definition"))
        rows.extend(db.execute("""
            SELECT path,line,kind FROM edge WHERE src=? AND kind IN ('calls','imports','invokes_field')
            UNION ALL SELECT path,line,'caller' FROM edge WHERE dst=? AND kind='calls'
            ORDER BY 1,2,3 LIMIT 12
        """, (ident, ident)))
        rows.extend(db.execute("""
            SELECT n.path,n.start,'callee_definition' FROM edge e JOIN node n ON n.id=e.dst
            WHERE e.src=? AND e.kind='calls' ORDER BY e.line,n.id LIMIT 8
        """, (ident,)))
    rows.extend(lexical)
    return rows


def render(snapshot, candidates, cap, count_tokens):
    """Measure the actual serialized content inserted into the user message."""
    packet = {"repository": snapshot.repository, "sha": snapshot.sha, "map": [], "excerpts": []}

    def fits():
        return count_tokens(canonical(packet)) <= cap

    if not fits():
        raise ValueError("Budget too small for snapshot provenance")
    # Use reviewed, pinned guidance when granted. Other repositories get a path map.
    if "AGENTS.md" in snapshot.files and snapshot.lines("AGENTS.md"):
        guides = ((f"AGENTS.md:{i}", line) for i, line in enumerate(snapshot.lines("AGENTS.md"), 1)
                  if line.strip())
    else:
        guides = ((p, "") for p in sorted(snapshot.files) if snapshot.lines(p))
    truncated = False
    for label, line in guides:
        entry = label + (" " + line if line else "")
        packet["map"].append(entry)
        if len(canonical(packet["map"]).encode()) > 400 or not fits():
            packet["map"].pop()
            truncated = True
            break

    seen = set()
    for path, line, relation in candidates:
        if (path, line) in seen:
            continue
        seen.add((path, line))
        lines = snapshot.lines(path)
        if not 1 <= line <= len(lines):
            raise ValueError("Index contains an invalid source range")
        # Prefer the witness plus a neighboring line. Shrink to the witness if needed.
        for end in dict.fromkeys((min(line + 1, len(lines)), line)):
            entry = dict(path=path, start=line, end=end, relation=relation,
                         text="\n".join(lines[line-1:end]))
            packet["excerpts"].append(entry)
            if fits():
                break
            packet["excerpts"].pop()
        else:
            truncated = True
    citations = [{k: entry[k] for k in ("path", "start", "end", "relation")} for entry in packet["excerpts"]]
    return canonical(packet), citations, truncated


@contextmanager
def open_retriever(snapshot, mode, *, index=None):
    """Retain one scoped reader for a sequence of queries on the same thread."""
    if mode not in ("B", "C", "D"):
        raise ValueError("Expected retrieval mode B, C or D")
    with ExitStack() as stack:
        ranking = fallback = None
        if mode == "D" and index is not None and Path(index).exists():
            from .helix import helix_reader
            with metrics.index_access(snapshot,"helix","index_open"):
                reader = stack.enter_context(helix_reader(snapshot, index))
            ranking = parity.RANKING
            if metrics.configured():
                metrics.observe_reader(snapshot,"helix",index,reader.counts)
            def candidates(query, symbol):
                return reader.candidates(parity.query_tokens(query), symbol)
        elif mode == "C" and index is not None and Path(index).is_file():
            with metrics.index_access(snapshot,"sqlite","index_open"):
                db = stack.enter_context(closing(readonly(index)))
                ranking = check_generation(db, snapshot)
            def counts():
                return dict(zip(("nodes","edges","files","lines"),db.execute("""SELECT
                    (SELECT count(*) FROM node),(SELECT count(*) FROM edge),
                    (SELECT count(*) FROM node WHERE kind='file'),(SELECT count(*) FROM lexical)""").fetchone()))
            metrics.observe_reader(snapshot,"sqlite",index,counts)
            tokenize = parity.query_tokens if ranking == parity.RANKING else words
            def candidates(query, symbol):
                return sql_hits(db, tokenize(query), symbol, ranking)
        else:
            fallback = "missing_index" if mode != "B" else None
            def candidates(query, symbol):
                return text_hits(snapshot, words(query))

        def lookup(query, *, symbol=None, cap=2000, count_tokens=None):
            if type(cap) is not int or not 1 <= cap <= 2000:
                raise ValueError("Context budget must be between 1 and 2000")
            units = "utf8_bytes" if count_tokens is None else "model_tokens"
            counter = count_tokens or (lambda s: len(s.encode("utf-8")))
            used = "B" if fallback else mode
            with metrics.retrieval(snapshot.identity["owner"],metrics.MODES[used],"lookup",requested=metrics.MODES[mode]) as m:
                matches = candidates(query,symbol)
                content, citations, truncated = render(snapshot,matches,cap,counter)
                budget_units = counter(content)
                m.update(hits=int(bool(citations)),items=len(citations),context_bytes=len(content.encode()),
                         truncated=int(truncated),fallbacks=int(bool(fallback)))
                if count_tokens is not None:
                    m.update(model_tokens=budget_units,token_packets=1,budget_tokens=cap)
                else:
                    m.update(budgeted_bytes=budget_units,budget_bytes=cap)
            return {"ranking": ranking, "requested": mode, "used": "B" if fallback else mode, "fallback": fallback,
                    "generation": snapshot.key, "packet_sha256": sha256(content.encode()).hexdigest(),
                    "budget_units": budget_units, "budget_unit_type": units, "truncated": truncated,
                    "citations": citations, "content": content}
        yield lookup


def retrieve(snapshot, mode, query, *, symbol=None, index=None, cap=2000, count_tokens=None):
    with open_retriever(snapshot, mode, index=index) as lookup:
        return lookup(query, symbol=symbol, cap=cap, count_tokens=count_tokens)
