"""RC03 acceptance. Install the pinned wheels to run the native tests on Linux."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from repository_context_retrieval import ROOT, open_snapshot
from benchmarks.repository_context import parity
from benchmarks.repository_context.__main__ import create_repository, git, report, run_fixture
from benchmarks.repository_context.graph import export_graph
from benchmarks.repository_context.helix import (
    EDGE_FIELDS, NODE_FIELDS, HelixUnavailable, build_helix, helix_reader, rows, sdk,
)
from benchmarks.repository_context.retrieval import build_index, readonly, retrieve, sql_hits
from benchmarks.repository_context.snapshot import Grant, canonical


class HelixTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.repo = self.base / "source"
        self.ids = create_repository(self.repo)
        self.grant = Grant("offline-fixture", "fixture/calendar", self.ids["base_sha"], ("business_days.py",))
        self.snap = open_snapshot(self.repo, self.grant)
        self.helix = self.base / "helix"
        self.sqlite = self.base / "sqlite"

    def assert_native_facts(self, snap, expected):
        h = sdk()
        with helix_reader(snap, self.helix) as reader:
            client = reader.client
            for label, key in (("File", "files"), ("Line", "lexical")):
                actual = rows(client, h.g().n_with_label(label), ["record"])
                self.assertCountEqual([json.loads(r["record"]) for r in actual], expected[key])
            nodes = rows(client, h.g().n_with_label("Symbol"), ["$id", *NODE_FIELDS])
            names = {n.pop("$id"): n["id"] for n in nodes}
            self.assertCountEqual(nodes, expected["nodes"])
            traversal = h.g().e_where(h.SourcePredicate.has_key("$id"))
            edges = [dict(src=names[e["$from"]], dst=names[e["$to"]], kind=e["$label"],
                          path=e["path"], line=e["line"]) for e in rows(client, traversal, EDGE_FIELDS)]
            self.assertCountEqual(edges, expected["edges"])

    def assert_parity(self, snap, queries):
        build_index(snap, self.sqlite, ranking=parity.RANKING)
        with helix_reader(snap, self.helix) as reader, closing(readonly(self.sqlite)) as db:
            for query, symbol in queries:
                terms = parity.query_tokens(query)
                self.assertEqual(sql_hits(db, terms, symbol, parity.RANKING), reader.candidates(terms, symbol))
        for query, symbol in queries:
            for cap in (400, 2000):
                c = retrieve(snap, "C", query, symbol=symbol, index=self.sqlite, cap=cap)
                d = retrieve(snap, "D", query, symbol=symbol, index=self.helix, cap=cap)
                for field in ("content", "packet_sha256", "citations", "generation", "truncated", "ranking"):
                    self.assertEqual(c[field], d[field], (query, symbol, cap, field))
                self.assertEqual((d["used"], d["fallback"]), ("D", None))

    def test_golden_roundtrip_scope_and_read_only(self):
        build_helix(self.snap, self.helix)
        golden = json.loads((ROOT / "tests/fixtures/repository-context/cal7-v1.json").read_text())
        self.assert_native_facts(self.snap, golden)
        self.assert_parity(self.snap, [("weekday", None), ("missing", None), ("", "business_days")])
        h = sdk()
        with helix_reader(self.snap, self.helix) as opened:
            write = h.write_batch().var_as("bad", h.g().add_n("Forbidden"))
            with self.assertRaises(h.HelixError):
                opened.client.query(write.to_query_request())
        for change in (dict(owner="foreign"), dict(repository="other/repo"),
                       dict(sha=self.ids["fixed_sha"]), dict(paths=())):
            changed = open_snapshot(self.repo, replace(self.grant, **change))
            with self.assertRaisesRegex(ValueError, "generation"):
                retrieve(changed, "D", "weekday", index=self.helix)
            with self.assertRaisesRegex(ValueError, "generation"):
                build_helix(changed, self.helix)

    def test_native_index_and_query_metrics(self):
        from memory import metrics
        journal=self.base/"metrics.sqlite"
        metrics.initialize(journal)
        with patch.dict("os.environ",{metrics.ENV:str(journal)}):
            build_helix(self.snap,self.helix)
            output=retrieve(self.snap,"D","weekday",index=self.helix)
            data=metrics.report(journal,self.grant.owner,24)
        self.assertEqual(output["used"],"D")
        self.assertEqual(data["indexes"][0]["nodes"],len(export_graph(self.snap)["nodes"]))
        self.assertGreater(data["indexes"][0]["index_bytes"],0)
        lookup=next(row for row in data["operations"] if row["operation"]=="lookup")
        self.assertEqual((lookup["backend"],lookup["hits"],lookup["fallbacks"]),("helix",1,0))

    def test_superseded_generation_with_active_reader(self):
        build_helix(self.snap, self.helix)
        newer = open_snapshot(self.repo, replace(self.grant, sha=self.ids["fixed_sha"]))
        next_index = self.base / "next"
        with helix_reader(self.snap, self.helix) as active:
            before = active.candidates(["weekday"], None)
            build_helix(newer, next_index)
            self.assertEqual(active.candidates(["weekday"], None), before)
            self.assertIn("weekday() < 5", retrieve(newer, "D", "weekday", index=next_index)["content"])
            with self.assertRaisesRegex(ValueError, "generation"):
                retrieve(self.snap, "D", "weekday", index=next_index)

    def test_previous_sqlite_generation_and_ranking_identity(self):
        build_index(self.snap, self.sqlite)
        expected = retrieve(self.snap, "C", "weekday", index=self.sqlite)
        # Recreate the one-column generation metadata published by RC02.
        with closing(sqlite3.connect(self.sqlite)) as db:
            db.executescript("ALTER TABLE generation RENAME TO metadata;"
                             "CREATE TABLE generation AS SELECT identity FROM metadata; DROP TABLE metadata;")
        self.assertEqual(retrieve(self.snap, "C", "weekday", index=self.sqlite), expected)
        self.assertEqual(expected["ranking"], parity.LEGACY)
        with self.assertRaisesRegex(ValueError, "different ranking"):
            build_index(self.snap, self.sqlite, ranking=parity.RANKING)

    def test_flywheel_callback_graph(self):
        paths = ("AGENTS.md", "runtime/native-build/broker.py", "runtime/native-build/supervisor.py")
        grant = Grant("owner", "genesis-nexus/flywheel", git(ROOT, "rev-parse", "HEAD"), paths)
        snap = open_snapshot(ROOT, grant)
        build_helix(snap, self.helix)
        self.assert_native_facts(snap, export_graph(snap))
        self.assert_parity(snap, [("broker patch", "Supervisor.work"), ("broker", None), ("", "provider_patch")])
        packet = retrieve(snap, "D", "broker patch", symbol="Supervisor.work", index=self.helix)
        self.assertEqual([r["relation"] for r in packet["citations"][:4]],
                         ["invokes_field", "binds_parameter", "defaults_to", "default_definition"])

    def test_unicode_ties_multiple_witnesses_and_denied_paths(self):
        (self.repo / "code.py").write_text(
            "def one(): pass\ndef two():\n    one()\n    one()\n"
            + "# CAFÉ ＦＯＯ Straße snake_case\n" * 135, encoding="utf-8")
        (self.repo / "denied.txt").write_text("private_marker\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "parity fixture")
        grant = replace(self.grant, sha=git(self.repo, "rev-parse", "HEAD"), paths=("code.py",))
        snap = open_snapshot(self.repo, grant)
        build_helix(snap, self.helix)
        self.assert_native_facts(snap, export_graph(snap))
        self.assert_parity(snap, [("cafe\u0301 foo STRASSE snake_case", "two"), ("private_marker", None)])
        with helix_reader(snap, self.helix) as reader:
            self.assertEqual(reader.candidates(["private", "marker"], None), [])
            hits = reader.candidates(["strasse", "foo"], None)
            self.assertEqual(hits, [("code.py", n, "text") for n in range(5, 37)])

    def test_concurrent_builders_readers_and_restart(self):
        def build(_):
            build_helix(open_snapshot(self.repo, self.grant), self.helix)

        with ThreadPoolExecutor(2) as pool:
            list(pool.map(build, range(2)))
        barrier = Barrier(2)

        def read(_):
            with helix_reader(self.snap, self.helix) as reader:
                barrier.wait(timeout=15)
                return reader.candidates(["weekday"], None)

        with ThreadPoolExecutor(2) as pool:
            first, second = pool.map(read, range(2))
        self.assertTrue(first)
        self.assertEqual(first, second)
        profile = self.base / "profile.json"
        profile.write_text(canonical(dict(mirror=str(self.repo), grant=vars(self.grant))))
        cmd = [sys.executable, "-m", "benchmarks.repository_context.inspect", str(profile)]
        subprocess.run(cmd + ["index", str(self.helix), "--backend", "helix"], check=True, capture_output=True, timeout=30)
        restarted = json.loads(subprocess.check_output(cmd + ["query", "D", "weekday", "--database", str(self.helix)], timeout=30))
        self.assertEqual(restarted, retrieve(self.snap, "D", "weekday", index=self.helix))

    def test_interrupted_native_writer_retry(self):
        script = """
import os, sys
from benchmarks.repository_context import helix
from benchmarks.repository_context.snapshot import Grant, Snapshot
repo, sha, dest = sys.argv[1:]
grant = Grant('offline-fixture', 'fixture/calendar', sha, ('business_days.py',))
snap = Snapshot(repo, grant, owner=grant.owner, repository=grant.repository, sha=sha)
def interrupt(client, snapshot):
    helix.write_rows(client, [helix.sdk().g().add_n('Partial')])
    os._exit(73)
helix.ingest = interrupt
helix.build_helix(snap, dest)
"""
        child = subprocess.run([sys.executable, "-c", script, str(self.repo), self.grant.sha, str(self.helix)],
                               cwd=ROOT, timeout=30)
        self.assertEqual(child.returncode, 73)
        self.assertFalse(self.helix.exists())
        missing = retrieve(self.snap, "D", "weekday", index=self.helix)
        self.assertEqual((missing["used"], missing["fallback"]), ("B", "missing_index"))
        build_helix(self.snap, self.helix)
        self.assert_native_facts(self.snap, export_graph(self.snap))

    def test_fixture_requests_and_rescore(self):
        hashes = {}
        for mode in ("C", "D"):
            path = self.base / mode
            cli = [sys.executable, "-m", "benchmarks.repository_context"]
            summary = json.loads(subprocess.check_output(cli + ["fixture", str(path), "--mode", mode], cwd=ROOT))
            self.assertEqual(summary, json.loads(subprocess.check_output(cli + ["score", str(path)], cwd=ROOT)))
            self.assertEqual((summary["requests"], summary["verified_trials"], summary["ranking"]),
                             (4, 2, parity.RANKING))
            requests = [json.loads(line) for line in (path / "usage.jsonl").read_text().splitlines()]
            hashes[mode] = [r["payload_sha256"] for r in requests if r["kind"] == "request"]
            for line in (path / "retrieval.jsonl").read_text().splitlines():
                trace = json.loads(line)
                self.assertEqual(trace["used"], mode)
                self.assertNotIn("content", trace)
        self.assertEqual(hashes["C"], hashes["D"])

    def test_networked_host_rejected_before_opening_native_client(self):
        devices = "header\nheader\nlo: 0\neth0: 0\n"
        with patch("pathlib.Path.read_text", return_value=devices):
            with self.assertRaisesRegex(HelixUnavailable, "loopback"):
                build_helix(self.snap, self.helix)
        self.assertFalse(self.helix.exists())

    def test_unavailable_arm_has_no_measurements(self):
        path = self.base / "missing"
        with patch("benchmarks.repository_context.__main__.build_helix", side_effect=HelixUnavailable("no wheels")):
            run_fixture(path, "D")
        summary = report(path)
        self.assertEqual((summary["status"], summary["reason"]), ("unavailable", "no wheels"))
        self.assertNotIn("total_tokens_per_verified", summary)
        self.assertEqual((path / "usage.jsonl").read_bytes(), b"")


if __name__ == "__main__":
    unittest.main()
