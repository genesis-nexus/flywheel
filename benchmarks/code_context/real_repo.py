"""The same comparison on a repository that is not Flywheel.

Twenty-five hand-labelled cases over mcp-use, a real mixed Python and TypeScript
project, served entirely through the standalone `codecontext` package. Flywheel's
own map packet does not apply here and is reported as not run.

    python -m benchmarks.code_context.real_repo --repo /tmp/mcpuse --rev <sha> \
        --scope /tmp/scope.txt --out /tmp/real [--cgr-python ...]
"""
import argparse
import json
from pathlib import Path
import sys

from codecontext import Scope, Source, build_index, counter as token_counter
from codecontext import generator, graph as graph_module
from codecontext.scope import canonical
from . import baselines
from .cases import Case, Label
from .evaluate import score

REPO = "mcp-use/mcp-use"
PYDIR = "libraries/python/mcp_use"
TS = "libraries/typescript/packages"
CLIENT = f"{PYDIR}/client"
TESTS = "libraries/python/tests"

CASES_REAL = (
    Case("r01", "Explicit symbol, real repository", 1, ("real",), "StdioConnector",
         labels=(Label("real", f"{CLIENT}/connectors/stdio.py", "class StdioConnector(BaseConnector):", "definition"),),
         symbols=("StdioConnector",), tags=("symbol",)),
    Case("r02", "Explicit path and line", 1, ("real",), f"{CLIENT}/session.py:96",
         labels=(Label("real", f"{CLIENT}/session.py", "async def call_tool(", "definition"),),
         paths=(f"{CLIENT}/session.py",), tags=("path",)),
    Case("r03", "Quoted phrase from a docstring", 1, ("real",), 'Where does "Initialize the MCP session" happen?',
         labels=(Label("real", f"{CLIENT}/connectors/stdio.py", "Initialize the MCP session for stdio servers", "definition"),),
         phrases=("Initialize the MCP session",), tags=("phrase",)),
    Case("r04", "Natural language: where a stdio subprocess starts", 2, ("real",),
         "Where is a stdio MCP server's subprocess actually launched?",
         labels=(Label("real", f"{PYDIR}/client/task_managers/stdio.py", "class StdioConnectionManager", "definition"),
                 Label("real", f"{CLIENT}/connectors/stdio.py", "async def connect(self) -> None:", "connector")),
         tags=("natural-language", "multi-hop")),
    Case("r05", "Natural language: loading a config file", 2, ("real",),
         "How does the client load its config file?",
         labels=(Label("real", f"{TS}/client/src/core/node.ts", "export function loadConfigFile(", "definition"),),
         tags=("natural-language", "cross-language")),
    Case("r06", "Natural language: roots advertised to the server", 2, ("real",),
         "Where does the client advertise its roots to the server?",
         labels=(Label("real", f"{CLIENT}/connectors/base.py", "def get_roots(self) -> list[Root]:", "definition"),),
         tags=("natural-language",)),
    Case("r07", "Natural language: automatic OAuth provisioning", 2, ("real",),
         "What decides whether OAuth is provisioned automatically?",
         labels=(Label("real", f"{TS}/client/src/core/config.ts", "export function shouldAutoProvisionOAuth(", "definition"),),
         tags=("natural-language", "cross-language")),
    Case("r08", "Explicit path into the TypeScript client", 2, ("real",),
         f"{TS}/client/src/core/session.ts",
         labels=(Label("real", f"{TS}/client/src/core/session.ts", "export class MCPConnection {", "definition"),
                 Label("real", f"{TS}/client/src/core/session.ts", "async callTool(", "method")),
         paths=(f"{TS}/client/src/core/session.ts",), tags=("path", "cross-language")),
    Case("r09", "Explicit path into the Python connector base", 2, ("real",),
         f"{CLIENT}/connectors/base.py",
         labels=(Label("real", f"{CLIENT}/connectors/base.py", "class BaseConnector(ABC):", "definition"),),
         paths=(f"{CLIENT}/connectors/base.py",), tags=("path",)),
    Case("r10", "TypeScript call into a tool invocation", 4, ("real",),
         "Which TypeScript method sends a tool call to the server?",
         labels=(Label("real", f"{TS}/client/src/core/session.ts", "async callTool(", "definition"),),
         tags=("cross-language",)),
    Case("r11", "A symbol name that exists on both sides", 3, ("real",), "ConnectionManager",
         labels=(Label("real", f"{PYDIR}/client/task_managers/base.py", "class ConnectionManager", "definition"),),
         symbols=("ConnectionManager",), tags=("ambiguity", "symbol")),
    Case("r12", "Telemetry event name", 3, ("real",), "usemcp_connection",
         labels=(Label("real", f"{TS}/client/src/telemetry/telemetry.ts", '"usemcp_connection"', "telemetry"),),
         phrases=("usemcp_connection",), tags=("phrase", "cross-language")),
    Case("r13", "Adding a connector: where it is registered", 5, ("real",),
         "Adding a new connector type: where is a connector constructed from config?",
         labels=(Label("real", f"{TS}/client/src/core/config.ts", "export function createConnectorFromConfig(", "factory"),
                 Label("real", f"{CLIENT}/connectors/base.py", "class BaseConnector(ABC):", "base")),
         tags=("multi-hop", "cross-language")),
    Case("r14", "A tool call's path through the client", 5, ("real",),
         "How does a tool call travel from the client API to the transport?",
         labels=(Label("real", f"{CLIENT}/session.py", "async def call_tool(", "api"),
                 Label("real", f"{CLIENT}/connectors/stdio.py", "class StdioConnector(BaseConnector):", "transport")),
         tags=("multi-hop",)),
    Case("r15", "Negative: nothing here runs Kubernetes", 3, ("real",),
         "Where is the Kubernetes operator reconcile loop?",
         tags=("negative",)),
    Case("r16", "Negative: a symbol from another project", 3, ("real",), "GraphRAG",
         symbols=("GraphRAG",), tags=("negative", "symbol")),
    Case("r17", "A test that exercises the stdio connector", 2, ("real",),
         "Which test constructs a StdioConnector?",
         labels=(Label("real", f"{TESTS}/unit/test_client_capabilities.py", "connector = StdioConnector()", "test"),),
         tags=("natural-language", "test")),
    Case("r18", "A test that covers client capabilities", 2, ("real",),
         "Which test asserts the client advertises its capabilities?",
         labels=(Label("real", f"{TESTS}/unit/test_client_capabilities.py", "from mcp_use.client.connectors.stdio import StdioConnector", "import"),
                 Label("real", f"{TESTS}/unit/test_client_capabilities.py", "connector = StdioConnector()", "test")),
         tags=("natural-language", "test")),
    Case("r19", "Disconnect on both sides", 4, ("real",),
         "Where is a session disconnected in Python and in TypeScript?",
         labels=(Label("real", f"{CLIENT}/session.py", "async def disconnect(self) -> None:", "definition"),
                 Label("real", f"{TS}/client/src/core/session.ts", "async disconnect(): Promise<void> {", "definition")),
         tags=("cross-language", "multi-hop")),
    Case("r20", "The deprecation shim", 3, ("real",),
         "Where is the deprecated StdioConnectionManager shim kept?",
         labels=(Label("real", f"{PYDIR}/task_managers/stdio.py", "class StdioConnectionManager(_StdioConnectionManager): ...", "shim"),),
         tags=("natural-language",)),
    Case("r21", "Client info string", 4, ("real",),
         "What builds the client info the server sees?",
         labels=(Label("real", f"{CLIENT}/connectors/base.py", "def client_info(self) -> Implementation:", "definition"),
                 Label("real", f"{TS}/client/src/core/config.ts", "export function normalizeClientInfo(input: unknown): ClientInfo {", "definition")),
         tags=("cross-language", "multi-hop")),
    Case("r22", "Wrong file named in the task", 4, ("real",),
         "In libraries/python/mcp_use/client/session.py, where is the OAuth provisioning decided?",
         labels=(Label("real", f"{TS}/client/src/core/config.ts", "export function shouldAutoProvisionOAuth(", "definition"),),
         paths=(f"{CLIENT}/session.py",), tags=("adversarial", "wrong-file")),
    Case("r23", "A phrase that appears in many places", 4, ("real",), "MCP session",
         labels=(Label("real", f"{CLIENT}/connectors/stdio.py", "Initialize the MCP session for stdio servers", "definition"),),
         phrases=("MCP session",), tags=("adversarial", "common-phrase")),
    Case("r24", "Symbol spelled differently in each language", 4, ("real",), "call_tool",
         labels=(Label("real", f"{CLIENT}/session.py", "async def call_tool(", "definition"),),
         symbols=("call_tool",), tags=("adversarial", "cross-language")),
    Case("r25", "Two connects: which one launches the process", 5, ("real",),
         "Which connect actually launches the process, the base one or the stdio one?",
         labels=(Label("real", f"{CLIENT}/connectors/stdio.py", "async def connect(self) -> None:", "definition"),
                 Label("real", f"{CLIENT}/connectors/base.py", "async def connect(self) -> None:", "base")),
         tags=("multi-hop", "ambiguity")),
)


def resolve(cases_list, source):
    resolved = []
    for case in cases_list:
        labels = []
        for label in case.labels:
            if label.path not in source.files:
                raise ValueError(f"{case.id}: {label.path} is outside the scope")
            hits = [n for n, text in enumerate(source.lines(label.path), 1) if label.anchor in text]
            if not hits:
                raise ValueError(f"{case.id}: anchor not found in {label.path}: {label.anchor!r}")
            labels.append(dict(corpus="real", path=label.path, line=hits[0], role=label.role,
                               anchor=label.anchor))
        resolved.append((case, labels))
    return resolved


def run(repo, revision, scope_path, out, *, cgr_python=None, token_cache=None, budget=600):
    paths = [line.strip() for line in Path(scope_path).read_text(encoding="utf-8").splitlines()
             if line.strip() and not line.startswith("#")]
    scope = Scope(REPO, revision, tuple(paths), root=str(Path(repo).resolve()))
    source = Source(scope)
    state = Path(out) / "state"
    state.mkdir(parents=True, exist_ok=True)
    index = build_index(source, state / (scope.key + ".sqlite"))
    count, unit = token_counter(token_cache)
    server = None
    graph_error = None
    if cgr_python:
        adapter = graph_module.CGRAdapter(cgr_python, state / "graph", "mcpuse")
        try:
            server = adapter.open(source, adapter.build(source))
        except (graph_module.CGRUnavailable, graph_module.CGRRefused) as error:
            graph_error = str(error)[:300]
    rows, summary = [], {}
    try:
        for case, labels in resolve(CASES_REAL, source):
            local = dict(budget=budget)
            literal = baselines.literal({"real": source}, case.request, budget=local["budget"],
                                        count_tokens=count)
            combined = generator.build(case.request, {"real": source}, budget=local["budget"],
                                       count_tokens=count, index_paths={"real": index}, server=server,
                                       symbols=case.symbols, phrases=case.phrases, paths=case.paths)
            cgr_arm = baselines.cgr({"real": source}, case.request, server=server, symbols=case.symbols,
                                    budget=local["budget"], count_tokens=count)
            arms = {"literal": score(literal, labels), "codecontext": score(combined, labels),
                    "cgr": score(cgr_arm, labels),
                    "flywheel_map": dict(status="not_run", tokens=0, found=0, expected=len(labels),
                                         recall=None, negative_ok=False, blocks=0, irrelevant=0,
                                         truncated=False, leaks=[], echoed=[], fallbacks=[])}
            rows.append(dict(id=case.id, title=case.title, tier=case.tier, tags=list(case.tags),
                             request=case.request, labels=labels, arms=arms, unit=unit))
    finally:
        if server is not None:
            server.close()
    for arm in ("literal", "codecontext", "cgr"):
        usable = [r["arms"][arm] for r in rows if r["arms"][arm]["status"] in ("ok", "disabled")]
        found = sum(a["found"] for a in usable)
        expected = sum(a["expected"] for a in usable)
        tokens = sum(a["tokens"] for a in usable)
        summary[arm] = dict(cases=len(usable), found=found, expected=expected,
                            recall=round(found / expected, 3) if expected else None,
                            total_tokens=tokens,
                            mean_tokens=round(tokens / len(usable), 1) if usable else None,
                            tokens_per_found=round(tokens / found, 1) if found else None,
                            negative_ok=sum(a["negative_ok"] for a in usable if a["expected"] == 0))
    out = Path(out)
    (out / "results.json").write_text(json.dumps({"unit": unit, "repository": REPO,
                                                  "revision": revision, "cases": rows,
                                                  "summary": summary}, indent=2, sort_keys=True) + "\n",
                                      encoding="utf-8")
    lines = ["# codecontext on mcp-use (not Flywheel)", "",
             f"`{REPO}@{revision}`, {len(source.files)} scoped files, budget {budget} `{unit}` per case.", "",
             "| Case | Tier | Tags | Labels | literal | codecontext | CGR |",
             "|---|---|---|---|---|---|---|"]
    for row in rows:
        def cell(arm):
            a = row["arms"][arm]
            if a["status"] == "not_run":
                return "not run"
            if a["expected"] == 0:
                return f"{a['tokens']} / {'empty' if a['negative_ok'] else 'noise'}"
            return f"{a['tokens']} / {a['found']}÷{a['expected']}"
        lines.append(f"| {row['id']} | {row['tier']} | {', '.join(row['tags'])} | {len(row['labels'])} | "
                     f"{cell('literal')} | {cell('codecontext')} | {cell('cgr')} |")
    (out / "scorecard.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"cases": len(rows), "summary": summary, "graph_error": graph_error}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--rev", required=True)
    parser.add_argument("--scope", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cgr-python", default=None)
    parser.add_argument("--tokenizer-cache", type=Path, default=Path.home() / ".cache/codecontext-tokenizer")
    parser.add_argument("--budget", type=int, default=600)
    args = parser.parse_args(argv)
    result = run(args.repo, args.rev, args.scope, args.out, cgr_python=args.cgr_python,
                 token_cache=args.tokenizer_cache, budget=args.budget)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
