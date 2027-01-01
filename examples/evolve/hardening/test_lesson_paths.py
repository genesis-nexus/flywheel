"""A deliberately narrow smoke suite for the historical lesson example."""
import unittest

from runner import lessons


class LessonPaths(unittest.TestCase):
    def test_allows_an_unrelated_file(self):
        self.assertIsNone(lessons.assert_no_leak_paths({"src/main.py": ""}, ["answer.py"]))


if __name__ == "__main__":
    unittest.main()
