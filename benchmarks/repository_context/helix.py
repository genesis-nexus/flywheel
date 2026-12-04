"""Optional, local embedded HelixDB adapter for the offline D arm."""
from collections import defaultdict
from contextlib import closing, contextmanager
from functools import lru_cache
from importlib import metadata
from itertools import islice
import json
import os
import time
from memory import metrics
from pathlib import Path
from tempfile import TemporaryDirectory

from . import parity
from .graph import export_graph
from .snapshot import canonical


PINS = {"helix-db": "0.4.0", "helix-db-embedded": "0.4.0"}
FORMAT = "flywheel.helix.v1"
NODE_FIELDS = ["id", "path", "kind", "name", "start", "end"]
EDGE_FIELDS = ["$label", "$to", "$from", "path", "line"]


class HelixUnavailable(RuntimeError):
    """D has no qualified local runtime or published index."""


def require_offline():
    # A dedicated Linux network namespace (unshare --net or Docker --network=none)
    # contains only lo. Check before the first native import on every entry point.
    try:
        devices = Path("/proc/thread-self/net/dev").read_text().splitlines()[2:]
    except OSError as exc:
        raise HelixUnavailable("Helix requires an offline Linux network namespace") from exc
    if {line.rsplit(":", 1)[0].strip() for line in devices} != {"lo"}:
        raise HelixUnavailable("Helix requires a network namespace with only loopback")
    os.environ["HELIX_TELEMETRY_LEVEL"] = "off"
    os.environ["DO_NOT_TRACK"] = "1"


@lru_cache(maxsize=1)
def sdk():
    require_offline()
    try:
        for package, expected in PINS.items():
            actual = metadata.version(package)
            if actual != expected:
                raise HelixUnavailable(f"Expected {package}=={expected}, found {actual}")
        import helixdb
        import helixdb_uniffi.helixdb  # Load the shared library before creating an index.
    except (ImportError, OSError, metadata.PackageNotFoundError) as exc:
        raise HelixUnavailable("Install the pinned helix-requirements.txt wheels") from exc
    return helixdb


def chunks(items, size=128):
    it = iter(items)
    while batch := list(islice(it, size)):
        yield batch


def write_rows(client, traversals, *, return_ids=False):
    h = sdk()
    ids = []
    for group in chunks(traversals):
        batch = h.write_batch()
        names = []
        for i, traversal in enumerate(group):
            name = f"r{i}"
            if return_ids:
                traversal = traversal.value_map(["$id"])
                names.append(name)
            batch = batch.var_as(name, traversal)
        result = client.query(batch.returning(names).to_query_request())
        for name in names:
            ids.append(result[name][0]["$id"])
    return ids


def rows(client, traversal, fields):
    batch = sdk().read_batch().var_as("rows", traversal.value_map(fields)).returning(["rows"])
    return client.query(batch.to_query_request())["rows"]


def matching(label, field, value):
    h = sdk()
    return h.g().n_with_label_where(label, h.SourcePredicate.eq(field, value))


def marker(snapshot):
    return canonical(dict(format=FORMAT, identity=snapshot.identity, ranking=parity.RANKING, pins=PINS))


def ingest(client, snapshot):
    h = sdk()
    facts = export_graph(snapshot)
    indexes = [("Symbol", "name"), ("Symbol", "path"), ("Posting", "term")]
    write_rows(client, (h.g().create_index_if_not_exists(h.IndexSpec.node_equality(label, field))
                       for label, field in indexes))
    native_ids = write_rows(client, (h.g().add_n("Symbol", node) for node in facts["nodes"]), return_ids=True)
    ids = {n["id"]: i for n, i in zip(facts["nodes"], native_ids)}
    write_rows(client, (h.g().n(ids[e["src"]]).add_e(e["kind"], ids[e["dst"]],
                                                     {"path": e["path"], "line": e["line"]})
                       for e in facts["edges"]))
    for label, records in (("File", facts["files"]), ("Line", facts["lexical"])):
        write_rows(client, (h.g().add_n(label, {"record": canonical(r)}) for r in records))

    postings = defaultdict(list)
    for r in facts["lexical"]:
        for t in parity.tokens(r["text"]):
            postings[t].append((r["path"], r["line"]))
    write_rows(client, (h.g().add_n("Posting", {"term": term, "locations": canonical(part)})
                       for term, locations in postings.items() for part in chunks(locations)))
    counts = metrics.graph_counts(facts)
    write_rows(client, [h.g().add_n("Generation", {"identity": marker(snapshot),"counts":canonical(counts)})])
    return counts


class HelixReader:
    def __init__(self, client, snapshot):
        self.client = client
        actual = rows(client, sdk().g().n_with_label("Generation"), ["identity"])
        if actual != [{"identity": marker(snapshot)}]:
            raise ValueError("Helix generation does not match admitted snapshot")

    def counts(self):
        result = rows(self.client,sdk().g().n_with_label("Generation"),["counts"])
        data = json.loads(result[0].get("counts") or "{}")
        return {k:data[k] for k in ("nodes","edges","files","lines") if type(data.get(k)) is int}

    def candidates(self, terms, symbol):
        h = sdk()

        def locations(term):
            for posting in rows(self.client, matching("Posting", "term", term), ["locations"]):
                yield from map(tuple, json.loads(posting["locations"]))

        lexical = parity.ranked_hits(locations(t) for t in terms)
        fields = ["$id", *NODE_FIELDS]
        if symbol:
            anchors = rows(self.client, matching("Symbol", "name", symbol), fields)
            anchors = sorted(anchors, key=lambda n: n["id"])[:4]
        elif lexical:
            path, line, _ = lexical[0]
            nodes = rows(self.client, matching("Symbol", "path", path), fields)
            enclosing = (n for n in nodes if n["kind"] in ("class", "function") and n["start"] <= line <= n["end"])
            anchors = sorted(enclosing, key=lambda n: (n["end"] - n["start"], n["id"]))[:1]
        else:
            anchors = []

        @lru_cache(maxsize=None)
        def outgoing(node, label=None):
            return rows(self.client, h.g().n(node).out_e(label), EDGE_FIELDS)

        @lru_cache(maxsize=None)
        def target(node):
            return rows(self.client, h.g().n(node), NODE_FIELDS)[0]

        result = []
        for anchor in anchors:
            ident = anchor["$id"]
            edges = outgoing(ident)
            chains = []
            for a in edges:
                if a["$label"] == "invokes_field":
                    for b in outgoing(a["$to"], "binds_parameter"):
                        for c in outgoing(b["$to"], "defaults_to"):
                            d = target(c["$to"])
                            order = (a["path"], a["line"], b["line"], c["line"], d["id"], b["path"], c["path"])
                            evidence = [(e["path"], e["line"], e["$label"]) for e in (a, b, c)]
                            chains.append((order, [*evidence, (d["path"], d["start"], "default_definition")]))
            for _, witnesses in sorted(chains)[:4]:
                result.extend(witnesses)
            result.append((anchor["path"], anchor["start"], "definition"))
            callers = rows(self.client, h.g().n(ident).in_e("calls"), EDGE_FIELDS)
            related = [(e["path"], e["line"], e["$label"]) for e in edges
                       if e["$label"] in ("calls", "imports", "invokes_field")]
            related.extend((e["path"], e["line"], "caller") for e in callers)
            result.extend(sorted(related)[:12])
            callees = [(e["line"], target(e["$to"])) for e in edges if e["$label"] == "calls"]
            for _, n in sorted(callees, key=lambda pair: (pair[0], pair[1]["id"]))[:8]:
                result.append((n["path"], n["start"], "callee_definition"))
        return result + lexical


@contextmanager
def helix_reader(snapshot, directory):
    if directory is None or not Path(directory).exists():
        raise HelixUnavailable("Helix index is unavailable")
    if not Path(directory).is_dir():
        raise ValueError("Expected a Helix generation directory")
    require_offline()
    h = sdk()
    with closing(h.Client.embedded_reader(h.Disk(str(Path(directory).resolve()), "context"))) as client:
        yield HelixReader(client, snapshot)


def build_helix(snapshot, destination):
    """Serialize local writers and publish a closed, reopened generation by rename."""
    require_offline()
    h = sdk()
    try:
        import fcntl
    except ImportError as exc:
        raise HelixUnavailable("Helix index publication requires POSIX file locking") from exc
    started = time.perf_counter_ns()
    destination = Path(destination).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    lock = destination.parent / ("." + destination.name + ".helix.lock")
    with lock.open("a+b") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        if destination.exists():
            with helix_reader(snapshot, destination):
                pass
            metrics.index_observed(snapshot,"helix",destination,started,built=False)
            return
        with TemporaryDirectory(prefix=".helix-stage-", dir=destination.parent) as tmp:
            stage = Path(tmp) / "generation"
            stage.mkdir(mode=0o700)
            with closing(h.Client.embedded(h.Disk(str(stage), "context"))) as client:
                counts = ingest(client, snapshot)
            with helix_reader(snapshot, stage):
                pass
            os.rename(stage, destination)
            metrics.index_observed(snapshot,"helix",destination,started,built=True,counts=counts)
