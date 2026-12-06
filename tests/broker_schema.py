"""Native broker JSON decoding and build-v1 schema validation behaviour."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "runtime/native-build")]
from broker import DEFS, decode, validate

SHA = "a" * 40
DIGEST = "sha256:" + "b" * 64


class BrokerSchemaTests(unittest.TestCase):
    def test_duplicate_json_fields_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "Duplicate JSON fields"):
            decode(b'{"a": 1, "a": 2}')
        self.assertEqual(decode(b'{"a": 1, "b": {"c": 2}}'), {"a": 1, "b": {"c": 2}})

    def test_patterns_must_fullmatch(self):
        validate(SHA, DEFS["sha"])
        validate(DIGEST, DEFS["digest"])
        for bad in (SHA + "\n", "x" + SHA, SHA[:-1], DIGEST + "\n"):
            with self.assertRaises(ValueError):
                validate(bad, DEFS["sha"] if len(bad) < 50 else DEFS["digest"])

    def test_identifier_pattern(self):
        validate("run-1/step.2", DEFS["id"])
        for bad in ("", "-leading", "has space", "ok\n", "a" * 201):
            with self.assertRaises(ValueError):
                validate(bad, DEFS["id"])

    def test_integer_bounds_and_types(self):
        validate(1, DEFS["positive"])
        for bad in (0, 9007199254740992, True, 1.0, "1", None):
            with self.assertRaises(ValueError):
                validate(bad, DEFS["positive"])
        validate(0, DEFS["cursor"])
        with self.assertRaises(ValueError):
            validate(-1, DEFS["cursor"])

    def test_text_length(self):
        validate("x", DEFS["text"])
        for bad in ("", "x" * 2049, 5):
            with self.assertRaises(ValueError):
                validate(bad, DEFS["text"])

    def test_objects_are_closed(self):
        criteria = {"assertion": "ok", "profile": "p", "test_inputs_digest": DIGEST}
        validate(criteria, DEFS["criteria"])
        with self.assertRaises(ValueError):
            validate({**criteria, "extra": 1}, DEFS["criteria"])
        with self.assertRaises(ValueError):
            validate({k: v for k, v in criteria.items() if k != "profile"}, DEFS["criteria"])
        with self.assertRaises(ValueError):
            validate([], DEFS["criteria"])

    def test_refs_and_nullable_fields_resolve(self):
        validate(SHA, DEFS["outcome"]["properties"]["head_sha"])
        validate(None, DEFS["outcome"]["properties"]["head_sha"])
        with self.assertRaises(ValueError):
            validate("nope", DEFS["outcome"]["properties"]["head_sha"])


if __name__ == "__main__":
    unittest.main()
