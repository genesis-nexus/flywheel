"""Offline tests of the verifier's Markdown reference check."""

import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runner.checks import docs_refs


def addition(line, name="guide.md"):
    return f"--- a/{name}\n+++ b/{name}\n@@ -0,0 +1 @@\n+{line}\n"


class DocsRefsTests(unittest.TestCase):
    def cli(self, diff, refs=None):
        with TemporaryDirectory() as directory:
            work = Path(directory)
            (work / "change.patch").write_text(diff, encoding="utf-8")
            cmd = [sys.executable, str(ROOT / "runner/checks/docs_refs.py"), "change.patch"]
            if refs is not None:
                (work / "refs.json").write_text(json.dumps(refs), encoding="utf-8")
                cmd += ["--refs", "refs.json"]
            return subprocess.run(cmd, cwd=work, capture_output=True, text=True)

    def test_matching(self):
        diff = addition('[PR #97](https://github.com/o/r/pull/97) and '
                        '[issue #104](</issues/104#comments> "Details")')
        result = self.cli(diff, {"97": "Docs update", "104": "Docs checker"})
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("| #97 | guide.md | Docs update |", result.stdout)
        self.assertIn("| #104 | guide.md | Docs checker |", result.stdout)
        self.assertEqual(result.stdout.count("| #97 |"), 1)

    def test_mismatched_text_and_url(self):
        diff = addition("[issue #104](/issues/97)")
        for refs in (None, {"97": "A", "104": "B"}):
            with self.subTest(refs=refs):
                result = self.cli(diff, refs)
                self.assertEqual(result.returncode, 1)
                self.assertIn("link text #104 does not match URL #97", result.stdout)

    def test_missing_url_number(self):
        result = self.cli(addition("[details](/pull/97)"), {})
        self.assertEqual(result.returncode, 1)
        self.assertIn("#97 is missing from refs", result.stdout)
        self.assertIn("| #97 | guide.md | unverified |", result.stdout)

    def test_non_markdown_ignored(self):
        diff = addition("issue #10") + addition("[PR #97](/pull/104)", "guide.txt")
        result = self.cli(diff, {"10": "Docs"})
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("| #10 | guide.md | Docs |", result.stdout)
        self.assertNotIn("#97", result.stdout)
        self.assertNotIn("#104", result.stdout)

    def test_only_added_lines_and_link_local_comparison(self):
        diff = """--- a/guide.md
+++ b/guide.md
@@ -1,2 +1,2 @@
 PR #10
-issue #11
++++ PR #97 and [#104](/issues/104)
"""
        rows, errors = docs_refs.check_refs(diff)
        self.assertEqual(errors, [])
        self.assertEqual(rows, [(97, "guide.md", "unverified"), (104, "guide.md", "unverified")])

    def test_fetch_both_types_across_pages(self):
        issue = {"number": 101, "title": "An issue"}
        pull = {"number": 100, "title": "A PR", "pull_request": {}}
        page_one = [{"number": i, "title": "Earlier"} for i in range(1, 100)] + [pull]
        pages = [io.StringIO(json.dumps(page)) for page in (page_one, [issue])]
        with TemporaryDirectory() as directory, patch.dict(
            os.environ, {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "test-token"}
        ), patch("urllib.request.urlopen", side_effect=pages) as urlopen:
            outfile = Path(directory) / "refs.json"
            self.assertEqual(docs_refs.main(["--fetch", str(outfile)]), 0)
            refs = json.loads(outfile.read_text(encoding="utf-8"))
        self.assertEqual(len(refs), 101)
        self.assertEqual(refs["100"], "A PR")
        self.assertEqual(refs["101"], "An issue")
        for page, call in enumerate(urlopen.call_args_list, 1):
            request = call.args[0]
            self.assertEqual(request.full_url,
                             f"https://api.github.com/repos/o/r/issues?state=all&per_page=100&page={page}")
            self.assertEqual(request.get_header("Authorization"), "Bearer test-token")


if __name__ == "__main__":
    unittest.main()
