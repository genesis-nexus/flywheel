"""Private, owner-scoped measurements for trusted context producers. No queries or packet bodies."""
from contextlib import closing, contextmanager
import logging
import os
from pathlib import Path
import sqlite3
import sys
import time

ENV = "FLYWHEEL_CONTEXT_METRICS_DB"
# Threads and processes share one journal, and every write is a short upsert, so the wait is
# normally invisible. It has to outlast a burst of concurrent writers: at a quarter of a second
# one writer's lock wait expired under load and the swallowed error dropped its increment.
WRITE_TIMEOUT = 2.0
HOUR = 3600
RETENTION = 30 * 24 * HOUR
MODES = {"B":"text", "C":"sqlite", "D":"helix"}
COUNTS = ("calls","hits","errors","items","context_bytes","truncated","fallbacks","elapsed_us",
          "lexical","semantic","reinforced","embedding_errors","model_tokens","token_packets",
          "budget_tokens","budget_bytes","budgeted_bytes")
GAUGES = ("index_bytes","nodes","edges","files","lines")
SCHEMA = """
CREATE TABLE IF NOT EXISTS context_hour (
 owner TEXT NOT NULL, hour INTEGER NOT NULL, backend TEXT NOT NULL, operation TEXT NOT NULL,
 requested TEXT NOT NULL, %s, max_us INTEGER NOT NULL, peak_rss INTEGER,
 PRIMARY KEY(owner,hour,backend,operation,requested));
CREATE INDEX IF NOT EXISTS context_expiry ON context_hour(hour);
CREATE TABLE IF NOT EXISTS context_generation (
 owner TEXT NOT NULL, backend TEXT NOT NULL, generation TEXT NOT NULL, observed INTEGER NOT NULL, sampled INTEGER,
 %s, PRIMARY KEY(owner,backend,generation));
CREATE INDEX IF NOT EXISTS context_generation_expiry ON context_generation(observed);
""" % (", ".join(k+" INTEGER NOT NULL" for k in COUNTS),", ".join(k+" INTEGER" for k in GAUGES))


def configured():
    return os.getenv(ENV)


def peak_rss():
    try:
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return peak if sys.platform=="darwin" else peak*1024
    except (ImportError, OSError, AttributeError):
        return None


def initialize(path):
    path = Path(path)
    fd = os.open(path,os.O_CREAT | os.O_WRONLY,0o600)
    os.close(fd)
    with closing(sqlite3.connect(path,timeout=2)) as c:
        c.executescript(SCHEMA)


def workspace_journal(hub):
    path = Path(configured() or Path(hub).with_name("context-metrics.sqlite")).resolve()
    try:
        initialize(path)
    except (sqlite3.Error,OSError) as exc:
        logging.warning("Context metrics collector unavailable (%s)",type(exc).__name__)
    return path


def update(owner,backend,operation,started,values,*,requested=None,index=None):
    path = configured()
    if not path:
        return
    try:
        now = int(time.time())
        elapsed = max(0,(time.perf_counter_ns()-started)//1000)
        v = dict(values,calls=1,elapsed_us=elapsed)
        cols = ",".join(COUNTS)
        increment = ",".join(k+"="+k+"+excluded."+k for k in COUNTS)
        with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=rw",uri=True,timeout=WRITE_TIMEOUT)) as c, c:
            hour = now//HOUR*HOUR
            c.execute(f"""INSERT INTO context_hour(owner,hour,backend,operation,requested,{cols},max_us,peak_rss)
                 VALUES ({','.join('?' for _ in range(len(COUNTS)+7))})
                 ON CONFLICT(owner,hour,backend,operation,requested) DO UPDATE SET {increment},
                 max_us=max(max_us,excluded.max_us),
                 peak_rss=coalesce(max(peak_rss,excluded.peak_rss),peak_rss,excluded.peak_rss)""",
                      (owner,hour,backend,operation,requested or backend,*(v.get(k,0) for k in COUNTS),elapsed,peak_rss()))
            if index:
                generation,gauges=index
                cols=",".join(GAUGES)
                assignments=",".join(k+"=coalesce(excluded."+k+","+k+")" for k in GAUGES)
                c.execute(f"""INSERT INTO context_generation(owner,backend,generation,observed,sampled,{cols})
                    VALUES ({','.join('?' for _ in range(len(GAUGES)+5))})
                    ON CONFLICT(owner,backend,generation) DO UPDATE SET observed=excluded.observed,
                    sampled=coalesce(excluded.sampled,sampled),{assignments}""",
                          (owner,backend,generation,now,gauges.get("sampled"),*(gauges.get(k) for k in GAUGES)))
            c.execute("DELETE FROM context_hour WHERE hour<=?",(hour-RETENTION,))
            c.execute("DELETE FROM context_generation WHERE observed<=?",(now-RETENTION,))
    except sqlite3.Error as exc:
        # A collector that is busy or broken must not delay or fail retrieval, but a dropped
        # increment must not be invisible either: silence is how a lost write looked like a pass.
        # Only a contended journal is worth a warning. A collector that is absent or unopenable is
        # an ordinary state, and it raises here too, so it stays at debug or every retrieval warns.
        if getattr(exc,"sqlite_errorcode",0)&0xFF in (getattr(sqlite3,"SQLITE_BUSY",5),getattr(sqlite3,"SQLITE_LOCKED",6)):
            logging.warning("Context metrics write dropped (%s)",type(exc).__name__)
        else:
            logging.debug("Context metrics write unavailable",exc_info=False)
    except OSError:
        # No collector configured or reachable: nothing was meant to be written.
        logging.debug("Context metrics write unavailable",exc_info=False)


@contextmanager
def retrieval(owner,backend,operation,*,requested=None):
    values = {}
    if not configured():
        yield values
        return
    started = time.perf_counter_ns()
    try:
        yield values
    except Exception:
        values["errors"] = 1
        raise
    finally:
        update(owner,backend,operation,started,values,requested=requested)


@contextmanager
def index_access(snapshot,backend,operation):
    started = time.perf_counter_ns()
    try:
        yield
    except Exception:
        if configured():
            update(snapshot.identity["owner"],backend,operation,started,{"errors":1})
        raise


def index_observed(snapshot,backend,destination,started,*,built=None,counts=None):
    if not configured():
        return
    gauges = dict(counts or {})
    if counts is not None:
        gauges["sampled"]=int(time.time())
    try:
        path = Path(destination)
        gauges["index_bytes"] = (sum(p.stat().st_size for p in path.rglob("*") if p.is_file() and not p.is_symlink())
                                 if path.is_dir() else path.stat().st_size)
    except OSError:
        pass
    operation = "index_open" if built is None else ("index_build" if built else "index_reuse")
    update(snapshot.identity["owner"],backend,operation,started,{},
           index=(snapshot.key,gauges))


def observe_reader(snapshot,backend,path,read_counts):
    """Sample an already-published generation when first seen or after an hour."""
    journal = configured()
    if not journal:
        return
    started = time.perf_counter_ns()
    try:
        with closing(sqlite3.connect(Path(journal).resolve().as_uri()+"?mode=ro",uri=True,timeout=.1)) as c:
            row=c.execute("""SELECT sampled FROM context_generation WHERE owner=? AND backend=?
                          AND generation=?""",(snapshot.identity["owner"],backend,snapshot.key)).fetchone()
        if row and row[0] is not None and row[0]>time.time()-HOUR:
            return
        counts = read_counts()
    except Exception:
        # A legacy generation or a temporarily unavailable collector can lack optional gauges.
        counts = {}
    index_observed(snapshot,backend,path,started,counts=counts)


def graph_counts(facts):
    return {k:len(facts[table]) for k,table in (("nodes","nodes"),("edges","edges"),("files","files"),("lines","lexical"))}


def report(path,owner,hours,now=None):
    if hours not in (24,168,720):
        raise ValueError("Select a 24-hour, 7-day or 30-day window")
    now = time.time() if now is None else now
    start = (int(now)//HOUR-hours+1)*HOUR
    totals = ",".join("sum("+k+") AS "+k for k in COUNTS)
    result = {"since":start,"until":now,"operations":[],"indexes":[],"collector":"available"}
    try:
        with closing(sqlite3.connect(Path(path).resolve().as_uri()+"?mode=ro",uri=True,timeout=1)) as c:
            c.row_factory = sqlite3.Row
            result["operations"] = [dict(row) for row in c.execute(f"""SELECT backend,operation,requested,{totals},
                max(max_us) AS max_us,max(peak_rss) AS peak_rss FROM context_hour
                WHERE owner=? AND hour BETWEEN ? AND ? GROUP BY backend,operation,requested
                ORDER BY backend,operation,requested""",(owner,start,now))]
            result["indexes"] = [dict(row) for row in c.execute("""SELECT * FROM
                (SELECT backend,generation,observed,index_bytes,nodes,edges,files,lines,
                 row_number() OVER (PARTITION BY backend ORDER BY observed DESC,rowid DESC) AS seq
                 FROM context_generation WHERE owner=? AND observed BETWEEN ? AND ?)
                WHERE seq=1 ORDER BY backend""",(owner,start,now))]
    except (sqlite3.Error,OSError):
        result["collector"]="unavailable"
    return result
