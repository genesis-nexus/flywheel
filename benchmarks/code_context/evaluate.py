"""Run the 25 cases against four arms at one budget and write the scorecard."""
import json
from pathlib import Path
import shutil
import tempfile
import time

from benchmarks.repository_context.retrieval import build_index as build_flywheel_index
from codecontext.index import build_index
from . import baselines, cases, cgr as cgr_module, corpora, generator

ARMS = ("literal", "map_sqlite", "cgr", "combined")
FLYWHEEL_SHA = "a37a1275fd17d094d418211c6392641a9664044d"


class MultiServer:
    """One adapter call answered by every corpus graph, merged in corpus order."""

    def __init__(self, servers):
        self.servers = servers

    def call(self, tool, arguments):
        if not self.servers:
            raise cgr_module.CGRUnavailable("no graph available")
        merged = {}
        first_error = None
        for key, server in sorted(self.servers.items()):
            try:
                answer = server.call(tool, arguments)
            except Exception as error:  # one project refusing must not silence the others
                first_error = first_error or error
                continue
            if isinstance(answer, list):
                merged.setdefault("hits", []).extend(answer)
            elif isinstance(answer, dict):
                for field, value in answer.items():
                    if isinstance(value, list):
                        merged.setdefault(field, []).extend(value)
                    else:
                        merged.setdefault(field, value)
        if not merged and first_error is not None:
            raise first_error
        if tool == "resolve":
            return merged.get("hits", [])
        return merged

    def close(self):
        for server in self.servers.values():
            server.close()


class Workspace:
    """One temporary directory holding every corpus, index and graph for a run."""

    def __init__(self, root, *, cgr_python=None, repository=None):
        self.root = Path(root)
        self.cgr_python = cgr_python
        self.repository = Path(repository or Path(__file__).resolve().parents[2])
        self.corpora, self.snapshots, self.indexes, self.graphs = {}, {}, {}, {}
        for name, key in (("helios-web", "web"), ("helios-billing", "billing")):
            mirror = self.root / name
            sha = corpora.create_fixture(name, mirror)
            self.corpora[key] = corpora.Corpus(key, f"fixture/{name}", mirror, sha,
                                               tuple(sorted(corpora.FILES[name])))
        self.corpora["flywheel"] = corpora.Corpus("flywheel", "genesis-nexus/flywheel", self.repository,
                                                  FLYWHEEL_SHA, corpora.FLYWEEL_PATHS
                                                  if hasattr(corpora, "FLYWEEL_PATHS") else corpora.FLYWHEEL_PATHS)

    def snapshot(self, key, paths=None):
        cache_key = (key, tuple(paths) if paths else None)
        if cache_key not in self.snapshots:
            self.snapshots[cache_key] = self.corpora[key].open(paths=paths)
        return self.snapshots[cache_key]

    def index(self, key, snapshot):
        """The package's index, for the generator arms."""
        if snapshot.key not in self.indexes:
            target = self.root / "index" / (snapshot.key + ".codecontext.sqlite")
            build_index(snapshot, target)
            self.indexes[snapshot.key] = target
        return self.indexes[snapshot.key]

    def map_index(self, key, snapshot):
        """Flywheel's own index, for the map+SQLite baseline arm only."""
        cache_key = "flywheel:" + snapshot.key
        if cache_key not in self.indexes:
            target = self.root / "index" / (snapshot.key + ".flywheel.sqlite")
            build_flywheel_index(snapshot, target)
            self.indexes[cache_key] = target
        return self.indexes[cache_key]

    def graph(self, key, snapshot):
        if snapshot.key in self.graphs:
            return self.graphs[snapshot.key]
        if not self.cgr_python:
            return None, None, "no pinned CGR interpreter configured"
        adapter = cgr_module.CGRAdapter(self.cgr_python, self.root / "graph" / snapshot.key, f"cc-{key}")
        try:
            identity = adapter.build(snapshot)
            server = adapter.open(snapshot, identity)
        except (cgr_module.CGRUnavailable, cgr_module.CGRRefused) as error:
            self.graphs[snapshot.key] = (None, None, str(error)[:300])
            return self.graphs[snapshot.key]
        self.graphs[snapshot.key] = (server, identity, None)
        return self.graphs[snapshot.key]

    def graphs_for(self, snapshots):
        servers, errors = {}, []
        for key, snapshot in sorted(snapshots.items()):
            server, _, error = self.graph(key, snapshot)
            if server is not None:
                servers[key] = server
            elif error:
                errors.append(f"{key}: {error}")
        return (MultiServer(servers) if servers else None), errors

    def close(self):
        for server, _, _ in self.graphs.values():
            if server is not None:
                server.close()


def score(arm, labels, must_absent=(), absent_strings=()):
    entries = arm.get("entries", [])

    def covers(entry, label):
        return (entry["corpus"] == label["corpus"] and entry["path"] == label["path"]
                and entry["start"] <= label["line"] <= entry["end"])

    found = [label for label in labels if any(covers(e, label) for e in entries)]
    relevant = [e for e in entries if any(covers(e, label) for label in labels)]
    text = arm.get("packet", "")
    return dict(
        status=arm.get("status", "ok"),
        tokens=arm.get("tokens", 0),
        bytes=arm.get("bytes", 0),
        expected=len(labels),
        found=len(found),
        recall=round(len(found) / len(labels), 3) if labels else None,
        negative_ok=(not labels and not entries),
        revocation_ok=(not labels and not [e for e in entries if e["path"] in must_absent]
                       and not [s for s in absent_strings if s in text]),
        blocks=len(entries),
        irrelevant=max(0, len(entries) - len(relevant)),
        truncated=bool(arm.get("truncated")),
        leaks=sorted({e["path"] for e in entries if e["path"] in must_absent}),
        echoed=[s for s in absent_strings if s in text],
        fallbacks=arm.get("fallbacks", []),
    )


def run_case(workspace, case, *, count_tokens=None, unit="utf8_bytes", cgr_enabled=True, disabled=False,
             packets_dir=None, budget_scale=1.0):
    snapshots = {key: workspace.snapshot(key, case.grant_paths.get(key)) for key in case.corpora}
    labels = cases.resolve(case, snapshots)
    budget = max(60, int(case.budget * budget_scale))
    indexes = {key: workspace.index(key, snapshot) for key, snapshot in snapshots.items()}
    map_indexes = {key: workspace.map_index(key, snapshot) for key, snapshot in snapshots.items()}
    server, graph_errors = workspace.graphs_for(snapshots) if (cgr_enabled and not disabled) else (None, [])
    started = time.monotonic()
    results = {
        "literal": baselines.literal(snapshots, case.request, budget=budget, count_tokens=count_tokens),
        "map_sqlite": baselines.map_sqlite(snapshots, case.request, indexes=map_indexes, budget=budget,
                                           count_tokens=count_tokens),
        "cgr": baselines.cgr(snapshots, case.request, server=server, symbols=case.symbols,
                             budget=budget, count_tokens=count_tokens),
    }
    if disabled:
        results["combined"] = dict(results["map_sqlite"], status="disabled")
    else:
        results["combined"] = generator.build(
            case.request, snapshots, budget=budget, count_tokens=count_tokens, index_paths=indexes,
            server=server, symbols=case.symbols, phrases=case.phrases, paths=case.paths,
            ambiguity=ambiguity(snapshots, case))
    elapsed = round(1000 * (time.monotonic() - started), 1)
    scored = {arm: score(results[arm], labels, case.must_absent, case.absent_strings) for arm in ARMS}
    if disabled:
        scored["combined"]["identical_to_map_sqlite"] = (
            results["combined"].get("packet") == results["map_sqlite"].get("packet"))
    if packets_dir is not None:
        for arm in ARMS:
            (Path(packets_dir) / f"{case.id}-{arm}.txt").write_text(results[arm].get("packet", ""),
                                                                    encoding="utf-8")
    return dict(id=case.id, title=case.title, tier=case.tier, tags=list(case.tags), request=case.request,
                budget=budget, unit=unit, labels=labels, arms=scored, wall_ms=elapsed,
                graph_errors=graph_errors, graph_available=server is not None)


def ambiguity(snapshots, case):
    lines = []
    if len(snapshots) < 2:
        return lines
    for phrase in case.phrases:
        hits = [key for key, snapshot in sorted(snapshots.items())
                if any(phrase in text for path in snapshot.files for text in snapshot.lines(path))]
        if len(hits) > 1:
            lines.append(f"Ambiguous: {phrase} appears in {', '.join(hits)}; the serving service "
                         "is not determined by the path alone")
    return lines


def stale_case(workspace, *, count_tokens=None, unit="utf8_bytes", cgr_enabled=False, packets_dir=None,
               budget_scale=1.0):
    """c22: an index and a graph built at one revision, served against the next."""
    case = cases.by_id("c22")
    budget = max(60, int(case.budget * budget_scale))
    old = workspace.snapshot("web")
    stale_index = workspace.index("web", old)
    stale_map_index = workspace.map_index("web", old)
    if cgr_enabled:
        workspace.graph("web", old)
    edited = corpora.edit_fixture("helios-web", workspace.corpora["web"].mirror, "src/ui/assets/coding.js",
                                  corpora.FILES["helios-web"]["src/ui/assets/coding.js"]
                                  + "\n// touched after the index was built\n")
    workspace.corpora["web"] = corpora.Corpus("web", "fixture/helios-web", workspace.corpora["web"].mirror,
                                              edited, workspace.corpora["web"].paths)
    snapshots = {"web": workspace.snapshot("web")}
    labels = cases.resolve(case, snapshots)
    server, identity, error = workspace.graphs.get(old.key, (None, None, "graph was not built"))
    combined = generator.build(case.request, snapshots, budget=budget, count_tokens=count_tokens,
                               index_paths={"web": stale_index}, server=server, symbols=case.symbols)
    arms = {
        "literal": score(baselines.literal(snapshots, case.request, budget=budget,
                                           count_tokens=count_tokens), labels),
        "map_sqlite": score(baselines.map_sqlite(snapshots, case.request, indexes={"web": stale_map_index},
                                                 budget=budget, count_tokens=count_tokens), labels),
        "cgr": score({"status": "not_run", "entries": []}, labels),
        "combined": score(combined, labels),
    }
    arms["combined"]["stale_index_refused"] = "stale_index" in combined.get("fallbacks", [])
    arms["combined"]["provenance_sha"] = edited if edited in combined.get("packet", "") else None
    arms["map_sqlite"]["stale_index_served"] = not arms["map_sqlite"]["leaks"] and bool(
        arms["map_sqlite"]["blocks"])
    if packets_dir is not None:
        for arm, payload in (("combined", combined), ("literal", None)):
            if payload is not None:
                (Path(packets_dir) / f"c22-{arm}.txt").write_text(payload.get("packet", ""), encoding="utf-8")
    return dict(id=case.id, title=case.title, tier=case.tier, tags=list(case.tags), request=case.request,
                budget=budget, unit=unit, labels=labels, arms=arms, wall_ms=0.0,
                graph_errors=[error] if error else [], graph_available=False,
                note="index and graph were built at the previous commit and served against the new one")


def scorecard(results, *, unit):
    rows = ["# Code context: 25-case token comparison", "",
            f"Budget unit: `{unit}`. Budget per case: 600, 1200 for the two multi-repository cases, "
            "2000 bytes for the absent-tokenizer case. Four arms, identical inputs and budget. "
            "Each cell is `tokens / found÷labelled`.", "",
            "| Case | Tier | Tags | Labels | literal | map+sqlite | CGR | combined |",
            "|---|---|---|---|---|---|---|---|"]
    for result in results:
        def cell(arm):
            a = result["arms"][arm]
            if a["status"] == "not_run":
                return "not run"
            shown = f"{a['tokens']} / {a['found']}÷{a['expected']}"
            if a["expected"] == 0:
                shown = f"{a['tokens']} / {'empty' if a['negative_ok'] else 'noise'}"
            return shown
        rows.append(f"| {result['id']} | {result['tier']} | {', '.join(result['tags'])} | "
                    f"{len(result['labels'])} | {cell('literal')} | {cell('map_sqlite')} | "
                    f"{cell('cgr')} | {cell('combined')} |")
    rows.append("")
    return "\n".join(rows)


def aggregate(results):
    summary = {}
    for arm in ARMS:
        arms = [r["arms"][arm] for r in results if r["arms"][arm]["status"] in ("ok", "disabled")]
        if not arms:
            summary[arm] = {"cases": 0}
            continue
        tokens = [a["tokens"] for a in arms]
        found = sum(a["found"] for a in arms)
        expected = sum(a["expected"] for a in arms)
        negatives = [a for a in arms if a["expected"] == 0]
        summary[arm] = {
            "cases": len(arms),
            "total_tokens": sum(tokens),
            "mean_tokens": round(sum(tokens) / len(tokens), 1),
            "median_tokens": sorted(tokens)[len(tokens) // 2],
            "found": found,
            "expected": expected,
            "recall": round(found / expected, 3) if expected else None,
            "tokens_per_found": round(sum(tokens) / found, 1) if found else None,
            "irrelevant_blocks": sum(a["irrelevant"] for a in arms),
            "truncated": sum(a["truncated"] for a in arms),
            "negative_cases": len(negatives),
            "negative_ok": sum(a["negative_ok"] for a in negatives),
            "revocation_ok": sum(a["revocation_ok"] for a in negatives),
            "leaks": sum(len(a["leaks"]) + len(a["echoed"]) for a in arms),
        }
    wins = [r["id"] for r in results
            if r["arms"]["literal"]["status"] == "ok" and r["arms"]["combined"]["status"] == "ok"
            and r["arms"]["literal"]["tokens"] <= r["arms"]["combined"]["tokens"]
            and (r["arms"]["literal"]["recall"] or 0) >= (r["arms"]["combined"]["recall"] or 0)]
    return {"arms": summary, "plain_search_wins": wins}


def run(out, *, cgr_python=None, count_tokens=None, unit="utf8_bytes", repository=None, keep=False,
        budget_scale=1.0):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    packets = out / "packets"
    packets.mkdir()
    root = Path(tempfile.mkdtemp(prefix="code-context-"))
    workspace = Workspace(root, cgr_python=cgr_python, repository=repository)
    results = []
    try:
        for case in cases.CASES:
            if case.id == "c22":
                continue
            results.append(run_case(workspace, case, count_tokens=count_tokens, unit=unit,
                                    cgr_enabled=bool(cgr_python), disabled=case.id == "c23",
                                    packets_dir=packets, budget_scale=budget_scale))
        results.append(stale_case(workspace, count_tokens=count_tokens, unit=unit,
                                  cgr_enabled=bool(cgr_python), packets_dir=packets))
        results.sort(key=lambda r: r["id"])
    finally:
        workspace.close()
        if not keep:
            shutil.rmtree(root, ignore_errors=True)
    summary = aggregate(results)
    (out / "results.json").write_text(json.dumps({"unit": unit, "budget_scale": budget_scale,
                                                  "cases": results, "summary": summary},
                                                 indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (out / "scorecard.md").write_text(scorecard(results, unit=unit) + "\n", encoding="utf-8")
    return {"cases": len(results), "summary": summary}
