"""ChatGPT account pool in the production coding path: round-robin, one run per account, cooldown, retry, queueing.

A fake bridge answers on loopback like the desktop's per-account bridge, so the real subscription transport runs.
"""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runner import account_pool, file_lock, hermes_coding, subscription_transport, subscriptions
from runner.hermes_coding import CodingError

SUB = dict(provider="chatgpt", owner="o", accounts=["a1", "a2", "a3"])
# A harness stand-in: ask the transport for one completion, then report the status it saw.
CHILD = r'''
import base64, json, sys
sys.stdin.readline()  # the prompt frame
sys.stdout.write(json.dumps({"kind": "completion", "data": base64.b64encode(json.dumps({"model": "m"}).encode()).decode()}) + "\n")
sys.stdout.flush()
answer = json.loads(sys.stdin.readline())
sys.stdout.write(json.dumps({"kind": "result", "status": 0 if answer["status"] == 200 else 1,
                             "data": base64.b64encode(str(answer["status"]).encode()).decode()}) + "\n")
'''
# The same, asking for several completions in one run and reporting every status it saw.
CHILD_MANY = r'''
import base64, json, sys
sys.stdin.readline()
seen = []
for _ in range(int(sys.argv[1])):
    sys.stdout.write(json.dumps({"kind": "completion", "data": base64.b64encode(json.dumps({"model": "m"}).encode()).decode()}) + "\n")
    sys.stdout.flush()
    seen.append(json.loads(sys.stdin.readline())["status"])
sys.stdout.write(json.dumps({"kind": "result", "status": 0, "data": base64.b64encode(json.dumps(seen).encode()).decode()}) + "\n")
'''


class Clock:
    def __init__(self):
        self.now = 1000.0
        self.slept = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


class Bridge:
    """A fake per-account bridge whose answer status and JSON body can be changed."""
    def __init__(self, home, account):
        self.status = 200
        self.statuses = []  # answered first, in order, before falling back to status
        self.body = {}  # the JSON body of every answer, e.g. the bridge's error envelope
        self.requests = []  # every request body it was sent, decoded
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                bridge.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                assert self.headers["Authorization"] == "Bearer " + "c" * 64
                self.send_response(bridge.statuses.pop(0) if bridge.statuses else bridge.status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(bridge.body).encode())

            def log_message(self, *args):
                pass
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        root = Path(home) / ".flywheel-subscriptions"
        folder = root / "accounts" / account
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        for d in (root, root / "accounts", folder):
            d.chmod(0o700)
        record = folder / "chatgpt.json"
        record.write_text(json.dumps(dict(port=self.server.server_port, token="c" * 64)))
        record.chmod(0o600)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class PoolState(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.clock = Clock()
        self.pool = account_pool.Pool(SUB["accounts"], Path(temp.name) / "pool.json", cooldown_minutes=45,
                                      clock=self.clock, sleep=self.clock.sleep)

    def test_round_robin_and_one_run_in_flight_per_account(self):
        self.assertEqual([self.pool.acquire(f"run{i}") for i in range(3)], ["a1", "a2", "a3"])
        self.assertIsNone(self.pool.acquire("run3"))  # every account is busy
        self.pool.release("a2", "run1")
        self.assertEqual(self.pool.acquire("run3"), "a2")
        self.pool.release("a1", "run0")
        self.pool.release("a2", "run3")
        # a3 is still busy. The least-used free account goes next, not always the first.
        self.assertEqual(self.pool.acquire("run4"), "a1")
        self.pool.release("a3", "someone-else")  # only the holder can release
        self.assertIsNone(self.pool.acquire("run5", skip=["a2"]))

    def test_threads_never_share_an_account(self):
        got, lock = [], threading.Lock()

        def take(i):
            name = self.pool.acquire(f"t{i}")
            with lock:
                got.append(name)
        threads = [threading.Thread(target=take, args=(i,)) for i in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        taken = [n for n in got if n]
        self.assertEqual(sorted(taken), ["a1", "a2", "a3"])
        self.assertEqual(got.count(None), 5)

    def test_a_dead_runs_lease_expires(self):
        self.pool.acquire("gone")
        self.pool.acquire("gone2"); self.pool.acquire("gone3")
        self.clock.now += account_pool.LEASE_SECONDS + 1
        self.assertEqual(self.pool.acquire("fresh"), "a1")

    def test_a_live_holder_keeps_its_account_past_the_old_expiry_and_a_dead_one_loses_it(self):
        self.pool.acquire("live")  # held by this process, which is alive
        self.pool.acquire("l2"); self.pool.acquire("l3")
        self.clock.now += 2 * 3600  # far beyond the previous 25 minute lease
        self.assertIsNone(self.pool.acquire("late"))
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        self.pool.release("a1", "live")
        self.assertEqual(self.pool.acquire("gone", pid=dead.pid), "a1")
        self.assertEqual(self.pool.acquire("next"), "a1")  # the dead holder's lease is dropped immediately
        self.clock.now += account_pool.LEASE_SECONDS + 1  # even a live holder has a ceiling
        self.assertEqual(self.pool.acquire("after-ceiling"), "a2")

    def test_waiting_picks_up_an_account_released_before_the_lease_would_expire(self):
        for i in range(3):
            self.pool.acquire(f"busy{i}")
        releases = []

        def sleep(seconds):
            self.clock.sleep(seconds)
            if not releases:
                releases.append(self.clock.now)
                self.pool.release("a2", "busy1")  # a worker finishes a moment later
        pool = account_pool.Pool(SUB["accounts"], self.pool.path, clock=self.clock, sleep=sleep)
        self.assertEqual(pool.acquire_wait("waiter", max_wait=480), "a2")
        self.assertLess(releases[0] - 1000, 60)
        # With nobody releasing, it waits the full time and then says every account is busy.
        quiet = account_pool.Pool(SUB["accounts"], self.pool.path, clock=self.clock, sleep=self.clock.sleep)
        before = self.clock.now
        with self.assertRaisesRegex(account_pool.AccountsUnavailable, "busy with another run"):
            quiet.acquire_wait("w2", max_wait=60)
        self.assertGreaterEqual(self.clock.now - before, 59)

    def test_unreadable_pool_state_fails_closed_and_is_not_overwritten(self):
        self.pool.acquire("held")
        for bad in ("{not json", "[]", '{"a1": 5}'):
            self.pool.path.write_text(bad)
            with self.assertRaisesRegex(account_pool.AccountsUnavailable, "unreadable"):
                self.pool.acquire("x")
            with self.assertRaises(account_pool.AccountsUnavailable):
                self.pool.summary()
            with self.assertRaises(account_pool.AccountsUnavailable):
                self.pool.acquire_wait("y", max_wait=5)
            self.assertEqual(self.pool.path.read_text(), bad)  # evidence kept, nothing reset
        status = subprocess.run([sys.executable, "-m", "runner.account_pool", "status"], cwd=ROOT, capture_output=True, text=True,
                                env=dict(os.environ, HOME=str(self.pool.path.parent.parent)))
        self.assertEqual(self.pool.path.read_text(), '{"a1": 5}')  # even the status command leaves the file alone

    def test_cooldown_skips_an_account_then_returns_it(self):
        self.pool.rest("a1", 429)
        self.assertEqual(self.pool.acquire("r1"), "a2")
        self.pool.release("a2", "r1")
        self.assertEqual(self.pool.acquire("r2"), "a3")  # a1 rests, a3 has fewer uses than a2
        self.pool.release("a2", "r2")
        self.clock.now += 45 * 60 + 1
        self.assertEqual(self.pool.get("a1")["reason"], "plan limit (429)")
        self.assertEqual(self.pool.acquire("r3"), "a1")  # back, and a1 has the fewest uses

    def test_sign_in_failures_stay_out_until_cleared(self):
        self.pool.rest("a1", 401)
        self.pool.rest("a2", 403)
        self.clock.now += 100000
        self.assertEqual(self.pool.acquire("r1"), "a3")
        self.assertIn("a1 needs sign-in", self.pool.describe(json.loads(self.pool.path.read_text()), self.clock()))
        self.pool.clear("a1")
        self.assertEqual(self.pool.acquire("r2"), "a1")

    def test_queue_waits_for_a_free_account_and_then_says_why_it_cannot(self):
        for name in ("a1", "a2", "a3"):
            self.pool.rest(name, 429)
        # Back in 45 minutes: more than the 8 minute wait, so the run is held with a clear reason.
        with self.assertRaisesRegex(account_pool.AccountsUnavailable, "resting for 45 more minutes"):
            self.pool.acquire_wait("r1", max_wait=480)
        self.assertEqual(self.clock.slept, [])
        pool = account_pool.Pool(SUB["accounts"], self.pool.path, cooldown_minutes=3, clock=self.clock, sleep=self.clock.sleep)
        self.pool.clear("a1"); self.pool.clear("a2"); self.pool.clear("a3")
        for name in ("a1", "a2", "a3"):
            pool.rest(name, 429)
        self.assertIn(pool.acquire_wait("r2", max_wait=480), ("a1", "a2", "a3"))
        self.assertTrue(self.clock.slept and sum(self.clock.slept) >= 180)
        for name in ("a1", "a2", "a3"):
            pool.rest(name, 403)
        with self.assertRaisesRegex(account_pool.AccountsUnavailable, "a1 needs sign-in"):
            pool.acquire_wait("r3")

    def test_the_reset_window_is_clamped_and_the_reason_names_its_source(self):
        self.assertEqual((account_pool.MIN_REST_SECONDS, account_pool.MAX_REST_SECONDS), (60, 6 * 3600))
        for window, rested, reason in ((None, 45 * 60, "plan limit (429)"),
                                       (600, 600, "plan limit (429), resets in 10 min (provider)"),
                                       ("600", 600, "plan limit (429), resets in 10 min (provider)"),
                                       (5, 60, "plan limit (429), resets in 1 min (provider)"),
                                       (10 * 86400, 21600, "plan limit (429), resets in 360 min (provider)")):
            self.pool.rest("a1", 429, reset_seconds=window)
            entry = self.pool.get("a1")
            self.assertEqual((entry["until"] - self.clock.now, entry["reason"]), (rested, reason), window)
        # The line an operator reads keeps today's prefix and says where the window came from.
        self.assertIn("a1 resting for 360 more minutes (plan limit (429), resets in 360 min (provider))", self.pool.summary())
        self.pool.rest("a2", 502, reset_seconds=120)
        self.assertEqual(self.pool.get("a2")["reason"], "repeated 502, resets in 2 min (provider)")
        # A rejected sign-in stays out until cleared, whatever window came with it.
        self.pool.rest("a3", 401, reset_seconds=60)
        entry = self.pool.get("a3")
        self.assertEqual((entry["needs_login"], entry["until"], entry["reason"]), (True, 0, "sign-in rejected (401)"))

    def test_a_bad_window_falls_back_to_the_cooldown_instead_of_resting_forever(self):
        past = subscription_transport.reset_window(b'{"error": {"reset_at": 900}}', now=self.clock.now)
        self.assertEqual(past, -100)  # a reset_at in the past, as the transport hands it to the pool
        for bad in ("soon", None, -5, 0, past, float("nan"), float("inf"), "inf", True, [600], {"s": 600}, 10 ** 400):
            self.pool.rest("a1", 429, reset_seconds=bad)
            entry = self.pool.get("a1")
            self.assertEqual((entry["until"] - self.clock.now, entry["reason"]), (45 * 60, "plan limit (429)"), bad)

    def test_the_pool_probes_while_every_account_rests_and_stops_once_one_is_free(self):
        self.assertEqual(account_pool.PROBE_SECONDS, 300)
        for name in ("a1", "a2", "a3"):
            self.pool.rest(name, 429)
        start, answers, asked = self.clock.now, [False, False, True], []

        def probe(name):
            asked.append(name)
            return answers.pop(0)
        self.assertEqual(self.pool.acquire_wait("r1", max_wait=900, probe=probe), "a3")
        # Every five minutes, not every ten seconds, and each account in turn rather than the same one three times.
        self.assertEqual((self.clock.slept, asked), ([300, 300, 300], ["a1", "a2", "a3"]))
        self.assertEqual(self.clock.now - start, 15 * 60)
        entry = self.pool.get("a3")  # the one that answered was cleared and taken by this run
        self.assertEqual((entry["until"], entry["reason"], entry["lease"]["id"]), (0, "", "r1"))
        for name in ("a1", "a2"):  # the ones that did not keep their windows
            self.assertEqual((self.pool.get(name)["until"], self.pool.get(name)["reason"]), (start + 2700, "plan limit (429)"))
        # A rest that ends before the next probe is simply waited out: nobody is asked.
        self.clock.slept.clear()
        self.pool.release("a3", "r1")
        for name in ("a1", "a2", "a3"):
            self.pool.rest(name, 429, reset_seconds=120)
        self.assertEqual(self.pool.acquire_wait("r2", max_wait=480, probe=probe), "a1")
        self.assertEqual((self.clock.slept, answers), ([120], []))

    def test_a_probe_that_never_answers_ends_with_todays_message(self):
        for name in ("a1", "a2", "a3"):
            self.pool.rest(name, 429)
        asked = []
        with self.assertRaises(account_pool.AccountsUnavailable) as probing:
            self.pool.acquire_wait("r1", max_wait=480, probe=lambda name: asked.append(name) or False)
        self.assertEqual((self.clock.slept, asked), ([300, 180], ["a1", "a2"]))
        with self.assertRaises(account_pool.AccountsUnavailable) as today:
            self.pool.acquire_wait("r2", max_wait=480)  # the same moment without a probe: today's path, no sleep
        self.assertEqual(self.clock.slept, [300, 180])
        self.assertEqual(str(probing.exception), str(today.exception))
        self.assertRegex(str(probing.exception), r"^No ChatGPT account is available: a1 resting for 37 more minutes "
                         r"\(plan limit \(429\)\); a2 resting .*; a3 resting .*\. The run can be started again once one is free\.$")
        # While a live run holds an account, the wait is for that run, as today: nobody is probed.
        self.pool.clear("a1")
        self.pool.acquire("holder")
        asked.clear()
        with self.assertRaisesRegex(account_pool.AccountsUnavailable, "a1 is busy with another run"):
            self.pool.acquire_wait("r3", max_wait=20, probe=lambda name: asked.append(name) or True)
        self.assertEqual(asked, [])


class Profiles(unittest.TestCase):
    def test_accounts_profile_validates(self):
        ok = dict(subscription=dict(SUB))
        subscriptions.configure(ok)
        self.assertEqual(ok["base_url"], "subscription://chatgpt")
        for bad in (dict(accounts=[]), dict(accounts=["A"]), dict(accounts=["a", "a"]), dict(accounts="a1"),
                    dict(account="a1"), dict(provider="copilot"), dict(cooldown_minutes=-1), dict(unknown=1),
                    dict(accounts=[{}]), dict(accounts=[None, "a1"]), dict(accounts=[["a1"]]), dict(accounts=["a1", 3])):
            with self.assertRaises(ValueError, msg=bad):
                subscriptions.configure(dict(subscription={**SUB, **bad}))
        with self.assertRaises(ValueError):  # a cooldown without accounts means nothing
            subscriptions.configure(dict(subscription=dict(provider="chatgpt", owner="o", cooldown_minutes=5)))

    def test_single_account_profiles_are_unchanged(self):
        profile = dict(model="m", subscription=dict(provider="chatgpt", owner="o", account="a2"))
        command = subscriptions.worker_command(profile, ["docker", "run"])
        self.assertEqual(command[2:5], ["--account=a2", "chatgpt", "m"])
        self.assertNotIn("--pooled", command)
        calls = []
        with patch.object(hermes_coding, "_coding_artifact", side_effect=lambda *a: calls.append(a) or "artifact"):
            self.assertEqual(hermes_coding.coding_artifact(profile, dict(lease_id="x")), "artifact")
        self.assertEqual(calls[0][0], profile)  # the very same profile, no pool involved


class Production(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = temp.name
        env = patch.dict(os.environ, {"HOME": self.home})
        env.start()
        self.addCleanup(env.stop)
        self.bridges = {n: Bridge(self.home, n) for n in SUB["accounts"]}
        for bridge in self.bridges.values():
            self.addCleanup(bridge.close)
        self.profile = dict(model="m", subscription=dict(SUB), repository="o/r")

    def transport(self, account):
        """Run the real subscription transport for one account as the pooled worker command does."""
        profile = dict(self.profile, subscription=dict(provider="chatgpt", owner="o", account=account, pooled=True))
        command = subscriptions.worker_command(profile, [sys.executable, "-c", CHILD])
        done = subprocess.run(command, input=b"{}", capture_output=True, env=dict(os.environ, PYTHONPATH=str(ROOT)), timeout=30)
        return done.returncode, done.stdout

    def transport_many(self, account, statuses):
        """One pooled transport run on account whose bridge answers statuses in order; returns (statuses seen, events)."""
        self.bridges[account].statuses = list(statuses)
        profile = dict(self.profile, subscription=dict(provider="chatgpt", owner="o", account=account, pooled=True))
        command = subscriptions.worker_command(profile, [sys.executable, "-c", CHILD_MANY, str(len(statuses))])
        done = subprocess.run(command, input=b"{}", capture_output=True, env=dict(os.environ, PYTHONPATH=str(ROOT)), timeout=30)
        events = [json.loads(line[9:]) for line in done.stderr.splitlines() if line.startswith(b"FW_EVENT ")]
        return json.loads(done.stdout), events

    def test_three_consecutive_errors_rest_the_account_naming_the_status(self):
        seen, _ = self.transport_many("a1", [502, 502, 502])
        self.assertEqual(seen, [502, 502, 502])
        entry = account_pool.for_profile(self.profile).get("a1")
        self.assertGreater(entry["until"], 0)
        self.assertEqual(entry["reason"], "repeated 502")
        self.assertFalse(entry["needs_login"])

    def test_two_consecutive_errors_do_not_rest_the_account(self):
        self.transport_many("a1", [502, 502, 200])
        self.assertEqual(account_pool.for_profile(self.profile).get("a1")["until"], 0)

    def test_a_success_between_errors_resets_the_count(self):
        self.transport_many("a1", [502, 502, 200, 502, 502])
        self.assertEqual(account_pool.for_profile(self.profile).get("a1")["until"], 0)
        self.transport_many("a2", [500, 502, 200, 503, 500, 502])  # the count is per run, so a1's errors do not carry over
        self.assertEqual(account_pool.for_profile(self.profile).get("a2")["reason"], "repeated 502")

    def test_the_subscription_event_names_the_account(self):
        _, events = self.transport_many("a2", [200, 502])
        self.assertEqual([(e["kind"], e["name"], e["account"], e["status"], e["http_status"]) for e in events],
                         [("subscription", "chatgpt", "a2", "ok", 200), ("subscription", "chatgpt", "a2", "error", 502)])
        self.assertEqual(set(events[0]), {"id", "kind", "name", "account", "status", "http_status"})
        # A run without an account (a single unpooled bridge) reports null for it.
        root = Path(self.home) / ".flywheel-subscriptions"
        (root / "chatgpt.json").write_text((root / "accounts" / "a3" / "chatgpt.json").read_text())
        (root / "chatgpt.json").chmod(0o600)
        profile = dict(self.profile, subscription=dict(provider="chatgpt", owner="o"))
        command = subscriptions.worker_command(profile, [sys.executable, "-c", CHILD])
        done = subprocess.run(command, input=b"{}", capture_output=True, env=dict(os.environ, PYTHONPATH=str(ROOT)), timeout=30)
        events = [json.loads(line[9:]) for line in done.stderr.splitlines() if line.startswith(b"FW_EVENT ")]
        self.assertEqual([(e["account"], e["http_status"]) for e in events], [(None, 200)])

    def fake_run(self, seen):
        def run(profile, job, session=None, metrics=None):
            account = profile["subscription"]["account"]
            seen.append(account)
            self.assertTrue(profile["subscription"]["pooled"])
            self.assertNotIn("accounts", profile["subscription"])
            code, out = self.transport(account)  # a real call through the fake bridge
            if code:
                raise CodingError("subscription run failed")
            return dict(label="ok", account=account)
        return run

    def test_a_plan_limit_is_retried_on_another_account_and_rested(self):
        seen, metrics = [], {}
        self.bridges["a1"].status = 429
        with patch.object(hermes_coding, "_coding_artifact", side_effect=self.fake_run(seen)):
            result = hermes_coding.coding_artifact(self.profile, dict(lease_id="lease-1"), None, metrics)
        self.assertEqual(seen, ["a1", "a2"])
        self.assertEqual(result["account"], "a2")
        self.assertEqual((metrics["account"], metrics["accounts_tried"]), ("a2", ["a1", "a2"]))
        pool = account_pool.for_profile(self.profile)
        self.assertGreater(pool.get("a1")["until"], 0)
        self.assertEqual((pool.get("a1")["lease"], pool.get("a2")["lease"]), (None, None))
        with patch.object(hermes_coding, "_coding_artifact", side_effect=self.fake_run(seen)):  # a1 now rests
            hermes_coding.coding_artifact(self.profile, dict(lease_id="lease-2"))
        self.assertEqual(seen[2:], ["a3"])  # the least-used free account, with a1 resting

    def test_the_profiles_cooldown_reaches_the_transport(self):
        self.bridges["a1"].status = 429
        profile = dict(self.profile, subscription=dict(SUB, cooldown_minutes=5))
        seen = []

        def run(prof, job, session=None, metrics=None):
            account = prof["subscription"]["account"]
            seen.append(account)
            self.assertEqual(prof["subscription"]["cooldown_minutes"], 5)
            code, _ = subprocess.run(subscriptions.worker_command(prof, [sys.executable, "-c", CHILD]), input=b"{}",
                                     capture_output=True, env=dict(os.environ, PYTHONPATH=str(ROOT)), timeout=30).returncode, None
            if code:
                raise CodingError("subscription run failed")
        import time
        before = time.time()
        with patch.object(hermes_coding, "_coding_artifact", side_effect=run):
            hermes_coding.coding_artifact(profile, dict(lease_id="c1"))
        rested = account_pool.for_profile(profile).get("a1")["until"] - before
        self.assertTrue(290 < rested < 330, rested)  # five minutes, not the 45 minute default

    def test_a_rejected_sign_in_retries_and_stays_out(self):
        seen = []
        self.bridges["a1"].status = 401
        with patch.object(hermes_coding, "_coding_artifact", side_effect=self.fake_run(seen)):
            hermes_coding.coding_artifact(self.profile, dict(lease_id="l1"))
        self.assertTrue(account_pool.for_profile(self.profile).get("a1")["needs_login"])

    def test_an_ordinary_failure_is_not_retried(self):
        seen = []

        def broken(profile, job, session=None, metrics=None):
            seen.append(profile["subscription"]["account"])
            raise CodingError("Patch collection failed")
        with patch.object(hermes_coding, "_coding_artifact", side_effect=broken):
            with self.assertRaisesRegex(CodingError, "Patch collection"):
                hermes_coding.coding_artifact(self.profile, dict(lease_id="l1"))
        self.assertEqual(seen, ["a1"])
        self.assertIsNone(account_pool.for_profile(self.profile).get("a1")["lease"])  # released on failure

    def test_every_account_limited_fails_with_the_reason(self):
        for bridge in self.bridges.values():
            bridge.status = 429
        seen = []
        with patch.object(hermes_coding, "_coding_artifact", side_effect=self.fake_run(seen)):
            # The run that uses up the pool is told which accounts stopped and why, not only the last harness error.
            with self.assertRaisesRegex(CodingError, "No ChatGPT account could finish this run: a1 resting.*a2 resting.*a3 resting"):
                hermes_coding.coding_artifact(self.profile, dict(lease_id="l1"))
            self.assertEqual(seen, ["a1", "a2", "a3"])
            with self.assertRaisesRegex(CodingError, "No ChatGPT account is available.*resting"):
                hermes_coding.coding_artifact(dict(self.profile, subscription=dict(SUB, max_wait_minutes=1)), dict(lease_id="l2"))
        self.assertEqual(seen, ["a1", "a2", "a3"])  # the second run never started a worker

    def envelope(self, **fields):
        """The bridge's completion error body: today's message plus the additive reset fields."""
        return {"error": {"message": "Subscription request failed (provider status 429, Error). Check sign-in, "
                                     "selected model and plan allowance.",
                          "provider_status": 429, "retry_after_seconds": None, "reset_at": None, **fields}}

    def rested_for(self, account, statuses):
        """Run the transport and return how many seconds from the run the account rests (bounded both sides)."""
        before = time.time()
        seen, _ = self.transport_many(account, statuses)
        after = time.time()
        until = account_pool.for_profile(self.profile).get(account)["until"]
        return seen, until - after, until - before

    def test_a_429_rest_uses_the_reset_window_the_provider_sent(self):
        self.bridges["a1"].body = self.envelope(retry_after_seconds=600)
        seen, low, high = self.rested_for("a1", [429])
        self.assertEqual(seen, [429])
        self.assertTrue(low <= 600 <= high, (low, high))  # ten minutes, not 45
        # Only an absolute reset time: the window is counted from now.
        self.bridges["a2"].body = self.envelope(reset_at=time.time() + 900)
        _, low, high = self.rested_for("a2", [429])
        self.assertTrue(low - 2 <= 900 <= high + 2, (low, high))
        # A body that is not the envelope (an older bridge) rests for the profile cooldown, as before.
        self.bridges["a3"].body = {"detail": "busy"}
        _, low, high = self.rested_for("a3", [429])
        self.assertTrue(low <= 45 * 60 <= high, (low, high))

    def test_the_reset_hint_tolerates_what_a_bridge_might_send(self):
        hint = subscription_transport.reset_hint
        self.assertEqual(hint(json.dumps(self.envelope(retry_after_seconds=120, reset_at=1.7e9)).encode()), (120, 1.7e9))
        self.assertEqual(hint(b'{"error": {"retry_after_seconds": "90", "reset_at": " 1700000000 "}}'), (90.0, 1.7e9))
        self.assertEqual(hint(b'{"error": {"message": "x"}}'), (None, None))  # an old bridge: message only
        self.assertEqual(hint(b'{"error": {"retry_after_seconds": "soon", "reset_at": true}}'), (None, None))
        self.assertEqual(hint(b'{"error": {"retry_after_seconds": "nan", "reset_at": ' + b"9" * 400 + b'}}'), (None, None))
        for junk in (b"", b"{}", b"[]", b'"error"', b'{"error": "x"}', b'{"error": [1]}', b"data: {}\n\n",
                     b"<html>502</html>", b"\xff\xfe", None):
            self.assertEqual(hint(junk), (None, None), junk)

    def test_the_probe_asks_the_bridge_and_reports_the_status(self):
        bridge, pool_file = self.bridges["a1"], account_pool.for_profile(self.profile).path
        self.assertEqual(subscription_transport.probe("chatgpt", "a1", "m"), 200)
        bridge.status = 429
        self.assertEqual(subscription_transport.probe("chatgpt", "a1", "m"), 429)
        ask = {"model": "m", "messages": [{"role": "user", "content": "Reply with the single word: ok"}]}
        self.assertEqual(bridge.requests, [ask, ask])  # one tiny completion each time, for the pinned model
        # The pool's callback: only a 2xx answers; no bridge at all is "still limited", not an error.
        self.assertFalse(account_pool.bridge_answers("chatgpt", "a1", "m"))
        bridge.status = 200
        self.assertTrue(account_pool.bridge_answers("chatgpt", "a1", "m"))
        self.assertFalse(account_pool.bridge_answers("chatgpt", "a9", "m"))
        self.assertFalse(pool_file.exists())  # nothing above read or wrote pool.json

    def test_the_subscription_event_carries_the_reset_window(self):
        keys = {"id", "kind", "name", "account", "status", "http_status"}
        self.bridges["a1"].body = self.envelope(retry_after_seconds=600)
        _, events = self.transport_many("a1", [429])
        self.assertEqual(set(events[0]), keys | {"retry_after_seconds"})
        self.assertEqual((events[0]["status"], events[0]["http_status"], events[0]["retry_after_seconds"]), ("error", 429, 600))
        self.bridges["a2"].body = self.envelope(reset_at=time.time() + 300)
        _, events = self.transport_many("a2", [429])
        self.assertTrue(298 <= events[0]["retry_after_seconds"] <= 300, events[0])
        # No window, or one already past: exactly today's keys.
        for body in ({}, self.envelope(), self.envelope(reset_at=time.time() - 60)):
            self.bridges["a3"].body = body
            _, events = self.transport_many("a3", [502])
            self.assertEqual(set(events[0]), keys, body)

    def test_a_pooled_transport_marks_the_account_unpooled_ones_do_not(self):
        code, _ = self.transport("a3")
        self.assertEqual(code, 0)
        self.bridges["a2"].status = 429
        profile = dict(self.profile, subscription=dict(provider="chatgpt", owner="o", account="a2"))
        command = subscriptions.worker_command(profile, [sys.executable, "-c", CHILD])
        subprocess.run(command, input=b"{}", capture_output=True, env=dict(os.environ, PYTHONPATH=str(ROOT)), timeout=30)
        self.assertEqual(account_pool.for_profile(self.profile).get("a2")["until"], 0)  # a single account profile is untouched


# Run with fcntl unavailable, as on Windows: every caller imports, and its lock goes through the Windows branch.
NO_FCNTL = r'''
import importlib.util, sys, tempfile, types
from pathlib import Path
sys.modules["fcntl"] = None
root = Path(sys.argv[1])
sys.path.insert(0, str(root))
from runner import account_pool, file_lock, lessons, memory_log
import runner.console_service  # the import chain scripts/dev.py takes at launch
spec = importlib.util.spec_from_file_location("worker", root / "apps/flywheel/src/repository_build/worker.py")
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)
sys.path.insert(0, str(root / "runner"))
import account_pool as script_mode  # how subscription_transport loads it when run as a script
calls = []  # installed only now: a msvcrt module makes subprocess believe it runs on Windows
sys.modules["msvcrt"] = types.SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=lambda fd, mode, size: calls.append(mode))
file_lock.POSIX = worker.file_lock.POSIX = False
with tempfile.TemporaryDirectory() as temp:
    with account_pool.Pool(["a1"], Path(temp) / "pool.json")._state(write=False):
        pass
    with lessons.Library(Path(temp) / "lessons")._locked():
        pass
    with memory_log.Archive(Path(temp) / "memory")._locked():
        pass
    with open(Path(temp) / "op.lock", "a") as handle:
        worker.file_lock.lock(handle, blocking=False)
print(calls)
'''


class FileLockBranches(unittest.TestCase):
    """runner/file_lock.py holds the account, lesson, memory and build-worker locks. Both branches run on any host."""

    def test_posix_branch_takes_flock(self):
        calls = []
        fake = SimpleNamespace(LOCK_EX=2, LOCK_NB=4, LOCK_UN=8, flock=lambda fd, op: calls.append((fd, op)))
        with patch.object(file_lock, "POSIX", True), patch.dict(sys.modules, fcntl=fake):
            file_lock.lock(7)
            file_lock.lock(7, blocking=False)
            file_lock.unlock(7)
        self.assertEqual(calls, [(7, 2), (7, 6), (7, 8)])

    def test_windows_branch_locks_the_first_byte_and_waits(self):
        calls, busy = [], [2]

        def locking(fd, mode, size):
            calls.append((os.lseek(fd, 0, os.SEEK_CUR), mode, size))
            if mode == 2 and busy[0]:
                busy[0] -= 1
                raise OSError("locked")
        fake = SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=locking)
        with tempfile.TemporaryFile() as handle, patch.object(file_lock, "POSIX", False), \
                patch.dict(sys.modules, msvcrt=fake), patch.object(file_lock.time, "sleep") as sleep:
            handle.write(b"appended")
            handle.flush()
            file_lock.lock(handle)
            self.assertEqual(sleep.call_count, 2)
            busy[0] = 1
            with self.assertRaises(BlockingIOError):
                file_lock.lock(handle.fileno(), blocking=False)
            file_lock.unlock(handle)
        self.assertEqual(calls, [(0, 2, 1)] * 4 + [(0, 0, 1)])

    def test_a_second_holder_is_refused_on_this_host(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "x.lock"
            with open(path, "a") as first, open(path, "a") as second:
                file_lock.lock(first)
                with self.assertRaises(BlockingIOError):
                    file_lock.lock(second, blocking=False)
                file_lock.unlock(first)
                file_lock.lock(second, blocking=False)

    def test_callers_import_and_lock_without_fcntl(self):
        done = subprocess.run([sys.executable, "-c", NO_FCNTL, str(ROOT)], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip(), "[2, 2, 0, 2, 2]")


if __name__ == "__main__":
    unittest.main()
