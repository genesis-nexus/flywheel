"""Offline replay tests plus an opt-in live PostgreSQL/pgvector round trip."""

from copy import deepcopy
from dataclasses import asdict
from importlib.util import find_spec
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from evolve import retrieval, retrieval_export
from evolve.workspace import engine_for
from memory.ranking import Policy, load_policy, pack
from runner.sessions import SCHEMA, evidence_id

EXAMPLE = ROOT / "examples/evolve/retrieval"


class RankingTests(unittest.TestCase):
    def test_default_rrf_reserves_warm_slots_and_never_mutates_input(self):
        notes = [dict(id=i, text="例" * 400, source_run="old") for i in range(1, 9)]
        original = deepcopy(notes)
        args = ("query", [1, 2, 3, 4, 5], [2, 1, 3, 4], [7, 8], notes)
        result, clipped = pack(*args)
        self.assertEqual([n["id"] for n in result], [2, 1, 3, 7])
        self.assertEqual(sum(len(n["text"].encode()) for n in result), 2400)
        self.assertTrue(clipped)
        self.assertEqual(notes, original)
        self.assertEqual(pack(*args), (result, clipped))

    def test_distinct_strategies_and_weight_bounds(self):
        notes = [dict(id=1, text="check " + "a" * 500), dict(id=2, text="z.py"),
                 dict(id=3, text="lease during slow retries")]
        args = ("z.py lease during retries", [1, 2, 3], [], [], notes)
        for mode, expected in (("reserve", 1), ("paths", 2), ("compact", 2), ("diverse", 3)):
            self.assertEqual(pack(*args, Policy(strategy=mode))[0][0]["id"], expected)
        for bad in (dict(k=0), dict(semantic=True), dict(lexical=5), dict(warm_after=6), dict(strategy="exec")):
            with self.assertRaises(ValueError):
                Policy(**bad)

    def test_separator_bytes_cannot_hide_the_credited_label(self):
        notes = [dict(id=i, text="a" * 600) for i in range(3)]
        notes.append(dict(id=3, text="b" * 595 + " x.py"))
        row = dict(query="x", lexical=list(range(4)), semantic=[], warm=[], targets=["x.py"],
                   useful={3}, notes=notes)
        scores, messages = retrieval._evaluate(Policy(), [row], 1000)
        self.assertEqual(len(messages[0].encode()), 2400)
        self.assertNotIn("x.py", messages[0])
        self.assertEqual(scores["recall"], 0)

    def test_only_actual_visible_text_earns_recall(self):
        self.assertFalse(retrieval._matches("src/x.py or x.py.bak", ["x.py"]))
        self.assertTrue(retrieval._matches("Change x.py.", ["x.py"]))
        row = dict(query="x", lexical=[1], semantic=[], warm=[], targets=["x.py"], useful={1},
                   notes=[dict(id=1, text="例" * 200 + " x.py")])
        self.assertEqual(retrieval._evaluate(Policy(), [row], 1000)[0]["recall"], 0)
        for bad in ([dict(id=1, text="x.py")], [dict(id=1, text="例")] * 2, [dict(id=2, text="x.py")]):
            with patch.object(retrieval, "pack", return_value=(bad, False)), self.assertRaises(ValueError):
                retrieval._evaluate(Policy(), [row], 1000)
        with patch.object(retrieval, "perf_counter", side_effect=[0, 0.5]), self.assertRaisesRegex(ValueError, "latency"):
            retrieval._evaluate(Policy(), [row], 50)
        with patch.object(retrieval, "pack", side_effect=[([], False), ([{}], False)]), self.assertRaises(ValueError):
            retrieval._evaluate(Policy(), [row], 50)


class ReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ctx = SimpleNamespace(resolve=lambda name: self.root / name, checkpoint=lambda: None)
        self.config = json.loads((EXAMPLE / "step.json").read_text())
        self.snapshot = json.loads((EXAMPLE / "replay.json").read_text())
        self.bank = [dict(id=row["task_id"], split="heldout") for row in self.snapshot["rows"][-2:]]

    def bigger(self, tasks=24):
        """A snapshot large enough to decide: a quarter of its rows are held out."""
        base = self.snapshot["rows"][-1]
        rows = []
        for index in range(tasks):
            row = deepcopy(base)
            row.update(id=f"example-{index}", at=1000 + 100 * index,
                       finished=1000 + 100 * index, task_id=f"task-{index}")
            rows.append(row)
        self.snapshot["rows"] = rows
        self.bank = [dict(id=f"task-{index}", split="heldout") for index in range(18, 24)]
        return self.bank

    def evaluate(self, **kw):
        (self.root / "replay.json").write_text(json.dumps(self.snapshot))
        (self.root / "bank.json").write_text(json.dumps(self.bank))
        return retrieval.run(dict(self.config, **kw), self.ctx)

    def test_time_split_proxy_experiment_cannot_promote(self):
        report = self.evaluate()
        self.assertFalse(report["passed"])
        self.assertIsNone(report["winner"])
        scores = report["metrics"]
        self.assertEqual((scores["train"], scores["heldout"]), (4, 2))
        self.assertEqual(scores["relative_gain"], 1.0)
        self.assertEqual(scores["tuned_heldout"]["recall"], 0.5)
        self.assertEqual(scores["evolved_heldout"]["recall"], 1.0)
        self.assertEqual(scores["candidates"], 12)
        self.assertEqual(scores["leader"]["strategy"], "paths")
        self.assertIn("Proxy", report["reason"])

    def test_bad_replay_and_source_leakage_refused(self):
        for kind in ("self", "future", "duplicate", "foreign", "no_time_split", "task", "no_positives"):
            data = deepcopy(self.snapshot)
            first, second = data["rows"][:2]
            if kind == "self":
                first["notes"][0]["source_run"] = first["id"]
            if kind == "future":
                first["notes"][0]["seen"] = first["at"]
            if kind == "duplicate":
                first["id"] = second["id"]
            if kind == "foreign":
                first["warm"] = [123456]
            if kind == "task":
                first["task_id"] = second["task_id"]
            if kind == "no_time_split":
                for row in data["rows"]:
                    row["at"] = 1000
            if kind == "no_positives":
                for row in data["rows"]:
                    row["targets"] = ["never-matches"]
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                retrieval.split(data)

    def test_training_feedback_never_contains_later_runs_or_labels(self):
        requests = []

        def propose(kind, payload):
            self.assertEqual(kind, "retrieval_proposal")
            requests.append(payload)
            return dict(policy={"strategy": "paths"} if len(requests) == 1 else {"lexical": 99})

        self.ctx.model = propose
        programs = {}
        db = SimpleNamespace(programs=programs, add=lambda p, iteration: programs.update({p.id: p}),
                             sample=lambda **kw: (programs["0"], [programs["1"]]))
        with patch.object(retrieval, "_population", return_value=(SimpleNamespace(Program=SimpleNamespace), db)):
            result = self.evaluate(model_proposals=True)
        self.assertEqual(len(requests), 6)
        self.assertEqual(len(programs), 7)
        self.assertNotIn("intake/store.py", json.dumps(requests))
        self.assertNotIn("task-5", json.dumps(requests))
        self.assertEqual(sum("rejected" in r for r in result["metrics"]["attempts"]), 5)

    @unittest.skipUnless(find_spec("openevolve"), "requires the OpenEvolve extra")
    def test_real_openevolve_population_with_local_policy_responses(self):
        def propose(kind, payload):
            self.assertIn("warm_after", payload["parent"])
            return dict(policy=dict(strategy="paths"))
        self.ctx.model = propose
        result = self.evaluate(model_proposals=True)
        self.assertEqual(result["metrics"]["leader"]["strategy"], "paths")

    def test_overlapping_run_cannot_train_on_future_outcomes(self):
        self.snapshot["rows"][3]["finished"] = 500
        train, test = retrieval.split(self.snapshot)
        self.assertEqual(len(train), 3)
        self.assertEqual(len(test), 2)

    def test_no_reselection_or_agent_spend_after_failed_holdout(self):
        for row in self.snapshot["rows"][-2:]:
            row["query"] = "unrelated"
        result = self.evaluate(bank="bank.json")
        self.assertFalse(result["passed"])
        self.assertNotIn("agent", result["metrics"])
        self.assertIn("10%", result["reason"])

    def test_paired_crossover_uses_sealed_tasks_and_writes_a_scoped_policy(self):
        calls = []

        def attempt(ctx, task, prefix):
            self.assertEqual(task["split"], "heldout")
            self.assertNotIn("task-", prefix)
            is_candidate = "verify boundaries" in prefix
            calls.append(is_candidate)
            return dict(passed=is_candidate, tokens=120, trace="private")

        # The example snapshot splits into two held-out tasks, and two decided tasks cannot
        # reach 0.05 on a sign test, so a perfect 2-0 sweep now fails closed. Six held-out
        # tasks is what makes this path pass again; that is a bank job (the plan's stage 0),
        # not a rule change. What this test still proves is the sealed-task handling and that
        # a small but perfect sample is not enough.
        with patch.dict(sys.modules, {"evolve.rollout": SimpleNamespace(rollout=attempt)}):
            result = self.evaluate(bank="bank.json")
            self.assertEqual(calls, [False, True, True, False, True, False, False, True])
            self.assertFalse(result["passed"])
            self.assertNotIn("private", json.dumps(result))
            self.assertEqual(result["metrics"]["agent"]["tasks"], 2)
            self.assertFalse(result["metrics"]["agent"]["significant"])
            self.assertFalse(result["metrics"]["agent"]["passed"])
            self.assertIn("sign test was not met", result["reason"])
            self.assertIn("decided tasks", result["reason"])
            self.assertFalse((self.root / "winner.json").exists())
            self.bank[0]["split"] = "train"
            with self.assertRaisesRegex(ValueError, "sealed"):
                self.evaluate(bank="bank.json")

    @unittest.skipUnless(os.getenv("FLYWHEEL_RETRIEVAL_TEST_IMAGE"), "requires a pinned Python Docker image")
    def test_run_step_with_metered_fixture_and_actual_hidden_verifier(self):
        from evolve.workflow import run_step
        repo = self.root / "repo"
        repo.mkdir()
        def git(*args):
            return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()
        git("init", "--quiet", "--template=")
        for index, task in enumerate(self.bank):
            source, test = f"rule{index}.py", f"check{index}.py"
            fixed = "def accepts(n): return n >= 0"
            verifier = f"from rule{index} import accepts\nassert accepts(0) and not accepts(-1)"
            (repo / source).write_text(fixed)
            (repo / test).write_text(verifier)
            git("add", source, test)
            git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
                "commit", "-qm", "Test regression")
            task.update(revision=git("rev-parse", "HEAD"), summary="Include zero", command=["python3", test],
                        buggy_files={source: fixed.replace(">=", ">")}, fixed_files={source: fixed},
                        test_files={test: verifier})

        def complete(messages):
            request = json.loads(messages[-1]["content"])
            self.assertNotIn("test_files", request)
            op = ">=" if "verify boundaries" in request["guidance"] else "<"
            return json.dumps(dict(edits=[dict(file=next(iter(request["files"])), before=">", after=op)])), 30, 10

        step = self.root / "step.json"
        step.write_text(json.dumps(dict(self.config, bank="bank.json")))
        (self.root / "replay.json").write_text(json.dumps(self.snapshot))
        (self.root / "bank.json").write_text(json.dumps(self.bank))
        output = self.root / "out"
        image = os.environ["FLYWHEEL_RETRIEVAL_TEST_IMAGE"]
        engine = engine_for(image, run=True)
        if engine is None:
            self.skipTest(f"no container engine can inspect {image}; set FLYWHEEL_EVOLVE_ENGINE or make the image visible to docker or podman")
        report = run_step(step, repo=repo, ref="HEAD", output=output, seats=SimpleNamespace(complete=complete),
                          image=image, engine=engine)
        # The example snapshot splits into two held-out tasks, and two decided tasks cannot
        # reach 0.05 on a sign test, so the run now fails closed at the confirmation. What
        # this test proves is the container path itself: eight real replays through the
        # engine, the tokens they measured, the agent's wins, and the instrument recorded.
        self.assertFalse(report["passed"], report)
        self.assertIn("sign test was not met", report["reason"])
        self.assertEqual(report["usage"]["sandbox_runs"], 8)
        self.assertEqual(report["usage"]["tokens"], 320)
        self.assertEqual(report["metrics"]["agent"]["wins"], 4)
        self.assertEqual(report["instrument"]["engine"], engine)
        self.assertIn(report["instrument"]["cpu_control"], ("cpuset", "cpus", "none"))
        self.assertFalse((output / "policy.json").exists())

    def test_efficiency_requires_a_significant_sample_and_accepts_one(self):
        # Six held-out tasks decide, so this test can accept again. The example snapshot has
        # two, which cannot reach 0.05 and is covered by the fail-closed cases above.
        self.bigger()
        for solved, accept in ((True, True), (False, False)):
            arms, control = [], []
            # The control arm's prompt is the first one _confirm issues (row 0, repeat 0 is
            # the control), and the two arms carry distinct prompts. Classifying by prompt
            # means a reordered loop shows up as a wrong count instead of passing silently.
            def attempt(ctx, task, prefix, solved=solved):
                if not control:
                    control.append(prefix)
                tuned = prefix == control[0]
                arms.append(tuned)
                return dict(passed=solved and not tuned, tokens=100 if tuned else 90)
            with patch.dict(sys.modules, {"evolve.rollout": SimpleNamespace(rollout=attempt)}):
                self.assertEqual(self.evaluate(bank="bank.json")["passed"], accept)
            self.assertEqual((arms.count(True), arms.count(False)), (12, 12))

    def test_an_even_split_cannot_confirm_however_many_tokens_it_saves(self):
        # The token branch only matters once a comparison is significant. An even split cannot
        # reach 0.05, so a cheaper candidate still fails closed.
        self.bigger()

        control = []

        def attempt(ctx, task, prefix):
            if not control:
                control.append(prefix)
            tuned = prefix == control[0]
            # Half the tasks to each arm: three decided each way, which cannot reach 0.05.
            return dict(passed=(int(task["id"].split("-")[1]) % 2 == 0) == tuned,
                        tokens=100 if tuned else 1)
        with patch.dict(sys.modules, {"evolve.rollout": SimpleNamespace(rollout=attempt)}):
            report = self.evaluate(bank="bank.json")
        self.assertFalse(report["passed"])
        self.assertIn("sign test was not met", report["reason"])
        agent = report["metrics"]["agent"]
        # wins and losses count pairs; decided counts tasks, three up and three down.
        self.assertEqual((agent["wins"], agent["losses"]), (6, 6))
        self.assertEqual(agent["decided"], 6)
        self.assertFalse(agent["significant"])


class AgentGate(unittest.TestCase):
    """The paired agent confirmation: six decided tasks is the first sample that can pass."""

    def confirm(self, decided):
        bank = [dict(id=f"task-{index}", split="heldout") for index in range(decided)]
        heldout = [dict(task_id=f"task-{index}") for index in range(decided)]

        def attempt(ctx, task, prefix):
            return dict(passed=prefix == "evolved", tokens=100)

        with patch.dict(sys.modules, {"evolve.rollout": SimpleNamespace(rollout=attempt)}):
            return retrieval._confirm(SimpleNamespace(checkpoint=lambda: None), bank, heldout,
                                      ["tuned"] * decided, ["evolved"] * decided, 1)

    def test_six_decided_tasks_can_pass(self):
        row = self.confirm(6)
        self.assertEqual(row["decided"], 6)
        self.assertAlmostEqual(row["exact_sign_p"], 2 / 64)
        self.assertTrue(row["significant"])
        self.assertTrue(row["passed"])

    def test_five_decided_tasks_fail_closed_at_the_boundary(self):
        row = self.confirm(5)
        self.assertEqual(row["decided"], 5)
        self.assertGreater(row["exact_sign_p"], retrieval.SIGN_LEVEL)
        self.assertFalse(row["significant"])
        self.assertFalse(row["passed"])


class ExportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "hub.sqlite"
        self.hub = sqlite3.connect(self.path)
        self.addCleanup(self.hub.close)
        self.hub.row_factory = sqlite3.Row
        self.hub.executescript((ROOT / "db/schema.sql").read_text() + SCHEMA)

    def add_run(self, rid, start, end, *, corrected=False, owner="alice"):
        flow = json.loads((ROOT / "templates/delivery.json").read_text())
        flow["memory"] = True
        flow["steps"][0]["adapter"] = "hermes-coding"
        grades = [dict(step=1, attempt=1, misses=["Missing term: evidence"]),
                  dict(step=1, attempt=2, misses=[])] if corrected else []
        snap = dict(id=rid, owner=owner, template_id="demo", brief="verify accepted lessons", workflow=flow,
                    events=[{"at": start}, {"at": end}], grades=grades)
        self.hub.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?)",
                         (rid, owner, "bob", "local", "completed", start, 0, json.dumps(snap)))
        self.hub.commit()

    def test_signed_patch_and_fail_then_pass_labels(self):
        self.add_run("a", 10, 20, corrected=True)
        self.add_run("b", 30, 40, owner="other")
        for index, candidate in enumerate((
                dict(passed=False, check_name="verify.py", patch="diff --git a/bad.py b/bad.py"),
                dict(passed=True, patch="diff --git a/x.py b/x.py")), 1):
            self.hub.execute("INSERT INTO coding_attempts VALUES (?,?,?,?,?,?)",
                             ("a", index, "lease", "review", json.dumps(candidate), "hash"))
        self.hub.execute("INSERT INTO coding_signoffs VALUES ('a',2,0,?,'bob')", (evidence_id(candidate),))
        runs = retrieval_export.history(self.hub, "alice", "demo", 0)
        self.assertEqual(list(runs), ["a"])
        self.assertEqual(runs["a"]["targets"], ["Missing term: evidence", "verify.py", "x.py"])
        self.assertNotIn("x.py", runs["a"]["query"])
        self.hub.execute("UPDATE coding_signoffs SET evidence_id='stale'")
        self.assertEqual(retrieval_export.history(self.hub, "alice", "demo", 0)["a"]["targets"],
                         ["Missing term: evidence"])

    @unittest.skipUnless(os.getenv("FLYWHEEL_RETRIEVAL_TEST_DSN"), "requires a disposable pgvector database")
    def test_pgvector_freeze_scope_as_of_time_and_live_policy(self):
        from memory.store import Memory
        self.add_run("source", 1, 2)
        self.add_run("slow", 2, 15)
        self.add_run("early", 10, 12, corrected=True)
        self.add_run("late", 20, 22, corrected=True)
        space = secrets.token_hex(10)
        encoder = SimpleNamespace(space="demo", vector=lambda _: "[1,0,0]")
        memory = Memory(self.path, os.environ["FLYWHEEL_RETRIEVAL_TEST_DSN"], space, encoder)
        memory.migrate()
        with memory.pg() as db:
            for rid, at, owner, note in (("source", 2, "alice", "Missing term: evidence"),
                                          ("slow", 3, "alice", "verify accepted lessons"),
                                          ("source", 1, "mallory", "other tenant")):
                memory.observe(db, dict(owner=owner, workflow="demo", step=0, note=note, run_id=rid, attempt=1,
                                        gate=2 if owner == "alice" else 3, kind="approval_note", occurred=at))
        while memory.index_one():
            pass
        vectors = dict(model_space="demo", queries={"early": [1, 0, 0], "late": [1, 0, 0]})
        snapshot = retrieval_export.freeze(memory, "alice", "demo", 0, vectors=vectors)
        self.assertEqual(snapshot, retrieval_export.freeze(memory, "alice", "demo", 0, embed_queries=True))
        train, test = retrieval.split(snapshot)
        self.assertEqual(len(train[0]["semantic"]), 1)
        self.assertEqual(len(test[0]["semantic"]), 2)
        self.assertNotIn("other tenant", json.dumps(snapshot))
        self.assertEqual(len(train[0]["notes"]), 1)
        policy = self.path.with_suffix(".json")
        policy.write_text(json.dumps(dict(version=1, scope=snapshot["scope"], policy=asdict(Policy(strategy="compact")))))
        with patch.dict(os.environ, FLYWHEEL_MEMORY_RANKER=str(policy)):
            installed = Memory(self.path, memory.dsn, space, encoder)
        scope = tuple(snapshot["scope"])
        row = test[0]
        actual = installed.retrieve((scope, row["query"]))
        expected, _ = pack(row["query"], row["lexical"], row["semantic"], row["warm"], row["notes"], installed.policy)
        self.assertEqual([r["id"] for r in actual], [r["id"] for r in expected])
        self.assertFalse(installed.retrieve(((space, "nobody", "demo", 0), row["query"])))


if __name__ == "__main__":
    unittest.main()
