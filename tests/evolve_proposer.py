"""Offline checks for the desktop seats and OpenEvolve adapter."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from evolve import log, proposer
from evolve.engine import Engine, Proposal, editable
from evolve.evaluator import Evaluation
from evolve.proposer import ProposalError, Proposer, Seats, SeatsUnavailable
from evolve.spec import Evaluator, Gate, Spec
from runner.account_pool import Pool

MESSAGES = [{"role": "user", "content": "mutate"}]
START = "# EVOLVE-BLOCK-START\n"
END = "# EVOLVE-BLOCK-END\n"
PREFIX = "# Seed header\n" + START
SUFFIX = END + "# Seed footer\n"
PARENT, MUTATION = "value = 'café'\n", "value = 42\n"
USAGE = {"prompt_tokens": 1200, "completion_tokens": 300}


def answer(text="ok", usage=USAGE):
    return 200, json.dumps({"choices": [{"message": {"content": text}}], "usage": usage})


class OfflineTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)


class SeatsTests(OfflineTest):
    def setUp(self):
        super().setUp()
        self.pool = Pool(["a", "b"], path=self.root / "pool.json", clock=lambda: 1000)

    def seats(self, post):
        return Seats(["a", "b"], "profile-model", post=post, pool=self.pool, lease="evolve", max_wait=0)

    def test_payload_usage_and_release(self):
        def post(account, payload):
            self.assertEqual(account, "a")
            self.assertEqual(payload, {"model": "profile-model", "messages": MESSAGES})
            self.assertEqual(self.pool.get(account)["lease"]["id"], "evolve")
            return answer()

        self.assertEqual(self.seats(post).complete(MESSAGES), ("ok", 1200, 300))
        self.assertIsNone(self.pool.get("a")["lease"])
        self.assertEqual(self.pool.acquire("another"), "b")

    def test_a_named_effort_travels_on_every_completion_and_an_unset_one_changes_nothing(self):
        seen = []

        def post(account, payload):
            seen.append(payload)
            return answer()

        quiet = Seats(["a", "b"], "profile-model", post=post, pool=self.pool, lease="evolve", max_wait=0)
        quiet.complete(MESSAGES)
        self.assertEqual(seen[0], {"model": "profile-model", "messages": MESSAGES})
        loud = Seats(["a", "b"], "profile-model", post=post, pool=self.pool, lease="evolve", max_wait=0,
                     reasoning_effort="high")
        loud.complete(MESSAGES)
        self.assertEqual(seen[1], {"model": "profile-model", "messages": MESSAGES, "reasoning_effort": "high"})

    def test_usage_aliases(self):
        post = lambda *_: answer(usage={"input_tokens": 1200, "output_tokens": 300})
        self.assertEqual(self.seats(post).complete(MESSAGES), ("ok", 1200, 300))

    def test_retry(self):
        for status in (502, 599, 429, 401, 403):
            with self.subTest(status=status):
                calls = []

                def post(account, payload):
                    calls.append((account, payload))
                    if len(calls) == 1:
                        return status, '{"error": {"retry_after_seconds": 175}}'
                    return answer()

                self.assertEqual(self.seats(post).complete(MESSAGES), ("ok", 1200, 300))
                (first, payload), (second, retried) = calls
                self.assertNotEqual(first, second)
                self.assertEqual(payload, retried)
                state = self.pool.get(first)
                self.assertEqual(state["needs_login"], status in (401, 403))
                if not state["needs_login"]:
                    self.assertEqual(state["until"], 1175)
                self.assertIsNone(state["lease"])
                self.pool.clear(first)

    def test_unavailable(self):
        for account in self.pool.names:
            self.pool.acquire(account)
        with self.assertRaises(SeatsUnavailable) as caught:
            self.seats(lambda *_: self.fail("unexpected POST")).complete(MESSAGES)
        self.assertEqual(caught.exception.summary, self.pool.summary())
        self.assertIn("busy", caught.exception.summary)


class FakeDatabase:
    def __init__(self, config):
        self.programs = {}
        self.saves = []

    def add(self, program, iteration):
        assert program.id == str(iteration)
        self.programs[program.id] = program

    def sample(self, num_inspirations):
        assert num_inspirations == 1
        parent = self.programs["1"]
        return parent, [self.programs.get("2", parent)]

    def save(self, path):
        self.saves.append(len(self.programs))
        Path(path).write_text(json.dumps([p.to_dict() for p in self.programs.values()]))

    def load(self, path):
        for program in json.loads(Path(path).read_text()):
            self.programs[program["id"]] = proposer._PopulationProgram(**program)


class FakeSampler:
    def __init__(self, config):
        self.config = config

    def build_prompt(self, **fields):
        self.fields = fields
        return {"system": "mutate program", "user": fields["current_program"]}


def parse_full_rewrite(text):
    return text.split("```")[1].removeprefix("python\n") if "```" in text else None


def marked(block):
    return START + block + END


def row(ordinal, status, score, block=MUTATION):
    return dict(ordinal=ordinal, parent=ordinal - 1 or None, status=status, score=score, block_after=marked(block))


class ProposerTests(OfflineTest):
    def setUp(self):
        super().setUp()
        self.seed = PREFIX + "value = 0\n" + SUFFIX
        self.spec = SimpleNamespace(base_revision="f" * 40, program="src/program.py")
        git = patch.object(subprocess, "run", return_value=SimpleNamespace(stdout=self.seed.encode()))
        self.addCleanup(git.stop)
        self.git = git.start()
        library = patch.object(proposer, "_library", return_value=SimpleNamespace(
            Config=SimpleNamespace, ProgramDatabase=FakeDatabase, DatabaseConfig=SimpleNamespace,
            PromptSampler=FakeSampler, PromptConfig=SimpleNamespace,
            code_utils=SimpleNamespace(parse_full_rewrite=parse_full_rewrite),
        ))
        self.addCleanup(library.stop)
        library.start()
        self.reply = "```python\n" + PREFIX + MUTATION + SUFFIX + "```"
        self.usage = USAGE
        self.pool = Pool(["coder"], path=self.root / "pool.json")

    def make(self, cap=80):
        def post(account, payload):
            self.messages = payload["messages"]
            return answer(self.reply, self.usage)

        seats = Seats(["coder"], "model", pool=self.pool, post=post, lease="test", max_wait=0)
        return Proposer(self.spec, base=self.root, seats=seats, db_path=self.root / "db", cap_lines=cap)

    def test_current_program_and_checkpoint(self):
        history = [row(1, "accepted", 0), row(2, "rejected", -1), row(3, "accepted", 9, PARENT),
                   row(4, "gate_failed", 10), row(5, "accepted", None)]
        mutation = self.make()
        self.assertEqual(mutation.propose(marked(PARENT), history=history),
                         Proposal(PREFIX + MUTATION + SUFFIX, 1, 1200, 300))
        prompt = mutation.sampler.fields
        self.assertEqual(prompt["current_program"], PREFIX + PARENT + SUFFIX)
        self.assertFalse(prompt["diff_based_evolution"])
        config = mutation.sampler.config
        self.assertEqual((config.num_top_programs, config.num_diverse_programs), (1, 1))
        self.assertFalse(config.include_artifacts)
        self.assertIs(config, mutation.config.prompt)
        self.assertEqual(mutation.config.full_rewrite_probability, 0.0)
        self.assertFalse(hasattr(config, "full_rewrite_probability"))
        self.assertEqual([p["id"] for p in prompt["top_programs"] + prompt["diverse_programs"]], ["2"])
        self.assertIn("80 lines total", self.messages[-1]["content"])
        self.assertEqual(list(mutation.db.programs), ["1", "2", "3"])
        mutation.propose(marked(PARENT), history=history)
        self.assertEqual(mutation.db.saves, [1, 2, 3])
        self.git.assert_called_once()
        restarted = self.make()
        self.assertEqual(list(restarted.db.programs), ["1", "2", "3"])
        restarted.propose(marked(PARENT), history=history + [row(6, "accepted", 8)])
        self.assertEqual(restarted.db.saves, [4])

    def test_cap_counts_additions_and_removals(self):
        for cap, block in ((1, PARENT), (2, MUTATION)):
            self.assertEqual(self.make(cap).propose(marked(PARENT), history=[]),
                             Proposal(PREFIX + block + SUFFIX, 1, 1200, 300))

    def test_cap_counts_changes_across_two_regions(self):
        first = "a = 0\n" * 25
        second = "b = 0\n" * 25
        rewrite = PREFIX + first + SUFFIX + marked(second)
        parent = rewrite.replace(" = 0", " = 1")
        self.git.return_value.stdout = rewrite.encode()  # Reply reverts the parent to the seed.
        # 25 removals and 25 additions per region: 100 changes in all.
        for reply in (f"```python\n{rewrite}```", rewrite):
            self.reply = reply
            for cap, expected in ((80, parent), (100, rewrite)):
                with self.subTest(cap=cap, fenced=reply.startswith("```")):
                    self.assertEqual(self.make(cap).propose(editable(parent), history=[]),
                                     Proposal(expected, 1, 1200, 300))

    def test_rebuilds_two_regions_from_the_scored_row(self):
        gap = "# keep this gap\n"
        tail = "#EVOLVE-BLOCK-START  \r\n{}#EVOLVE-BLOCK-END"
        seed = PREFIX + PARENT + END + gap + tail.format("other = 0\r\n")
        self.git.return_value.stdout = seed.encode()
        replacement = "other = 1\r\n"
        self.reply = f"```python\n{marked(MUTATION)}\n{marked(replacement)}```"
        self.spec = Spec(
            "owner/repo", self.spec.base_revision, self.spec.program,
            Evaluator("example/evaluator@sha256:" + "a" * 64, ["unused"], "utf8_bytes", 10, 1),
            Gate(["unused"], True), "maximize", {"candidates": 2},
        )
        mutation = self.make()
        job = log.open_job(self.root / "jobs.sqlite", self.spec, evaluator_digest="b" * 64)
        self.addCleanup(job.close)
        scored = []

        def evaluate(spec, path, *, workdir):
            scored.append(path.read_bytes())
            return Evaluation(len(scored), [], spec.evaluator.unit, [], 0)

        outcome = Engine(self.spec, base=self.root, job=job, evaluate=evaluate, propose=mutation.propose).run()
        self.assertEqual(outcome.best_ordinal, 2)
        self.assertEqual(scored[1], (PREFIX + MUTATION + END + gap + tail.format(replacement)).encode())
        self.assertEqual(mutation._program_text(job.best()["block_after"]).encode(), scored[1])

    def test_wrong_region_count_is_left_for_the_engine(self):
        seed = self.seed + marked(PARENT)
        self.git.return_value.stdout = seed.encode()
        rewrite = PREFIX + MUTATION + SUFFIX
        self.reply = f"```python\n{rewrite}```"
        self.assertEqual(self.make(cap=1).propose(editable(seed), history=[]),
                         Proposal(rewrite, 1, 1200, 300))

    def test_raw_reply(self):
        self.reply = "No fenced code here."
        self.assertEqual(self.make().propose(marked(PARENT), history=[]), Proposal(self.reply, 1, 1200, 300))

    def test_no_proposal_without_usage(self):
        mutation = self.make()
        for self.usage in (None, {}, {"prompt_tokens": 1, "completion_tokens": True}):
            with self.assertRaisesRegex(ProposalError, "token usage"):
                mutation.propose(marked(PARENT), history=[])
            self.assertIsNone(self.pool.get("coder")["lease"])
        self.assertFalse(mutation.db.programs)


class ImportTests(unittest.TestCase):
    def test_import_without_openevolve(self):
        code = "import sys; sys.modules['openevolve'] = None; import evolve.proposer"
        subprocess.run([sys.executable, "-c", code], cwd=ROOT, check=True)


if __name__ == "__main__":
    unittest.main()
