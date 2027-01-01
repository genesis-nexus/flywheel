"""Exercise the subscription worker boundary without personal accounts or model spend."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from contextlib import closing

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runner.hermes_coding import load_profile
from runner.console_service import CodingConsole
from runner.subscriptions import authorize, hermes_command, worker_command
from runner.subscription_transport import check_connection, patience


class SubscriptionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.sub = {"provider": "copilot", "owner": "developer"}
        self.raw = dict(repository="acme/test", checkout=".", revision="a"*40, hermes_image="agent",
                        verifier_image="verifier", check="/opt/check", model="selected", subscription=self.sub)
        self.profile = self.load(self.raw)

    def load(self, raw):
        file = self.home / "profile.json"
        file.write_text(json.dumps(raw))
        return load_profile(file)

    def test_config_is_explicit_legacy_profiles_work(self):
        self.assertEqual(self.profile["network"],"none")
        self.assertEqual(self.profile["base_url"],"subscription://copilot")
        for change in ({"key_env":"API"}, {"base_url":"http://other/v1"}, {"network":"elsewhere"},
                       {"subscription":{"provider":"claude","owner":"developer"}}):
            with self.assertRaises(ValueError):
                self.load({**self.raw, **change})
        raw = self.raw.copy()
        raw.pop("subscription")
        profile = self.load(dict(raw, network="model-net", base_url="http://model/v1"))
        self.assertEqual(hermes_command(profile,[])[0],"hermes")
        self.assertEqual(worker_command(profile,["docker"]),["docker"])
        local = load_profile(self.home / "profile.json", ("chatgpt","developer","chosen"))
        self.assertEqual(local["base_url"],"subscription://chatgpt")
        self.assertEqual((local["model"], local["network"]), ("chosen","none"))

    def test_transport_honors_the_subscriptions_directory_override(self):
        from runner.subscription_transport import connection
        with tempfile.TemporaryDirectory() as tmp:
            home, root = Path(tmp) / "home", Path(tmp) / "custom"
            for base, port in ((home / ".flywheel-subscriptions", 1111), (root, 2222)):
                folder = base / "accounts" / "a1"
                folder.mkdir(parents=True)
                for d in (base, base / "accounts", folder):
                    d.chmod(0o700)
                record = folder / "chatgpt.json"
                record.write_text(json.dumps({"port": port, "token": "a" * 64}))
                record.chmod(0o600)
            # Path.home() reads USERPROFILE on Windows and HOME elsewhere.
            with patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)}):
                os.environ.pop("FLYWHEEL_SUBSCRIPTIONS_DIR", None)
                self.assertEqual(connection("chatgpt", "a1")["port"], 1111)
                os.environ["FLYWHEEL_SUBSCRIPTIONS_DIR"] = str(root)
                self.assertEqual(connection("chatgpt", "a1")["port"], 2222)

    def test_deep_reasoning_waits_longer_than_the_bridge(self):
        waits = [patience(json.dumps({"reasoning_effort": e}).encode()) for e in (None, "medium", 3, " HIGH ", "max")]
        self.assertEqual(waits, [155, 155, 155, 620, 620])
        self.assertEqual([patience(body) for body in (b"{}", b"[]", b"not json")], [155, 155, 155])

    def pooled_run(self, statuses):
        """Drive the pooled transport through one completion per bridge status; return the pool's rest calls."""
        from runner import subscription_transport
        child = ("import base64, json, sys\n"
                 "sys.stdin.readline()\n"
                 "body = base64.b64encode(json.dumps({'model': 'selected'}).encode()).decode()\n"
                 f"for _ in range({len(statuses)}):\n"
                 "    print(json.dumps({'kind': 'completion', 'data': body}), flush=True)\n"
                 "    sys.stdin.readline()\n"
                 "print(json.dumps({'kind': 'result', 'status': 0, 'data': ''}), flush=True)\n")
        replies = iter(statuses)
        stdin = type("In", (), {"buffer": io.BytesIO(b"prompt")})()
        stdout = type("Out", (), {"buffer": io.BytesIO()})()
        with patch.object(subscription_transport, "connection", return_value={}), \
             patch.object(subscription_transport, "desktop",
                          side_effect=lambda *a, **k: (next(replies), "application/json", b"{}")), \
             patch("runner.account_pool.Pool") as pool, \
             patch.object(sys, "stdin", stdin), patch.object(sys, "stdout", stdout), \
             patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(subscription_transport.run("chatgpt", "selected", [sys.executable, "-c", child],
                                                        "a1", pooled=True), 0)
        return [c.args for c in pool.return_value.rest.call_args_list]

    def test_a_plan_limit_rests_the_seat_on_the_first_reply(self):
        self.assertEqual(self.pooled_run([429]), [("a1", 429)])
        self.assertEqual(self.pooled_run([503]), [("a1", 503)])

    def test_a_transient_bridge_error_needs_three_failures_in_a_row(self):
        self.assertEqual(self.pooled_run([500]), [])
        self.assertEqual(self.pooled_run([500, 500]), [])
        self.assertEqual(self.pooled_run([500, 200, 500, 500]), [])
        self.assertEqual(self.pooled_run([500, 500, 500]), [("a1", 500)])

    def test_only_the_owners_live_local_lease_can_spend(self):
        db = self.home / "hub.sqlite"
        run = dict(owner="developer",target="local/developer",status="running",attempt=1,
                   template_id="hermes-coding",lease={"id":"l", "expires_at":int(time.time())+30})
        job = dict(run_id="r",lease_id="l",attempt=1,adapter="hermes-coding")
        with closing(sqlite3.connect(db)) as c:
            c.execute("CREATE TABLE runs(id TEXT PRIMARY KEY, snapshot TEXT)")
            c.execute("INSERT INTO runs VALUES('r',?)",(json.dumps(run),))
            c.commit()
            authorize(db,self.profile,job,"hermes-coding")
            for changes in (dict(owner="other"),dict(target="central"),dict(target="local/other"),
                            dict(status="review"),dict(attempt=2),dict(template_id="other"),
                            dict(lease={"id":"different","expires_at":time.time()+5}),
                            dict(lease={"id":"l","expires_at":0})):
                c.execute("UPDATE runs SET snapshot=?",(json.dumps({**run,**changes}),))
                c.commit()
                with self.assertRaises(ValueError):
                    authorize(db,self.profile,job,"hermes-coding")
        with self.assertRaises(ValueError):
            authorize(None,self.profile,job,"hermes-coding")

    @unittest.skipIf(os.name == "nt", "The stand-in for the Linux container CLI uses a POSIX executable")
    def test_real_host_guest_model_roundtrip_and_missing_connection(self):
        seen = []
        token = "a"*64
        class Model(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass

            def do_GET(self):
                assert self.headers["Authorization"] == "Bearer " + token
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"model":"selected"}')

            def do_POST(self):
                assert self.path == "/copilot/v1/chat/completions"
                assert self.headers["Authorization"] == "Bearer " + token
                seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.send_header("Content-Type","application/json")
                self.end_headers()
                self.wfile.write(b'{"choices":[{"message":{"content":"verified"}}]}')

        server = ThreadingHTTPServer(("127.0.0.1",0), Model)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        config = self.home / ".flywheel-subscriptions"
        config.mkdir(mode=0o700)
        record = config / "copilot.json"
        record.write_text(json.dumps(dict(port=server.server_port,token=token)))
        record.chmod(0o600)
        hermes = self.home / "hermes"
        hermes.write_text("""#!/usr/bin/env python3
import json, os, sys, urllib.request
assert sys.stdin.read() == 'from Flywheel'
assert os.environ['OPENAI_API_KEY'] == 'local-session'
url = sys.argv[sys.argv.index('--base-url')+1]
assert url.startswith('http://127.0.0.1:')
body = {'model':'selected','messages':[{'role':'user','content':'hello'}]}
with urllib.request.urlopen(urllib.request.Request(url + '/chat/completions', data=json.dumps(body).encode())) as result:
    print(json.load(result)['choices'][0]['message']['content'])
""")
        hermes.chmod(0o700)
        with patch.dict(os.environ, {"HOME":str(self.home),"USERPROFILE":str(self.home),
                                     "PATH":str(self.home)+os.pathsep+os.environ["PATH"]}):
            check_connection("copilot","selected")
            profile_path = self.home / "worker.json"
            console = CodingConsole(self.home / "hub.sqlite", profile_file=profile_path)
            developer = {"id":"developer", "role":"editor"}
            route = "/api/coding/profile"
            view = console.route("GET",route,{},developer,local=True)
            self.assertIn(dict(provider="copilot", model="selected"),view["connections"])
            self.assertEqual(console.route("GET",route,{},developer)["connections"],[])
            checkout = self.home / "checkout"
            checkout.mkdir()
            git = ["git", "-C", str(checkout)]
            subprocess.run([*git, "init", "-q"], check=True)
            subprocess.run([*git, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                            "commit", "-q", "--allow-empty", "-m", "fixture"], check=True)
            revision = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
            payload = dict(checkout=str(checkout), repository="acme/test", revision=revision,
                           model_source="copilot", model="browser-input", base_url="http://unused/v1")
            with patch.object(console,"run_check",return_value=True):
                with self.assertRaisesRegex(ValueError,"Connect this subscription"):
                    console.route("POST",route,dict(payload,model_source="chatgpt"),developer,local=True)
                result = console.route("POST",route,payload,developer,local=True)
                self.assertEqual(result["model_source"],"copilot")
                self.assertTrue(result["pending"])
                checks = console.route("POST",route+"/check",payload,developer,local=True)["checks"]
                self.assertNotIn("Model network",[check["label"] for check in checks])
            saved = json.loads(profile_path.read_text())
            self.assertEqual(saved["subscription"],self.sub)
            self.assertNotIn("base_url",saved)
            self.assertNotIn("network",saved)
            self.assertEqual(load_profile(profile_path)["model"],"selected")
            cli_record = config / "copilot-cli.json"
            cli_record.write_bytes(record.read_bytes())
            cli_record.chmod(0o600)
            with patch.object(console,"run_check",return_value=True):
                result = console.route("POST",route,dict(payload,model_source="copilot-cli"),developer,local=True)
            self.assertEqual(result["model_source"],"copilot-cli")
            cli_profile = load_profile(profile_path)
            self.assertEqual(cli_profile["subscription"],dict(provider="copilot-cli", owner="developer"))
            self.assertEqual(cli_profile["network"],"none")
            with self.assertRaises(ValueError):
                check_connection("copilot","other-model")
            entry,args = hermes_command(self.profile,[])
            self.assertEqual(entry,"python3")
            engine = os.environ.get("FLYWHEEL_SUBSCRIPTION_ENGINE")
            if engine:
                image = "localhost/flywheel-subscription-fixture:test"
                build = self.home / "image"
                build.mkdir()
                (build / "hermes").write_bytes(hermes.read_bytes())
                (build / "Dockerfile").write_text("FROM docker.io/library/python:3.12-alpine\n"
                                                  "COPY --chmod=755 hermes /usr/local/bin/hermes\n")
                subprocess.run([engine,"build","-q","-t",image,str(build)],check=True,timeout=180)
                command = [engine,"run","--rm","-i","--network","none","--read-only","--cap-drop=ALL",
                           "--user","65532:65532","--tmpfs","/tmp:rw,mode=1777",
                           "--entrypoint",entry,image,*args]
            else:
                command = [sys.executable,*args]
            actual = worker_command(self.profile,command)
            def invoke():
                try:
                    return subprocess.run(actual, input=b"from Flywheel", capture_output=True, timeout=60)
                except subprocess.TimeoutExpired as expired:
                    raise AssertionError(
                        f"the subscription transport did not finish in 60s: {actual!r}\n"
                        f"stdout: {(expired.stdout or b'')[-2000:]!r}\n"
                        f"stderr: {(expired.stderr or b'')[-2000:]!r}") from None
            success = invoke()
            self.assertEqual(success.returncode,0,success.stderr)
            self.assertEqual(success.stdout,b"verified\n")
            record.unlink()
            self.assertNotEqual(invoke().returncode,0)
            self.assertEqual(len(seen),1)


if __name__ == "__main__":
    unittest.main()
