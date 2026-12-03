"""Exercise the shipped corporate configuration through hosted admission on loopback."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from build_identity import encode
from smoke import api, port, wait

ROOT = Path(__file__).resolve().parents[1]


class CorporatePilot(unittest.TestCase):
    def test_source_to_scoped_worker(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = Path(tmp.name)
        shutil.copytree(ROOT / "examples/corporate-build", cfg, dirs_exist_ok=True)

        def read(name):
            return json.loads((cfg / name).read_text())

        def write(name, value):
            (cfg / name).write_text(json.dumps(value))

        profile = read("profile.json")
        self.assertFalse(profile["enabled"])
        profile.update(enabled=True, repository_id=27, base_sha="a"*40, image="sha256:" + "b"*64)
        criterion = profile["criteria"][0]
        test = profile["profiles"][criterion["profile"]]
        test["digest"] = criterion["test_inputs_digest"] = "sha256:" + "c"*64
        write("profile.json", profile)
        users = read("hub.json")
        for user in users["users"]:
            for k in ("token", "central_token"):
                if k in user:
                    user[k] = secrets.token_urlsafe()
        write("hub.json", users)
        identity = read("identity.json")
        key = Ed25519PrivateKey.generate()
        identity["keys"] = {"test": encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))}
        write("identity.json", identity)
        owner = profile["principal"]
        subject = next(s for s, u in identity["subjects"].items() if u == owner)
        claims = dict(iss=identity["issuer"], aud=identity["audience"], sub=subject, exp=int(time.time())+600)
        signing = encode(b'{"alg":"EdDSA","kid":"test"}') + "." + encode(json.dumps(claims).encode())
        bearer = signing + "." + encode(key.sign(signing.encode()))
        (cfg / owner).write_text(bearer)

        source = read("source.json")
        connections = read("connections.json")
        connection = connections[source["connection"]]
        seen = []
        class Jira(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((self.path, self.headers["Authorization"], body))
                issue = dict(id="101", key="PILOT-1", fields=dict(project={"key":"PILOT"},
                             summary="Pilot defect", description=criterion["assertion"], updated="v1",
                             status={"name":source["ready"]}))
                payload = json.dumps(dict(startAt=0, total=1, issues=[issue])).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", str(cfg/"key.pem"), "-out", str(cfg/"cert.pem")], check=True, capture_output=True)
        jira = ThreadingHTTPServer(("127.0.0.1", 0), Jira)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cfg/"cert.pem", cfg/"key.pem")
        jira.socket = tls.wrap_socket(jira.socket, server_side=True)
        threading.Thread(target=jira.serve_forever, daemon=True).start()
        self.addCleanup(jira.server_close)
        self.addCleanup(jira.shutdown)
        connection.update(site=f"https://127.0.0.1:{jira.server_port}/jira", deployment="data_center")
        write("connections.json", connections)
        subprocess.run([sys.executable, "scripts/check_build_setup.py", str(cfg)], cwd=ROOT, check=True)
        ports = set()
        while len(ports) < 4:
            ports.add(port())
        hub, local, central_gateway, local_gateway = ports
        def url(p):
            return f"http://127.0.0.1:{p}"
        env = dict(os.environ, FLYWHEEL_DB=str(cfg/"control.sqlite"), FLYWHEEL_CONFIG=str(cfg/"hub.json"),
                   FLYWHEEL_BUILD_PROFILE=str(cfg/"profile.json"), FLYWHEEL_IDENTITY_PROFILE=str(cfg/"identity.json"))
        def start(args, **settings):
            proc = subprocess.Popen(args, cwd=ROOT, env={**env, **settings})
            self.addCleanup(proc.wait, 10)
            self.addCleanup(proc.terminate)

        binary = os.environ.get("FLYWHEEL_TEST_BINARY", str(ROOT/"target/debug/flywheel"))
        start([binary, "hub"], FLYWHEEL_BIND=f"127.0.0.1:{hub}")
        wait(lambda: api(url(hub), "/api/state", bearer))
        start([binary, "local"], FLYWHEEL_BIND=f"127.0.0.1:{local}", FLYWHEEL_CENTRAL_URL=url(hub))
        wait(lambda: api(url(local), "/api/state", bearer))
        start([sys.executable, "-m", "intake.gateway", "--connections", str(cfg/"connections.json"),
               "--hub-backend-port", str(hub), "--local-backend-port", str(local),
               "--hub-port", str(central_gateway), "--local-port", str(local_gateway)],
              FLYWHEEL_INTAKE_TOKENS=str(cfg), SSL_CERT_FILE=str(cfg/"cert.pem"), CORP_JIRA_TOKEN="mock-jira")
        front = url(local_gateway)
        wait(lambda: api(front, "/api/state", bearer))
        preview = api(front, "/api/intake/preview", bearer, source)
        self.assertEqual(preview["matches"], 1)
        src = api(front, "/api/intake/create", bearer, source)["id"]
        item = api(front, "/api/intake/state", bearer)["items"][0]
        api(front, "/api/intake/accept", bearer, dict(source=src, id=item["id"], brief=item["brief"], revision=item["revision"]))
        grant = api(url(central_gateway), "/api/identity/grants", bearer,
                    dict(audience="worker", target=source["target"], ttl_seconds=60))
        jobs = wait(lambda: api(url(central_gateway), "/api/worker/builds", grant["token"]))
        self.assertEqual(len(jobs), 1)
        inputs = jobs[0]["submit"]["inputs"]
        self.assertEqual((inputs["source_id"], inputs["repository"], inputs["base_sha"]),
                         ("jira/PILOT-1", source["repository"], profile["base_sha"]))
        self.assertEqual(seen[0][:2], ("/jira/rest/api/2/search", "Bearer mock-jira"))
        self.assertIn("project in (PILOT)", seen[0][2]["jql"])


if __name__ == "__main__":
    unittest.main()
