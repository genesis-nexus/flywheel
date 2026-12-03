"""Adaptive tools, two-arm accounting and native broker contract."""

import base64
import json
import socket
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch as mock_patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "runtime/native-build")]
from broker import broker_timeout, provider_patch

from benchmarks.repository_context.agent_demo import ScriptedDriver
from benchmarks.repository_context.agent_pilot import campaign, report
from benchmarks.repository_context.meter import append_event, read_events
from benchmarks.repository_context.snapshot import Grant, Snapshot, canonical, digest
from runtime.repository_agent import build_patch_reply
from runtime.repository_tools import RepositoryTools


class AgentTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.driver = ScriptedDriver(self.work)
        self.profile = self.driver.profile()
        self.task = self.profile["tasks"][0]
        grant = Grant(**self.task["grant"])
        self.snap = Snapshot(
            self.task["mirror"], grant, owner=grant.owner, repository=grant.repository, sha=grant.sha
        )

    def run_campaign(self, driver=None, source="scripted-fixture"):
        return campaign(
            self.work / "runs", self.profile, driver or self.driver, source=source, driver_digest="0" * 64
        )

    def test_direct_read_map_search_and_lazy_index(self):
        cache = self.work / "indices"
        control = RepositoryTools(self.snap)
        optional = RepositoryTools(self.snap, sqlite_cache=cache)
        self.assertEqual(control.initial_map(), optional.initial_map())
        self.assertEqual(control.definitions, optional.definitions[:-1])
        args = {"path": "business_days.py", "start": 8, "end": 8}
        self.assertIn("weekday() <= 5", optional.call("read_lines", args)["lines"][0]["text"])
        self.assertEqual(
            control.call("search", {"text": "weekday()"}), optional.call("search", {"text": "weekday()"})
        )
        self.assertFalse(cache.exists())
        with self.assertRaises(ValueError):
            control.call("relationships", {"symbol": "business_days"})
        for invalid in [
            {"path": "../secrets", "start": 1, "end": 1},
            dict(args, start=True),
            dict(args, start=200000, end=200000),
            dict(args, mirror="/other"),
        ]:
            with self.assertRaises((ValueError, PermissionError)):
                optional.call("read_lines", invalid)
        packet = optional.call("relationships", {"symbol": "business_days"})
        self.assertEqual(self.snap.sha, packet["sha"])
        self.assertTrue(optional.index.exists())
        self.assertTrue(any(e["relation"] == "definition" for e in packet["excerpts"]))
        profile = self.work / "read-profile.json"
        profile.write_text(canonical(self.task))
        cmd = [
            sys.executable,
            "-m",
            "runtime.repository_tools",
            str(profile),
            "call",
            "read_lines",
            canonical(args),
        ]
        self.assertEqual(json.loads(subprocess.check_output(cmd, cwd=ROOT)), control.call("read_lines", args))

    def test_read_and_search_continuations(self):
        from benchmarks.repository_context.__main__ import git

        source = self.driver.calendar / "business_days.py"
        source.write_text("α" * 4200 + "\n" + "needle\n" * 14)
        git(self.driver.calendar, "commit", "-am", "cursor fixture")
        sha = git(self.driver.calendar, "rev-parse", "HEAD")
        grant = Grant("a", "r", sha, ("business_days.py",))
        snap = Snapshot(self.driver.calendar, grant, owner="a", repository="r", sha=sha)
        tools = RepositoryTools(snap)
        args = {"path": "business_days.py", "start": 1, "end": 1}
        pieces = []
        while True:
            part = tools.call("read_lines", args)
            pieces.append(part["lines"][0]["text"])
            if part["next"] is None:
                break
            args.update(part["next"])
        self.assertEqual("".join(pieces), "α" * 4200)
        first = tools.call("search", {"text": "needle"})
        second = tools.call("search", dict(text="needle", **first["next"]))
        self.assertEqual([m["line"] for m in first["matches"] + second["matches"]], list(range(2, 16)))

    def test_demo_and_independent_rescore(self):
        card = self.run_campaign()
        path = self.work / "runs" / self.profile["campaign"]
        self.assertEqual(card, report(path))
        self.assertTrue(card["complete"])
        self.assertIsNone(card["actual_cost_per_verified_savings_pct"])
        events = read_events(path / "ledger.jsonl")
        for arm in ("files", "sqlite"):
            row = card["arms"][arm]
            self.assertEqual((row["requests"], row["verified_trials"], row["known_cost_microusd"]), (4, 2, 4))
            self.assertEqual(row["graph_calls"], int(arm == "sqlite"))
        self.assertTrue(all("body" not in e and "arguments" not in e for e in events))
        self.assertFalse(
            any("relationships" == e.get("name") and "/calendar/" in e["trial_id"] for e in events)
        )
        with self.assertRaises(FileExistsError):
            self.run_campaign()

    def test_incomplete_receipt_stops_campaign_and_preserves_unknown(self):
        for problem in ("timeout", "usage", "digest", "cost", "model"):
            with self.subTest(problem=problem):
                self.profile["campaign"] = "case-" + problem

                def send(raw, **kw):
                    self.assertEqual(100, kw["max_cost_microusd"])
                    if problem == "timeout":
                        raise TimeoutError()
                    result = self.driver.send_once(raw, **kw)
                    if problem == "usage":
                        result["response"].pop("usage")
                    elif problem == "digest":
                        result["payload_sha256"] = "wrong"
                    elif problem == "cost":
                        result["cost_microusd"] = 101
                    else:
                        result["response"]["model"] = "floating-model"
                    return result

                class Driver:
                    send_once = staticmethod(send)
                    verify = self.driver.verify

                with self.assertRaises((TimeoutError, ValueError)):
                    self.run_campaign(Driver())
                path = self.work / "runs" / self.profile["campaign"]
                events = read_events(path / "ledger.jsonl")
                self.assertEqual(sum(e["kind"] == "request" for e in events), 1)
                card = report(path)
                self.assertFalse(card["complete"])
                self.assertIsNone(card["actual_cost_per_verified_savings_pct"])

                if problem == "usage":
                    pending = next(e for e in events if e["kind"] == "receipt")
                    append_event(
                        path / "ledger.jsonl",
                        dict(
                            pending,
                            usage_status="reported",
                            usage={"input": 120, "output": 24, "cached_input": None},
                        ),
                    )
                    recovered = report(path)
                    self.assertEqual(sum(r["requests_with_usage"] for r in recovered["arms"].values()), 1)
                    self.assertFalse(recovered["complete"])

    def test_configured_driver_cli(self):
        driver = self.work / "operator.py"
        driver.write_text("""from hashlib import sha256
import json
usage_source = 'scripted-fixture'
def send_once(raw, *, request_id, max_cost_microusd, trial_id):
    result = {'id': request_id, 'model': json.loads(raw)['model'],
              'choices':[{'finish_reason':'stop','message':{'content':'answer'}}],
              'usage':{'prompt_tokens':10,'completion_tokens':1}}
    return dict(request_id=request_id,payload_sha256=sha256(raw).hexdigest(),cost_microusd=0,response=result)
def verify(task_id, identity, verification_digest, candidate):
    return candidate == 'answer'
""")
        profile = self.work / "profile.json"
        profile.write_text(canonical(dict(self.profile, driver=str(driver))))
        cmd = [sys.executable, "-m", "benchmarks.repository_context.agent_pilot"]
        dest = self.work / "campaigns"
        out = json.loads(subprocess.check_output(cmd + ["run", str(profile), str(dest)], cwd=ROOT))
        self.assertEqual(
            out,
            json.loads(
                subprocess.check_output(cmd + ["score", str(dest / self.profile["campaign"])], cwd=ROOT)
            ),
        )
        self.assertTrue(out["complete"])
        self.assertIsNone(out["actual_cost_per_verified_savings_pct"])

    def test_failed_and_capped_trials_stay_in_cost_denominator(self):
        # Test the operator arithmetic with controlled receipts. These are only test data.
        charges = []
        fixture = self.driver

        def send(raw, **kw):
            arm = kw["trial_id"].split("/")[-1]
            result = fixture.send_once(raw, **kw)
            result["cost_microusd"] = 2 if arm == "files" else 1
            charges.append((arm, kw["max_cost_microusd"]))
            if (
                arm == "sqlite"
                and "/calendar/" in kw["trial_id"]
                and result["response"]["choices"][0]["finish_reason"] == "stop"
            ):
                result["response"]["choices"][0]["message"]["content"] = "incorrect"
            return result

        class Driver:
            send_once = staticmethod(send)
            verify = fixture.verify

        card = self.run_campaign(Driver(), "operator-receipts")
        self.assertEqual(card["lost_verified_tasks"], ["calendar"])
        self.assertEqual(card["actual_cost_per_verified_savings_pct"], 0)
        self.assertEqual(card["median_paired_actual_cost_savings_pct"], 50)
        self.assertEqual(card["arms"]["sqlite"]["verified_trials"], 1)
        self.assertEqual(set(charges), {("files", 100), ("files", 98), ("sqlite", 100), ("sqlite", 99)})
        self.profile.update(campaign="tiny", total_microusd=4)
        limited = self.run_campaign()
        self.assertTrue(limited["complete"])
        for stats in limited["arms"].values():
            self.assertEqual((stats["known_cost_microusd"], stats["verified_trials"]), (2, 0))
            self.assertIsNone(stats["cost_per_verified_microusd"])

    def test_file_and_sqlite_first_messages_and_payload_bytes(self):
        payloads = {}

        def send(raw, **kw):
            key = kw["trial_id"]
            if key not in payloads:
                payloads[key] = json.loads(raw)
            return self.driver.send_once(raw, **kw)

        class Driver:
            send_once = staticmethod(send)
            verify = self.driver.verify

        self.run_campaign(Driver())
        for task in ("callback", "calendar"):
            group = [payloads[f"adaptive-demo/{task}/{arm}"].copy() for arm in ("files", "sqlite")]
            left_tools, right_tools = [r.pop("tools") for r in group]
            self.assertEqual(group[0], group[1])
            self.assertEqual(left_tools, right_tools[:-1])
            self.assertEqual("relationships", right_tools[-1]["function"]["name"])

    def test_native_broker_reply_replay_and_scope(self):
        inputs = {
            "principal": self.snap.identity["owner"],
            "repository": self.snap.repository,
            "backend_id": "pilot-native",
            "base_sha": self.snap.sha,
            "budget_cents": 3,
            "criteria": [{"assertion": "unified patch excluding weekends"}],
        }
        identity = {
            "principal": inputs["principal"],
            "repository": inputs["repository"],
            "backend_id": "pilot-native",
            "operation_id": "fixture-build",
            "input_digest": "sha256:" + digest(inputs),
        }
        options = dict(
            identity=identity,
            tools=RepositoryTools(self.snap),
            authorized_cents=2,
            journal=self.work / "journal",
            model=self.profile["model"],
            max_turns=4,
            max_output_tokens=512,
            send_once=self.driver.send_once,
        )
        request = dict(identity=identity, inputs=inputs, max_cents=2, checkout_pack="")
        with self.assertRaises(PermissionError):
            build_patch_reply(dict(request, max_cents=3), **options)
        with self.assertRaises(PermissionError):
            build_patch_reply(dict(request, inputs=dict(inputs, base_sha="a" * 40)), **options)

        class LocalWire:
            def settimeout(self, timeout):
                assert timeout == 5

            def connect(self, addr):
                assert addr == "/operator/fixture.sock"

            def sendall(self, wire):
                self.reply = build_patch_reply(json.loads(wire), **options)

            def shutdown(self, direction):
                pass

            def makefile(self, mode):
                return BytesIO((canonical(self.reply) + "\n").encode())

        with mock_patch("broker.socket.socket", return_value=nullcontext(LocalWire())):
            patch, cents = provider_patch(
                {"socket": "/operator/fixture.sock", "max_cents": 2, "timeout_seconds": 5},
                identity,
                inputs,
                b"fixture pack",
            )
        self.assertEqual((patch.decode(), cents), (self.driver.patch, 1))
        options["send_once"] = lambda *a, **kw: self.fail("replayed paid dispatch")
        self.assertEqual(build_patch_reply(request, **options)["total_cents"], 1)
        with self.assertRaises(PermissionError):
            build_patch_reply(request, **dict(options, model="other"))
        self.assertEqual(broker_timeout({}), 15)
        with self.assertRaises(ValueError):
            broker_timeout({"timeout_seconds": True})

    def test_uncertain_native_dispatch_is_never_reissued(self):
        inputs = {
            "principal": self.snap.identity["owner"],
            "repository": self.snap.repository,
            "backend_id": "pilot-native",
            "base_sha": self.snap.sha,
            "budget_cents": 1,
            "criteria": [],
        }
        identity = {k: inputs[k] for k in ("principal", "repository", "backend_id")}
        identity["input_digest"] = "sha256:" + digest(inputs)
        request = dict(inputs=inputs, identity=identity, max_cents=1)

        def lost(raw, **kw):
            raise TimeoutError()

        args = dict(
            identity=identity,
            tools=RepositoryTools(self.snap),
            authorized_cents=1,
            journal=self.work / "journal",
            model="pinned",
            max_turns=3,
            max_output_tokens=20,
            send_once=lost,
        )
        with self.assertRaises(TimeoutError):
            build_patch_reply(request, **args)
        with self.assertRaisesRegex(RuntimeError, "claimed"):
            build_patch_reply(request, **args)
        events = read_events(self.work / "journal" / digest(identity) / "ledger.jsonl")
        self.assertEqual([e["kind"] for e in events], ["request"])

    def test_unix_socket_transport(self):
        try:
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        except PermissionError:
            self.skipTest("Host disallows Unix socket creation")
        address = str(self.work / "loop.sock")
        with server, ThreadPoolExecutor(1) as pool:
            server.bind(address)
            server.listen(1)
            server.settimeout(5)

            def serve():
                conn, _ = server.accept()
                with conn, conn.makefile("rb") as stream:
                    request = json.loads(stream.readline())
                    reply = {
                        "identity": request["identity"],
                        "patch": base64.b64encode(b"test").decode(),
                        "total_cents": 0,
                    }
                    conn.sendall((canonical(reply) + "\n").encode())

            job = pool.submit(serve)
            self.assertEqual(
                provider_patch({"socket": address, "max_cents": 1}, {"id": "demo"}, {}, b""), (b"test", 0)
            )
            job.result(timeout=10)

    def test_duplicate_or_conflicting_receipt_rejected(self):
        self.run_campaign()
        path = self.work / "runs" / self.profile["campaign"]
        rows = read_events(path / "ledger.jsonl")
        receipt = next(r for r in rows if r["kind"] == "receipt")
        append_event(path / "ledger.jsonl", receipt)
        self.assertTrue(report(path)["complete"])
        append_event(path / "ledger.jsonl", dict(receipt, cost_microusd=2))
        with self.assertRaises(ValueError):
            report(path)


if __name__ == "__main__":
    unittest.main()
