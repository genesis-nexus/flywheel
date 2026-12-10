"""Hidden check for guest-stuck-calls, derived from the tests 701bdcf added to tests/coding_harnesses.py.

The guest is run the way production runs it (`python3 -I -c <source> MODE SPEC`) and imported as a module for the
ACP client, the permission policy and the loopback handler. Probes that hang on a broken guest run concurrently,
each with its own bound, so the whole check stays well under a minute.
"""
import base64
import importlib.util
import json
import os
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

SOURCE_PATH = Path.cwd() / "runner" / "harness_guest.py"
SOURCE = SOURCE_PATH.read_text()
spec_ = importlib.util.spec_from_file_location("harness_guest_under_test", SOURCE_PATH)
guest = importlib.util.module_from_spec(spec_)
spec_.loader.exec_module(guest)

RESULT_PREFIX = "FLYWHEEL_HARNESS_RESULT "
CONTEXT = json.dumps(dict(instruction="Fix it", brief="the brief", feedback="", previous=None, followups=[])).encode()
# A harness that makes one model call through the guest's loopback endpoint, then exits.
FAKE = r'''
import json, os, urllib.request
req = urllib.request.Request(os.environ["FAKE_BASE"] + "/chat/completions",
                             json.dumps({"model": "m-1", "messages": [{"role": "user", "content": "hi"}]}).encode(),
                             {"Content-Type": "application/json"})
urllib.request.urlopen(req).read()
'''

failures = []
lock = threading.Lock()


def fail(message):
    with lock:
        failures.append(message)


def parse(raw):
    lines = raw.decode("utf-8", "replace").splitlines()
    for line in reversed(lines):
        if line.startswith(RESULT_PREFIX):
            return json.loads(line[len(RESULT_PREFIX):])
    return None


def reader(stream):
    lines = queue.Queue()

    def pump():
        for line in iter(stream.readline, b""):
            lines.put(line)
        lines.put(None)
    threading.Thread(target=pump, daemon=True).start()
    return lines


def run_guest(mode, spec, home, extra_env=None):
    return subprocess.Popen([sys.executable, "-I", "-c", SOURCE, mode, json.dumps(spec)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            env=dict(os.environ, HOME=str(home), OPENAI_API_KEY="sk-test", **(extra_env or {})))


def harness_spec(root, timeout, **extra):
    (root / "work").mkdir(exist_ok=True)
    (root / "fake.py").write_text(FAKE)
    return dict(argv=[sys.executable, str(root / "fake.py")], env={"FAKE_BASE": "{base_url}"}, model="m-1",
                timeout=timeout, cwd=str(root / "work"), **extra)


def unanswered_transport(root):
    # Subscription mode: the host never answers the completion frame. After the harness is stopped at its limit,
    # the guest must still send its result frame (timed out) instead of waiting on the stuck call.
    proc = run_guest("subscription", harness_spec(root, 2), root)
    try:
        proc.stdin.write(base64.b64encode(CONTEXT) + b"\n")
        proc.stdin.flush()
        lines, started, kinds = reader(proc.stdout), time.monotonic(), []
        while time.monotonic() - started < 15:
            try:
                line = lines.get(timeout=max(0.1, 15 - (time.monotonic() - started)))
            except queue.Empty:
                break
            if line is None:
                break
            frame = json.loads(line)
            kinds.append(frame["kind"])
            if frame["kind"] == "result":
                result = parse(base64.b64decode(frame["data"]))
                if not result or not result.get("timed_out"):
                    fail(f"subscription: result frame should report timed_out, got {result}")
                return
        fail(f"subscription: no result frame within 15s after an unanswered completion (frames seen: {kinds})")
    finally:
        proc.kill()
        proc.wait()


def stuck_upstream(root):
    # Direct mode: the upstream accepts the connection and never replies. Same expectation as above.
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    held = []
    threading.Thread(target=lambda: [held.append(listener.accept()) for _ in range(8)], daemon=True).start()
    spec = harness_spec(root, 2, upstream=f"http://127.0.0.1:{listener.getsockname()[1]}/v1")
    proc = run_guest("direct", spec, root)
    try:
        proc.stdin.write(CONTEXT)
        proc.stdin.close()
        out = queue.Queue()
        threading.Thread(target=lambda: out.put(proc.stdout.read()), daemon=True).start()
        try:
            result = parse(out.get(timeout=15))
        except queue.Empty:
            return fail("direct: no result within 15s while the upstream never answered")
        if not result or not result.get("timed_out"):
            fail(f"direct: result should report timed_out, got {result}")
    finally:
        proc.kill()
        proc.wait()
        listener.close()


def silent_acp_agent(_root):
    # An ACP agent that never reads its stdin must not hold the session past the request deadline.
    child = subprocess.Popen(["sleep", "30"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    outcome = queue.Queue()

    def call():
        client = guest.Acp(child, "/work", ["/work"])
        try:
            client.request("session/prompt", dict(text="x" * 4_000_000), time.monotonic() + 1)
            outcome.put("returned")
        except TimeoutError:
            outcome.put("timeout")
        except Exception as exc:  # noqa: BLE001
            outcome.put(type(exc).__name__)
    started = time.monotonic()
    threading.Thread(target=call, daemon=True).start()
    try:
        got = outcome.get(timeout=10)
    except queue.Empty:
        got = None
    finally:
        child.kill()
        child.wait()
    if got != "timeout":
        fail(f"acp: request to a silent agent should raise TimeoutError near its 1s deadline, got {got!r} "
             f"after {time.monotonic() - started:.1f}s")


def bounded_chunks(_root):
    server = ThreadingHTTPServer(("127.0.0.1", 0), guest.make_handler("direct", dict(model="m-1", upstream="http://127.0.0.1:9/v1")))
    server.daemon_threads = True
    server.handle_error = lambda *_: None  # a broken handler's traceback is noise here; the reply is what counts
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        # Sizes are hex: negative, 16 MiB, and one byte over the 2 MiB body limit.
        for size in (b"-1", b"1000000", b"200001"):
            with socket.create_connection(("127.0.0.1", server.server_port), timeout=4) as conn:
                conn.sendall(b"POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n"
                             + size + b"\r\nabc")
                # The connection stays open: a handler that tries to read the whole chunk waits for more bytes.
                try:
                    reply = conn.recv(200)
                except socket.timeout:
                    reply = b"(no reply)"
                if b" 400 " not in reply:
                    fail(f"chunked body with chunk size {size.decode()} should be refused with 400, got {reply[:40]!r}")
        # A well-formed chunked body still reaches the model path (the upstream on port 9 is down: 502/500, not 400).
        with socket.create_connection(("127.0.0.1", server.server_port), timeout=10) as conn:
            body = json.dumps({"model": "m-1", "messages": []}).encode()
            conn.sendall(b"POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n"
                         + b"%x\r\n" % len(body) + body + b"\r\n0\r\n\r\n")
            try:
                reply = conn.recv(200)
            except socket.timeout:
                reply = b"(no reply)"
            if not reply.startswith(b"HTTP/") or b" 400 " in reply:
                fail(f"a well-formed chunked request should not be refused, got {reply[:40]!r}")
    finally:
        server.shutdown()
        server.server_close()


def permissions():
    roots = ["/work"]
    edit = dict(kind="edit", locations=[dict(path="/work/x")])
    always_only = [dict(optionId="always", kind="allow_always"), dict(optionId="r", kind="reject_once")]
    got = guest.permission_decision(dict(toolCall=edit, options=always_only), roots, "/work")[:2]
    if got != (None, False):
        fail(f"permission: with only a persistent approval offered, nothing should be granted, got {got}")
    both = [dict(optionId="always", kind="allow_always"), dict(optionId="once", kind="allow_once")]
    got = guest.permission_decision(dict(toolCall=edit, options=both), roots, "/work")[:2]
    if got != ("once", True):
        fail(f"permission: the one-shot approval should be chosen, got {got}")
    outside = dict(kind="edit", locations=[dict(path="/etc/passwd")])
    got = guest.permission_decision(dict(toolCall=outside, options=always_only), roots, "/work")[:2]
    if got != ("r", False):
        fail(f"permission: a path outside the work directory should still be rejected, got {got}")


permissions()
with tempfile.TemporaryDirectory() as tmp:
    probes = [unanswered_transport, stuck_upstream, silent_acp_agent, bounded_chunks]
    threads = []
    for probe in probes:
        root = Path(tmp) / probe.__name__
        root.mkdir()
        thread = threading.Thread(target=probe, args=(root,), daemon=True)
        thread.start()
        threads.append((probe, thread))
    deadline = time.monotonic() + 40
    for probe, thread in threads:
        thread.join(max(0, deadline - time.monotonic()))
        if thread.is_alive():
            fail(f"{probe.__name__}: probe did not finish")

if failures:
    print("guest-stuck-calls: FAIL")
    for line in failures:
        print(" -", line)
    sys.exit(1)
print("guest-stuck-calls: ok")
