"""Offline RC02 scope, graph export, immutable index and runner acceptance."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from benchmarks.repository_context.__main__ import create_repository, git, reference_body
from benchmarks.repository_context.graph import export_graph
from benchmarks.repository_context.retrieval import build_index, retrieve
from benchmarks.repository_context.snapshot import Grant, Snapshot, canonical


def open_snapshot(path, grant):
    return Snapshot(path, grant, owner=grant.owner, repository=grant.repository, sha=grant.sha)


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.repo = self.base / "source"
        self.ids = create_repository(self.repo)
        self.grant = Grant("offline-fixture", "fixture/calendar", self.ids["base_sha"], ("business_days.py",))
        self.snap = open_snapshot(self.repo, self.grant)
        self.index = self.base / "gen.sqlite"

    def test_golden_export_order_and_reference_prompt(self):
        expected = (ROOT / "tests/fixtures/repository-context/cal7-v1.json").read_text(encoding="utf-8")
        golden = json.loads(expected)
        # CI can run another Python parser generation with identical fixture facts.
        self.assertEqual(golden["generation"], hashlib.sha256(canonical(golden["identity"]).encode()).hexdigest())
        golden["identity"]["parser"] = sys.implementation.cache_tag
        golden["generation"] = hashlib.sha256(canonical(golden["identity"]).encode()).hexdigest()
        self.assertEqual(export_graph(self.snap), golden)
        # Hash of the unmodified RC01 reference request for the deterministic fixture.
        body = reference_body(self.repo, self.grant.sha, False)
        self.assertEqual(hashlib.sha256(body).hexdigest(), "1305af2e3465f313ffd77b0a7c03741335354a915491ccdf766c7dd6335c4ca0")

    def test_citations_on_pinned_source_and_missing_index(self):
        git(self.repo, "checkout", "fixture/fixed")
        text = retrieve(self.snap, "B", "weekday")
        fallback = retrieve(self.snap, "C", "weekday", index=self.index)
        self.assertEqual((fallback["requested"], fallback["used"], fallback["fallback"]), ("C", "B", "missing_index"))
        self.assertEqual(text["packet_sha256"], fallback["packet_sha256"])
        self.assertIn("weekday() <= 5", text["content"])
        self.assertFalse(self.index.exists())
        build_index(self.snap, self.index)
        result = retrieve(self.snap, "C", "weekday", index=self.index)
        self.assertEqual((result["used"], result["fallback"]), ("C", None))
        self.assertIn("weekday() <= 5", result["content"])

    def test_scope_policy_and_stale_index(self):
        build_index(self.snap, self.index)
        for change in ({"owner": "other"}, {"repository": "other/repo"}, {"sha": self.ids["fixed_sha"]}):
            request = dict(owner=self.grant.owner, repository=self.grant.repository, sha=self.grant.sha)
            with self.assertRaises(PermissionError):
                Snapshot(self.base / "nonexistent", self.grant, **dict(request, **change))
        for change in ({"owner": "other"}, {"repository": "other/repo"}, {"sha": self.ids["fixed_sha"]},
                       {"paths": ()}):
            other = open_snapshot(self.repo, replace(self.grant, **change))
            with self.assertRaisesRegex(ValueError, "generation"):
                retrieve(other, "C", "weekday", index=self.index)
            with self.assertRaisesRegex(ValueError, "generation"):
                build_index(other, self.index)
        with self.assertRaises(PermissionError):
            self.snap.lines("test_weekend.py")

    def test_lexical_fallback_and_authorized_blobs(self):
        (self.repo / "broken.py").write_text("def broken(\nsecret_marker = 1\n")
        (self.repo / "binary.py").write_bytes(b"\x00private")
        (self.repo / "ignored.txt").write_text("excluded_marker\n")
        git(self.repo, "add", ".")
        # Insert a symlink as a Git object even on hosts without symlink privileges.
        oid = git(self.repo, "hash-object", "-w", "ignored.txt")
        git(self.repo, "update-index", "--add", "--cacheinfo", "120000", oid, "alias")
        git(self.repo, "commit", "-m", "mixed fixture")
        sha = git(self.repo, "rev-parse", "HEAD")
        snap = open_snapshot(self.repo, replace(self.grant, sha=sha, paths=("broken.py", "binary.py", "alias")))
        graph = export_graph(snap)
        self.assertEqual([f["path"] for f in graph["files"]], ["broken.py"])
        self.assertNotIn("excluded_marker", canonical(graph))
        build_index(snap, self.index)
        for mode in ("B", "C"):
            result = retrieve(snap, mode, "secret_marker", index=self.index)
            self.assertIn("secret_marker", result["content"])

    def test_resolved_import_call_and_shadowed_parameter(self):
        (self.repo / "worker.py").write_text(
            "import business_days as calendar\nfrom business_days import business_days as count\n"
            "def actual(a, b):\n    return calendar.business_days(a,b) + count(a,b)\n"
            "def injected(count):\n    return count()\n", encoding="utf-8")
        git(self.repo, "add", "worker.py")
        git(self.repo, "commit", "-m", "call fixture")
        grant = replace(self.grant, sha=git(self.repo, "rev-parse", "HEAD"),
                        paths=("worker.py", "business_days.py"))
        snap = open_snapshot(self.repo, grant)
        facts = export_graph(snap)
        self.assertTrue(any(e["kind"] == "imports" and e["dst"] == "business_days.py#" for e in facts["edges"]))
        calls = [e for e in facts["edges"] if e["kind"] == "calls"]
        self.assertTrue(any(e["src"] == "worker.py#actual" and e["dst"] == "business_days.py#business_days"
                            for e in calls))
        self.assertFalse(any(e["src"] == "worker.py#injected" for e in calls))
        reordered = open_snapshot(self.repo, replace(grant, paths=tuple(reversed(grant.paths))))
        self.assertEqual(canonical(facts), canonical(export_graph(reordered)))

    def test_concurrent_publish_reopen_and_budget(self):
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _: build_index(open_snapshot(self.repo, self.grant), self.index), (1, 2)))
        first = self.index.read_bytes()
        build_index(self.snap, self.index)
        self.assertEqual(first, self.index.read_bytes())
        for mode in ("B", "C"):
            for cap in (150, 400, 2000):
                result = retrieve(self.snap, mode, "weekday", index=self.index, cap=cap)
                self.assertLessEqual(len(result["content"].encode()), cap)
                self.assertEqual(result["budget_units"], len(result["content"].encode()))
            with self.assertRaises(ValueError):
                retrieve(self.snap, mode, "weekday", cap=2001)
        self.assertEqual(len(list(self.base.glob(".context-*"))), 0)

    def test_default_callback_witnesses_on_flywheel(self):
        sha = git(ROOT, "rev-parse", "HEAD")
        paths = ("runtime/native-build/supervisor.py", "runtime/native-build/broker.py", "AGENTS.md")
        grant = Grant("owner", "genesis-nexus/flywheel", sha, paths)
        snap = open_snapshot(ROOT, grant)
        build_index(snap, self.index)
        packet = retrieve(snap, "C", "broker patch", symbol="Supervisor.work", index=self.index)
        self.assertLessEqual(packet["budget_units"], 2000)
        excerpts = json.loads(packet["content"])["excerpts"]
        expected = {"invokes_field": "self.broker(provider", "binds_parameter": "self.broker = broker",
                    "defaults_to": "broker=provider_patch", "default_definition": "def provider_patch("}
        for kind, needle in expected.items():
            item = next(x for x in excerpts if x["relation"] == kind)
            lines = snap.lines(item["path"])[item["start"]-1:item["end"]]
            self.assertEqual(item["text"], "\n".join(lines))
            self.assertIn(needle, item["text"])
        graph = export_graph(snap)
        self.assertFalse(any(e["src"].endswith("#Supervisor.work") and e["kind"] == "calls"
                             and e["dst"].endswith("#provider_patch") for e in graph["edges"]))

    def test_fixture_entry_points_and_private_trace(self):
        for mode in ("B", "C"):
            directory = self.base / mode
            cmd = [sys.executable, "-m", "benchmarks.repository_context"]
            result = json.loads(subprocess.check_output(cmd + ["fixture", str(directory), "--mode", mode], cwd=ROOT))
            self.assertEqual(result, json.loads(subprocess.check_output(cmd + ["score", str(directory)], cwd=ROOT)))
            self.assertEqual((result["mode"], result["verified_trials"], result["requests"]), (mode, 2, 4))
            for line in (directory / "retrieval.jsonl").read_text().splitlines():
                row = json.loads(line)
                self.assertEqual(row["used"], mode)
                self.assertNotIn("content", row)
                self.assertTrue(row["citations"])
                self.assertEqual(row["budget_unit_type"], "utf8_bytes")
                self.assertLessEqual(row["budget_units"], 2000)


if __name__ == "__main__":
    unittest.main()
