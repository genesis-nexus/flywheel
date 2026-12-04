"""Private loopback service for indexing completed evidence and recalling workflow lessons."""
import argparse
import hmac
import json
import logging
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import BoundedSemaphore, Event, Thread

from .embeddings import Embeddings
from .store import Memory


def background(memory, stop):
    while not stop.is_set():
        try:
            count = memory.deliver()
            indexed = memory.index_one()
            stop.wait(0.05 if indexed or count == 32 else 1.0)
        except Exception as error:
            logging.warning("Memory indexing deferred (%s)", type(error).__name__)
            stop.wait(2.0)


def listener(port, memory, token):
    if len(token) < 24:
        raise ValueError("Set a dedicated memory service credential")
    slots = BoundedSemaphore(8)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, code, value):
            raw = json.dumps(value, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            auth = self.headers.get("Authorization", "")
            if not hmac.compare_digest(auth.encode(), ("Bearer "+token).encode()):
                return self.reply(401, {"error":"Unauthorized"})
            if not slots.acquire(blocking=False):
                return self.reply(503, {"error":"Memory service busy"})
            try:
                self.connection.settimeout(3)
                size = int(self.headers.get("Content-Length", "0"))
                if size < 1 or size > 4096 or self.headers.get("Transfer-Encoding"):
                    return self.reply(400, {"error":"Invalid request"})
                b = json.loads(self.rfile.read(size))
                if self.path == "/recall":
                    result = memory.recall(b["run"], b["lease"])
                elif self.path == "/build-recall":
                    result = memory.build_recall(b["run"],b["owner"],b["target"],b["attempt"])
                elif self.path == "/metrics":
                    result = memory.inventory(b["owner"])
                elif self.path == "/list":
                    result = memory.page(b["owner"], b["workflow"], b.get("before"), b.get("lesson"))
                elif self.path == "/retire":
                    result = memory.retire(b["owner"], b["workflow"], b["id"])
                else:
                    return self.reply(404, {"error":"Unknown operation"})
                self.reply(200, result)
            except (KeyError, ValueError, TypeError):
                self.reply(400, {"error":"Invalid memory request"})
            except Exception as error:
                logging.warning("Memory request failed (%s)", type(error).__name__)
                self.reply(503, {"error":"Memory unavailable"})
            finally:
                slots.release()

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hub-db", required=True)
    parser.add_argument("--port", type=int, default=7420)
    args = parser.parse_args()
    embedding = Embeddings(os.environ["FLYWHEEL_EMBEDDINGS_URL"], os.environ["FLYWHEEL_EMBEDDINGS_MODEL"],
                           int(os.environ["FLYWHEEL_EMBEDDINGS_DIMENSIONS"]), os.getenv("FLYWHEEL_EMBEDDINGS_KEY"))
    memory = Memory(args.hub_db, os.environ["FLYWHEEL_MEMORY_DSN"], os.environ["FLYWHEEL_MEMORY_WORKSPACE"], embedding)
    memory.migrate()
    server = listener(args.port, memory, os.environ["FLYWHEEL_MEMORY_TOKEN"])
    stop = Event()
    thread = Thread(target=background, args=(memory,stop), daemon=True)
    thread.start()
    try:
        server.serve_forever()
    finally:
        stop.set()
        server.server_close()
        thread.join(5)


if __name__ == "__main__":
    main()
