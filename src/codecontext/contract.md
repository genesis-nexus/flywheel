# Integration contract

`codecontext` gives an agent a short, task-specific map of where to start in a
repository, before its first search. It is a library, a CLI and an MCP server.
No generative model, embedding model, vector service or network call is involved
in indexing, ranking, summarising or serving, and the same inputs always produce
the same bytes.

## The four inputs

Every call needs exactly these, and nothing is guessed from the environment:

| Input | Type | Meaning |
|---|---|---|
| scope | `Scope(repository, revision, paths)` | What may be read. `revision` is a full 40-character commit SHA; `paths` is the explicit list of repository-relative files. |
| repository root | `Source(scope, root=...)` | Where the git checkout is. Must contain `.git`. |
| budget | `int` | Ceiling for the whole delivered packet, counted in model tokens when a tokenizer is supplied and in UTF-8 bytes otherwise. |
| request | `str` | The task in the caller's own words, plus optional explicit `symbols`, `phrases` and `paths`. |

A path outside `paths` raises `PermissionError` on read. An index or graph built
from a different revision is refused, never served: the packet names the revision
it was built from and the caller sees `stale_index` in `fallbacks`.

## The output

```json
{"packet": "acme/api@<sha>\ndefinition src/reports.ts:14 export function buildRange(...)\n...",
 "entries": [{"path": "...", "start": 14, "end": 17, "role": "definition", "reason": "..."}],
 "tokens": 587, "unit": "o200k_base_tokens", "truncated": false, "fallbacks": [], "packet_sha256": "..."}
```

`packet` is the text to put in front of the model, unchanged. `entries` is the
same evidence as data, for logging or for a caller that wants to render it its
own way. Provenance appears once per repository, then one line per excerpt with
the matching line first. An empty `packet` means the tool found nothing worth
delivering; it never pads.

## Library

```python
from codecontext import Scope, Source, build_index, build_map, counter
scope = Scope("acme/api", sha, ("src/app.ts", "services/handler.py"))
source = Source(scope, root="/srv/acme")
index = build_index(source, "/var/cache/codecontext/api.sqlite")
count, unit = counter("~/.cache/flywheel-tokenizer")
packet = build_map("add a 14-day reporting window", source, budget=600,
                   count_tokens=count, index=index)
```

`index` is optional: without it the generator uses literal evidence only. The
graph adapter is optional and additive.

## CLI

```sh
codecontext scope --repo /srv/acme --rev <sha> --all            # what a full scope would be
codecontext index --repo /srv/acme --rev <sha> --scope paths.txt
codecontext map   --repo /srv/acme --rev <sha> --scope paths.txt --request "..."
codecontext serve --repo /srv/acme --rev <sha> --scope paths.txt   # MCP over stdio
```

`--scope` is a file with one repository-relative path per line, or repeated
`--path`. Without one, `map` and `serve` refuse to guess.

## MCP server

Private, read-only, newline-delimited JSON-RPC over stdio. The scope is fixed when
the process starts; no tool accepts a repository root, a path, a query or a
provider credential.

| Tool | Arguments | Returns |
|---|---|---|
| `scope_info` | none | repository, revision, file count, budget, unit, graph state |
| `context_map` | `request`, optional `budget_tokens`, `symbols`, `phrases` | the packet, citations, tokens, truncation, fallbacks |
| `definition` | `symbol` | definition locations |
| `callers` | `symbol` | direct callers |
| `callees` | `symbol` | direct callees |
| `tests_reaching` | `symbol` | test locations that reference it |
| `files` | optional `prefix` | the scoped files |

There is deliberately no tool that needs a model (`ask_agent`, `query_code_graph`),
none that runs a raw query, and none that writes.

## Optional graph

Point `--graph-python` at an interpreter holding `code-graph-rag==0.7.294` and the
adapter builds one private graph for the same scope, with embeddings off and no
credentials, then exposes seven allowlisted tools. A missing, failed or stale graph
degrades to text and reports why; it never blocks the map.

## Limits

- Python relationships come from the native `ast` index. Other languages contribute
  files and lexical lines, plus whatever the graph resolves.
- The scope is a flat list of files, not a directory pattern. The caller decides.
- One repository per call today; a multi-repository scope is not implemented.
