"""Offline B/C retrieval and immutable SQLite generations for an admitted snapshot."""
from contextlib import closing
from hashlib import sha256
import heapq
import os
from pathlib import Path
import re
import sqlite3
import tempfile

from .graph import export_graph
from .snapshot import canonical


def readonly(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro&immutable=1", uri=True)


def check_generation(db, snapshot):
    row = db.execute("SELECT identity FROM generation").fetchone()
    if row != (canonical(snapshot.identity),):
        raise ValueError("Index generation does not match admitted snapshot")


def build_index(snapshot, destination):
    """Publish a complete database by exclusive link. Concurrent builds converge."""
    destination = Path(destination)
    if destination.exists():
        with closing(readonly(destination)) as db:
            check_generation(db, snapshot)
        return
    facts = export_graph(snapshot)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=destination.parent, prefix=".context-")
    os.close(fd)
    try:
        with closing(sqlite3.connect(temp)) as db:
            db.executescript("""
                CREATE TABLE generation(identity TEXT NOT NULL);
                CREATE TABLE node(id TEXT PRIMARY KEY, kind TEXT, name TEXT, path TEXT, start INT, end INT);
                CREATE INDEX by_name ON node(name);
                CREATE INDEX enclosing ON node(path,start);
                CREATE TABLE edge(src TEXT, kind TEXT, dst TEXT, path TEXT, line INT);
                CREATE INDEX outgoing ON edge(src,kind);
                CREATE INDEX incoming ON edge(dst,kind);
                CREATE VIRTUAL TABLE lexical USING fts5(path UNINDEXED, line UNINDEXED, text);
            """)
            db.execute("INSERT INTO generation VALUES (?)", (canonical(snapshot.identity),))
            db.executemany("INSERT INTO node VALUES (:id,:kind,:name,:path,:start,:end)", facts["nodes"])
            db.executemany("INSERT INTO edge VALUES (:src,:kind,:dst,:path,:line)", facts["edges"])
            db.executemany("INSERT INTO lexical VALUES (:path,:line,:text)", facts["lexical"])
            db.commit()
        try:
            os.link(temp, destination)
        except FileExistsError:
            with closing(readonly(destination)) as db:
                check_generation(db, snapshot)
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


def sql_hits(db, terms, symbol):
    lexical = []
    if terms:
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
            ORDER BY a.path,a.line,b.line,c.line,d.id LIMIT 4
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


def retrieve(snapshot, mode, query, *, symbol=None, index=None, cap=2000, count_tokens=None):
    if type(cap) is not int or not 1 <= cap <= 2000:
        raise ValueError("Context budget must be between 1 and 2000")
    if mode not in ("B", "C"):
        raise ValueError("Expected retrieval mode B or C")
    # Conservative for byte-level tokenizers; callers can pass their model tokenizer.
    units = "utf8_bytes" if count_tokens is None else "model_tokens"
    if count_tokens is None:
        count_tokens = lambda s: len(s.encode("utf-8"))
    terms = words(query)
    fallback = None
    if mode == "C" and index is not None and Path(index).is_file():
        with closing(readonly(index)) as db:
            check_generation(db, snapshot)
            hits = sql_hits(db, terms, symbol)
    else:
        if mode == "C":
            fallback = "missing_index"
        hits = text_hits(snapshot, terms)
    content, citations, truncated = render(snapshot, hits, cap, count_tokens)
    return {"requested": mode, "used": "B" if fallback else mode, "fallback": fallback,
            "generation": snapshot.key, "packet_sha256": sha256(content.encode()).hexdigest(),
            "budget_units": count_tokens(content), "budget_unit_type": units, "truncated": truncated,
            "citations": citations, "content": content}
