import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from benchmarks.coding_harness.dashboard import serve


class DashboardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        # outer holds a file the dashboard must never serve; root is the results directory.
        self.outer = Path(self.tmp.name)
        root = self.root = self.outer / "results"
        (root / "set1").mkdir(parents=True)
        (root / "set1" / "runs.jsonl").write_text(json.dumps({"task": "t", "harness": "pi@acp", "passed": True}) + "\nnot json\n")
        (root / "set1" / "results.md").write_text("# r")
        (root / "set1" / "credential.json").write_text("{}")
        (self.outer / "outside.txt").write_text("secret")
        (self.outer / "outside.json").write_text('{"secret": 1}')
        self.server = serve.make_server(root, 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as error:
            return error.code, b""

    def test_pages_and_data(self):
        self.assertEqual(self.get("/")[0], 200)
        data = json.loads(self.get("/api/data")[1])
        self.assertEqual(data["sets"][0]["runs"][0]["harness"], "pi@acp")
        self.assertEqual(len(data["sets"][0]["runs"]), 1)
        self.assertEqual(self.get("/raw/set1/results.md"), (200, b"# r"))

    def test_cache_hit_rate_per_run(self):
        rate = serve.cache_hit_rate
        self.assertEqual(rate({"prompt_tokens": 1000, "cached_tokens": 250}), 0.25)
        self.assertEqual(rate({"prompt_tokens": 100, "cached_tokens": 500}), 1.0)
        for run in ({"prompt_tokens": 0, "cached_tokens": 0}, {"prompt_tokens": None, "cached_tokens": None},
                    {"prompt_tokens": 100, "cached_tokens": 50, "tokens_metered": False}, {"task": "t"}):
            self.assertIsNone(rate(run), run)
        with (self.root / "set1" / "runs.jsonl").open("a") as f:
            f.write(json.dumps({"task": "u", "harness": "pi", "account": "a1", "prompt_tokens": 400, "cached_tokens": 100}) + "\n")
        runs = json.loads(self.get("/api/data")[1])["sets"][0]["runs"]
        self.assertEqual([r["cache_hit_rate"] for r in runs], [None, 0.25])

    def test_raw_is_confined(self):
        # outside.txt has an allowed suffix, so only the containment check can refuse it.
        self.assertEqual(self.get("/raw/set1/results.md")[0], 200)
        for path in ("/raw/../outside.txt", "/raw/%2e%2e/outside.txt", "/raw/set1/../../outside.txt",
                     "/raw/set1/%2e%2e/%2e%2e/outside.json", "/raw/set1/credential.json", "/raw/set1/runs.py"):
            self.assertEqual(self.get(path)[0], 404, path)
        self.assertNotIn(b"credential", self.get("/raw/set1/")[1])

    def test_symlinks_cannot_leave_the_results_directory(self):
        (self.root / "linked").mkdir()
        os.symlink(self.outer / "outside.json", self.root / "linked" / "accounts.json")
        os.symlink(self.outer / "outside.json", self.root / "linked" / "results.json")
        (self.root / "linked" / "runs.jsonl").write_text("{}\n")
        os.symlink(self.outer / "outside.json", self.root / "set1" / "accounts.json")
        os.symlink(self.outer, self.root / "escape")
        data = self.get("/api/data")[1]
        self.assertNotIn(b"secret", data)
        self.assertNotIn(b'"escape"', data)
        self.assertEqual(self.get("/raw/escape/outside.txt")[0], 404)
        os.symlink(self.outer / "outside.txt", self.root / "set1" / "leak.txt")
        self.assertEqual(self.get("/raw/set1/leak.txt")[0], 404)

    def test_names_are_escaped_in_listings(self):
        evil = '"><img src=x onerror=alert(1)>'
        (self.root / evil).mkdir()
        (self.root / evil / "runs.jsonl").write_text("{}\n")
        (self.root / "set1" / "a&b<i>.txt").write_text("x")
        for path in ("/raw/", "/raw/set1/"):
            body = self.get(path)[1].decode()
            self.assertNotIn("<img", body, path)
            self.assertNotIn("<i>", body, path)
        # Listing links must resolve to the file they name.
        self.assertEqual(self.get("/raw/set1/a%26b%3Ci%3E.txt"), (200, b"x"))

    def test_loopback_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        with serve.make_server(self.root, 0) as other:
            self.assertEqual(other.server_address[0], "127.0.0.1")


if __name__ == "__main__":
    unittest.main()
