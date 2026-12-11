"""Regression cases for the first repository-context benchmark checkpoint."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(os.environ.get("FLYWHEEL_TEST_ROOT") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(ROOT))
from benchmarks.repository_context.meter import metered_send, score


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.body = b'{ "messages" : [{"content":"keep these bytes"}] }'
        self.manifest = {"mode": "A-reference", "usage_source": "fixture", "trial_ids": ["t"]}
        self.outcomes = [{"trial_id": "t", "first_attempt_verified": True, "verified": True}]

    def submit(self, response):
        return metered_send(self.body, lambda _: response, self.events.append,
                            trial_id="t", attempt=1)

    def summary(self):
        return score(self.manifest, self.events, self.outcomes)

    def test_prompt_parity_retry_and_replayed_receipt(self):
        observed = []
        def send(raw):
            observed.append(raw)
            return {"id": str(len(observed)), "usage": {"prompt_tokens": 10, "completion_tokens": 4,
                    "prompt_tokens_details": {"cached_tokens": 6}}}
        send(self.body)
        for attempt in (1, 2):
            metered_send(self.body, send, self.events.append, trial_id="t", attempt=attempt)
        self.events.append(self.events[-1].copy())
        self.assertEqual(observed, [self.body] * 3)
        self.assertNotIn("keep these bytes", json.dumps(self.events))
        summary = self.summary()
        self.assertEqual(summary["requests"], 2)
        self.assertEqual(summary["known_input_tokens"], 20)
        self.assertEqual(summary["cached_input_tokens"], 12)
        self.assertEqual(summary["total_tokens_per_verified"], 28)

    def test_missing_usage_can_be_reconciled(self):
        self.submit({"id": "abc"})
        self.assertIsNone(self.summary()["input_per_verified"])
        reconciled = dict(self.events[-1], usage={"input": 0, "output": 5, "cached_input": None},
                          usage_status="reported")
        self.events.append(reconciled)
        self.assertTrue(self.summary()["complete"])
        self.assertIsNone(self.summary()["cached_input_tokens"])
        self.assertEqual(self.summary()["input_per_verified"], 0)
        self.events.append(dict(reconciled, usage={"input": 2, "output": 5, "cached_input": None}))
        with self.assertRaisesRegex(ValueError, "Conflicting usage"):
            self.summary()

    def test_invalid_provider_usage_preserves_answer(self):
        for raw in [dict(prompt_tokens=1, completion_tokens=-1),
                    dict(prompt_tokens=1, completion_tokens=0, prompt_tokens_details={"cached_tokens": 2})]:
            response = {"choices": ["answer"], "usage": raw}
            self.assertIs(self.submit(response), response)
            self.assertEqual(self.events[-1]["usage_status"], "invalid")
            self.assertFalse(self.summary()["complete"])

    def test_uncertain_send_partial_campaign_and_zero_verified(self):
        def disconnected(_):
            raise TimeoutError()
        with self.assertRaises(TimeoutError):
            metered_send(self.body, disconnected, self.events.append, trial_id="t", attempt=1)
        self.outcomes.clear()
        self.assertEqual(self.summary()["requests"], 1)
        self.assertFalse(self.summary()["complete"])
        self.assertIsNone(self.summary()["total_tokens_per_verified"])
        self.events.clear()
        self.submit({"usage": {"prompt_tokens": 2, "completion_tokens": 0}})
        self.outcomes.append({"trial_id": "t", "verified": False, "first_attempt_verified": False})
        self.assertTrue(self.summary()["complete"])
        self.assertIsNone(self.summary()["input_per_verified"])

    def test_shared_provider_id_needs_reconciliation(self):
        self.submit({"id": "same"})
        self.submit({"id": "same"})
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            self.summary()


class ReferenceFixtureTests(unittest.TestCase):
    def test_cli_outputs_survive_restart_and_count_failed_trials(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "campaign"
            cli = [sys.executable, "-m", "benchmarks.repository_context"]
            def run(command):
                return subprocess.check_output(cli + [command, str(out)], cwd=ROOT)
            result = json.loads(run("fixture"))
            self.assertEqual(result, json.loads(run("score")))
            self.assertEqual(result["usage_source"], "synthetic-recording-provider")
            self.assertEqual((result["first_attempt_verified"], result["verified_trials"]), (1, 2))
            self.assertEqual((result["requests"], result["known_input_tokens"]), (4, 480))
            self.assertEqual(result["input_per_verified"], 240)
            self.assertEqual(result["total_tokens_per_verified"], 288)
            outcomes = [json.loads(s) for s in (out / "outcomes.jsonl").read_text().splitlines()]
            self.assertEqual([o["candidate_exit"] for o in outcomes], [0, 0, 1])
            self.assertTrue(all(o["base_exit"] == 1 for o in outcomes))


if __name__ == "__main__":
    unittest.main()
