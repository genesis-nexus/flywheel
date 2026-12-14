"""Hidden check for intake-pause-switch, derived from test_dispatch_pause_switches (5547040) and
test_pause_file_location (38bf98e) in tests/intake_sources.py.

Works on a private copy of the checkout so it can create <checkout>/.flywheel/PAUSE. Launches go to a real loopback
fake hub that counts POST /api/runs, and dispatch runs from an unrelated working directory.
"""
import base64
import json
import logging
import os
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

failures = []


def expect(ok, message):
    if not ok:
        failures.append(message)


class Hub(BaseHTTPRequestHandler):
    launches = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        type(self).launches.append((self.path, json.loads(body or b"{}")))
        data = b"{}"
        # Like a hub that accepted the request but whose receipt never reached intake: the launch stays pending.
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


class Records(logging.Handler):
    def __init__(self):
        super().__init__(logging.WARNING)
        self.records = []

    def emit(self, record):
        self.records.append(record)


for name in ("FLYWHEEL_PAUSE", "FLYWHEEL_IDENTITY_PROFILE", "FLYWHEEL_ORCHESTRATION_DSN"):
    os.environ.pop(name, None)

with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    checkout = tmp / "checkout"
    shutil.copytree(Path.cwd(), checkout, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    elsewhere = tmp / "elsewhere"
    elsewhere.mkdir()
    sys.path.insert(0, str(checkout))
    os.chdir(elsewhere)  # the pause location must not depend on the working directory

    from intake.service import Intake  # noqa: E402
    from intake.store import db  # noqa: E402

    hub = ThreadingHTTPServer(("127.0.0.1", 0), Hub)
    threading.Thread(target=hub.serve_forever, daemon=True).start()
    records = Records()
    logging.getLogger().addHandler(records)
    try:
        path = tmp / "hub.sqlite"
        with db(path) as c:
            c.executescript((checkout / "db" / "schema.sql").read_text())
            c.execute("INSERT INTO templates VALUES('build','{}')")
        owner = {"id": "dev", "role": "editor", "central_token": "fixture", "token": "fixture"}
        service = Intake(path, {"users": [owner]}, {}, f"http://127.0.0.1:{hub.server_port}")
        source = service.create("dev", dict(kind="upload", target="central", template="build", reviewer="dev",
                                            repository="o/r"), False)["id"]
        csv = base64.b64encode(b"ID,Title,Criteria\n1,Checkout,Verify totals\n2,Refunds,Verify refunds\n").decode()
        service.action("dev", "upload", {"source": source, "name": "work.csv", "bytes": csv})
        for row in service.state("dev")["items"]:
            service.action("dev", "accept", dict(source=source, id=row["id"], revision=row["revision"],
                                                 brief="Verify " + row["id"]))
        queued = service.state("dev")["runs"]
        expect(len(queued) == 2, f"setup: two launches should be queued, got {len(queued)}")

        def dispatch():
            Hub.launches.clear()
            records.records.clear()
            service.dispatch()
            return [p for p, _ in Hub.launches], [r for r in records.records if r.levelno >= logging.WARNING]

        launched, _ = dispatch()
        expect(launched == ["/api/runs", "/api/runs"], f"unpaused: both queued launches should go to the hub, got {launched}")

        def paused(label):
            launched, warnings = dispatch()
            expect(launched == [], f"{label}: no launch may reach the hub while paused, got {launched}")
            expect(len(warnings) == 1, f"{label}: one warning per paused dispatch pass, got {len(warnings)}")
            expect(service.state("dev")["runs"] == queued, f"{label}: the queue must be left as it was")

        os.environ["FLYWHEEL_PAUSE"] = "1"
        paused("FLYWHEEL_PAUSE=1")
        del os.environ["FLYWHEEL_PAUSE"]

        launched, warnings = dispatch()
        expect(len(launched) == 2 and not warnings, f"env switch cleared: dispatch should resume, got {launched}")

        # A PAUSE file in the working directory is not the switch; the one in the checkout is.
        (elsewhere / ".flywheel").mkdir()
        (elsewhere / ".flywheel" / "PAUSE").touch()
        launched, _ = dispatch()
        expect(len(launched) == 2, f"a .flywheel/PAUSE in the working directory must not pause dispatch, got {launched}")

        pause = checkout / ".flywheel" / "PAUSE"
        pause.parent.mkdir(exist_ok=True)
        pause.touch()
        paused("<checkout>/.flywheel/PAUSE")
        pause.unlink()

        launched, warnings = dispatch()
        expect(len(launched) == 2 and not warnings, f"pause file removed: dispatch should resume, got {launched}")
    finally:
        logging.getLogger().removeHandler(records)
        hub.shutdown()
        hub.server_close()

if failures:
    print("intake-pause-switch: FAIL")
    for line in failures:
        print(" -", line)
    sys.exit(1)
print("intake-pause-switch: ok")
