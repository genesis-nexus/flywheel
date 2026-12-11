"""Offline conformance vectors for flywheel.build.v1. Run directly with Python 3.9+."""

import hashlib
import json
import os
import re
import unittest
from copy import deepcopy
from pathlib import Path

ROOT = Path(os.environ.get("FLYWHEEL_TEST_ROOT") or Path(__file__).resolve().parents[1]) / "contracts/build-v1"
EXAMPLES = ROOT / "examples"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


WIRE = load(ROOT / "messages.schema.json")
VIEW = load(ROOT / "owner-view.schema.json")


def digest(value):
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return "sha256:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def require(condition, code):
    if not condition:
        raise ValueError(code)


def validate(value, schema, document):
    """Evaluate the JSON Schema keywords used by the two v1 schemas."""
    if "$ref" in schema:
        filename, pointer = schema["$ref"].split("#/$defs/")
        target = WIRE if filename == "messages.schema.json" else document
        return validate(value, target["$defs"][pointer], target)
    if "oneOf" in schema:
        matches = 0
        for candidate in schema["oneOf"]:
            try:
                validate(value, candidate, document)
                matches += 1
            except ValueError:
                pass
        require(matches == 1, "oneOf")
        return
    if "const" in schema:
        require(value == schema["const"], "const")
    if "enum" in schema:
        require(value in schema["enum"], "enum")
    kind = schema.get("type")
    if kind == "object":
        require(isinstance(value, dict), "object")
        require(set(schema["required"]) <= value.keys(), "missing field")
        require(value.keys() <= schema["properties"].keys(), "unknown field")
        for key, item in value.items():
            validate(item, schema["properties"][key], document)
    elif kind == "array":
        require(isinstance(value, list) and len(value) >= schema["minItems"], "array")
        for item in value:
            validate(item, schema["items"], document)
    elif kind == "integer":
        require(type(value) is int and schema["minimum"] <= value <= schema["maximum"], "integer")
    elif kind == "string":
        require(isinstance(value, str), "string")
        require(schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", len(value)), "length")
        if "pattern" in schema:
            require(re.fullmatch(schema["pattern"], value) is not None, "pattern")
    elif kind == "boolean":
        require(type(value) is bool, "boolean")
    elif kind == "null":
        require(value is None, "null")


class Replay:
    """Single-operation conformance oracle over authorized, ordered fixture messages."""

    def __init__(self, submit):
        validate(submit, WIRE, WIRE)
        require(submit["kind"] == "submit", "submit required")
        self.inputs = submit["inputs"]
        self.identity = submit["identity"]
        require(self.identity["input_digest"] == digest(self.inputs), "conflict")
        require(self.inputs["contract_digest"] == digest(self.inputs["criteria"]), "contract digest")
        for field in ("principal", "backend_id", "repository"):
            require(self.identity[field] == self.inputs[field], "identity")
        require(self.inputs["evidence_audience"]["owner"] == self.identity["principal"], "owner")
        self.attempt = 0
        self.replay_until = 0
        self.advertised_attempt = 0
        self.events = []
        self.head = None
        self.proven = set()
        self.intent = None
        self.receipts = {}
        self.usage = {}
        self.cancelled = False
        self.terminal = False

    def consume(self, message):
        validate(message, WIRE, WIRE)
        require(message["identity"] == self.identity, "identity")
        kind = message["kind"]
        if kind == "submit":
            require(message["inputs"] == self.inputs, "conflict")
            return "duplicate"
        if kind in ("lookup_result", "accepted"):
            require(message["attempt"] >= self.advertised_attempt, "stale")
            self.advertised_attempt = message["attempt"]
            self.replay_until = message["last_seq"]
            if self.replay_until <= len(self.events):
                self.advance_attempt(self.advertised_attempt)
            return
        if "seq" not in message:
            return
        seq = message["seq"]
        if seq <= len(self.events):
            require(message == self.events[seq - 1], "conflict")
            return "duplicate"
        require(seq == len(self.events) + 1, "gap")
        if seq <= self.replay_until:
            # Only the authenticated backend log may supply this historical range.
            require(self.attempt <= message["attempt"] <= self.advertised_attempt, "stale")
            self.advance_attempt(message["attempt"])
        require(message["attempt"] == self.attempt and self.attempt > 0, "stale")
        require(not self.terminal, "finished")
        if kind == "progress":
            if message["head_sha"] != self.head:
                require(self.intent is None, "reconcile first")
                self.head = message["head_sha"]
                self.proven.clear()
        elif kind == "validation":
            proof = message["proof"]
            criterion = {k: proof[k] for k in ("profile", "assertion", "test_inputs_digest")}
            require(criterion in self.inputs["criteria"], "criterion")
            require(proof["contract_digest"] == self.inputs["contract_digest"], "contract digest")
            require(proof["base_sha"] == self.inputs["base_sha"] and proof["head_sha"] == self.head, "revision")
            if proof["verdict"] == "verified":
                require(proof["base_result"] == "expected_assertion" and proof["base_exit"] != 0
                        and proof["head_exit"] == 0 and self.head != proof["base_sha"], "regression")
                self.proven.add(digest(criterion))
            else:
                self.proven.discard(digest(criterion))
        elif kind == "publish_intent":
            dest = message["destination"]
            require(all(digest(item) in self.proven for item in self.inputs["criteria"]), "proof")
            require(all(dest[k] == self.inputs[k] for k in ("base_ref", "base_sha", "repository"))
                    and dest["head_sha"] == self.head and dest["head_ref"] != dest["base_ref"], "destination")
            require(self.intent is None and not self.cancelled, "intent")
            self.intent = dest
        elif kind == "effect_receipt":
            require(self.intent == message["destination"], "destination")
            confirmed = message["status"] == "confirmed"
            effect = message["effect"]
            require((message["draft_pr_number"] is not None) == (confirmed and effect == "draft_pr"), "PR identity")
            require((message["operator_action"] is None) == confirmed, "reconciler")
            if effect == "draft_pr":
                require(self.receipts.get("branch_push") == "confirmed", "branch receipt")
            self.receipts[effect] = message["status"]
        elif kind == "usage":
            require(message["total_cents"] <= self.inputs["budget_cents"], "budget")
            prior = self.usage.get(message["report_id"])
            value = (message["total_cents"], message["final"])
            require(prior in (None, value), "conflicting usage")
            if self.usage:
                last = list(self.usage.values())[-1]
                require(value[0] >= last[0] and (not last[1] or prior == last), "usage decreased or finalized")
            self.usage[message["report_id"]] = value
        elif kind == "cancel_ack":
            require(self.intent is None or message["disposition"] == "reconcile_delivery", "reconcile first")
            self.cancelled = True
        elif kind == "outcome":
            status = message["status"]
            require(message["head_sha"] == self.head, "revision")
            if status == "verified_draft_pr":
                require(self.head is not None and self.receipts.get("draft_pr") == "confirmed", "PR receipt")
            elif status == "awaiting_reconciliation":
                require(self.intent is not None, "intent")
            elif status == "cancelled":
                require(self.cancelled and self.intent is None, "reconcile first")
            else:
                require(self.intent is None, "reconcile first")
                if status == "no_change":
                    require(self.head in (None, self.inputs["base_sha"]), "changed head")
            self.terminal = status != "awaiting_reconciliation"
        self.events.append(deepcopy(message))

        if seq == self.replay_until:
            self.advance_attempt(self.advertised_attempt)

    def advance_attempt(self, attempt):
        if attempt > self.attempt:
            require(self.intent is None and not self.terminal, "reconcile first")
            self.attempt = attempt

    def require_complete(self, lookup_result):
        self.consume(lookup_result)
        require(len(self.events) == lookup_result["last_seq"], "gap")


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.trace = load(EXAMPLES / "retry-exchange.json")
        self.submit = self.trace[0]

    def test_round_trip_and_schemas(self):
        for name, schema in (("retry-exchange", WIRE), ("responses", WIRE), ("owner-views", VIEW)):
            vectors = load(EXAMPLES / (name + ".json"))
            for vector in vectors.values() if isinstance(vectors, dict) else vectors:
                with self.subTest(name=name, vector=vector.get("kind", vector.get("status"))):
                    self.assertEqual(vector, json.loads(json.dumps(vector)))
                    validate(vector, schema, schema)

    def test_retry_with_lost_receipts(self):
        state = Replay(self.submit)
        for msg in self.trace[1:]:
            state.consume(msg)
            if msg["kind"] == "lookup_result":
                state.require_complete(msg)
        self.assertEqual(state.consume(self.submit), "duplicate")
        self.assertEqual(state.consume(self.trace[-2]), "duplicate")
        self.assertEqual(state.receipts, {"branch_push": "confirmed", "draft_pr": "confirmed"})
        self.assertEqual(list(state.usage.values()), [(24, True)])
        self.assertTrue(state.terminal)

    def test_other_outcomes(self):
        for status, trace in load(EXAMPLES / "other-outcomes.json").items():
            with self.subTest(status=status):
                state = Replay(trace[0])
                for msg in trace[1:]:
                    state.consume(msg)
                self.assertEqual(trace[-1]["status"], status)
                self.assertTrue(state.terminal)

    def test_retry_identity_and_input_binding(self):
        state = Replay(self.submit)
        changed = deepcopy(self.submit)
        changed["inputs"]["budget_cents"] += 1
        with self.assertRaisesRegex(ValueError, "conflict"):
            state.consume(changed)
        with self.assertRaisesRegex(ValueError, "conflict"):
            Replay(changed)
        changed["identity"]["input_digest"] = digest(changed["inputs"])
        with self.assertRaisesRegex(ValueError, "identity"):
            state.consume(changed)
        for key in self.submit["identity"]:
            other = deepcopy(self.trace[1])
            other["identity"][key] = digest("foreign") if key == "input_digest" else "other/id"
            with self.assertRaisesRegex(ValueError, "identity"):
                state.consume(other)

    def test_fences_and_replay(self):
        state = Replay(self.submit)
        state.consume(self.trace[1])
        progress = self.trace[4]
        with self.assertRaisesRegex(ValueError, "gap"):
            state.consume(dict(progress, seq=2))
        with self.assertRaisesRegex(ValueError, "gap"):
            state.require_complete(dict(self.trace[3], last_seq=1))
        state.consume(dict(self.trace[3], attempt=2))
        with self.assertRaisesRegex(ValueError, "stale"):
            state.consume(progress)
        current = dict(progress, attempt=2)
        state.consume(current)
        self.assertEqual(state.consume(current), "duplicate")
        with self.assertRaisesRegex(ValueError, "conflict"):
            state.consume(dict(current, phase="building"))

    def test_proof_invalidation_and_unconfirmed_delivery(self):
        state = Replay(self.submit)
        for msg in self.trace[1:6]:
            state.consume(msg)
        state.consume(dict(self.trace[4], seq=3, head_sha="c" * 40))
        with self.assertRaisesRegex(ValueError, "proof"):
            state.consume(dict(self.trace[6], seq=4))
        with self.assertRaisesRegex(ValueError, "revision"):
            state.consume(dict(self.trace[5], seq=4))
        state = Replay(self.submit)
        for msg in self.trace[1:10]:
            state.consume(msg)
        self.assertFalse(state.terminal)
        with self.assertRaisesRegex(ValueError, "PR receipt"):
            state.consume(dict(self.trace[-1], seq=7))

    def test_owner_cards(self):
        views = load(EXAMPLES / "owner-views.json")
        self.assertEqual(views["approved"]["lane"], "Done")
        self.assertEqual(views["needs_review"]["decision"]["head_sha"], views["needs_review"]["validation"]["head_sha"])
        for key in ("lost_receipt", "changed_head"):
            self.assertEqual(views[key]["lane"], "Blocked")
            self.assertIsNotNone(views[key]["operator_action"])
            self.assertIsNone(views[key]["decision"]["head_sha"])
        self.assertIsNone(views["changed_head"]["validation"])

    def test_legacy_text_receipt(self):
        # Mirrors flywheel_engine::{Receipt, Artifact}, including the optional repository.
        receipt = load(EXAMPLES / "legacy-text-receipt.json")
        artifact = receipt["artifact"]
        self.assertEqual((artifact["label"], artifact["body"], receipt["cost_cents"]),
                         ("Agent output", "Synthetic text result.", 2))
        self.assertIsNone(artifact.get("repository"))
        self.assertIsNone(artifact.get("url"))
        with self.assertRaises(ValueError):
            validate(receipt, WIRE, WIRE)


if __name__ == "__main__":
    unittest.main()
