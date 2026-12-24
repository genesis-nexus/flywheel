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
from evolve import proposer
from evolve.engine import Proposal
from evolve.proposer import ProposalError, Proposer, Seats, SeatsUnavailable
from runner.account_pool import Pool

MESSAGES = [{"role": "user", "content": "mutate"}]
PREFIX = "# Seed header\n# EVOLVE-BLOCK-START\n"
SUFFIX = "# EVOLVE-BLOCK-END\n# Seed footer\n"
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
        return self.programs["1"], [self.programs["2"]]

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


def row(ordinal, status, score, block=MUTATION):
    return dict(ordinal=ordinal, parent=ordinal - 1 or None, status=status, score=score, block_after=block)


class ProposerTests(OfflineTest):
    def setUp(self):
        super().setUp()
        self.seed = PREFIX + "value = 0\n" + SUFFIX
        self.spec = SimpleNamespace(base_revision="f" * 40, program="src/program.py")
        git = patch.object(subprocess, "run", return_value=SimpleNamespace(stdout=self.seed.encode()))
        self.addCleanup(git.stop)
        self.git = git.start()
        library = patch.object(proposer, "_library", return_value=SimpleNamespace(
            ProgramDatabase=FakeDatabase, DatabaseConfig=SimpleNamespace,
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
        self.assertEqual(mutation.propose(PARENT, history=history), Proposal(PREFIX + MUTATION + SUFFIX, 1, 1200, 300))
        prompt = mutation.sampler.fields
        self.assertEqual(prompt["current_program"], PREFIX + PARENT + SUFFIX)
        self.assertFalse(prompt["diff_based_evolution"])
        config = mutation.sampler.config
        self.assertEqual((config.num_top_programs, config.num_diverse_programs), (1, 1))
        self.assertFalse(config.include_artifacts)
        self.assertEqual(config.full_rewrite_probability, 0.0)
        self.assertEqual([p["id"] for p in prompt["top_programs"] + prompt["diverse_programs"]], ["2"])
        self.assertIn("80 lines total", self.messages[-1]["content"])
        self.assertEqual(list(mutation.db.programs), ["1", "2", "3"])
        mutation.propose(PARENT, history=history)
        self.assertEqual(mutation.db.saves, [1, 2, 3])
        self.git.assert_called_once()
        restarted = self.make()
        self.assertEqual(list(restarted.db.programs), ["1", "2", "3"])
        restarted.propose(PARENT, history=history + [row(6, "accepted", 8)])
        self.assertEqual(restarted.db.saves, [4])

    def test_cap_counts_additions_and_removals(self):
        for cap, block in ((1, PARENT), (2, MUTATION)):
            self.assertEqual(self.make(cap).propose(PARENT, history=[]),
                             Proposal(PREFIX + block + SUFFIX, 1, 1200, 300))

    def test_raw_reply(self):
        self.reply = "No fenced code here."
        self.assertEqual(self.make().propose(PARENT, history=[]), Proposal(self.reply, 1, 1200, 300))

    def test_no_proposal_without_usage(self):
        mutation = self.make()
        for self.usage in (None, {}, {"prompt_tokens": 1, "completion_tokens": True}):
            with self.assertRaisesRegex(ProposalError, "token usage"):
                mutation.propose(PARENT, history=[])
            self.assertIsNone(self.pool.get("coder")["lease"])
        self.assertFalse(mutation.db.programs)


class ImportTests(unittest.TestCase):
    def test_import_without_openevolve(self):
        code = "import sys; sys.modules['openevolve'] = None; import evolve.proposer"
        subprocess.run([sys.executable, "-c", code], cwd=ROOT, check=True)


if __name__ == "__main__":
    unittest.main()
