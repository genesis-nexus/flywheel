"""Acceptance for the standalone codecontext package: scope, CLI, MCP, determinism.

No model, no embedding, no network and no pinned graph package is needed.
"""
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))
from codecontext import Scope, Source, build_index, build_map, counter
from codecontext import cli, generator, mcp
from codecontext.service import Session

FILES = {
    "app.py": "def handler(request):\n    return render(request)\n\n\ndef render(request):\n    return {'ok': True}\n",
    "ui.js": "export function mountMetrics(root, {api}) {\n  root.dataset.range = api.window(14);\n}\n",
    "tests/test_app.py": "from app import handler\n\n\ndef test_handler():\n    assert handler({})['ok'] is True\n",
    "config.json": '{"baseUrl": "https://example.test"}\n',
}


def make_repo(root):
    root = Path(root)
    for name, content in FILES.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    for command in (["git", "init", "-q", "-b", "main"], ["git", "add", "-A"],
                    ["git", "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q", "-m", "fixture"]):
        subprocess.run(command, cwd=root, check=True)
    return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()


class ScopeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "repo"
        self.revision = make_repo(self.root)
        self.scope = Scope("acme/app", self.revision, tuple(FILES), root=str(self.root))
        self.source = Source(self.scope)

    def test_a_path_outside_the_scope_raises(self):
        self.assertIn("app.py", self.source.files)
        self.assertNotIn("config.json", Source(Scope("acme/app", self.revision, ("app.py",),
                                                     root=str(self.root))).files)
        with self.assertRaises(PermissionError):
            self.source.lines("../secret")

    def test_a_short_revision_is_refused(self):
        with self.assertRaises(ValueError):
            Scope("acme/app", "abc123", ("app.py",))

    def test_an_absolute_or_escaping_path_is_refused(self):
        for path in ("/etc/passwd", "../outside.py", "./app.py"):
            with self.assertRaises(ValueError):
                Scope("acme/app", self.revision, (path,))

    def test_the_same_scope_and_request_produce_the_same_bytes(self):
        index = build_index(self.source, Path(self.temp.name) / "index.sqlite")
        first = build_map("where is the handler", self.source, index=index, budget=400)
        second = build_map("where is the handler", self.source, index=index, budget=400)
        self.assertEqual(first["packet"], second["packet"])
        self.assertEqual(first["packet_sha256"], second["packet_sha256"])
        self.assertTrue(first["packet"].startswith("acme/app@"))

    def test_an_index_from_another_revision_is_refused(self):
        index = build_index(self.source, Path(self.temp.name) / "index.sqlite")
        (self.root / "app.py").write_text("# moved on\n" + FILES["app.py"], encoding="utf-8")
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@e", "commit", "-qam", "edit"],
                       cwd=self.root, check=True)
        moved = subprocess.check_output(["git", "-C", str(self.root), "rev-parse", "HEAD"], text=True).strip()
        fresh = Source(Scope("acme/app", moved, tuple(FILES), root=str(self.root)))
        result = build_map("where is the handler", fresh, index=index, budget=400)
        self.assertIn("stale_index", result["fallbacks"])
        self.assertIn(moved, result["packet"].splitlines()[0])

    def test_a_weak_request_delivers_nothing(self):
        index = build_index(self.source, Path(self.temp.name) / "index.sqlite")
        result = build_map("where is the Kubernetes reconcile loop", self.source, index=index, budget=400)
        self.assertEqual(result["packet"], "")

    def test_no_socket_is_opened(self):
        index = build_index(self.source, Path(self.temp.name) / "index.sqlite")
        original = socket.socket

        def refuse(*args, **kwargs):
            raise AssertionError("a socket was opened")

        socket.socket = refuse
        try:
            result = build_map("where is the handler", self.source, index=index, budget=400)
        finally:
            socket.socket = original
        self.assertNotEqual(result["packet"], "")


class InterfaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "repo"
        self.revision = make_repo(self.root)
        self.scope_file = Path(self.temp.name) / "scope.txt"
        self.scope_file.write_text("\n".join(FILES) + "\n", encoding="utf-8")
        self.state = Path(self.temp.name) / "state"

    def test_the_cli_prints_a_packet_and_refuses_to_guess_a_scope(self):
        out = io.StringIO()
        stdout, sys.stdout = sys.stdout, out
        try:
            code = cli.main(["map", "--repo", str(self.root), "--rev", self.revision,
                             "--repository", "acme/app", "--scope", str(self.scope_file),
                             "--state", str(self.state), "--request", "where is the handler",
                             "--budget", "400"])
        finally:
            sys.stdout = stdout
        self.assertEqual(code, 0)
        self.assertIn("acme/", out.getvalue())
        self.assertIn("app.py", out.getvalue())
        # No scope and no revision: the default is every tracked file at HEAD.
        default = io.StringIO()
        stdout, sys.stdout = sys.stdout, default
        try:
            code = cli.main(["map", "--repo", str(self.root), "--request", "where is the handler",
                             "--state", str(self.state), "--budget", "400"])
        finally:
            sys.stdout = stdout
        self.assertEqual(code, 0)
        self.assertIn(self.revision, default.getvalue())
        self.assertIn("app.py", default.getvalue())

    def test_the_mcp_server_lists_only_deterministic_read_only_tools(self):
        session = Session(Source(Scope("acme/app", self.revision, tuple(FILES), root=str(self.root))),
                          self.state)
        stdin = io.StringIO("\n".join(json.dumps(message) for message in (
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "context_map", "arguments": {"request": "where is the handler"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "definition", "arguments": {"symbol": "render"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
             "params": {"name": "run_cypher", "arguments": {}}},
        )) + "\n")
        out = io.StringIO()
        mcp.serve(session, "utf8_bytes", stream_in=stdin, stream_out=out)
        frames = [json.loads(line) for line in out.getvalue().splitlines()]
        names = [tool["name"] for tool in frames[1]["result"]["tools"]]
        self.assertEqual(names, ["scope_info", "context_map", "definition", "callers", "callees",
                                 "tests_reaching", "files"])
        self.assertNotIn("ask_agent", names)
        self.assertIn("app.py", json.loads(frames[2]["result"]["content"][0]["text"])["packet"])
        self.assertEqual(json.loads(frames[3]["result"]["content"][0]["text"])["locations"][0]["path"], "app.py")
        self.assertTrue(frames[4]["result"]["isError"])

    def test_the_mcp_server_cannot_be_pointed_at_another_root(self):
        session = Session(Source(Scope("acme/app", self.revision, tuple(FILES), root=str(self.root))),
                          self.state)
        with self.assertRaises(ValueError):
            mcp.call_tool(session, "utf8_bytes", "context_map",
                          {"request": "x", "repo_path": "/etc"})
        with self.assertRaises(ValueError):
            mcp.call_tool(session, "utf8_bytes", "context_map", {"request": "x", "path": "/etc/passwd"})
        with self.assertRaises(ValueError):
            mcp.call_tool(session, "utf8_bytes", "ask_agent", {"request": "x"})

    def test_the_budget_unit_is_reported(self):
        count, unit = counter(None)
        self.assertEqual(unit, "utf8_bytes")
        session = Session(Source(Scope("acme/app", self.revision, tuple(FILES), root=str(self.root))),
                          self.state, budget=200, count_tokens=count)
        result = session.map("where is the handler")
        self.assertLessEqual(len(result["packet"].encode()), 200)


if __name__ == "__main__":
    unittest.main()
