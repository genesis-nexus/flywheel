# Flywheel graph implementation and benchmark plan

**Decision to make**
Should Flywheel ship its existing source retrieval, a lightweight Markdown map, a SQLite code graph, or an embedded HelixDB code graph? Choose the simplest option that delivers correct work at the required token cost and latency. The implementation point is the private model broker on `integration/repository-builds`, reviewed at `92e8bb4`. This plan specifies an experiment. It contains no measured database advantage or token savings.

## 1. Freeze the four comparisons

| Mode | How it finds source | Comparison it enables |
| --- | --- | --- |
| A · Current broker, no graph | Preserve the current operator broker’s source discovery, ordinary reads, and prompt assembly. Disable experimental context and both databases. Instrument what actually reaches the model. | The value of each proposed change over doing nothing. |
| B · Map and text search, no database | Add one short reviewed repository map, bounded exact text search, and Git line-range reads. Use no persistent index. | How much a map and better excerpt selection buy on their own. |
| C · SQLite graph | Give the broker B’s map and reads, plus a local SQLite index of files, symbols, references and typed edges. Use indexed edges for traversal and FTS5 for lexical lookup. | Incremental benefit of a graph over B, and total benefit over A. |
| D · Embedded HelixDB graph | Consume exactly C’s extracted records. Use the same graph operations, candidates, ranking rules, tie-break and rendering in the parity run. | Cost of serving equivalent results with HelixDB versus SQLite, plus total benefit over A. |

A complete checkout crosses the private broker socket. That does not tell us how much source an operator sends to a model. If an instrumentable deployment is unavailable, implement and label an ordinary unindexed file-search/read **reference baseline**. Report results against that baseline explicitly and leave the production savings figure open. [Broker request](https://github.com/genesis-nexus/flywheel/blob/92e8bb4188d06b38240f397b3fdd32bdd7fbb8ed/runtime/native-build/broker.py#L47-L63)

B, C and D share a **2,000-token maximum** for the initial repo map and retrieved excerpts. Return only useful material. All arms retain equivalent access to ordinary source reads and the same whole-task spend, attempt and time ceilings. Preserve A’s actual packaging so A measures the net product change. B controls for the smaller initial packet. For backend parity, use a shared tokenizer/scorer and stable source-ID ordering, check complete candidate sets and packet hashes on fixtures, and label any intentional difference. Test engine-native ranking or Helix vector search later as a separately named variant. Include embedding generation, storage and query costs in that variant.

## 2. Land the work in four reviewable changes

| Order | Deliverable | Acceptance before proceeding |
| --- | --- | --- |
| 1 · Meter the current broker | In the operator’s upstream model adapter, log one event per actual model request. Add a benchmark harness and recording-provider fixture alongside `tests/build_pilot.py`. Produce one JSONL usage log and one task-outcome row per trial. | An offline test covers a first pass, a failed attempt followed by success, a duplicated receipt, and missing provider usage. Counts reconcile to the fixture. A control run with instrumentation produces the same prompt bytes. |
| 2 · Add the map, extractor and SQLite | Add a broker-side context module. Read admitted Git blobs and export deterministic file/symbol records and typed links with path, line range, extractor version and evidence. Implement B and C over the same read interface. Start with definitions, imports, direct calls and default callback bindings. | Recover the callback behind `Supervisor.work` and its source spans. Distinguish an injected default from an unconditional call. A stale snapshot and a foreign owner cannot return excerpts. |
| 3 · Add embedded HelixDB | Load the same export into an on-disk generation using one writer. Open a verified generation read-only in the broker. Pin and smoke-test a compatible SDK/native-runtime pair in the target runner image. | Import, close, reopen, query, and compare results with C. Test concurrent readers, a superseded generation and interrupted indexing. If the Helix runtime is unavailable, mark D unavailable and keep its measurements blank. |
| 4 · Evaluate and roll out | Add a paired benchmark runner, a versioned task manifest and a scorecard. Run offline correctness and timing checks in CI. Run the model-backed comparison on the designated broker. Enable the winner for one opted-in profile. | Record the benchmark manifest, results, fallback rate and decision. Monitor the same quality, latency and token measures during the pilot. A profile switch restores A or B. |

Build indexes outside the broker’s current 15-second socket read timeout. Key generations by access scope, repository, SHA and extractor/policy version. Fetch final excerpts from the admitted commit and attach source citations. On a missing graph, use bounded text search on that commit and record the fallback against the assigned arm. Include update, eviction and rebuild costs. Preserve the hub’s existing validation, approval and spending decisions. [Native worker](https://github.com/genesis-nexus/flywheel/blob/92e8bb4188d06b38240f397b3fdd32bdd7fbb8ed/runtime/native-build/supervisor.py#L179-L215) · [Embedded database](https://docs.helix-db.com/database/helix-db/start-here/local-development/embedded-database) · [SQLite FTS5](https://sqlite.org/fts5.html)

## 3. Run two benchmarks

**Engine and retrieval, offline.** Freeze the corpus, extracted facts, machine, CPU/memory limits and query list. Include small and larger admitted snapshots and record file, symbol and edge counts. Replay named operations such as symbol lookup, reverse caller lookup, two-hop impact analysis and relevant-test discovery. For A and B, measure time to answer the equivalent source question using their normal retrieval path.

Measure full index build from an empty directory, one-commit refresh, reopen-to-first-result, warm lookup p50/p95, peak resident memory and on-disk bytes. Report isolated lookups and four concurrent readers separately. A starting protocol is five independent cold runs and at least 100 timed warm queries per workload and concurrency level, with shuffled order and a warm-up. Document OS cache state. A reopened process can still benefit from the OS file cache. Report both ready-index lookup times and first-use time including preparation.

For each query, score the share of expected source spans or tests returned in the top five, whether at least one correct hit is present, and whether citations resolve at the right SHA. Hide the answer key from every index. Record fallback and timeout rates. If C and D produce identical model packets, the direct comparison tests latency, footprint and index maintenance. Those packet bytes alone produce identical input token counts for the same tokenizer.

**Agent outcomes, end to end.** Begin with a small development set including the CAL-7 weekend fix, the default broker callback, the lost-receipt retry test and a UI-to-backend trace. Freeze a separate held-out suite before tuning. A proposed first scored round is **24 tasks × 4 modes × 3 repetitions = 288 task trials**, before any authorized retries. Balance easy lookups, indirect or cross-file traces, impact/test selection and executable fixes. Use tasks with independently checkable answers. An initial eight-task, one-repetition run across all modes costs 32 trials and can validate instrumentation before the larger run. Size the provider allowance from that pilot’s measured usage and the per-trial cap.

Run each task in all modes on the same pinned SHA, model revision, prompt, hardware class, tool permissions and limits. Start fresh sessions, randomize or counterbalance mode order within task, and freeze workflow memory or turn it off for all modes. Record provider prompt-cache usage and use comparable cache conditions. Keep solved commits, regression patches, benchmark labels and scoring guides outside the retrieval corpus. Score navigation against acceptable answers and source ranges. Score fixes with Flywheel’s independent base-fail/head-pass validation. Blind any manual scoring to mode. Use fixture publication for benchmark builds. [CAL-7 fixture](https://github.com/genesis-nexus/flywheel/blob/92e8bb4188d06b38240f397b3fdd32bdd7fbb8ed/tests/fixtures/repository-builds/README.md) · [Offline build pilot](https://github.com/genesis-nexus/flywheel/blob/92e8bb4188d06b38240f397b3fdd32bdd7fbb8ed/tests/build_pilot.py) · [Build evidence contract](https://github.com/genesis-nexus/flywheel/blob/92e8bb4188d06b38240f397b3fdd32bdd7fbb8ed/contracts/build-v1/README.md)

## 4. Count tokens and elapsed time at the right boundary

| Unit of observation | Fields to record |
| --- | --- |
| Task trial | Task ID and type, SHA, mode, repetition, model/config digest, first-attempt result, final verified result, attempts, total wall time, spend, fallback and failure reason. |
| Provider request | Trial and attempt IDs, unique provider request ID, total input tokens, cached input subset, output tokens, billed cost if available and usage status. Include system messages, schemas, tool results, follow-up reads and retries as counted by the provider. |
| Retrieval operation | Query type, snapshot/index generation, cache state, backend, latency, candidate count, returned source IDs and spans, packet hash and packet tokens. Store raw source only where the operation’s audience permits it. |

Sum actual provider requests once. Two real retries each consume tokens. Replayed receipts for one request count once. Normalize providers that report cache tokens separately so cached input is included exactly once in total input. Track cached versus uncached input, output tokens and billed cost separately. Keep locally tokenized prompt estimates in a separate column. Missing usage or ambiguous spend stays unknown until reconciliation. The measured report includes usage coverage, and its token verdict requires complete or reconciled comparable data.

**Headline measure.** For each mode, divide input tokens across **all** assigned trials, including failures and retries, by the number of verified completions. Compute savings for each database against A and against B using these formulas.

```text
input per verified completion = sum(input tokens from all trials) / verified completions
savings % = 100 × (1 − candidate input per verified completion / baseline input per verified completion)
```

If a mode has zero verified completions, report that outcome and leave its normalized savings undefined. As a purely illustrative calculation, 144,000 control tokens for eight verified completions is 18,000 per completion. A candidate using 120,000 tokens for ten verified completions uses 12,000 per completion, a 33.3% saving. These figures illustrate the calculation.

**Paired check.** Also report median per-task percentage savings for trials where both modes verified, the number of matched trials, regressions and newly solved tasks. Aggregate repetitions within task and bootstrap *tasks* for a paired 95% interval. Always display first-attempt success, final success, raw total input/output, cost, and end-to-end p50/p95 beside token savings. Apply the same savings formula to input plus output to report total model-token savings, and to measured wall time per verified completion to report end-to-end time savings. This exposes a system that spends fewer tokens by failing early or shifts cost into output generation. Show counts and uncertainty for small samples.

**Index payback.** For a single SHA, divide the extra index-build time over the comparison arm by the mean per-query time saved to estimate queries needed to recover setup time. If each query is slower, there is no latency payback on that workload. Compare that figure with observed queries per SHA and include refresh costs at the expected commit rate. Report cash cost per verified task separately, including amortized indexing or embedding costs where applicable.

## 5. Decide before changing the default

- Carry forward the proposed **25% reduction in median paired input tokens per verified task versus A**. Require an improvement in the all-trial tokens-per-verified-completion metric too, with no observed decrease in first-attempt or final success on the held-out suite. Inspect quality regressions by task class. If the uncertainty interval spans no benefit or the sample cannot resolve a material quality loss, extend the suite before promotion.
- Compare C and D with B. If the map alone achieves the goal and the graphs add no meaningful quality, token or latency advantage, ship B. Choose SQLite when its results and operating costs satisfy the target.
- Choose HelixDB when it delivers a reproducible advantage over SQLite on representative work, such as finding needed evidence on more verified tasks or meeting a pre-agreed warm p95 budget SQLite misses, with acceptable cold cost and memory. Set the latency and footprint limits from the pilot host and broker budget **before** opening held-out results.
- Publish a scorecard with one row per mode and workload, the two no-database comparisons, C versus D, uncertainty intervals, wrong-SHA/visibility checks, unknown usage, and fallback counts. Keep the manifest, package versions, query traces and scoring code together so the decision can be reproduced after a model or repository change.

**Start with one pull request** covering the instrumented control path, recording fixture and scoring harness. The earlier SQLite example established feasibility on a narrow source sample. The earlier environment could not install HelixDB’s embedded runtime. Neither database has a measured Flywheel token saving yet.
