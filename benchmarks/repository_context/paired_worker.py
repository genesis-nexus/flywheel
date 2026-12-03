"""Fresh-process measurement of one frozen workload. Scoring keys stay in the parent."""

import json
import random
import resource
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from threading import Barrier
from time import perf_counter_ns

from . import parity
from .helix import HelixUnavailable, build_helix
from .retrieval import build_index, open_retriever, words
from .snapshot import Grant, Snapshot, canonical, digest


def snapshot(spec, refresh=False):
    corpus = spec["corpus"]
    sha = corpus["refresh_sha" if refresh else "sha"]
    grant = Grant(spec["owner"], corpus["repository"], sha, tuple(corpus["paths"]))
    snap = Snapshot(spec["mirror"], grant, owner=grant.owner, repository=grant.repository, sha=sha)
    expected = corpus["refresh_digest" if refresh else "source_digest"]
    if digest(snap.files) != expected:
        raise ValueError("Frozen corpus file digest changed")
    return snap


def reference(snap, query, *, symbol=None):
    # Generalize the RC01 unindexed Git grep + whole-blob read to an explicit grant.
    patterns = [v for word in words(query) for v in ("-e", word)]
    files = []
    if patterns and snap.files:
        try:
            found = snap.git("grep", "-liz", "-F", *patterns, snap.sha, "--", *sorted(snap.files))
        except subprocess.CalledProcessError as exc:
            if exc.returncode != 1:
                raise
            found = b""
        for match in found.split(b"\0"):
            if match:
                path = match.decode().removeprefix(snap.sha + ":")
                blob, _ = snap.files[path]
                source = snap.git("cat-file", "blob", blob)
                if b"\0" not in source:
                    try:
                        files.append({"path": path, "text": source.decode()})
                    except UnicodeDecodeError:
                        continue
    content = canonical({"repository": snap.repository, "sha": snap.sha, "source": files})
    cites = [
        {"path": f["path"], "start": 1, "end": len(f["text"].splitlines()), "relation": "whole_file"}
        for f in files
    ]
    return {
        "used": "A-reference",
        "fallback": None,
        "ranking": None,
        "content": content,
        "citations": cites,
        "packet_sha256": sha256(content.encode()).hexdigest(),
        "generation": snap.key,
    }


@contextmanager
def reader(spec):
    snap = snapshot(spec)
    if spec["mode"] == "A-reference":
        yield snap, lambda query, symbol: reference(snap, query, symbol=symbol)
    else:
        with open_retriever(snap, spec["mode"], index=spec["index"]) as lookup:
            yield snap, lambda query, symbol: lookup(query, symbol=symbol)


def footprint(path):
    entries = [path, *path.rglob("*")] if path.is_dir() else [path]
    return {
        "bytes": sum(p.stat().st_size for p in entries if p.is_file()),
        "allocated_bytes": sum(p.stat().st_blocks * 512 for p in entries),
    }


def build(spec):
    snap = snapshot(spec, spec["phase"] == "refresh")
    dest = Path(spec["index"])
    if dest.exists():
        raise FileExistsError(dest)
    start = perf_counter_ns()
    if spec["mode"] == "D":
        build_helix(snap, dest)
    else:
        build_index(snap, dest, ranking=parity.RANKING)
    return dict(ns=perf_counter_ns() - start, generation=snap.key, **footprint(dest))


def validate_packet(snap, packet):
    body = json.loads(packet["content"])
    if (body["sha"], body["repository"], packet["generation"]) != (snap.sha, snap.repository, snap.key):
        raise ValueError("Wrong packet provenance")
    entries = body.get("source", body.get("excerpts", []))
    if len(packet["citations"]) != len(entries):
        raise ValueError("Citation count differs from packet")
    for entry, cite in zip(entries, packet["citations"]):
        path, start, end = cite["path"], cite["start"], cite["end"]
        lines = snap.lines(path)
        if path != entry["path"] or not 1 <= start <= end <= len(lines):
            raise ValueError("Invalid citation range")
        if "source" in body:
            if (start, end) != (1, len(lines)) or entry["text"].splitlines() != lines:
                raise ValueError("Whole-file citation differs from pinned source")
        elif (entry["start"], entry["end"], entry["text"]) != (start, end, "\n".join(lines[start - 1 : end])):
            raise ValueError("Excerpt differs from pinned source")


def cold(spec):
    task = spec["queries"][0]
    start = perf_counter_ns()
    with reader(spec) as (snap, lookup):
        packet = lookup(task["text"], task["symbol"])
        elapsed = perf_counter_ns() - start
        validate_packet(snap, packet)
    row = {k: packet[k] for k in ("generation", "packet_sha256", "citations", "used", "fallback", "ranking")}
    row.update(ns=elapsed, content_bytes=len(packet["content"].encode()))
    if spec["capture"]:
        row["content"] = packet["content"]
    return row


def warm(spec):
    count = spec["readers"]
    gate = Barrier(count, timeout=60)

    def measure(reader_id):
        records = []
        queries = spec["queries"]
        order = [q for i in range(reader_id, spec["samples"], count) for q in queries]
        random.Random(spec["seed"] + reader_id).shuffle(order)
        with reader(spec) as (_, lookup):
            for q in queries:
                lookup(q["text"], q["symbol"])
            gate.wait()
            for q in order:
                start = perf_counter_ns()
                packet = lookup(q["text"], q["symbol"])
                elapsed = perf_counter_ns() - start
                if packet["packet_sha256"] != spec["hashes"][q["id"]] or packet["used"] != spec["mode"]:
                    raise ValueError("Warm lookup differs from its cold packet or assigned arm")
                records.append((q["id"], elapsed))
        return records

    with ThreadPoolExecutor(count) as pool:
        groups = list(pool.map(measure, range(count)))
    samples = {q["id"]: [] for q in spec["queries"]}
    for group in groups:
        for task, ns in group:
            samples[task].append(ns)
    return {"ns": samples}


def main():
    spec = json.load(sys.stdin)
    try:
        if spec["phase"] in ("build", "refresh"):
            data = build(spec)
        elif spec["phase"] == "cold":
            data = cold(spec)
        else:
            data = warm(spec)
        data.update(status="ok", peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    except HelixUnavailable as exc:
        data = {"status": "unavailable", "reason": str(exc)}
    print(json.dumps(data))


if __name__ == "__main__":
    main()
