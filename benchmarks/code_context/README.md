# Code context without a model

An offline first-turn context generator for Flywheel, and the comparison that
measures it. No generative model, no embedding model, no vector service and no
provider credential is used for indexing, ranking, summarising or serving
context. The existing coding model and its configuration are untouched.

The generator, the graph adapter and the token counter now live in the standalone
`codecontext` package at the repository root, with a CLI, an MCP server and an
integration contract (`codecontext/contract.md`). This directory keeps the
comparison: fixtures, the 25 Flywheel cases, the baselines that are Flywheel's own
packet, and the scoring.

`real_repo.py` runs a second, 25-case suite against a repository that is not
Flywheel (mcp-use, 382 scoped files, Python and TypeScript) using only the
standalone package; `scorecard-mcpuse.md` holds that result.

## What is here

| Module | Role |
|---|---|
| `generator.py` | The combined arm: starting points from literal text, the Flywheel SQLite index and (optionally) the graph; narrow expansion through native Python wiring; deterministic rank; verification against the admitted snapshot; packing under a token budget. |
| `baselines.py` | The three comparison arms: `literal` (grep, then read the block), `map_sqlite` (the existing map plus FTS5 packet, unchanged), `cgr` (the pinned graph alone). |
| `cgr.py` | The isolated adapter: seven allowlisted tools, project scope set by the adapter, caller-supplied roots refused, reads refused unless the graph was built from the exact admitted revision. |
| `index_worker.py` | Builds one private graph with the embedded SQLite backend, embeddings off, isolated home and state. |
| `corpora.py` | Two fixture repositories (TypeScript/JavaScript calling into Python, a duplicate route in a second service) and this repository at a pinned commit. |
| `cases.py` | The 25 hand-labelled cases, tier 1 to tier 5, with anchors that fail loudly if the code moves. |
| `evaluate.py` | Runs the arms per case, scores recall against the labels, and writes the scorecard. |
| `tokens.py` | `o200k_base` when the pinned vocabulary is cached, UTF-8 bytes otherwise; the unit is recorded on every measurement. |

## Reproduce

```sh
# token counts, with the graph arm (needs code-graph-rag==0.7.294 and tiktoken==0.12.0)
FLYWHEEL_CGR_PYTHON=/path/to/venv/bin/python \
  python -m benchmarks.code_context run --out /tmp/cc --cgr-python /path/to/venv/bin/python

# the same suite in UTF-8 bytes, with no graph and no tokenizer
python -m benchmarks.code_context run --out /tmp/cc-bytes --bytes

# the tuning sweep the plan asks for: 300, 600 and 1200 tokens
python -m benchmarks.code_context run --out /tmp/cc-300 --budget-scale 0.5 --cgr-python "$PY"
```

Each run writes `results.json`, `scorecard.md` and one packet per case and arm
under `packets/`. The suite is deterministic: the same inputs produce the same
packet bytes, and the tests assert it.

The offline acceptance suite needs neither CGR nor a tokenizer:

```sh
python tests/code_context.py -v
```

## What the comparison found

`scorecard-v1.md` holds every case. At 600 tokens:

| Arm | Recall of labelled locations | Mean tokens per case | Tokens per location found |
|---|---|---|---|
| literal search | 0.521 | 561 | 561 |
| map + SQLite (existing) | 0.417 | 621 | 776 |
| CGR alone | 0.200 | 139 | 355 |
| combined generator | 0.792 | 594 | 391 |

The same ordering holds at 300 and at 1200 tokens. The generator's advantage is
largest on Python wiring (`c05`: dispatch, parameter binding and the default
callback, 4 of 4 at 590 tokens against 0 of 4 for every baseline) and on
cross-language route questions.

## Where it does not help

- Plain search wins on `c06`, `c10`, `c11`, `c17`, `c20`, `c21`, `c22` and
  `c25` at 600 tokens: a distinctive phrase, a config key, a revoked path or a
  duplicate route needs no map at all.
- `c04`, the acceptance case for a 14-day reporting window, reaches 1 of 4
  labelled locations at 300, 600 and 1200 tokens, against 1, 1 and 2 for plain
  search. Four scattered roles across two languages do not fit the budget, and
  the rank prefers wiring and route evidence over the selector and the test.
- CGR alone never exceeds 0.20 recall and never spends its budget; its free-text
  slice picks one definition and stops.
- The existing map packet spends most of a 600-token budget on `AGENTS.md`, and
  still injects it for a request that matches nothing (`c18`).
- Fixture recall is not production cost. Nothing here measures tokens per
  verified fix on a real task; that is milestone 4 and it is unmeasured.

## Known gaps

- `cgr` indexes with the embedded SQLite backend only. One upstream cleanup
  statement chains eight one-hop expansions and the embedded engine cannot nest
  them, which marks the sync as failed and blocks every read. `index_worker.py`
  lowers that depth to two, which upstream's own comment calls the realistic
  case, and changes nothing else. This must be revisited on a CGR upgrade.
- The graph arm covers only the first repository of a multi-repository case.
- Nothing is wired into `RepositoryTools`, the broker or the Hermes runner; the
  operator modes `off`, `shadow` and `on` are milestone 4.
- Hermes is unchanged, as the plan requires until this comparison passes review.

## Rollback

Nothing to roll back: no existing module, profile or default changed. Deleting
`benchmarks/code_context/`, `tests/code_context.py` and this file restores the
previous tree exactly.
