"""End to end: a pooled run survives its ChatGPT access token dying mid-flight.

    python3 tests/token_expiry.py

Three stubs, named every time: the provider is a local fake (an HTTP server on 127.0.0.1 inside
tests/fixtures/fake_provider_bridge.js, reached through a global.fetch stub), the tokens are synthetic, and the
harness child is a fixture (CHILD below). Everything downstream of those is production code: the real bridge.js,
chatgpt.js and headless.js file context in a real node process, the real subscription_transport.py started through
subscriptions.worker_command, and the real account pool writing a real pool.json.

Everything runs under a private temp HOME with FLYWHEEL_SUBSCRIPTIONS_DIR inside it; nothing here can reach
~/.flywheel-subscriptions. The temp directory is removed at the end whatever happened.
"""
import base64
import inspect
import json
import os
from pathlib import Path
import queue
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runner import account_pool, subscriptions  # noqa: E402
from runner.subscription_transport import desktop  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "fake_provider_bridge.js"
ACCOUNT = "a1"
MODEL = "fixture"           # the only slug the fake provider's catalog lists
LIFETIME = 3600             # expires_in the fake provider grants (Track A measured 3600 s on a real seat)
COOLDOWN = 45 * 60          # account_pool.COOLDOWN_MINUTES, what a 429 rests for without a provider window
SKEW = 30                   # chatgpt.js token(): a token is fresh while more than 30 s remain
# Stub 3, the harness child: a stand-in for Hermes that asks the transport for N completions in one run and reports
# every status it saw, the reply text of each success and the error envelope of each failure.
CHILD = r'''
import base64, json, sys
sys.stdin.readline()  # the prompt frame
body = json.dumps({"model": "fixture", "messages": [{"role": "user", "content": "Reply with the single word: ok"}]}).encode()
seen = {"statuses": [], "replies": [], "errors": []}
for _ in range(int(sys.argv[1])):
    sys.stdout.write(json.dumps({"kind": "completion", "data": base64.b64encode(body).decode()}) + "\n")
    sys.stdout.flush()
    answer = json.loads(sys.stdin.readline())
    payload = json.loads(base64.b64decode(answer["data"]) or b"null")
    seen["statuses"].append(answer["status"])
    if answer["status"] == 200:
        seen["replies"].append(payload["choices"][0]["message"]["content"])
    else:
        seen["errors"].append(payload.get("error") if isinstance(payload, dict) else payload)
sys.stdout.write(json.dumps({"kind": "result", "status": 0, "data": base64.b64encode(json.dumps(seen).encode()).decode()}) + "\n")
'''

RESULTS = []


def check(name, ok, observed, pending=None):
    """Record one assertion with what was actually observed. pending names the missing change when ok is moot."""
    verdict = "PENDING" if pending and not ok else ("PASS" if ok else "FAIL")
    RESULTS.append((verdict, name, observed))
    print(f"{verdict:7} {name}\n        observed: {observed}" + (f"\n        pending: {pending}" if verdict == "PENDING" else ""),
          flush=True)
    return ok


class Fixture:
    """The fixture bridge process: a fake provider (stub) in front of the real bridge, client and file context."""

    def __init__(self, env):
        self.proc = subprocess.Popen(["node", str(FIXTURE), ACCOUNT], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, env=env, cwd=ROOT)
        self.messages, self.provider, self.stderr, self.n = queue.Queue(), [], [], 0
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=lambda: self.stderr.extend(self.proc.stderr), daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            message = json.loads(line)
            if "provider" in message:
                self.provider.append(message["provider"])
            else:
                self.messages.put(message)
        self.messages.put({"eof": self.proc.wait()})

    def wait(self, key, timeout=30):
        deadline = time.time() + timeout
        while True:
            try:
                message = self.messages.get(timeout=max(0.1, deadline - time.time()))
            except queue.Empty:
                raise TimeoutError(f"fixture sent no {key!r} in {timeout} s; stderr: {b''.join(self.stderr)[-2000:]!r}")
            if key in message:
                return message[key]
            if "eof" in message:
                raise RuntimeError(f"fixture exited {message['eof']} before {key!r}; stderr: {b''.join(self.stderr)[-2000:]!r}")

    def send(self, command):
        self.proc.stdin.write((json.dumps(command) + "\n").encode())
        self.proc.stdin.flush()

    def sync(self):
        """Every provider event printed before this call has been read once it returns (stdout is ordered)."""
        self.n += 1
        self.send({"sync": self.n})
        while self.wait("ack") != self.n:
            pass

    def close(self):
        """Close stdin (the fixture's stop signal). Returns the fixture's stopped report and exit code."""
        stopped, code = None, None
        try:
            if not self.proc.stdin.closed:
                self.proc.stdin.close()
            stopped = self.wait("stopped", timeout=15)
            code = self.proc.wait(timeout=15)
        except Exception as exc:  # report it, then make sure nothing is left running
            print(f"        fixture did not stop cleanly: {exc}", flush=True)
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait()
        return stopped, code


def private_dir(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)


def seat(home, expiry_ms):
    """Step 1: a temp HOME with the subscriptions directory, accounts/a1 at 0700 and a credential.json at 0600."""
    subs = home / ".flywheel-subscriptions"
    real = Path(os.path.expanduser("~")) / ".flywheel-subscriptions"
    if subs.resolve() == real.resolve():
        raise RuntimeError("refusing to use the real ~/.flywheel-subscriptions")
    for d in (home, subs, subs / "accounts", subs / "accounts" / ACCOUNT):
        private_dir(d)
    credential = {"scope": "resource.invoke chatgpt.tokens.use.direct",
                  "access": "synthetic-access-0-" + secrets.token_hex(12),
                  "refresh": "synthetic-refresh-0-" + secrets.token_hex(12),
                  "expiry": expiry_ms, "client": "synthetic-client", "subject": "synthetic-subject",
                  "id": "synthetic-id-token"}
    file = subs / "accounts" / ACCOUNT / "credential.json"
    fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(credential, handle)
    env = dict(os.environ, HOME=str(home), FLYWHEEL_SUBSCRIPTIONS_DIR=str(subs), PYTHONPATH=str(ROOT),
               FAKE_PROVIDER_ACCESS=credential["access"], FAKE_PROVIDER_REFRESH=credential["refresh"])
    return subs, file, credential, env


def transport(env, count):
    """Step 3: the real pooled transport, built by subscriptions.worker_command, around the fixture child."""
    profile = dict(model=MODEL, subscription=dict(provider="chatgpt", owner="o", account=ACCOUNT, pooled=True))
    command = subscriptions.worker_command(profile, [sys.executable, "-c", CHILD, str(count)])
    done = subprocess.run(command, input=b"{}", capture_output=True, env=env, timeout=120, cwd=ROOT)
    if done.returncode != 0:
        raise RuntimeError(f"transport exited {done.returncode}: {done.stderr[-2000:]!r}")
    events = [json.loads(line[9:]) for line in done.stderr.splitlines() if line.startswith(b"FW_EVENT ")]
    return json.loads(done.stdout), events


def label(token, initial):
    if token == initial:
        return "T0(initial)"
    return "T" + token.split("-")[2] if token and token.startswith("synthetic-access-") else repr(token)


def port_closed(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        return False
    except OSError:
        return True


def teardown(fixture, subs, port):
    stopped, code = fixture.close()
    descriptor = subs / "accounts" / ACCOUNT / "chatgpt.json"
    check("the bridge is stopped at the end and its descriptor is gone",
          code == 0 and port_closed(port) and not descriptor.exists()
          and not (subs / "accounts" / ACCOUNT / "serve.lock").exists(),
          f"fixture exit {code}; bridge port {port} refuses connections: {port_closed(port)}; "
          f"chatgpt.json exists after bridge.stop(): {stopped and stopped['descriptor_after_stop']} "
          f"(fixture-side cleanup then removed it), exists now: {descriptor.exists()}; "
          f"serve.lock exists: {(subs / 'accounts' / ACCOUNT / 'serve.lock').exists()}")


def mid_flight(base):
    """The run from the brief: the token the client still calls fresh stops working after the first completion."""
    print("\n== scenario 1: the provider stops accepting the access token after the first completion ==", flush=True)
    home = base / "mid-flight"
    # Not the literal "one second": any expiry inside chatgpt.js's 30 s skew refreshes on the clock during connect(),
    # before the first completion, and the 401 retry under test never runs (scenario 2 shows exactly that). This
    # credential is fresh by the client's clock for the whole run, so only the provider can declare it dead.
    expiry = int(time.time() * 1000) + 120_000
    subs, file, before, env = seat(home, expiry)
    fixture = Fixture(env)
    port = None
    try:
        # Step 2: the descriptor, from stdout and from disk.
        printed = fixture.wait("descriptor")
        record = json.loads((subs / "accounts" / ACCOUNT / "chatgpt.json").read_text())
        port = record["port"]
        check("the fixture bridge wrote a descriptor and printed the same {port, token}",
              record == {"port": printed["port"], "token": printed["token"]} and printed["model"] == MODEL,
              f"port {record['port']}, token {len(record['token'])} hex chars, model {printed['model']!r}")

        # Steps 3 and 4: one run, three completions; the provider answers 200, then 401 for the pre-refresh token on
        # the second, which the bridge refreshes and retries, then 200 with the refreshed one.
        started = time.time()
        seen, events = transport(env, 3)
        elapsed = time.time() - started
        fixture.sync()
        responses = [e for e in fixture.provider if e["path"] == "/v1/responses"]
        grants = [e for e in fixture.provider if e.get("grant_type") == "refresh_token"]
        check("all three statuses the child saw are 200 (the run survived)",
              seen["statuses"] == [200, 200, 200] and seen["replies"] == ["ok", "ok", "ok"],
              f"child statuses {seen['statuses']}, replies {seen['replies']}, FW_EVENT http_status "
              f"{[e['http_status'] for e in events]}, run took {elapsed:.2f} s")
        initial = before["access"]
        check("the provider saw a 401 for the pre-refresh token on the second completion",
              [(label(e["bearer"], initial), e["status"]) for e in responses]
              == [("T0(initial)", 200), ("T0(initial)", 401), ("T1", 200), ("T1", 200)],
              f"/v1/responses at the provider: {[(label(e['bearer'], initial), e['status']) for e in responses]}")
        first, third = responses[0]["bearer"], responses[-1]["bearer"]
        check("exactly one refresh_token grant, and the third completion's bearer differs from the first's",
              len(grants) == 1 and grants[0]["status"] == 200 and grants[0]["refresh_token"] == before["refresh"]
              and first != third,
              f"{len(grants)} refresh_token grant(s) {[g['status'] for g in grants]}, spending the initial refresh "
              f"token: {bool(grants) and grants[0]['refresh_token'] == before['refresh']}; bearer 1 = "
              f"{label(first, initial)}, bearer 3 = {label(third, initial)}")

        after = json.loads(file.read_text())
        mode = stat.S_IMODE(file.stat().st_mode)
        check("credential.json has a later expiry, a rotated refresh token, and mode 0600",
              after["expiry"] > before["expiry"] and after["refresh"] != before["refresh"] and mode == 0o600,
              f"expiry moved {(after['expiry'] - before['expiry']) / 1000:+.1f} s "
              f"(was now+{(before['expiry'] - started * 1000) / 1000:.0f} s, now expires "
              f"{(after['expiry'] / 1000 - time.time()):.0f} s out); refresh rotated: "
              f"{after['refresh'] != before['refresh']}; mode {oct(mode)}")

        # The refresh route, through the production Python client and the descriptor token.
        status, _, payload = desktop(record, "POST", "/chatgpt/refresh")
        body = json.loads(payload)
        fixture.sync()
        grants = [e for e in fixture.provider if e.get("grant_type") == "refresh_token"]
        rotated = json.loads(file.read_text())
        check("POST /chatgpt/refresh with the descriptor token returns 200, expires_in, and no token",
              status == 200 and set(body) == {"refreshed", "expiry", "expires_in"} and body["refreshed"] is True
              and body["expires_in"] == LIFETIME and body["expiry"] == rotated["expiry"]
              and b"synthetic-" not in payload and not any(t.encode() in payload for t in (
                  before["access"], before["refresh"], after["access"], after["refresh"],
                  rotated["access"], rotated["refresh"])),
              f"status {status}, keys {sorted(body)}, expires_in {body.get('expires_in')}, expiry matches the "
              f"stored credential: {body.get('expiry') == rotated['expiry']}, any token text in the body: "
              f"{b'synthetic-' in payload}; that made grant #{len(grants)} and rotated the refresh token again: "
              f"{rotated['refresh'] != after['refresh']}")

        pool_file = subs / "pool.json"
        state = json.loads(pool_file.read_text()) if pool_file.exists() else None
        check("pool.json has no needs_login for a1 after the run",
              not (state or {}).get(ACCOUNT, {}).get("needs_login", False),
              "pool.json absent: the transport never rested a1" if state is None else f"a1 = {state.get(ACCOUNT)}")

        # One completion answered 429 with Retry-After: 600.
        fixture.send({"next_responses": [{"status": 429, "retry_after": 600}]})
        fixture.sync()
        limited_at = time.time()
        seen, events = transport(env, 1)
        settled = time.time()
        entry = account_pool.Pool(path=pool_file).get(ACCOUNT)
        out = entry["until"] - settled
        has_window = "reset_seconds" in inspect.signature(account_pool.Pool.rest).parameters
        envelope = seen["errors"][0] if seen["errors"] else {}
        check("the 429 reaches the child with the provider's Retry-After in the bridge's error envelope",
              seen["statuses"] == [429] and envelope.get("provider_status") == 429
              and envelope.get("retry_after_seconds") == 600,
              f"child statuses {seen['statuses']}, envelope provider_status {envelope.get('provider_status')}, "
              f"retry_after_seconds {envelope.get('retry_after_seconds')}, reset_at {envelope.get('reset_at')}; "
              f"FW_EVENT {[{k: v for k, v in e.items() if k != 'id'} for e in events]}")
        check("a 429 rests a1 without marking it needs_login",
              entry["until"] > settled and not entry["needs_login"],
              f"needs_login {entry['needs_login']}, resting: {entry['until'] > settled}, reason {entry['reason']!r}")
        check("after a 429 with Retry-After: 600, pool.get('a1')['until'] is ten minutes out, not forty-five",
              abs((entry["until"] - limited_at) - 600) <= 5 + (settled - limited_at),
              f"until - now = {out:.1f} s ({out / 60:.1f} min), reason {entry['reason']!r}",
              pending=None if has_window else "Pool.rest(name, status, reset_seconds=None) is Track B "
              "(feat/pool-reset-window); this branch is stacked on Track A only, so the pool still rests the "
              "flat COOLDOWN_MINUTES = 45")
    finally:
        teardown(fixture, subs, port)


def clock_expiry(base):
    """The brief's literal setup, expiry one second out: the 30 s skew refreshes on the clock during connect()."""
    print("\n== scenario 2: credential expiry one second in the future (the brief's literal step 1) ==", flush=True)
    home = base / "clock"
    subs, file, before, env = seat(home, int(time.time() * 1000) + 1000)
    fixture = Fixture(env)
    port = None
    try:
        port = fixture.wait("descriptor")["port"]
        seen, _ = transport(env, 3)
        fixture.sync()
        order = [("grant" if e.get("grant_type") else e["path"], label(e.get("bearer"), before["access"]), e["status"])
                 for e in fixture.provider]
        grants = [e for e in fixture.provider if e.get("grant_type") == "refresh_token"]
        responses = [e for e in fixture.provider if e["path"] == "/v1/responses"]
        check("with expiry now+1 s the run survives on the clock path: one refresh, before the first request",
              seen["statuses"] == [200, 200, 200] and len(grants) == 1 and fixture.provider[0] is grants[0]
              and all(e["status"] == 200 for e in fixture.provider),
              f"child statuses {seen['statuses']}; provider order {order}")
        check("so the brief's 'third bearer differs from the first' cannot hold with a 1 s expiry (expected)",
              responses[0]["bearer"] == responses[-1]["bearer"],
              f"bearer 1 = {label(responses[0]['bearer'], before['access'])}, bearer 3 = "
              f"{label(responses[-1]['bearer'], before['access'])}: the 401 retry was never reached")
    finally:
        teardown(fixture, subs, port)


def main():
    base = Path(tempfile.mkdtemp(prefix="fw-token-expiry-"))
    try:
        for scenario in (mid_flight, clock_expiry):
            try:
                scenario(base)
            except Exception as exc:
                check(f"{scenario.__name__} ran to the end", False, f"{type(exc).__name__}: {exc}")
    finally:
        shutil.rmtree(base, ignore_errors=True)
        check("the temp directory is removed", not base.exists(), f"{base} exists: {base.exists()}")
    counts = {v: sum(1 for r in RESULTS if r[0] == v) for v in ("PASS", "PENDING", "FAIL")}
    print(f"\n{counts['PASS']} passed, {counts['PENDING']} pending, {counts['FAIL']} failed", flush=True)
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
