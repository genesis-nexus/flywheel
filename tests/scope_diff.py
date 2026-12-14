"""Offline tests for the verifier's scope check."""

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runner.checks.scope_diff import check_scope

SCRIPT = ROOT / "runner/checks/scope_diff.py"
BRIEF = "## Why\nA small fix.\n\n## Files in scope\n- `src/main.py`\n"


def edit(path, removed="before"):
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            f"@@ -1 +1 @@\n-{removed}\n+after\n")


class ScopeDiffTests(unittest.TestCase):
    def test_in_scope(self):
        self.assertEqual(check_scope(edit("src/main.py"), BRIEF), (0, ""))

    def test_out_of_scope(self):
        brief = BRIEF + "\n## Other files\n- `src/other.py`\n"
        status, report = check_scope(edit("src/main.py") + edit("src/other.py"), brief)
        self.assertNotEqual(status, 0)
        self.assertIn("Out of scope: 'src/other.py'", report)

    def test_workflow_even_when_listed(self):
        workflow = ".github/workflows/ci.yml"
        status, report = check_scope(edit(workflow), BRIEF + f"- `{workflow}`\n")
        self.assertNotEqual(status, 0)
        self.assertIn("Forbidden workflow path", report)

    def test_workflow_rename_source(self):
        old, new = ".github/workflows/ci.yml", "ci.yml"
        patch = f"diff --git a/{old} b/{new}\nrename from {old}\nrename to {new}\n"
        status, report = check_scope(patch, BRIEF + f"- `{old}`\n- `{new}`\n")
        self.assertNotEqual(status, 0)
        self.assertIn(old, report)

    def test_mode_only_change(self):
        patch = "diff --git a/tool name b/tool name\nold mode 100644\nnew mode 100755\n"
        self.assertNotEqual(check_scope(patch, BRIEF)[0], 0)
        self.assertEqual(check_scope(patch, BRIEF + "- `tool name`\n"), (0, ""))

    def test_git_quoted_path(self):
        patch = edit("café.md").replace('a/café.md', r'"a/caf\303\251.md"')
        patch = patch.replace('b/café.md', r'"b/caf\303\251.md"')
        self.assertEqual(check_scope(patch, BRIEF + "- `café.md`\n"),
                         (0, "Removed from 'café.md':\n- before"))

    def test_file_addition(self):
        patch = "--- /dev/null\n+++ b/src/main.py\n@@ -0,0 +1 @@\n+first line\n"
        self.assertEqual(check_scope(patch, BRIEF), (0, ""))

    def test_markdown_removals(self):
        patch = edit("guide.md", "-- existing sentence") + edit("src/main.py")
        patch += edit("notes.md", "old note")
        status, report = check_scope(patch, BRIEF + "- `guide.md`\n- `notes.md`\n")
        self.assertEqual(status, 0)
        self.assertEqual(report, "Removed from 'guide.md':\n- -- existing sentence\n"
                                 "Removed from 'notes.md':\n- old note")

    def test_missing_section(self):
        status, report = check_scope(edit("anywhere"), "## Why\nSmall fix.\n")
        self.assertEqual(status, 0)
        self.assertTrue(report.startswith("Warning:"))
        self.assertEqual(len(report.splitlines()), 1)

    def test_cli_exit_status(self):
        with TemporaryDirectory() as directory:
            Path(directory, "change.patch").write_text(edit("extra.py"), encoding="utf-8")
            Path(directory, "brief.md").write_text(BRIEF, encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(SCRIPT), "change.patch", "brief.md"],
                cwd=directory, capture_output=True, text=True, check=False,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Out of scope: 'extra.py'", result.stdout)


if __name__ == "__main__":
    unittest.main()
