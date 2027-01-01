"""A focused contract for codecontext.window, runnable in a Python-only image."""
import sys
import unittest

sys.path.insert(0, "src")
from codecontext.generator import window


class WindowTests(unittest.TestCase):
    def test_short_input(self):
        self.assertEqual(window("abc", ["z"]), "abc")

    def test_first_match_regardless_of_term_order(self):
        self.assertEqual(window("abcdefghi", ["H", "d"], 3), "…cde…")

    def test_truncated_at_end(self):
        self.assertEqual(window("abcdefghi", ["i"], 3), "…hi")

    def test_no_matches_or_no_terms(self):
        for terms in (["z"], [], [""]):
            self.assertEqual(window("abcdefghi", terms, 3), "abc…")


unittest.main()
