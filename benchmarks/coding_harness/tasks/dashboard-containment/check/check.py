"""Hidden check for dashboard-containment, derived from tests/results_dashboard.py at 35d77a2.

Runs the results dashboard on loopback over a results directory that sits next to files it must never serve,
then probes it over HTTP the way a browser or a curious user would.
"""
import html
import http.client
import json
import os
import re
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, os.getcwd())
from benchmarks.coding_harness.dashboard import serve  # noqa: E402

failures = []


def expect(ok, message):
    if not ok:
        failures.append(message)


with tempfile.TemporaryDirectory() as tmp:
    outer = Path(tmp)
    root = outer / "results"
    (root / "set1").mkdir(parents=True)
    (root / "set1" / "runs.jsonl").write_text(json.dumps({"task": "t", "harness": "pi@acp", "passed": True}) + "\nnot json\n")
    (root / "set1" / "results.md").write_text("# r")
    (root / "set1" / "credential.json").write_text("{}")
    (outer / "outside.txt").write_text("secret")
    (outer / "outside.json").write_text('{"secret": 1}')

    server = ThreadingHTTPServer(("127.0.0.1", 0), serve.make_handler(root))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"

    def get(path):
        try:
            with urllib.request.urlopen(base + path, timeout=10) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()
        except (ValueError, OSError, http.client.HTTPException) as error:  # e.g. a link that is not a valid URL path
            return None, repr(error).encode()

    try:
        # What already worked keeps working.
        status, body = get("/api/data")
        data = json.loads(body)
        expect(status == 200 and [s["name"] for s in data["sets"]] == ["set1"], "/api/data should list set1")
        expect(data["sets"][0]["runs"] == [{"task": "t", "harness": "pi@acp", "passed": True}], "set1 runs should be read")
        expect(get("/raw/set1/results.md") == (200, b"# r"), "/raw/set1/results.md should be served")
        for path in ("/raw/../outside.txt", "/raw/%2e%2e/outside.txt", "/raw/set1/../../outside.txt",
                     "/raw/set1/%2e%2e/%2e%2e/outside.json", "/raw/set1/credential.json", "/raw/set1/runs.py"):
            expect(get(path)[0] == 404, f"{path} should be refused")
        expect(b"credential" not in get("/raw/set1/")[1], "hidden files should not be listed")

        # Symlinks inside the results directory must not reach files outside it.
        (root / "linked").mkdir()
        os.symlink(outer / "outside.json", root / "linked" / "accounts.json")
        os.symlink(outer / "outside.json", root / "linked" / "results.json")
        (root / "linked" / "runs.jsonl").write_text("{}\n")
        os.symlink(outer / "outside.json", root / "set1" / "accounts.json")
        os.symlink(outer, root / "escape")
        status, body = get("/api/data")
        expect(status == 200, "/api/data should still answer with symlinks present")
        expect(b"secret" not in body, "/api/data must not include content read through a symlink out of --results")
        expect(b'"escape"' not in body, "/api/data must not list a set reached through a symlink out of --results")
        expect(get("/raw/escape/outside.txt")[0] == 404, "/raw/escape/outside.txt should be refused")
        os.symlink(outer / "outside.txt", root / "set1" / "leak.txt")
        expect(get("/raw/set1/leak.txt")[0] == 404, "/raw/set1/leak.txt (symlink out) should be refused")

        # Listings must escape names, and every link must open what it names.
        evil = '"><img src=x onerror=alert(1)>'
        (root / evil).mkdir()
        (root / evil / "runs.jsonl").write_text("{}\n")
        (root / "set1" / "a&b<i>.txt").write_text("x")
        (root / "set1" / "two words #1.md").write_text("y")
        for path in ("/raw/", "/raw/set1/"):
            status, body = get(path)
            text = body.decode()
            expect(status == 200, f"{path} listing should answer 200")
            expect("<img" not in text and "<i>" not in text, f"{path} listing must escape names")
        expect(get("/raw/set1/a%26b%3Ci%3E.txt") == (200, b"x"), "a file with & and < in its name should be reachable")
        listing = get("/raw/set1/")[1].decode()
        hrefs = [html.unescape(h) for h in re.findall(r'href="([^"]*)"', listing)]
        wanted = {"results.md": b"# r", "a&b<i>.txt": b"x", "two words #1.md": b"y"}
        for name, content in wanted.items():
            matches = [h for h in hrefs if urllib.request.unquote(h.rsplit("/", 1)[-1]) == name]
            expect(len(matches) == 1, f"listing should link {name!r} once, got {hrefs}")
            for href in matches:
                expect(get(href) == (200, content), f"listing link {href!r} should open {name!r}")
        top = [html.unescape(h) for h in re.findall(r'href="([^"]*)"', get("/raw/")[1].decode())]
        evil_links = [h for h in top if urllib.request.unquote(h).strip("/").split("/")[-1] == evil]
        expect(len(evil_links) == 1, f"/raw/ should link the oddly named set once, got {top}")
        for href in evil_links:
            expect(get(href)[0] == 200, f"/raw/ link {href!r} should open the set it names")
    finally:
        server.shutdown()
        server.server_close()

if failures:
    print("dashboard-containment: FAIL")
    for line in failures:
        print(" -", line)
    sys.exit(1)
print("dashboard-containment: ok")
