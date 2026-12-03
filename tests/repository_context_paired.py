"""RC04 scorecard and four-engine offline integration checks."""

import os
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from benchmarks.repository_context import paired
from benchmarks.repository_context.meter import read_events
from benchmarks.repository_context.paired_score import (
    bootstrap,
    evidence,
    savings,
    scorecard,
)
from benchmarks.repository_context.snapshot import digest


class Scores(unittest.TestCase):
    def test_top_five_requires_complete_span(self):
        span = [("a", 4, 5)]
        cited = {"path": "a", "start": 4, "end": 5}
        wrong = dict(cited, end=4)
        self.assertEqual(evidence([wrong] * 5 + [cited], span), 0)
        self.assertEqual(evidence([cited, cited], span + [("b", 1, 2)]), 0.5)
        self.assertIsNone(savings(3, 0))
        self.assertIsNone(bootstrap([15], 19))
        self.assertEqual(bootstrap([1, 4, 12], 19), bootstrap([1, 4, 12], 19))

    def test_frozen_grants_exclude_key_and_queries_share_hints(self):
        suite = paired.read(paired.SUITE)
        self.assertEqual(digest(paired.read(paired.KEY)), suite["answer_key_digest"])
        queries = suite["queries"]
        self.assertEqual(len({q["id"] for q in queries}), len(queries))
        for q in queries:
            if q["symbol"]:
                self.assertIn(q["symbol"], q["text"].split())
        for corpus in suite["corpora"].values():
            self.assertNotIn(str(paired.KEY.relative_to(ROOT)), corpus["paths"])
            self.assertFalse(any("known-fix.patch" in p or "regression.patch" in p for p in corpus["paths"]))


class PairedRun(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.directory = Path(cls.temp.name) / "run"
        cache = os.environ.get("FLYWHEEL_TEST_TOKENIZER_CACHE")
        cls.card = paired.run(cls.directory, quick=True, seed=23, cache=Path(cache) if cache else None)
        cls.manifest = paired.read(cls.directory / "manifest.json")
        cls.events = read_events(cls.directory / "observations.jsonl")

    def test_all_four_modes_cold_and_concurrent(self):
        self.assertEqual(self.card, paired.rescore(self.directory))
        self.assertEqual(self.manifest["warm_samples"], 4)
        self.assertEqual(len(self.manifest["fixture_order"]), 4)
        for mode in paired.MODES:
            self.assertEqual(self.card["arms"][mode]["measured_queries"], 6)
            for row in self.card["queries"][mode].values():
                self.assertEqual(row["status"], "ok")
                self.assertEqual(row["fallback_cold_runs"], 0)
                for readers in ("1", "4"):
                    self.assertEqual(row["warm"][readers]["n"], 4)
            for corpus in self.manifest["suite"]["corpora"]:
                stats = self.card["workloads"][f"{mode}/{corpus}"]
                self.assertEqual(stats["index_bytes"] > 0, mode in ("C", "D"))
                self.assertEqual(stats["refresh_ms"] > 0, mode in ("C", "D"))
        self.assertTrue(all("content" not in r for r in self.events))
        for q in self.card["queries"]["D"]:
            self.assertEqual(
                self.card["queries"]["C"][q]["packet_sha256"], self.card["queries"]["D"][q]["packet_sha256"]
            )

    def test_all_fixture_attempts_contribute(self):
        for row in self.card["fixture"].values():
            self.assertEqual((row["assigned_trials"], row["verified_trials"], row["requests"]), (3, 2, 4))
            if self.manifest["tokenizer"]:
                self.assertGreater(row["local_content_tokens"], sum(row["solved"].values()))
                self.assertEqual(row["local_tokens_per_verified"], row["local_content_tokens"] / 2)
        self.assertTrue(all(p["production_token_savings_pct"] is None for p in self.card["comparisons"]))

    def test_missing_batch_and_packet_divergence(self):
        fixture = self.card["fixture"]
        keys = paired.read(paired.KEY)
        events = deepcopy(self.events)
        d = next(e for e in events if e["phase"] == "cold" and e["mode"] == "D")
        original = d["packet_sha256"]
        d["packet_sha256"] = "invalid"
        with self.assertRaisesRegex(ValueError, "parity"):
            scorecard(self.manifest, events, keys, fixture, paired.MODES)
        d["packet_sha256"] = original
        d["status"] = "timeout"
        card = scorecard(self.manifest, events, keys, fixture, paired.MODES)
        row = card["queries"]["D"][d["query"]]
        self.assertEqual(row, {"status": "timeout"})
        self.assertEqual(card["workloads"]["D/" + d["corpus"]]["timeout_batches"], 1)
        pairs = [p for p in card["comparisons"] if p["candidate"] == "D"]
        self.assertTrue(all(p["median_packet_token_savings_pct"] is None for p in pairs))


if __name__ == "__main__":
    unittest.main()
