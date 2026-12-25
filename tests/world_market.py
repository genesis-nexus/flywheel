"""Contract checks for the supplied market; run with python3 tests/world_market.py."""

import ast
from collections import deque
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ROOT / "evolve" / "targets"
WORLD_PATH = TARGETS / "world.py"
POLICY_PATH = TARGETS / "world_policy.py"
WORLD_SHA256 = "16443e45b726a4d96bf40fe33a2a437426a5debc7963262bd95fa1bc38f1e55e"

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(TARGETS))
from evolve.spec import BLOCK_END, BLOCK_START, _region_spans
import world
import world_policy


class WorldMarketTests(unittest.TestCase):
    def test_01_world_bytes_are_pinned(self):
        self.assertEqual(hashlib.sha256(WORLD_PATH.read_bytes()).hexdigest(), WORLD_SHA256)

    def test_02_run_is_deterministic_and_replayable(self):
        seed = 3
        expected = json.dumps(world.run(seed), sort_keys=True)
        self.assertEqual(json.dumps(world.run(seed), sort_keys=True), expected)
        log = deque()

        def record(v):
            decision = world.rules(v)
            log.append((v["week"], v["firm"], decision.copy()))
            return decision

        recorded = world.run(seed, decide=record)
        self.assertEqual(len(log), 208)
        self.assertEqual(json.dumps(recorded, sort_keys=True), expected)

        def replay(v):
            self.assertTrue(log, "replay requested more decisions than were recorded")
            week, firm, decision = log.popleft()
            self.assertEqual((v["week"], v["firm"]), (week, firm))
            return decision

        replayed = world.run(seed, decide=replay)
        self.assertFalse(log, "replay left unused decisions in the log")
        self.assertEqual(json.dumps(replayed, sort_keys=True), expected)

    def test_03_all_live_firms_decide_before_any_apply(self):
        seen = {}
        with patch.object(world, "apply", wraps=world.apply) as apply:
            def decide(v):
                apply.assert_not_called()
                self.assertNotIn(v["firm"], seen)
                seen[v["firm"]] = v
                return {"hire_senior": 1, "hire_junior": 0, "price": 1.1, "memo": ""}

            result = world.run(3, weeks=4, firms=8, decide=decide)

        live = {f["id"]: f for f in result["firms"] if f["alive"]}
        self.assertGreater(len(live), 1)
        self.assertEqual(set(seen), set(live))
        self.assertEqual(apply.call_count, len(live))
        for ident, v in seen.items():
            with self.subTest(firm=ident):
                self.assertEqual(v["week"], 4)
                self.assertEqual(v["price"], 1.0)
                self.assertEqual({r["firm"]: r["price"] for r in v["rivals"]},
                                 dict.fromkeys(live.keys() - {ident}, 1.0))
                self.assertEqual(live[ident]["price"], 1.1)

    def test_04_history_rows_are_copies(self):
        genes = {"pricing": "fixed", "autonomy": 1, "review": 2, "junior": 0.25, "bench": 0.1}
        firm = world.new_firm(0, genes)
        world.apply(firm, {"hire_senior": 0, "hire_junior": 0, "price": 1.0, "memo": "hold"}, 3)
        original = firm["history"][0].copy()
        snapshot = world.view(firm, [firm], 7, "base", [])
        self.assertEqual(snapshot["history"], [original])
        snapshot["history"][0]["memo"] = "rewritten"
        self.assertEqual(firm["history"], [original])

    def test_05_region_wraps_only_decide_body(self):
        source = POLICY_PATH.read_text(encoding="utf-8")
        spans = _region_spans(source.splitlines())
        self.assertEqual(len(spans), 1)
        (start, end), = spans
        decisions = [node for node in ast.parse(source).body
                     if isinstance(node, ast.FunctionDef) and node.name == "decide"]
        self.assertEqual(len(decisions), 1)
        body = decisions[0].body
        self.assertEqual(start + 1, body[0].lineno - 1)
        self.assertEqual(end + 1, body[-1].end_lineno + 1)
        world_source = WORLD_PATH.read_text(encoding="utf-8")
        self.assertNotIn(BLOCK_START, world_source)
        self.assertNotIn(BLOCK_END, world_source)

    def test_06_seed_policy_matches_rules(self):
        v = {
            "week": 8,
            "firm": 0,
            "genes": {"pricing": "fixed", "autonomy": 1, "review": 2, "junior": 0.25, "bench": 0.1},
            "cash": 140.0,
            "senior": 8,
            "junior": 2,
            "price": 1.1,
            "reputation": 0.95,
            "backlog": 45.0,
            "rework": 1.0,
            "capacity": 10.0,
            "history": [{"week": 4, "cash": 130.0, "price": 1.1,
                         "hire_senior": 0, "hire_junior": 0, "memo": "hold"}],
            "events": [None, "outage", None, None],
            "rivals": [{"firm": 1, "price": 1.0, "reputation": 1.05}],
        }
        self.assertEqual(world_policy.decide(v), world.rules(v))

    def test_07_seed_policy_reproduces_full_runs(self):
        for seed in (1, 2, 3):
            self.assertEqual(json.dumps(world.run(seed, decide=world_policy.decide), sort_keys=True),
                             json.dumps(world.run(seed), sort_keys=True))

    def test_08_shipped_gate_blocks_policies_that_could_reach_the_scorer(self):
        spec = json.loads((ROOT / "evolve/specs/world.json").read_text(encoding="utf-8"))
        policy = (ROOT / spec["program"]).read_text(encoding="utf-8")

        def passes(extra, signature="decide(v)"):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / spec["program"]
                path.parent.mkdir(parents=True)
                path.write_text(policy.replace("decide(v)", signature) + extra, encoding="utf-8")
                return subprocess.run(
                    [sys.executable, *spec["gate"]["command"][1:]], cwd=directory, capture_output=True,
                ).returncode == 0

        for extra in ("", "\nimport math\nROOT = math.sqrt(2)\n", "\nZEROS = [0 for _ in range(3)]\n",
                      "\nNOTE = 'EVOLVE-BLOCK-START'\n"):
            self.assertTrue(passes(extra), extra)
        for extra in ("import os", "import world", "import math, os", "from random import _os", "from . import x",
                      "().__class__", "__import__('os')", "open('/out/score.json')", "getattr(1, 'real')",
                      "# EVOLVE-BLOCK-START\n# EVOLVE-BLOCK-END"):
            self.assertFalse(passes(f"\n{extra}\n"), extra)
        for signature in ("decide()", "decide(v, w)", "decide(v, *, x=1)", "decide(v, *rest)", "decide(v, **kw)"):
            self.assertFalse(passes("", signature), signature)


if __name__ == "__main__":
    unittest.main()
