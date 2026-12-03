"""Run inside the offline agent container. The only host channel is model I/O."""
import base64
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import subprocess
import sys
import tempfile
import threading


def send(kind, data, **fields):
    frame = {"kind": kind, "data": base64.b64encode(data).decode("ascii"), **fields}
    sys.stdout.buffer.write(json.dumps(frame).encode() + b"\n")
    sys.stdout.buffer.flush()


class Model(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        size = int(self.headers.get("Content-Length", 0))
        if self.path != "/v1/chat/completions" or not 0 < size <= 2 * 1024 * 1024:
            return self.send_error(400)
        send("completion", self.rfile.read(size))
        frame = json.loads(sys.stdin.buffer.readline(4 * 1024 * 1024))
        data = base64.b64decode(frame["data"], validate=True)
        self.send_response(frame["status"])
        self.send_header("Content-Type", frame["mime"])
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main():
    prompt = base64.b64decode(sys.stdin.buffer.readline(1024 * 1024).strip(), validate=True)
    with HTTPServer(("127.0.0.1", 0), Model) as server, tempfile.TemporaryFile() as output:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}/v1"
        env = dict(os.environ, OPENAI_API_KEY="local-session", OPENAI_BASE_URL=url)
        result = subprocess.run(["hermes", *sys.argv[1:], "--base-url", url],
                                env=env, input=prompt, stdout=output)
        server.shutdown()
        output.seek(0)
        # Larger review artifacts are rejected by the existing verifier.
        send("result", output.read(24001), status=result.returncode)


if __name__ == "__main__":
    main()
