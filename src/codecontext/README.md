# codecontext

A deterministic, model-free first-turn context map for any repository. It tells an
agent where to start before its first search: a short packet of the definitions,
callers, routes and tests that a task actually touches, each excerpt tied to a file
at a pinned revision.

No generative model, no embedding model, no vector service, no network call. The
same scope and request always produce the same bytes.

Runtime dependencies: the Python standard library and the `git` binary. Nothing else.

## What it answers, and what it does not

The map is good at what you name and bad at what you describe.

Ask where a symbol is defined, who calls it, what tests reach it, or where a term
appears, and the packet usually starts you in the right file. Ask a sentence about
behaviour with no symbol in it, the kind of question you would put to a colleague
("where does a worker take over a task another worker has queued?"), and it does not
reliably get you there: on the behaviour family of our own suite it resolved one of
twenty implementation sites across ten behaviour requests, against zero for plain
search on the same requests. That is a narrow advantage, not a working feature.

Three designs were measured for that family and none paid for itself: generating
candidate terms from the request, weighting rare words with a check on name
components, and a separate ranking profile for requests that name no symbol. The
first two moved no case. The third found one real answer and cost more than it gave,
pushing the right file lower on five of ten cases and losing a test-location on guava,
net zero. None of the three ships.

So use the map to start a search, not to end one. For a question about behaviour,
phrase it around the words the code itself uses, or pin the path with `--path`.

## Install

```sh
pip install codecontext-map            # stdlib + git only
pip install "codecontext-map[tokens]"  # + tiktoken==0.12.0 for model-token budgets
pip install "codecontext-map[graph]"   # + code-graph-rag[treesitter-full]==0.7.294
pip install "codecontext-map[all]"
```

## Use it in another repository

```sh
cd /srv/acme
git rev-parse HEAD > /tmp/sha

# 1. decide the scope: one repository-relative path per line
git ls-tree -r --name-only "$(cat /tmp/sha)" -- src services tests > /tmp/scope.txt

# 2. index it once (immutable, keyed by the scope and revision)
codecontext index --repo . --rev "$(cat /tmp/sha)" --scope /tmp/scope.txt --repository acme/api

# 3. build a map for a task
codecontext map --repo . --rev "$(cat /tmp/sha)" --scope /tmp/scope.txt \
  --repository acme/api --request "add a 14-day reporting window to Metrics" --budget 600
```

Output is the packet on stdout, ready to put in front of a model:

```text
acme/api@<sha>
definition src/reports.ts:14 export function buildRange(days: number) {
caller src/ui/metrics.js:31 const series = await api.reportingWindow(days);
test tests/metrics.test.js:10 assert.equal(rangeButton.dataset.selected, "Last 14 days");
```

`--json` adds the citations, the token count, the unit and the fallbacks. An empty
packet means nothing cleared the evidence floor; the tool never pads.

## Serve it to an agent over MCP

```sh
codecontext-mcp --repo . --rev "$(cat /tmp/sha)" --scope /tmp/scope.txt --repository acme/api
```

Private, read-only, newline-delimited JSON-RPC over stdio. The scope is fixed when
the process starts, and no tool accepts a repository root, a path, a raw query or a
credential.

| Tool | Arguments | Returns |
|---|---|---|
| `scope_info` | none | repository, revision, file count, budget, unit, graph state |
| `context_map` | `request`, optional `budget_tokens`, `symbols`, `phrases` | packet, citations, tokens, truncation, fallbacks |
| `definition` | `symbol` | definition locations |
| `callers` | `symbol` | direct callers |
| `callees` | `symbol` | direct callees |
| `tests_reaching` | `symbol` | tests that reference it |
| `files` | optional `prefix` | the scoped files |

## What degrades without each extra

| Without | Still works | Degrades |
|---|---|---|
| `[tokens]` | everything | budgets are counted in UTF-8 bytes and reported as `utf8_bytes`; no vocabulary is downloaded, ever |
| `[graph]` | everything | non-Python relationships come from the native index only (files and lexical lines); `scope_info` reports the graph as unavailable and why |
| `git` | nothing | the scope cannot be read; there is no fallback to a working tree, by design |

## Library

```python
from codecontext import Scope, Source, build_index, build_map
scope = Scope("acme/api", sha, ("src/app.ts", "services/handler.py"))
source = Source(scope, root="/srv/acme")
index = build_index(source, "/var/cache/codecontext/api.sqlite")
packet = build_map("add a 14-day reporting window", source, budget=600, index=index)
```

The integration contract, including the output shape and the limits, is in
`contract.md`.

## Built and proven outside Flywheel

The wheel is built from this tree with `uv build`, installed into an empty venv
with `--no-deps`, and run against `pallets/click` at a pinned commit (119 scoped
files) with every socket operation refused by an audit hook in that venv:

```sh
uv build                                        # dist/codecontext_map-0.1.0-py3-none-any.whl
uv venv /tmp/clean-venv --python 3.12
uv pip install --python /tmp/clean-venv/bin/python --no-deps \
  dist/codecontext_map-0.1.0-py3-none-any.whl
/tmp/clean-venv/bin/codecontext index --repo . --rev "$SHA" --scope scope.txt
/tmp/clean-venv/bin/codecontext map   --repo . --rev "$SHA" --scope scope.txt \
  --request "how does a command decide whether to prompt the user for input" --budget 600
```

Measured there: index 720 ms for 119 files, one map 404 ms, one six-message MCP
session 393 ms. The installed tree has no third-party package beside `codecontext`
itself, and `scope_info` reports `"graph": "unavailable: no graph interpreter
configured"` and `"unit": "utf8_bytes"`, which is what both extras being absent
should look like.
