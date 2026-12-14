"""desktop/subscriptions/accounts-status.py: account states for the orchestrator, never token contents.

A fake accounts directory uses the headless.js layout (<root>/accounts/<name>/credential.json and the bridge
descriptor chatgpt.json) and a pool state accounts.json like the benchmark's. A fake bridge answers 401 to
unauthenticated requests on loopback, as bridge.js does.
"""
import builtins
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SCRIPT = ROOT / "desktop" / "subscriptions" / "accounts-status.py"
spec = importlib.util.spec_from_file_location("accounts_status_script", SCRIPT)
accounts_status = importlib.util.module_from_spec(spec)
spec.loader.exec_module(accounts_status)

TOKEN = "tok-SECRET-4f1e9c0b7a6d5e3f2a1b0c9d8e7f6a5b"
BRIDGE_TOKEN = "ab" * 32


class Bridge(BaseHTTPRequestHandler):
    seen = []

    def do_GET(self):
        Bridge.seen.append((self.path, self.headers.get("Authorization")))
        body = json.dumps({"error": {"message": "The desktop connection is private"}}).encode()
        self.send_response(401)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def closed_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class AccountsStatus(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / ".flywheel-subscriptions"
        self.out = Path(temp.name) / "results"
        self.out.mkdir()
        self.server = HTTPServer(("127.0.0.1", 0), Bridge)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        Bridge.seen = []
        self.now = time.time()
        self.until = int(self.now) + 1800
        live, dead = self.server.server_address[1], closed_port()
        self.account("a1", live)                       # ok
        self.account("a2", live)                       # cooldown
        self.account("a3", live)                       # needs_login (rejected sign-in)
        self.account("a4", dead)                       # signed in, bridge not running
        self.account("a5", None, credential=False)     # never finished sign-in
        self.account("a6", live)                       # cooldown already over
        (self.out / "accounts.json").write_text(json.dumps({
            "a1": {"until": 0, "needs_login": False, "reason": ""},
            "a2": {"until": self.until, "needs_login": False, "reason": "plan limit (429)"},
            "a3": {"until": 0, "needs_login": True, "reason": "sign-in rejected (401)"},
            "a6": {"until": self.now - 60, "needs_login": False, "reason": "plan limit (429)"},
        }))

    def account(self, name, port, credential=True):
        directory = self.root / "accounts" / name
        directory.mkdir(parents=True, mode=0o700)
        if credential:
            (directory / "credential.json").write_text(json.dumps({
                "access": TOKEN, "refresh": TOKEN + "-refresh", "id": TOKEN + "-id", "client": "c", "subject": "s"}))
        (directory / "pending.json").write_text(json.dumps({"verifier": TOKEN, "state": TOKEN}))
        if port is not None:
            (directory / "chatgpt.json").write_text(json.dumps({"port": port, "token": BRIDGE_TOKEN}))

    def run_script(self, *extra):
        env = dict(os.environ, FLYWHEEL_SUBSCRIPTIONS_DIR=str(self.root))
        return subprocess.run([sys.executable, str(SCRIPT), "--state", str(self.out / "accounts.json"), *extra],
                              capture_output=True, text=True, env=env, timeout=30)

    def test_states_and_bridges(self):
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads(done.stdout)
        self.assertEqual(result, {
            "a1": {"bridge_reachable": True, "state": "ok", "cooldown_until": None},
            "a2": {"bridge_reachable": True, "state": "cooldown", "cooldown_until": accounts_status.iso(self.until)},
            "a3": {"bridge_reachable": True, "state": "needs_login", "cooldown_until": None},
            "a4": {"bridge_reachable": False, "state": "ok", "cooldown_until": None},
            "a5": {"bridge_reachable": False, "state": "needs_login", "cooldown_until": None},
            "a6": {"bridge_reachable": True, "state": "ok", "cooldown_until": None},
        })
        self.assertTrue(result["a2"]["cooldown_until"].endswith("Z"))
        # Probed on the real status route, without the bridge session token.
        self.assertTrue(Bridge.seen)
        self.assertTrue(all(p == "/chatgpt/status" and auth is None for p, auth in Bridge.seen))

    def test_default_state_is_runner_pool(self):
        (self.root / "pool.json").write_text(json.dumps({
            "a1": {"until": self.until, "needs_login": False, "reason": "plan limit (429)", "lease": None, "uses": 2}}))
        env = dict(os.environ, FLYWHEEL_SUBSCRIPTIONS_DIR=str(self.root))
        done = subprocess.run([sys.executable, str(SCRIPT)], capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["a1"]["state"], "cooldown")

    def test_malformed_state_is_an_error(self):
        (self.out / "accounts.json").write_text("[1, 2]")
        done = self.run_script()
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(done.stdout, "")

    def test_token_never_printed(self):
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        for secret in (TOKEN, BRIDGE_TOKEN):
            self.assertNotIn(secret, done.stdout)
            self.assertNotIn(secret, done.stderr)
        # Also when the state is unreadable.
        (self.out / "accounts.json").write_text("{")
        done = self.run_script()
        self.assertNotIn(TOKEN, done.stdout + done.stderr)

    def test_credential_files_never_opened(self):
        opened = []
        real_builtin, real_io = builtins.open, io.open

        def spy(real):
            def wrapper(file, *args, **kwargs):
                opened.append(str(file))
                return real(file, *args, **kwargs)
            return wrapper

        state = accounts_status.load_state(self.out / "accounts.json")
        with patch.object(builtins, "open", spy(real_builtin)), patch.object(io, "open", spy(real_io)):
            result = accounts_status.status(self.root, state, self.now)
        self.assertEqual(result["a1"]["state"], "ok")
        self.assertFalse([f for f in opened if f.endswith(("credential.json", "pending.json"))], opened)


if __name__ == "__main__":
    unittest.main()
