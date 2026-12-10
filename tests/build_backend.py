"""FW05 acceptance. NativeContainerTests require Linux Docker with cgroup v2 limits."""
import base64
from copy import deepcopy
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
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "runtime/native-build"
FIXTURES = ROOT / "tests/fixtures/repository-builds"
sys.path[:0] = [str(NATIVE), str(FIXTURES)]
from fixture import create_repository, docker_skip_reason
from isolation import DOCKER, Docker, canonical, digest
from supervisor import Supervisor

IMAGE = "python@sha256:5f0cc9bc924d72614831d2b1575de5d7c4114609a0d42ca60dfc2f0abca10dd6"
DOCKER_SKIP = docker_skip_reason()


class FakeDocker:
    def __init__(self):
        self.offline = False
        self.creates = 0

    def check(self, config):
        if self.offline:
            raise ConnectionError("Fixture outage")

    def create(self, name, config):
        self.creates += 1

    def execute(self, name, config, payload):
        return {"head_sha":payload["base"], "pack":""}

    def remove(self, name):
        pass


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.repo = self.dir / "mirror"
        self.manifest = create_repository(self.repo)
        trace = json.loads((ROOT / "contracts/build-v1/examples/retry-exchange.json").read_text())
        self.submit = trace[0]
        self.inputs = self.submit["inputs"]
        self.inputs["base_sha"] = self.manifest["base_sha"]
        self.inputs["criteria"][0]["test_inputs_digest"] = self.manifest["test_inputs_digest"]
        self.inputs["contract_digest"] = digest(canonical(self.inputs["criteria"]).encode())
        self.config = dict(principal="owner-ada", repository="fixture/calendar", enabled=True,
                           image=self.inputs["runtime_digest"], base_ref="refs/heads/main",
                           mirror=str(self.repo), database=str(self.dir / "backend.sqlite"),
                           timeout_seconds=30, argv=["/bin/true"])

    def bind(self):
        self.inputs["runtime_digest"] = self.config["image"]
        self.identity = self.submit["identity"]
        self.identity["input_digest"] = digest(canonical(self.inputs).encode())
        self.grant = dict(identity=self.identity.copy(), reserved_cents=75, attempt=1)
        return self.grant

    def open(self, engine=None):
        store = Supervisor(self.config, self.grant, docker=engine)
        self.addCleanup(store.db.close)
        return store

    def lookup(self, after=0):
        return dict(protocol="flywheel.build.v1", kind="lookup", identity=self.identity, after_seq=after)

    def cancel(self):
        return dict(protocol="flywheel.build.v1", kind="cancel", identity=self.identity, reason="Owner request")


class ProtocolTests(Fixture):
    def test_lost_acceptance_across_restart_and_duplicate_cancel(self):
        self.bind()
        docker = FakeDocker()
        first = self.open(docker)
        first.exchange(self.submit)  # Accepted; transport discards the reply.
        second = self.open(docker)
        self.assertEqual(second.exchange(self.lookup())[0]["kind"], "lookup_result")
        self.assertEqual(second.exchange(self.submit)[0]["last_seq"], 0)
        ack = second.exchange(self.cancel())
        self.assertEqual(ack, first.exchange(self.cancel()))
        self.assertEqual(ack[0]["disposition"], "stopping")
        self.assertEqual(second.exchange(self.lookup(1))[-1]["status"], "cancelled")
        with self.assertRaisesRegex(ValueError, "unavailable"):
            second.work()
        self.assertEqual(docker.creates, 0)

    def test_authorization_digests_budget_and_outage(self):
        self.bind()
        docker = FakeDocker()
        store = self.open(docker)
        self.assertEqual(store.exchange(dict(self.submit, protocol="unsupported"))[0]["code"], "unsupported")
        denied = deepcopy(self.submit)
        denied["identity"]["repository"] = "other/repo"
        with self.assertRaisesRegex(ValueError, "Unauthorized"):
            store.exchange(denied)
        changed = deepcopy(self.submit)
        changed["inputs"]["budget_cents"] += 1
        self.assertEqual(store.exchange(changed)[0]["code"], "conflict")
        self.grant["reserved_cents"] = 1
        with self.assertRaisesRegex(ValueError, "reservation"):
            self.open(docker).exchange(self.submit)
        docker.offline = True
        with self.assertRaises(ConnectionError):
            store.exchange(self.submit)
        self.assertEqual(store.exchange(self.lookup())[0]["code"], "unknown")
        docker.offline = False
        store.exchange(self.submit)
        docker.offline = True
        with self.assertRaises(ConnectionError):
            store.work()
        self.assertEqual(store.exchange(self.lookup())[0]["last_seq"], 0)
        self.assertEqual(docker.creates, 0)

    def test_pre_dispatch_replacement_fences_old_grant(self):
        self.bind()
        docker = FakeDocker()
        first = self.open(docker)
        first.exchange(self.submit)
        self.grant["attempt"] = 2
        second = self.open(docker)
        second.replace()
        with self.assertRaisesRegex(ValueError, "Stale"):
            first.work()
        second.work()
        replay = first.exchange(self.lookup())
        self.assertTrue(all(frame["attempt"] == 2 for frame in replay))
        self.assertEqual(replay[-1]["status"], "no_change")
        self.assertEqual(docker.creates, 1)
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            second.replace()

    def test_cancel_on_either_side_of_candidate_handoff(self):
        self.bind()
        docker = FakeDocker()
        store = self.open(docker)
        candidate = {"head_sha": "c" * 40, "pack": "fixture"}
        with patch.object(docker, "execute", return_value=candidate):
            store.exchange(self.submit)
            store.work()
            self.assertEqual(store.exchange(self.cancel())[0]["disposition"], "stopping")
            with self.assertRaisesRegex(ValueError, "No candidate"):
                store.candidate()
            self.identity["operation_id"] = "op-2"
            self.bind()
            second = self.open(docker)
            second.exchange(self.submit)
            second.work()
            self.assertEqual(second.candidate(), candidate)
            self.assertEqual(second.exchange(self.cancel())[0]["disposition"], "reconcile_delivery")

    def test_missing_isolation_refuses_admission(self):
        self.bind()
        store = self.open()
        unsupported = dict(CgroupVersion="2", MemoryLimit=False, PidsLimit=True, CpuCfsQuota=True,
                           SecurityOptions=["seccomp"])
        with patch("isolation.run", return_value=json.dumps(unsupported).encode()):
            with self.assertRaisesRegex(ValueError, "cgroup"):
                store.exchange(self.submit)
        self.assertEqual(store.exchange(self.lookup())[0]["code"], "unknown")

    def test_lost_broker_receipt_retains_spend_and_fences_retry(self):
        self.config["provider"] = {"socket": str(self.dir / "missing"), "max_cents": 20}
        self.bind()
        docker = FakeDocker()
        store = self.open(docker)
        store.exchange(self.submit)
        with self.assertRaises(OSError):
            store.work()
        events = store.exchange(self.lookup())[1:]
        self.assertEqual(events[-1]["status"], "failed")
        self.assertFalse(any(e["kind"] == "usage" for e in events))
        with self.assertRaisesRegex(ValueError, "unavailable"):
            store.work()
        self.assertEqual(docker.creates, 0)


@unittest.skipIf(DOCKER_SKIP, DOCKER_SKIP)
class NativeContainerTests(Fixture):
    @classmethod
    def setUpClass(cls):
        # A missing isolation facility makes the complete acceptance command fail.
        subprocess.run(DOCKER + ["pull", IMAGE], check=True, stdout=subprocess.DEVNULL)
        cls.image_id = subprocess.check_output(DOCKER + ["image","inspect","--format","{{.Id}}",IMAGE],
                                               text=True).strip()
        Docker().check({"image": cls.image_id})

    def cli_args(self, action):
        cfg, grant = self.dir / "profile.json", self.dir / "grant.json"
        cfg.write_text(canonical(self.config))
        grant.write_text(canonical(self.grant))
        return [sys.executable, "-E", "-s", str(NATIVE / "supervisor.py"),
                "--config", str(cfg), "--grant", str(grant), action]

    def test_pinned_build_with_scoped_provider_and_dependency(self):
        self.config["image"] = self.image_id
        deps = FIXTURES / "regression.patch"
        self.config["dependency"] = dict(path=str(deps), digest=digest(deps.read_bytes()))
        self.config["argv"] = ["/usr/local/bin/python3","-c", """
import os, pathlib, subprocess, sys
assert not any(k in os.environ for k in ('GITHUB_TOKEN','AWS_SECRET_ACCESS_KEY','FLYWHEEL_WORKER_TOKEN'))
assert not pathlib.Path('/var/run/docker.sock').exists()
assert sorted(os.listdir('/sys/class/net')) == ['lo']
subprocess.run(['git','apply','/work/dependencies'], check=True)
subprocess.run([sys.executable, '-B', 'test_weekend.py'], check=True)
"""]
        address = str(self.dir / "model.sock")
        self.config["provider"] = dict(socket=address, max_cents=20)
        self.bind()
        store = self.open()
        calls = []
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(address)
            listener.listen(1)
            listener.settimeout(30)

            def serve():
                conn, _ = listener.accept()
                with conn, conn.makefile("rb") as stream:
                    calls.append(json.loads(stream.readline()))
                    reply = dict(identity=self.identity, total_cents=8,
                                 patch=base64.b64encode((FIXTURES / "known-fix.patch").read_bytes()).decode())
                    conn.sendall(canonical(reply).encode() + b"\n")

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            store.exchange(self.submit)
            env = dict(os.environ, GITHUB_TOKEN="synthetic", AWS_SECRET_ACCESS_KEY="synthetic",
                       FLYWHEEL_WORKER_TOKEN="synthetic")
            subprocess.run(self.cli_args("work"), check=True, env=env, timeout=60)
            thread.join(2)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["max_cents"], 20)
        self.assertEqual(calls[0]["identity"], self.identity)
        events = store.exchange(self.lookup())
        self.assertEqual(events[-2]["total_cents"], 8)
        candidate = store.candidate()
        self.assertEqual(events[-1]["head_sha"], candidate["head_sha"])
        # Import the synthetic result into its fixture mirror and verify its parent and contents.
        subprocess.run(["git","-C",str(self.repo),"index-pack","--stdin"],
                       input=base64.b64decode(candidate["pack"]), check=True, stdout=subprocess.DEVNULL)
        def git(*args):
            return subprocess.check_output(["git","-C",str(self.repo),*args])
        head = candidate["head_sha"]
        self.assertEqual(git("rev-parse",head+"^").decode().strip(), self.manifest["base_sha"])
        self.assertEqual(git("show",head+":business_days.py"), git("show","fixture/fixed:business_days.py"))
        self.assertEqual(subprocess.check_output(DOCKER + ["ps","-aq","--filter","name="+store.name]), b"")
        with self.assertRaisesRegex(ValueError, "unavailable"):
            store.work()

    def test_cancel_a_running_container_from_reconnected_client(self):
        self.config.update(image=self.image_id, argv=["/bin/sleep","60"], timeout_seconds=50)
        self.bind()
        store = self.open()
        store.exchange(self.submit)
        proc = subprocess.Popen(self.cli_args("work"), stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and proc.poll() is None:
                if subprocess.check_output(DOCKER + ["ps","-q","--filter","name="+store.name]).strip():
                    break
                time.sleep(.1)
            else:
                self.fail("Container did not start")
            self.assertEqual(store.exchange(self.cancel())[0]["disposition"], "stopping")
            proc.wait(timeout=10)
            self.assertEqual(store.exchange(self.lookup())[-1]["status"],"cancelled")
            self.assertEqual(subprocess.check_output(DOCKER + ["ps","-aq","--filter","name="+store.name]), b"")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            Docker().remove(store.name)


if __name__ == "__main__":
    unittest.main()
