"""Isolated adapter over the pinned Code-Graph-RAG MCP server.

The server advertises 31 tools, including ones that need a language model
(`ask_agent`, `query_code_graph`). This adapter exposes seven deterministic ones,
sets the project itself, refuses caller-supplied roots, and keeps the transport
private over stdio. Anything else is rejected before a frame is written.

Reads are refused unless the graph was built from the exact revision being
served: the index worker records the package version, settings and root, and the
adapter compares that record with the admitted snapshot.
"""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

PACKAGE = "code-graph-rag"
VERSION = "0.7.294"
TOOLS = frozenset({"resolve", "definition", "callers", "callees", "tests_reaching",
                   "context", "endpoint_callers", "remote_dependencies"})
FORBIDDEN_ARGUMENTS = frozenset({"repo_path", "root", "path", "directory", "graph_path",
                                 "database", "sqlite_path", "cypher", "query"})


class CGRUnavailable(RuntimeError):
    """The pinned package or its interpreter is not present."""


class CGRRefused(RuntimeError):
    """The adapter refused a call before sending it."""


@dataclass(frozen=True)
class Identity:
    version: str
    project: str
    sha: str
    root: str

    def matches(self, snapshot, project, root):
        return (self.version == VERSION and self.project == project
                and self.sha == snapshot.sha and self.root == str(Path(root).resolve()))


def interpreter():
    return os.environ.get("FLYWHEEL_CGR_PYTHON")


def available(python=None):
    python = python or interpreter()
    if not python or not Path(python).is_file():
        return False, "no pinned CGR interpreter configured (set FLYWHEEL_CGR_PYTHON)"
    probe = subprocess.run([python, "-c", f"import importlib.metadata as m;print(m.version({PACKAGE!r}))"],
                           capture_output=True, text=True, timeout=120)
    if probe.returncode != 0:
        return False, f"interpreter cannot import {PACKAGE}: {probe.stderr.strip().splitlines()[-1:] or ''}"
    found = probe.stdout.strip()
    if found != VERSION:
        return False, f"expected {PACKAGE}=={VERSION}, found {found}"
    return True, found


class StdioServer:
    """One private MCP server process, spoken to over newline-delimited JSON."""

    def __init__(self, python, state, project, timeout=180):
        self.timeout = timeout
        environment = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL") if k in os.environ}
        environment.update(GRAPH_BACKEND="sqlite", CGR_SKIP_EMBEDDINGS="1",
                           SQLITE_GRAPH_PATH=str(Path(state) / "graph.sqlite"),
                           HOME=str(Path(state) / "home"), TARGET_REPO_PATH=str(state))
        self.process = subprocess.Popen(
            [python, "-c", "import sys;from codebase_rag.cli import app;sys.exit(app(sys.argv[1:]))",
             "mcp-server", "--read-only"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=environment, text=True, bufsize=1)
        self.project = project
        self._id = 0
        self._rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                 "clientInfo": {"name": "flywheel-code-context", "version": "1"}})

    def _rpc(self, method, params=None):
        self._id += 1
        message = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            message["params"] = params
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()
        while True:
            line = self.process.stdout.readline()
            if not line:
                raise CGRUnavailable("CGR server closed the transport")
            line = line.strip()
            if not line:
                continue
            try:
                frame = json.loads(line)
            except ValueError:
                continue
            if frame.get("id") == self._id:
                return frame

    def call(self, tool, arguments):
        if tool not in TOOLS:
            raise CGRRefused(f"{tool} is not on the allowlist")
        for key in arguments:
            if key in FORBIDDEN_ARGUMENTS:
                raise CGRRefused(f"{tool} may not take {key}")
            if key == "project" and arguments[key] != self.project:
                raise CGRRefused("project scope is set by the adapter")
        payload = dict(arguments, project=self.project)
        frame = self._rpc("tools/call", {"name": tool, "arguments": payload})
        if "error" in frame:
            raise CGRUnavailable(frame["error"].get("message", "transport error"))
        content = frame.get("result", {}).get("content") or []
        text = "".join(part.get("text", "") for part in content if part.get("type") == "text")
        if frame["result"].get("isError"):
            raise CGRRefused(text.strip()[:400] or "tool error")
        try:
            return json.loads(text)
        except ValueError:
            return {"text": text}

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()


class CGRAdapter:
    """Build and read one project's graph for exactly one admitted snapshot."""

    def __init__(self, python, workdir, project):
        self.python = python
        self.workdir = Path(workdir)
        self.project = project
        self.state = self.workdir / "state"
        self.root = self.workdir / "source"

    def build(self, snapshot, paths=None):
        """Materialize the granted files, then index them. Returns an Identity."""
        if self.root.exists():
            shutil.rmtree(self.root)
        self.root.mkdir(parents=True)
        for name in sorted(paths or snapshot.files):
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("\n".join(snapshot.lines(name)) + "\n", encoding="utf-8")
        identity_path = self.workdir / "identity.json"
        completed = subprocess.run(
            [self.python, "-m", "benchmarks.code_context.index_worker", "--root", str(self.root),
             "--project", self.project, "--state", str(self.state), "--identity", str(identity_path)],
            capture_output=True, text=True, timeout=1800, cwd=str(Path(__file__).resolve().parents[2]))
        if completed.returncode != 0:
            raise CGRUnavailable(f"indexing failed: {(completed.stderr or completed.stdout).strip()[-800:]}")
        recorded = json.loads(identity_path.read_text(encoding="utf-8"))
        return Identity(recorded["version"], self.project, snapshot.sha, recorded["root"])

    def open(self, snapshot, identity, timeout=180):
        if not identity.matches(snapshot, self.project, self.root):
            raise CGRRefused("graph generation does not match the admitted snapshot")
        return StdioServer(self.python, self.state, self.project, timeout=timeout)


class FakeServer:
    """Deterministic stand-in used by the offline tests; records every call."""

    def __init__(self, answers=None):
        self.answers = answers or {}
        self.calls = []

    def call(self, tool, arguments):
        if tool not in TOOLS:
            raise CGRRefused(f"{tool} is not on the allowlist")
        for key in arguments:
            if key in FORBIDDEN_ARGUMENTS:
                raise CGRRefused(f"{tool} may not take {key}")
        self.calls.append((tool, dict(arguments)))
        answer = self.answers.get((tool, arguments.get("target") or arguments.get("qualified_name")))
        return answer if answer is not None else {}

    def close(self):
        pass
