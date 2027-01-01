"""Run the real Rust hub, runtime, authenticated adapter and versioned resource API locally."""
from hashlib import sha256
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.smoke import api, port, wait
from tests.evolve_workflow import corpus
from runner.hermes_coding import CodingError, CodingJobs
from evolve.adapter import Binding, MAX_MINUTES, REQUEST_SECONDS
from evolve.workflow import _hand_off, run_step, write_json
from evolve.publish import publish
from examples.shim import Handler

BINARY = ROOT / "target/debug/flywheel"


class BindingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.spec = ROOT / "examples/evolve/retrieval/step.json"
        self.worker = self.base / "worker"
        write_json(self.worker, dict(subscription=dict(provider="chatgpt", owner="author", accounts=["fixture"])))
        self.db = self.base / "hub.sqlite"

    def test_adapter_timeout_covers_every_hosted_example_and_rejects_oversize(self):
        entries = json.loads((ROOT / "examples/evolve/registry.json").read_text())
        self.assertEqual(entries["evolve"]["timeout_seconds"], REQUEST_SECONDS)
        for path in (ROOT / "examples/evolve").glob("*/step.json"):
            Binding(path, ROOT, "HEAD", None, None, self.base)
        spec = self.base / "long.json"
        write_json(spec, dict(budget=dict(wall_clock_minutes=MAX_MINUTES+1)))
        with self.assertRaisesRegex(ValueError, "wall clock"):
            Binding(spec, ROOT, "HEAD", None, None, self.base)

    def test_live_profile_needs_active_local_owner_and_rechecks_on_each_checkpoint(self):
        with self.assertRaisesRegex(ValueError, "session-db"):
            Binding(self.spec, ROOT, "HEAD", None, self.worker, self.base)
        binding = Binding(self.spec, ROOT, "HEAD", None, self.worker, self.base, self.db)
        lease = dict(id="opaque", expires_at=int(time.time())+60)
        run = dict(owner="author", target="local/author", status="running", attempt=1,
                   template_id="user-template-identifier", lease=lease, cursor=0,
                   workflow=dict(steps=[dict(kind="agent", adapter="evolve")]))
        job = dict(run_id="r", lease_id=sha256(b"opaque").hexdigest(), adapter="evolve", attempt=1)
        conn = sqlite3.connect(self.db)
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE runs(id TEXT PRIMARY KEY,snapshot TEXT)")

        def update(**changes):
            with conn:
                conn.execute("INSERT OR REPLACE INTO runs VALUES('r',?)", (json.dumps(dict(run, **changes)),))

        with patch("evolve.adapter.run_step") as step:
            with self.assertRaises(CodingError):
                binding.artifact(job)
            for changes in (dict(owner="other"), dict(target="central"), dict(target="local/other"),
                            dict(status="stopped"), dict(attempt=2), dict(cursor=1),
                            dict(workflow=dict(steps=[dict(kind="agent", adapter="other")])),
                            dict(lease=dict(lease, id="different")), dict(lease=dict(lease, expires_at=0)),
                            dict(lease=dict(lease, renew_until=0))):
                update(**changes)
                with self.subTest(changes=changes), self.assertRaises(CodingError):
                    binding.artifact(job)
            step.assert_not_called()

            def interrupt(*args, paused, **kwargs):
                self.assertFalse(paused())
                (self.base / "PAUSE").touch()
                self.assertTrue(paused())
                (self.base / "PAUSE").unlink()
                update(status="stopped")
                paused()

            update()
            step.side_effect = interrupt
            with self.assertRaisesRegex(CodingError, "active local"):
                binding.artifact(job)
            step.assert_called_once()
            update()
            self.worker.write_text("{}")
            with self.assertRaisesRegex(CodingError, "profile changed"):
                binding.artifact(job)
            step.assert_called_once()


@unittest.skipUnless(BINARY.is_file(), "build the Flywheel hub for the black-box test")
class HubTests(unittest.TestCase):
    def test_pinning_dispatch_and_rejected_proxy(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        key, worker, user, reviewer, local = (secrets.token_urlsafe(36) for _ in range(5))
        shim = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(shim.server_close)
        shim.token, shim.routes = key, {"evolve"}
        shim.evolve_jobs = CodingJobs(base / "receipts.sqlite")
        shim.evolution = Binding(ROOT / "examples/evolve/retrieval/step.json", ROOT, "HEAD", None, None, base)
        threading.Thread(target=shim.serve_forever, daemon=True).start()
        self.addCleanup(shim.shutdown)
        address = f"127.0.0.1:{port()}"
        hub = "http://" + address
        entries = json.loads((ROOT / "examples/evolve/registry.json").read_text())
        entries["evolve"]["endpoint"] = f"http://127.0.0.1:{shim.server_port}/evolve"
        catalog = dict(entries, **{"hermes-coding": {"charge_cents": 1}, "hermes-pr-review": {"charge_cents": 1}})
        write_json(base / "registry", entries)
        write_json(base / "config", dict(adapters=catalog, users=[
            dict(id="author", token=user, role="editor", central_token=worker, worker_token=local, budget_cents=500),
            dict(id="reviewer", token=reviewer, role="reviewer", budget_cents=500)]))
        env = {k: v for k, v in os.environ.items() if not k.startswith("FLYWHEEL_")}
        env.update(FLYWHEEL_CONFIG=str(base / "config"), FLYWHEEL_DB=str(base / "db"),
                   FLYWHEEL_BIND=address, FLYWHEEL_CENTRAL_URL=hub,
                   FLYWHEEL_LOCAL_ADAPTERS=str(base / "registry"), FLYWHEEL_SHIM_TOKEN=key,
                   FLYWHEEL_WORKER_TOKEN=worker)

        def start(mode):
            process = subprocess.Popen([str(BINARY), mode], env=env)
            self.addCleanup(process.wait, 10)
            self.addCleanup(process.terminate)
        start("hub")
        wait(lambda: api(hub, "/mode", ""))
        common = dict(target="central", reviewer="reviewer", brief="Fixture")
        for mode, adapter in (("skill", "hermes-coding"), ("review", "hermes-pr-review")):
            folder = base / mode
            folder.mkdir()
            winner = _hand_off(SimpleNamespace(output=folder), mode, {}, "Preserve observable results.")
            write_json(folder / "report.json", dict(passed=True, mode=mode, winner=winner))
            receipt = publish(folder, ROOT / "templates" / (adapter+".json"), 0, hub, user)
            self.assertTrue(receipt["template_id"])
            run = api(hub, "/api/runs", user, dict(common, template_id=adapter, resource_revision=receipt["revision"]))
            self.assertEqual(run["template_id"], adapter)
            job = api(hub, "/api/worker/claim", worker, dict(run_id=run["id"], adapters=[adapter]))
            self.assertIn("Preserve observable results.", job["instruction"])
            api(hub, f"/api/worker/{run['id']}/finish", worker,
                dict(lease_id=job["lease_id"], result={"Err": "Fixture finished"}))
            api(hub, "/api/runs", user, dict(common, template_id=adapter, resource_revision="missing"), 400)
        template = json.loads((ROOT / "examples/evolve/workflow.json").read_text())
        ident = api(hub, "/api/templates", user, template)["id"]
        run = api(hub, "/api/runs", user, dict(common, template_id=ident))
        start("runtime")

        def finished():
            state = api(hub, "/api/runs/" + run["id"], user)
            return state if state["status"] not in ("queued", "running") else None
        result = wait(finished)
        self.assertEqual(result["status"], "failed", result)
        artifact = result["artifacts"][0]["artifact"]
        self.assertFalse(artifact["tests_passed"])
        self.assertIn("Proxy only", artifact["body"])
        self.assertEqual(len(list((base / "evolve").glob("*/report.json"))), 1)

        # Check a real owner-bound claim against the hub database without opening a connection.
        profile = base / "worker.json"
        write_json(profile, dict(subscription=dict(provider="chatgpt", owner="author", accounts=["fixture"]),
                                 repository="test/repo", checkout=str(ROOT), revision=shim.evolution.pin, model="test"))
        metered = Binding(shim.evolution.spec, ROOT, "HEAD", None, profile, base, base / "db")
        run = api(hub, "/api/runs", user, dict(common, template_id=ident, target="local"))
        job = api(hub, "/api/worker/claim", local, dict(run_id=run["id"], adapters=["evolve"]))
        receipt = dict(job, lease_id=sha256(job["lease_id"].encode()).hexdigest())
        with patch("evolve.workflow.Seats", return_value=SimpleNamespace(model="fixture")):
            self.assertIn("Proxy only", metered.artifact(receipt)["body"])
        api(hub, f"/api/worker/{run['id']}/finish", local,
            dict(lease_id=job["lease_id"], result={"Err": "Fixture finished"}))
        with self.assertRaises(CodingError):
            metered.artifact(receipt)

        # Drive the success path through the same hub, shim and approval API. Only inference is a fixture.
        write_json(base / "cases.json", corpus())
        write_json(base / "review.json", dict(type="evolve", mode="review", corpus="cases.json",
                                              budget=dict(candidates=1)))
        shim.evolution = Binding(base / "review.json", ROOT, "HEAD", None, None, base)

        def answer(messages):
            request = json.loads(messages[-1]["content"])
            if request["operation"] == "review_reflect":
                return json.dumps(dict(text="Look for dropped inputs.")), 30, 8
            file = request["diff"][0]["filename"]
            line = int(file[1])
            hits = request["task"].startswith("Look for dropped") and line in (1, 3, 4)
            findings = [dict(file=file, line=line, regression="Input ignored.")] if hits else []
            return json.dumps(dict(findings=findings)), 12, 4

        seats = SimpleNamespace(complete=answer, model="local-fixture")
        with patch("evolve.adapter.run_step", side_effect=lambda *a, **kw: run_step(*a, seats=seats, **kw)):
            run = api(hub, "/api/runs", user, dict(common, template_id=ident))
            result = wait(finished)
        self.assertEqual(result["status"], "review", result)
        artifact = result["artifacts"][0]["artifact"]
        self.assertTrue(artifact["tests_passed"])
        self.assertIn("Look for dropped inputs.", artifact["body"])
        decision = dict(attempt=result["attempt"], cursor=result["cursor"], decision="approve", note="")
        approved = api(hub, f"/api/runs/{run['id']}/decision", reviewer, decision)
        self.assertEqual(approved["status"], "completed")


if __name__ == "__main__":
    unittest.main()
