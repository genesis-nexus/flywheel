"""Run one coding harness inside the agent container and meter its model traffic.

Started as `python3 -I -c <this file> MODE SPEC_JSON`. The step context arrives on stdin.

MODE is "subscription" or "direct".
- subscription: the container is offline. Completions leave through the transport frames on
  stdin/stdout (see subscription_transport.py), exactly like subscription_guest.py. The result
  goes back in a "result" frame.
- direct: completions are forwarded over HTTP to SPEC["upstream"] with $OPENAI_API_KEY. The result
  is printed on stdout.

In both modes the harness only ever talks to an OpenAI-compatible Chat Completions server on
loopback, so every harness is configured the same way and every model call is counted in one
place. The result is the tail of the harness stdout followed by one FLYWHEEL_HARNESS_RESULT line.
"""
import base64
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

RESULT_PREFIX = "FLYWHEEL_HARNESS_RESULT "
TAIL_BYTES = 18000
INLINE_TASK_BYTES = 60000
METER = dict(requests=0, errors=0, prompt_tokens=0, completion_tokens=0, cached_tokens=0, model_seconds=0.0)
LOCK = threading.Lock()


def send(kind, data, **fields):
    frame = {"kind": kind, "data": base64.b64encode(data).decode("ascii"), **fields}
    sys.stdout.buffer.write(json.dumps(frame).encode() + b"\n")
    sys.stdout.buffer.flush()


def usage_of(payload):
    """Return the usage object of a JSON completion or the last one in an event stream."""
    found = None
    try:
        found = json.loads(payload).get("usage")
    except (ValueError, AttributeError):
        for line in payload.decode("utf-8", "replace").splitlines():
            if line.startswith("data:") and '"usage"' in line:
                try:
                    found = json.loads(line[5:].strip()).get("usage") or found
                except (ValueError, AttributeError):
                    continue
    return found if isinstance(found, dict) else {}


def count(status, payload, seconds):
    use = usage_of(payload) if 200 <= status < 300 else {}
    number = lambda v: v if type(v) in (int, float) and v >= 0 else 0
    details = use.get("prompt_tokens_details")
    with LOCK:
        METER["requests"] += 1
        METER["errors"] += 0 if 200 <= status < 300 else 1
        METER["prompt_tokens"] += number(use.get("prompt_tokens", use.get("input_tokens")))
        METER["completion_tokens"] += number(use.get("completion_tokens", use.get("output_tokens")))
        METER["cached_tokens"] += number(details.get("cached_tokens")) if isinstance(details, dict) else 0
        METER["model_seconds"] += seconds


def make_handler(mode, spec):
    class Model(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def reply(self, status, mime, data):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path.rstrip("/") in ("/v1/models", "/models"):
                data = json.dumps({"object": "list", "data": [{"id": spec["model"], "object": "model"}]}).encode()
                return self.reply(200, "application/json", data)
            self.send_error(404)

        def do_POST(self):
            size = int(self.headers.get("Content-Length", 0))
            if not self.path.split("?")[0].endswith("/chat/completions") or not 0 < size <= 2 * 1024 * 1024:
                return self.send_error(400)
            body = self.rfile.read(size)
            started = time.monotonic()
            if mode == "subscription":
                send("completion", body)
                frame = json.loads(sys.stdin.buffer.readline(4 * 1024 * 1024))
                status, mime, data = frame["status"], frame["mime"], base64.b64decode(frame["data"], validate=True)
            else:
                request = urllib.request.Request(
                    spec["upstream"].rstrip("/") + "/chat/completions", data=body, method="POST",
                    headers={"Content-Type": "application/json",
                             "Authorization": "Bearer " + os.environ.get("OPENAI_API_KEY", "none")})
                try:
                    with urllib.request.urlopen(request, timeout=300) as response:
                        status, mime = response.status, response.headers.get("Content-Type", "application/json")
                        data = response.read(8 * 1024 * 1024)
                except urllib.error.HTTPError as error:
                    status, mime, data = error.code, error.headers.get("Content-Type", "application/json"), error.read(1 << 20)
                except (OSError, ValueError):
                    status, mime, data = 502, "application/json", b'{"error":{"message":"model endpoint unreachable"}}'
            count(status, data, time.monotonic() - started)
            self.reply(status, mime, data)
    return Model


def task_text(context):
    text = lambda v: v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    parts = [text(context.get("instruction") or "")]
    for key, title in (("brief", "Brief"), ("previous", "Previous attempt"), ("feedback", "Reviewer feedback")):
        if context.get(key):
            parts.append(title + ":\n" + text(context[key]))
    for note in context.get("followups") or []:
        parts.append("Follow-up from the operator:\n" + text(note))
    parts.append("Work only inside the current directory, which is the repository checkout. "
                 "It has no .git directory; do not create one. Leave the files you changed in place. "
                 "Do not ask questions; finish the task and stop.")
    return "\n\n".join(parts)


def tail(path):
    with open(path, "rb") as stream:
        stream.seek(0, 2)
        size = stream.tell()
        stream.seek(max(0, size - TAIL_BYTES))
        data = stream.read()
    if size > TAIL_BYTES and b"\n" in data:
        data = data.split(b"\n", 1)[1]
    return data.decode("utf-8", "replace")


def main():
    mode, spec = sys.argv[1], json.loads(sys.argv[2])
    raw = sys.stdin.buffer.readline(1024 * 1024).strip() if mode == "subscription" else sys.stdin.buffer.read(512 * 1024 + 1)
    raw = base64.b64decode(raw, validate=True) if mode == "subscription" else raw
    context = json.loads(raw)
    text = task_text(context)
    home = os.environ.get("HOME", "/tmp")
    work = os.path.join(home, "flywheel-task")
    os.makedirs(work, exist_ok=True)
    task_file = os.path.join(work, "task.md")
    with open(task_file, "w", encoding="utf-8") as handle:
        handle.write(text)
    inline = text if len(text.encode()) <= INLINE_TASK_BYTES else f"Read the task from {task_file} and complete it."
    with HTTPServer(("127.0.0.1", 0), make_handler(mode, spec)) as server, tempfile.NamedTemporaryFile() as output:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        origin = f"http://127.0.0.1:{server.server_port}"
        values = {"{origin}": origin, "{base_url}": origin + "/v1", "{model}": spec["model"], "{home}": home,
                  "{task_file}": task_file, "{task}": inline}

        def fill(value):
            for key, replacement in values.items():
                value = value.replace(key, replacement)
            return value
        for path, content in (spec.get("files") or {}).items():
            path = fill(path)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(fill(content))
        env = dict(os.environ, OPENAI_API_KEY="local-session", OPENAI_BASE_URL=origin + "/v1")
        env.update({k: fill(v) for k, v in (spec.get("env") or {}).items()})
        stdin = {"context": raw, "task": text.encode()}.get(spec.get("stdin"))
        started = time.monotonic()
        timed_out = False
        try:
            child = subprocess.Popen([fill(a) for a in spec["argv"]], cwd=spec.get("cwd", "/work"), env=env,
                                     stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                                     stdout=output, start_new_session=True)
        except OSError as exc:
            child, code, error = None, 127, type(exc).__name__
        else:
            error = ""
            if stdin is not None:
                def feed():
                    try:
                        child.stdin.write(stdin)
                        child.stdin.close()
                    except OSError:
                        pass
                threading.Thread(target=feed, daemon=True).start()
            try:
                code = child.wait(timeout=spec["timeout"])
            except subprocess.TimeoutExpired:
                timed_out = True
                for sig in (signal.SIGTERM, signal.SIGKILL):
                    try:
                        os.killpg(child.pid, sig)
                        code = child.wait(timeout=5)
                        break
                    except (ProcessLookupError, subprocess.TimeoutExpired):
                        continue
                else:
                    code = -9
        wall = round(time.monotonic() - started, 3)
        server.shutdown()
        output.flush()
        result = dict(exit_code=code, timed_out=timed_out, error=error, wall_seconds=wall,
                      meter={k: round(v, 3) if isinstance(v, float) else v for k, v in METER.items()})
        data = (tail(output.name).rstrip("\n") + "\n" + RESULT_PREFIX + json.dumps(result) + "\n").encode()
    if mode == "subscription":
        send("result", data, status=0)
    else:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
