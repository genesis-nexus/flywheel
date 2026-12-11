"""Replay the offline rubric check with python3 tests/rubric.py."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TOOL = Path(__file__).resolve().parents[1] / "runner/checks/rubric.py"
KNOWN_ISSUE, KNOWN_PR = 27, 39
UNKNOWN_ISSUE, UNKNOWN_PR = 28, 270
REPO_URL = "https://github.com/example/project"
ISSUE = f"""## Why

Follow up on issue #{KNOWN_ISSUE} and {REPO_URL}/pull/{KNOWN_PR}.

## Files in scope

- `runner/checks/rubric.py` (new)
- `tests/`

## Out of scope

- `runner/publisher.py`
"""


def patch_for(path, line=f"Follow up on #{KNOWN_ISSUE}"):
    return (f"diff --git a/{path} b/{path}\nnew file mode 100644\n"
            f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+{line}\n").encode("utf-8")


# Audit before loading the CLI, so initialization is covered too. -B prevents
# interpreter bytecode writes; the CLI has no need for subprocesses or sockets.
AUDIT = """
import os
import runpy
import sys

output = sys.argv[1]

def audit(event, args):
    if event == 'open':
        path, _, flags = args
        writes = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
        if flags & writes and path != output:
            raise AssertionError(f'unexpected write: {path}')
    if event.startswith(('socket.', 'subprocess.', 'urllib.')) or event in {
        'os.chmod', 'os.chown', 'os.exec', 'os.fork', 'os.link', 'os.mkdir',
        'os.posix_spawn', 'os.remove', 'os.rename', 'os.rmdir', 'os.symlink',
        'os.system', 'os.truncate', 'os.utime',
    }:
        raise AssertionError(f'unexpected side effect: {event}')

sys.addaudithook(audit)
sys.argv = sys.argv[2:]
runpy.run_path(sys.argv[0], run_name='__main__')
"""


class Rubric(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.issue = self.root / "issue.md"
        self.issue.write_text(ISSUE, encoding="utf-8")
        self.patch = self.root / "candidate.patch"
        self.lessons = self.root / "lessons.md"
        self.output = self.root / "result.json"

    def replay(self, patch, *args, passed=True, audit=False):
        self.patch.write_bytes(patch)
        cmd = [sys.executable, "-B"]
        if audit:
            cmd += ["-c", AUDIT, str(self.output)]
        cmd += [str(TOOL), "--patch", str(self.patch), "--issue", str(self.issue),
                "--lessons", str(self.lessons), *args]
        proc = subprocess.run(cmd, cwd=self.root, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0 if passed else 1, proc.stderr or proc.stdout)
        if "--output" in args:
            self.assertEqual(proc.stdout, "")
            data = self.output.read_text(encoding="utf-8")
        else:
            data = proc.stdout
        result = json.loads(data)
        self.assertEqual(set(result), {"items", "passed"})
        self.assertIs(result["passed"], passed)
        for item in result["items"]:
            self.assertEqual(set(item), {"id", "passed", "reason"})
            self.assertIs(type(item["passed"]), bool)
            self.assertEqual(item["reason"].splitlines(), [item["reason"]])
        items = {item["id"]: item for item in result["items"]}
        self.assertEqual(set(items), {"scope", "citations", "size"})
        return items

    def test_patch_fixtures(self):
        scoped = patch_for("runner/checks/rubric.py") + patch_for("tests/nested/test_file.py")
        out_of_scope = patch_for("runner/publisher.py")
        oversized = patch_for("runner/checks/rubric.py", "é" * 12_001)
        for name, fixture, failure, reason in (
            ("scoped", scoped, None, ""),
            ("out of scope", out_of_scope, "scope", "runner/publisher.py"),
            ("oversized", oversized, "size", "24,000"),
        ):
            with self.subTest(name=name):
                items = self.replay(fixture, passed=failure is None)
                self.assertEqual({key for key, item in items.items() if not item["passed"]},
                                 {failure} if failure else set())
                if failure:
                    self.assertIn(reason, items[failure]["reason"])
                self.assertIn("No lessons file", items["size"]["reason"])

    def test_size_boundary(self):
        path = "tests/size.py"
        payload = "x" * (24_000 - len(patch_for(path, "")))
        self.replay(patch_for(path, payload[:-1]))
        item = self.replay(patch_for(path, payload), passed=False)["size"]
        self.assertFalse(item["passed"])

    def test_checks_patch_and_pr_body_citations_against_issue(self):
        body = self.root / "pr.md"
        body.write_text(f"Refs PR {KNOWN_PR} and {REPO_URL}/issues/{UNKNOWN_PR}.", encoding="utf-8")
        args = ("--pr-body", str(body))
        candidate = patch_for("tests/code.py", f"See example/project#{UNKNOWN_ISSUE}")
        item = self.replay(candidate, *args, passed=False)["citations"]
        self.assertFalse(item["passed"])
        self.assertIn(f"#{UNKNOWN_ISSUE}, #{UNKNOWN_PR}", item["reason"])
        body.write_text(f"Refs PR {KNOWN_PR} and {REPO_URL}/issues/{KNOWN_ISSUE}.", encoding="utf-8")
        self.replay(patch_for("tests/code.py"), *args)

    def test_git_paths_include_both_sides_and_metadata_only_changes(self):
        rename = (b'diff --git "a/tests/old \\303\\251.py" "b/testsuite/new \\303\\251.py"\n'
                  b'similarity index 100%\nrename from "tests/old \\303\\251.py"\n'
                  b'rename to "testsuite/new \\303\\251.py"\n')
        item = self.replay(rename, passed=False)["scope"]
        self.assertFalse(item["passed"])
        self.assertIn("testsuite/new \\u00e9.py", item["reason"])
        self.replay(b"diff --git a/tests/with b/space b/tests/with b/space\n"
                    b"old mode 100644\nnew mode 100755\n")

    def test_offline_and_only_writes_requested_output(self):
        self.lessons.write_text("- Keep the patch in scope.\n", encoding="utf-8")
        patch = patch_for("tests/a.py", f"See {REPO_URL}/pull/{KNOWN_PR}")
        items = self.replay(patch, "--output", str(self.output), audit=True)
        self.assertNotIn("No lessons file", items["size"]["reason"])
        self.output.unlink()
        self.replay(patch, audit=True)
        self.assertFalse(self.output.exists())
        self.assertEqual(set(self.root.iterdir()), {self.patch, self.issue, self.lessons})


if __name__ == "__main__":
    unittest.main()
