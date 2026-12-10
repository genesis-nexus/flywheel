import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from benchmarks.coding_harness.dashboard import serve


class DashboardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "set1").mkdir()
        (root / "set1" / "runs.jsonl").write_text(json.dumps({"task": "t", "harness": "pi@acp", "passed": True}) + "\nnot json\n")
        (root / "set1" / "results.md").write_text("# r")
        (root / "set1" / "credential.json").write_text("{}")
        (root.parent / "outside.txt").write_text("secret")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), serve.make_handler(root))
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

    def test_raw_is_confined(self):
        for path in ("/raw/../outside.txt", "/raw/set1/credential.json", "/raw/%2e%2e/outside.txt", "/raw/set1/runs.py"):
            self.assertEqual(self.get(path)[0], 404, path)
        self.assertNotIn(b"credential", self.get("/raw/set1/")[1])

    def test_loopback_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")


if __name__ == "__main__":
    unittest.main()
