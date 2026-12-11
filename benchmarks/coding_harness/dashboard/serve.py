#!/usr/bin/env python3
"""Read-only results dashboard for coding-harness benchmark output directories.

    python3 benchmarks/coding_harness/dashboard/serve.py --results ~/results [--port 8765]

Binds 127.0.0.1 only (reach it with `ssh -L 8765:127.0.0.1:8765`). Serves index.html, /api/data (every
<results>/<set>/runs.jsonl plus optional accounts.json, attempts.jsonl and results.json config,
with a per-run cache_hit_rate = cached / prompt tokens) and /raw/<set>/<file>
for .json, .jsonl, .md and .txt files only. It never writes, and never reads outside --results.
"""
import argparse
import html
import json
import time
from urllib.parse import quote, unquote
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
RAW_SUFFIXES = {".json", ".jsonl", ".md", ".txt"}
HIDDEN = ("token", "secret", "credential", "password", "auth", ".key", ".pem")
MAX_TEXT = 2000


def inside(root, path):
    """True when path resolves (symlinks followed) to a location strictly under root."""
    try:
        return root.resolve() in path.resolve().parents
    except (OSError, RuntimeError):
        return False


def read_jsonl(path):
    rows = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                rows.append(row)
    except OSError:
        pass
    return rows


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def clip(run):
    """Shorten long free text so one page load stays small."""
    acp = run.get("acp")
    if isinstance(acp, dict):
        acp = dict(acp)
        if isinstance(acp.get("final_message"), str):
            acp["final_message"] = acp["final_message"][:MAX_TEXT]
        if isinstance(acp.get("calls"), list):
            acp["calls"] = acp["calls"][:60]
        run = dict(run, acp=acp)
    if isinstance(run.get("error"), str):
        run = dict(run, error=run["error"][:MAX_TEXT])
    return run


def cache_hit_rate(run):
    """Cached share of prompt tokens for one run, or None when the run was not metered or sent no prompt tokens."""
    prompt, cached = run.get("prompt_tokens"), run.get("cached_tokens")
    if run.get("tokens_metered") is False or type(prompt) not in (int, float) or type(cached) not in (int, float) or prompt <= 0:
        return None
    return round(min(max(cached, 0), prompt) / prompt, 4)


def collect(root):
    root = root.resolve()
    sets = []
    for directory in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
        runs_file = directory / "runs.jsonl"
        if not runs_file.is_file() or not inside(root, runs_file):
            continue
        results = (read_json(directory / "results.json") if inside(root, directory / "results.json") else None) or {}
        config = results.get("config") if isinstance(results, dict) else None
        if isinstance(config, dict):
            config = {k: config.get(k) for k in ("harnesses", "model", "repeats", "container_engine")}
            sub = (results.get("config") or {}).get("subscription")
            if isinstance(sub, dict):
                config["accounts"] = sub.get("accounts")
        sets.append({"name": directory.name, "mtime": runs_file.stat().st_mtime,
                     "config": config, "runs": [dict(clip(r), cache_hit_rate=cache_hit_rate(r)) for r in read_jsonl(runs_file)],
                     "accounts": read_json(directory / "accounts.json") if inside(root, directory / "accounts.json") else None,
                     "attempts": read_jsonl(directory / "attempts.jsonl")[-200:] if inside(root, directory / "attempts.jsonl") else []})
    return {"now": time.time(), "sets": sets}


def make_handler(root):
    root = root.resolve()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, status, mime, body):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; connect-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                return self.send(200, "text/html; charset=utf-8", (HERE / "index.html").read_bytes())
            if path == "/api/data":
                return self.send(200, "application/json", json.dumps(collect(root)).encode())
            if path == "/raw" or path == "/raw/":
                names = sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
                links = "".join(f'<li><a href="/raw/{html.escape(quote(n), quote=True)}/">{html.escape(n)}</a></li>' for n in names)
                return self.send(200, "text/html; charset=utf-8", f"<h1>Raw results</h1><ul>{links}</ul>".encode())
            if path.startswith("/raw/"):
                try:
                    target = (root / unquote(path[5:]).lstrip("/")).resolve()
                except (OSError, ValueError, RuntimeError):
                    return self.send(404, "text/plain", b"not found")
                if root not in target.parents or any(h in target.name.lower() for h in HIDDEN):
                    return self.send(404, "text/plain", b"not found")
                if target.is_dir():
                    items = sorted(p.name for p in target.iterdir() if p.is_file() and p.suffix in RAW_SUFFIXES
                                   and not any(h in p.name.lower() for h in HIDDEN))
                    rel = quote(target.relative_to(root).as_posix())
                    links = "".join(f'<li><a href="/raw/{html.escape(rel, quote=True)}/{html.escape(quote(n), quote=True)}">{html.escape(n)}</a></li>' for n in items)
                    return self.send(200, "text/html; charset=utf-8", f"<ul>{links}</ul>".encode())
                if target.is_file() and target.suffix in RAW_SUFFIXES:
                    mime = "text/plain; charset=utf-8"
                    return self.send(200, mime, target.read_bytes())
            self.send(404, "text/plain", b"not found")

    return Handler


def make_server(root, port=8765):
    """The one place the bind address is chosen: loopback only."""
    return ThreadingHTTPServer(("127.0.0.1", port), make_handler(root))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = make_server(args.results, args.port)
    print(f"Results dashboard on http://127.0.0.1:{args.port}/ (loopback only), reading {args.results}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
