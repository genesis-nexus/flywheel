# Repository context implementation

Feature branch `feature/repository-context-benchmark` starts at `92e8bb4188d06b38240f397b3fdd32bdd7fbb8ed` on `integration/repository-builds`. [GitHub task tracker](https://github.com/genesis-nexus/flywheel/issues/19) · [Benchmark design and acceptance criteria](benchmark.md)

**Latest checkpoint.** [RC05 adaptive tools and operator pilot pickup](handoffs/RC05.md) includes a reproducible two-arm rehearsal and the live receipt contract. The [RC04 scorecard](handoffs/RC04.md) records the four-mode offline measurements. [RC03](handoffs/RC03.md), [RC02](handoffs/RC02.md) and [RC01](handoffs/RC01.md) record native parity, scope and extraction, and reference accounting.

| Task | Scope | Dependency |
| --- | --- | --- |
| [RC01 · Reference metering](https://github.com/genesis-nexus/flywheel/issues/20) | Exact request bytes, independent fixture verification, durable usage/outcome files, reference score | Foundation |
| [RC02 · Map and SQLite](https://github.com/genesis-nexus/flywheel/issues/21) | Bounded text reads, canonical symbol/edge export, immutable SQLite generation and citation rendering | RC01 |
| [RC03 · Embedded HelixDB](https://github.com/genesis-nexus/flywheel/issues/22) | Embedded package qualification, same export, immutable generations, parity and recovery | RC02 export contract |
| [RC04 · Paired benchmark](https://github.com/genesis-nexus/flywheel/issues/23) | Cold/warm timings, evidence quality and paired four-mode scorecards | RC01 accounting, RC02/03 for four-arm results |
| [RC05 · Operator pilot](https://github.com/genesis-nexus/flywheel/issues/24) | Production broker instrumentation, actual usage and capped campaign | RC04, designated provider and allowance |

## Run the reference benchmark

From the repository root with Python 3.9+ and Git, choose a fresh output directory. One process owns that directory.

```sh
python -m benchmarks.repository_context fixture /tmp/flywheel-context-run-01
python -m benchmarks.repository_context score /tmp/flywheel-context-run-01
python tests/repository_context_benchmark.py -v
python -m benchmarks.repository_context fixture /tmp/flywheel-context-b --mode B
python -m benchmarks.repository_context fixture /tmp/flywheel-context-c --mode C
python tests/repository_context_retrieval.py -v
```

The CLI builds the existing CAL-7 fixture, finds production source with Git text search at its frozen base SHA, sends the serialized request to the recording provider and grades each returned patch in a fresh fixture worktree. The verifier applies the regression file outside the model context. A known fix, an unsuccessful first attempt followed by a fix, and a permanently unsuccessful trial exercise the accounting.

The manifest pins the task, revision, arm and usage source. `usage.jsonl` records a durable intent before each physical send, then a receipt with the provider response identity and normalized counts. `outcomes.jsonl` records one terminal outcome per trial. A lost send stays unknown. To reconcile, append a matching receipt under its original request ID and rescore. Replay is idempotent and conflicting identities or counts fail scoring. Missing usage or unfinished trials suppress normalized totals. Cached input is a subset of input. Each fixture request reports the same synthetic counts. Timing covers the local fixture and its verification.

The production provider is operator-owned. Integrate `benchmarks.repository_context.meter.metered_send` around a single non-retrying transport operation at that upstream boundary, with retries above the wrapper. Its reference normalizer accepts non-streaming Chat Completions usage. Keep real and synthetic trials in distinct campaigns. The run harness is intentionally limited to the trusted CAL-7 fixture; future operator runs use Flywheel’s existing isolated validator.

## Agent handoff

Use the tracker for current task state and a task issue for the last verified commit. To claim a task, record the agent/session, starting SHA and owned paths on its issue and create a topic branch from the indicated checkpoint. Resuming an existing claim uses its published topic branch. Open follow-up changes against the feature branch.

At every checkpoint commit the working code and tests, then record the commit permalink, exact test commands and results, output provenance, pending work and the first next action. A different agent can reproduce the handoff using just the repository and issue. Keep paid runs and credentials outside the offline checkpoint.
