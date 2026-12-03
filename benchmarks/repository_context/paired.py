"""Run or rescore the frozen, offline RC04 retrieval experiment on Linux."""

import argparse
import json
import os
import platform
import random
import shutil
import sqlite3
import subprocess
import sys
from hashlib import sha1, sha256
from importlib import metadata
from pathlib import Path
from statistics import median
from tempfile import NamedTemporaryFile, TemporaryDirectory, gettempdir
from urllib.request import urlopen

from . import parity
from .__main__ import ROOT, create_repository, git, report, run_fixture
from .graph import export_graph
from .meter import append_event, read_events
from .paired_score import percentile, scorecard
from .paired_worker import snapshot
from .snapshot import canonical, digest

MODES = ("A-reference", "B", "C", "D")
SUITE = Path(__file__).with_name("paired-v1.json")
KEY = ROOT / "tests/fixtures/repository-context/paired-key-v1.json"
VOCAB_URL = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
VOCAB_SHA = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"


def save(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def prepare_tokenizer(cache):
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / sha1(VOCAB_URL.encode()).hexdigest()
    if target.is_file() and sha256(target.read_bytes()).hexdigest() == VOCAB_SHA:
        return
    with urlopen(VOCAB_URL, timeout=30) as response:
        vocab = response.read()
    if sha256(vocab).hexdigest() != VOCAB_SHA:
        raise ValueError("Downloaded vocabulary digest mismatch")
    with NamedTemporaryFile(dir=cache, delete=False) as tmp:
        tmp.write(vocab)
    Path(tmp.name).replace(target)


def linux_environment(packages):
    def first_field(path, name):
        return next(
            (
                line.split(":", 1)[1].strip()
                for line in Path(path).read_text().splitlines()
                if line.split(":", 1)[0].strip() == name
            ),
            None,
        )

    limits = {}
    for name in ("cpu.max", "memory.max"):
        p = Path("/sys/fs/cgroup") / name
        limits[name] = p.read_text().strip() if p.exists() else None
    fs = subprocess.check_output(["stat", "-f", "-c", "%T", gettempdir()], text=True).strip()
    return {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "packages": packages,
        "cpus": len(os.sched_getaffinity(0)),
        "cpu": first_field("/proc/cpuinfo", "model name"),
        "mem_total": first_field("/proc/meminfo", "MemTotal"),
        "limits": limits,
        "index_filesystem": fs,
    }


def tokenizer(cache):
    if cache is None:
        return None
    cached = cache / sha1(VOCAB_URL.encode()).hexdigest()
    if not cached.is_file() or sha256(cached.read_bytes()).hexdigest() != VOCAB_SHA:
        raise ValueError("Expected the pinned offline o200k_base vocabulary in the cache")
    if metadata.version("tiktoken") != "0.12.0":
        raise ValueError("Expected tiktoken==0.12.0")
    os.environ["TIKTOKEN_CACHE_DIR"] = str(cache.resolve())
    import tiktoken

    enc = tiktoken.get_encoding("o200k_base")
    return lambda text: len(enc.encode_ordinary(text))


def fixture_stats(path):
    summary = report(path)
    if summary.get("status") == "unavailable":
        return summary
    outcomes = read_events(path / "outcomes.jsonl")
    requests = {e["request_id"]: e for e in read_events(path / "usage.jsonl") if e["kind"] == "request"}
    has_tokens = all("local_content_tokens" in r for r in requests.values()) and bool(requests)
    total = sum(r["local_content_tokens"] for r in requests.values()) if has_tokens else None
    verified = summary["verified_trials"]
    elapsed = [r["wall_seconds"] for r in outcomes]
    summary.update(
        local_content_tokens=total,
        local_tokens_per_verified=total / verified
        if total is not None and verified and summary["complete"]
        else None,
        solved={
            r["trial_id"]: (
                sum(e["local_content_tokens"] for e in requests.values() if e["trial_id"] == r["trial_id"])
                if has_tokens
                else None
            )
            for r in outcomes
            if r["verified"]
        },
        wall_per_verified_s=sum(elapsed) / verified if verified and summary["complete"] else None,
        wall_p50_s=median(elapsed) if elapsed else None,
        wall_p95_s=percentile(elapsed, 0.95) if elapsed else None,
        billed_cost=None,
    )
    return summary


def rescore(output):
    manifest = read(output / "manifest.json")
    keys = read(KEY)
    if (
        digest(keys) != manifest["suite"]["answer_key_digest"]
        or digest(manifest["suite"]) != manifest["suite_digest"]
    ):
        raise ValueError("Frozen suite or answer key digest mismatch")
    fixtures = {}
    for mode in MODES:
        path = output / "fixture" / mode
        arm = read(path / "manifest.json")
        if (
            arm["mode"] != mode
            or arm["base_sha"] != manifest["suite"]["corpora"]["calendar"]["sha"]
            or arm["task"] != "CAL-7"
            or arm["usage_source"] != "synthetic-recording-provider"
            or arm["trial_ids"] != ["first-pass", "retry", "unsolved"]
            or (mode in ("C", "D") and arm["ranking"] != manifest["ranking"])
        ):
            raise ValueError(f"Fixture assignment mismatch for {mode}")
        fixtures[mode] = fixture_stats(path)
    return scorecard(manifest, read_events(output / "observations.jsonl"), keys, fixtures, MODES)


def run(output, *, quick, seed, cache):
    if sys.platform != "linux":
        raise ValueError("The paired runner measures Linux resource usage")
    counter = tokenizer(cache)
    output.mkdir(parents=True, exist_ok=False)
    suite = read(SUITE)
    if (
        set(read(KEY)) != {q["id"] for q in suite["queries"]}
        or digest(read(KEY)) != suite["answer_key_digest"]
    ):
        raise ValueError("Frozen query IDs or key digest mismatch")
    cold_runs, warm_samples = (1, 4) if quick else (5, 100)
    rng = random.Random(seed)

    def shuffled(values):
        result = list(values)
        rng.shuffle(result)
        return result

    packages = {}
    for package in ("helix-db", "helix-db-embedded", "tiktoken"):
        try:
            packages[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            packages[package] = None
    manifest = {
        "version": 1,
        "suite": suite,
        "suite_digest": digest(suite),
        "seed": seed,
        "cold_runs": cold_runs,
        "warm_samples": warm_samples,
        "concurrency": [1, 4],
        "ranking": parity.RANKING,
        "packet_cap_utf8_bytes": 2000,
        "cache_state": "OS page cache retained",
        "environment": linux_environment(packages),
        "tokenizer": {"name": "o200k_base", "version": "0.12.0", "vocab_sha256": VOCAB_SHA}
        if counter
        else None,
        "code_digest": digest(
            {p.name: sha256(p.read_bytes()).hexdigest() for p in sorted(SUITE.parent.glob("*.py"))}
        ),
        "query_digests": {q["id"]: digest(q) for q in suite["queries"]},
        "inventory": {},
    }
    with TemporaryDirectory(prefix="flywheel-rc04-") as temp:
        work = Path(temp)
        calendar = work / "calendar"
        create_repository(calendar)
        mirrors = {"calendar": calendar, "flywheel": ROOT}
        specs = {}
        for cid, corpus in suite["corpora"].items():
            if git(mirrors[cid], "rev-parse", corpus["refresh_sha"] + "^") != corpus["sha"]:
                raise ValueError("Refresh must be a direct child of the scored snapshot")
            spec = {"owner": suite["owner"], "corpus": corpus, "mirror": str(mirrors[cid])}
            snap = snapshot(spec)
            updated = snapshot(spec, True)
            if updated.files == snap.files:
                raise ValueError("Refresh must change an admitted blob")
            graph = export_graph(snap)
            manifest["inventory"][cid] = {
                "generation": snap.key,
                "facts_digest": digest(graph),
                "source_bytes": sum(n for _, n in snap.files.values()),
                "counts": {k: len(graph[k]) for k in ("files", "nodes", "edges", "lexical")},
            }
            specs[cid] = spec
        save(output / "manifest.json", manifest)
        log = output / "observations.jsonl"

        def observe(
            cid, mode, phase, index, *, tasks=(), repetition=0, readers=1, hashes=None, capture=False
        ):
            identity = {
                "corpus": cid,
                "mode": mode,
                "phase": phase,
                "repetition": repetition,
                "readers": readers,
            }
            if phase == "cold":
                identity["query"] = tasks[0]["id"]
            job = dict(
                specs[cid],
                mode=mode,
                phase=phase,
                index=str(index),
                queries=tasks,
                hashes=hashes,
                readers=readers,
                samples=warm_samples,
                capture=capture,
                seed=rng.getrandbits(32),
            )
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "benchmarks.repository_context.paired_worker"],
                    cwd=ROOT,
                    input=canonical(job),
                    text=True,
                    capture_output=True,
                    check=True,
                    timeout=600 if phase == "warm" else 90,
                )
            except subprocess.TimeoutExpired:
                row = {"status": "timeout"}
            except subprocess.CalledProcessError as exc:
                raise RuntimeError(f"Measurement failed for {identity}\n{exc.stderr[-1500:]}") from exc
            else:
                row = json.loads(result.stdout)
            if "content" in row:
                content = row.pop("content")
                if counter:
                    row["local_content_tokens"] = counter(content)
            append_event(log, dict(identity, **row))
            return row

        indices, blocked, packet_hashes, refresh_jobs = {}, set(), {}, []
        for cid, mode in shuffled((c, m) for c in specs for m in MODES):
            case = (cid, mode)
            base = work / f"{cid}-{mode}"
            indices[case] = base / "base"
            packet_hashes[case] = {}
            if mode not in ("C", "D"):
                continue
            for rep in range(cold_runs):
                root = base if rep == 0 else work / f"{cid}-{mode}-{rep}"
                built = observe(cid, mode, "build", root / "base", repetition=rep)
                if built["status"] != "ok":
                    blocked.add(case)
                    break
                refresh_jobs.append((cid, mode, root, rep))
        for rep in range(cold_runs):
            for q in shuffled(suite["queries"]):
                cid = q["corpus"]
                for mode in shuffled(MODES):
                    case = (cid, mode)
                    if case in blocked:
                        continue
                    row = observe(
                        cid, mode, "cold", indices[case], tasks=[q], repetition=rep, capture=rep == 0
                    )
                    if row["status"] == "ok":
                        packet_hashes[case][q["id"]] = row["packet_sha256"]
        for cid, mode, readers in shuffled((c, m, n) for c in specs for m in MODES for n in (1, 4)):
            tasks = [q for q in suite["queries"] if q["corpus"] == cid]
            case = (cid, mode)
            if case not in blocked and len(packet_hashes[case]) == len(tasks):
                observe(
                    cid, mode, "warm", indices[case], tasks=tasks, readers=readers, hashes=packet_hashes[case]
                )
        # The successor (including CAL-7's fixed revision) is never indexed during scored lookups.
        for cid, mode, root, rep in shuffled(refresh_jobs):
            observe(cid, mode, "refresh", root / "refresh", repetition=rep)
            if rep:
                shutil.rmtree(root)
        order = shuffled(MODES)
        manifest["fixture_order"] = order
        for mode in order:
            run_fixture(output / "fixture" / mode, mode, count_message_tokens=counter)
        save(output / "manifest.json", manifest)
    card = rescore(output)
    save(output / "scorecard.json", card)
    return card


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    run_cmd = sub.add_parser("run")
    run_cmd.add_argument("directory", type=Path)
    run_cmd.add_argument("--quick", action="store_true")
    run_cmd.add_argument("--seed", type=int, default=19)
    run_cmd.add_argument("--tokenizer-cache", type=Path)
    sub.add_parser("prepare-tokenizer").add_argument("directory", type=Path)
    sub.add_parser("score").add_argument("directory", type=Path)
    args = parser.parse_args()
    if args.command == "prepare-tokenizer":
        prepare_tokenizer(args.directory)
        return
    if args.command == "run":
        card = run(args.directory, quick=args.quick, seed=args.seed, cache=args.tokenizer_cache)
    else:
        card = rescore(args.directory)
    print(json.dumps(card["comparisons"], indent=2))


if __name__ == "__main__":
    main()
