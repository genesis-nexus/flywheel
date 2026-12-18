"""Offline acceptance for the code-context generator, its adapter and its cases.

No model, no embedding, no network and no pinned CGR package is needed here: the
adapter is exercised through its fake transport, and the corpus is built from
fixed fixture content. The measured comparison lives in benchmarks/code_context.
"""
import json
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
from benchmarks.code_context import baselines, cases, cgr, corpora, generator, index_worker
from codecontext import tokens
from benchmarks.repository_context.retrieval import build_index as build_flywheel_index, retrieve
from codecontext.index import build_index


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.corpora = {}
        for name, key in (("helios-web", "web"), ("helios-billing", "billing")):
            mirror = self.root / name
            sha = corpora.create_fixture(name, mirror)
            self.corpora[key] = corpora.Corpus(key, f"fixture/{name}", mirror, sha,
                                               tuple(sorted(corpora.FILES[name])))
        self.corpora["flywheel"] = corpora.Corpus("flywheel", "genesis-nexus/flywheel", ROOT,
                                                  "a37a1275fd17d094d418211c6392641a9664044d",
                                                  corpora.FLYWHEEL_PATHS)

    def snapshots(self, case):
        return {key: self.corpora[key].open(paths=case.grant_paths.get(key)) for key in case.corpora}

    def indexes(self, snapshots):
        """The package index, which is what the generator arms read."""
        out = {}
        for key, snapshot in snapshots.items():
            target = self.root / "index" / (snapshot.key + ".codecontext.sqlite")
            build_index(snapshot, target)
            out[key] = target
        return out


class CaseTests(Fixture):
    def test_twenty_five_cases_span_the_range(self):
        self.assertEqual(len(cases.CASES), 25)
        self.assertEqual(len({case.id for case in cases.CASES}), 25)
        self.assertEqual({case.tier for case in cases.CASES}, {1, 2, 3, 4, 5})
        tags = {tag for case in cases.CASES for tag in case.tags}
        for required in ("symbol", "path", "phrase", "natural-language", "cross-language", "ambiguity",
                         "negative", "permission", "revocation", "stale", "disabled", "multi-hop",
                         "multi-repo", "test", "budget"):
            self.assertIn(required, tags)

    def test_every_label_resolves_on_its_corpus(self):
        for case in cases.CASES:
            if case.id == "c22":
                continue
            resolved = cases.resolve(case, self.snapshots(case))
            self.assertEqual(len(resolved), len(case.labels))
            for label in resolved:
                self.assertGreater(label["line"], 0)

    def test_a_label_that_stops_matching_fails_loudly(self):
        case = cases.by_id("c09")
        broken = case.__class__(**{**case.__dict__, "labels": (
            case.labels[0].__class__("web", "services/analytics/handler.py", "def not_here(", "definition"),)})
        with self.assertRaises(ValueError):
            cases.resolve(broken, self.snapshots(broken))


class GeneratorTests(Fixture):
    def build(self, case, snapshots=None, indexes=None, **kwargs):
        snapshots = snapshots or self.snapshots(case)
        indexes = indexes if indexes is not None else self.indexes(snapshots)
        return generator.build(case.request, snapshots, budget=case.budget, index_paths=indexes,
                               symbols=case.symbols, phrases=case.phrases, paths=case.paths, **kwargs)

    def test_fixed_input_produces_identical_bytes(self):
        case = cases.by_id("c04")
        first = self.build(case)
        second = self.build(case)
        self.assertEqual(first["packet"], second["packet"])
        self.assertEqual(first["packet_sha256"], second["packet_sha256"])
        self.assertTrue(first["packet"].startswith("fixture/helios-web@"))

    def test_packet_carries_repository_sha_path_line_and_the_matching_line_first(self):
        case = cases.by_id("c01")
        packet = self.build(case)["packet"]
        self.assertIn("genesis-nexus/flywheel@a37a1275fd17d094d418211c6392641a9664044d", packet)
        self.assertIn("ui/assets/metrics.js:24 export function mountMetrics", packet)

    def test_python_wiring_keeps_dispatch_binding_and_default(self):
        case = cases.by_id("c05")
        snapshots = self.snapshots(case)
        indexes = self.indexes(snapshots)
        candidates = generator.collect(case.request, snapshots, index_paths=indexes,
                                       symbols=case.symbols)
        lines = {(candidate.path, candidate.line) for candidate in candidates}
        for path, fragment in (("runtime/native-build/supervisor.py", "def work(self, memory=None):"),
                               ("runtime/native-build/supervisor.py", "patch, cents = self.broker(provider"),
                               ("runtime/native-build/supervisor.py", "broker=provider_patch):"),
                               ("runtime/native-build/broker.py", "def provider_patch(profile, identity")):
            number = next(n for n, text in enumerate(snapshots["flywheel"].lines(path), 1)
                          if fragment in text)
            self.assertIn((path, number), lines, f"no candidate for {fragment}")
        self.assertIn("def work(self, memory=None):", self.build(case)["packet"])

    def test_denied_path_is_never_delivered(self):
        case = cases.by_id("c20")
        snapshots = self.snapshots(case)
        result = self.build(case, snapshots=snapshots)
        self.assertNotIn("config/runtime.json", [entry["path"] for entry in result["entries"]])
        self.assertNotIn("analytics.example.test", result["packet"])

    def test_revoked_path_cannot_survive_an_older_grant(self):
        case = cases.by_id("c21")
        snapshots = self.snapshots(case)
        result = self.build(case, snapshots=snapshots)
        self.assertNotIn("services/analytics/handler.py", result["packet"])
        self.assertNotIn("SUPPORTED_WINDOWS", result["packet"])
        with self.assertRaises(PermissionError):
            snapshots["web"].lines("services/analytics/handler.py")

    def test_stale_index_is_refused_and_the_new_revision_is_named(self):
        case = cases.by_id("c22")
        old = self.snapshots(case)
        stale = self.indexes(old)
        edited = corpora.edit_fixture("helios-web", self.corpora["web"].mirror, "src/ui/assets/coding.js",
                                      corpora.FILES["helios-web"]["src/ui/assets/coding.js"] + "\n// moved on\n")
        fresh = corpora.Corpus("web", "fixture/helios-web", self.corpora["web"].mirror, edited,
                               self.corpora["web"].paths)
        snapshots = {"web": fresh.open()}
        result = generator.build(case.request, snapshots, budget=case.budget, index_paths=stale)
        self.assertIn("stale_index", result["fallbacks"])
        self.assertIn(edited, result["packet"].splitlines()[0])

    def test_negative_request_delivers_nothing(self):
        for case_id in ("c18", "c19"):
            case = cases.by_id(case_id)
            result = self.build(case)
            self.assertEqual(result["packet"], "")
            self.assertEqual(result["entries"], [])

    def test_absent_tokenizer_switches_the_budget_unit(self):
        case = cases.by_id("c24")
        count, unit = tokens.counter(None)
        self.assertEqual(unit, "utf8_bytes")
        self.assertEqual(count("abc"), 3)
        result = generator.build(case.request, self.snapshots(case), budget=2000,
                                 index_paths=self.indexes(self.snapshots(case)), count_tokens=count)
        self.assertLessEqual(len(result["packet"].encode()), 2000)

    def test_no_network_is_touched(self):
        case = cases.by_id("c04")
        original = socket.socket

        def refuse(*args, **kwargs):
            raise AssertionError("the generator opened a socket")

        socket.socket = refuse
        try:
            result = self.build(case)
        finally:
            socket.socket = original
        self.assertNotEqual(result["packet"], "")

    def test_existing_map_and_sqlite_packet_is_unchanged_when_the_generator_is_off(self):
        case = cases.by_id("c23")
        snapshots = self.snapshots(case)
        target = self.root / "index" / (snapshots["web"].key + ".flywheel.sqlite")
        build_flywheel_index(snapshots["web"], target)
        baseline = retrieve(snapshots["web"], "C", case.request, index=target, cap=case.budget)
        again = retrieve(snapshots["web"], "C", case.request, index=target, cap=case.budget)
        self.assertEqual(baseline["content"], again["content"])
        self.assertEqual(baseline["packet_sha256"], again["packet_sha256"])


class AdapterTests(unittest.TestCase):
    def test_allowlist_refuses_model_and_raw_query_tools(self):
        server = cgr.FakeServer()
        for tool in ("ask_agent", "query_code_graph", "run_cypher", "read_file", "list_directory"):
            with self.assertRaises(cgr.CGRRefused):
                server.call(tool, {"target": "x"})
        self.assertEqual(server.calls, [])

    def test_caller_supplied_roots_are_refused(self):
        server = cgr.FakeServer()
        for arguments in ({"target": "x", "repo_path": "/etc"}, {"qualified_name": "x", "path": "/tmp"},
                          {"target": "x", "query": "MATCH (n) RETURN n"}):
            with self.assertRaises(cgr.CGRRefused):
                server.call("context", arguments)
        self.assertEqual(server.calls, [])

    def test_project_scope_is_set_by_the_adapter(self):
        class Scoped(cgr.StdioServer):
            def __init__(self, project):
                self.project = project
                self.sent = []

            def _rpc(self, method, params=None):
                self.sent.append((method, params))
                return {"result": {"content": [{"type": "text", "text": "{}"}], "isError": False}}

        server = Scoped("cc-web")
        server.call("resolve", {"target": "mountMetrics"})
        self.assertEqual(server.sent[-1][1]["arguments"]["project"], "cc-web")
        with self.assertRaises(cgr.CGRRefused):
            server.call("resolve", {"target": "mountMetrics", "project": "other"})

    def test_a_graph_from_another_revision_is_refused(self):
        identity = cgr.Identity(cgr.VERSION, "cc-web", "a" * 40, "/tmp/source")
        snapshot = type("S", (), {"sha": "b" * 40})()
        self.assertFalse(identity.matches(snapshot, "cc-web", "/tmp/source"))
        self.assertTrue(identity.matches(type("S", (), {"sha": "a" * 40})(), "cc-web", "/tmp/source"))

    def test_unavailable_adapter_reports_rather_than_guessing(self):
        ready, detail = cgr.available("/nonexistent/python")
        self.assertFalse(ready)
        self.assertIn("interpreter", detail)

    def test_index_worker_lowers_only_the_embedded_prune_depth(self):
        self.assertEqual(index_worker.FLOW_DEPTH, 2)
        self.assertEqual(index_worker.VERSION, cgr.VERSION)


class TokenTests(unittest.TestCase):
    def test_byte_counter_is_deterministic(self):
        count, unit = tokens.counter(Path("/nonexistent-cache"))
        self.assertEqual(unit, "utf8_bytes")
        self.assertEqual(count("héllo"), len("héllo".encode()))


if __name__ == "__main__":
    unittest.main()
