# Workflow memory

A delivery reviewer asks an agent to attach processor evidence for disputed payments. After the corrected run succeeds, a later delivery run can recall that lesson even when its brief uses the word “chargeback.” A research workflow using the same agent starts with its own history.

## Using it

Open **Workflows → Customize → Workflow settings → Workflow memory**, choose **Learn from completed runs**, and save the template. Launch that saved template again to reuse its history. Each immutable template ID has its own memory. A copied or newly saved template starts fresh even when its name and steps are identical. Switching runtime or execution target preserves memory for the same agent step. Existing templates default to memory off.

In either console, **Workflow memory** opens the signed-in owner's lessons for the selected template. **Sources** shows the original note, run, attempt and reason. **Retire lesson** immediately removes it from future recall and clears its vector. A later duplicate stays retired. Retirement preserves the evidence ledger. Previously delivered context is already part of that execution.

## Local setup

1. Install the service dependency with `python -m pip install -r memory/requirements.txt`.
2. Set `POSTGRES_PASSWORD`, then run `docker compose -f memory/compose.yaml up -d --wait`. Alternatively, supply an existing PostgreSQL database with pgvector. At first start the service creates its tables and enables the vector extension. Have an administrator preinstall the extension if the service role cannot create it.
3. Set the following variables in the launcher environment. Use separate database credentials and a unique, stable workspace namespace for each Flywheel hub database. Use TLS with certificate verification for remote PostgreSQL deployments.

| Variable | Value |
| --- | --- |
| `FLYWHEEL_MEMORY_DSN` | PostgreSQL connection string. The local example listens on port 7432 and uses database and user `flywheel_memory`. Percent-encode special characters in a URI password. |
| `FLYWHEEL_MEMORY_WORKSPACE` | Stable identifier for the hub, such as `engineering-dev`. |
| `FLYWHEEL_EMBEDDINGS_URL` | Complete OpenAI-compatible embeddings URL, including `/v1/embeddings`. HTTPS is required outside loopback. |
| `FLYWHEEL_EMBEDDINGS_MODEL` | Model or deployment name supported by that endpoint. |
| `FLYWHEEL_EMBEDDINGS_DIMENSIONS` | Expected length of the endpoint's output. Configure the provider to return this length. |
| `FLYWHEEL_EMBEDDINGS_KEY` | Optional bearer credential for the embedding endpoint. |

4. Start Flywheel with `python scripts/dev.py --workflow-memory`. The launcher gives the hub and memory service a separate internal credential. Local and Fargate workers use the existing claim API and need no database or embedding credential.

For a manually managed hub, run `python -m memory.service --hub-db /path/to/hub.sqlite --port 7420` alongside it. The service needs read/write access to the hub file for outbox acknowledgment. Set a dedicated random `FLYWHEEL_MEMORY_TOKEN` of at least 24 characters in the service and hub, and set `FLYWHEEL_MEMORY_URL=http://127.0.0.1:7420` on the hub. Keep the service on the control-plane host. Supply database and embedding variables only to the memory service.

## What Flywheel learns

| Signal | Admission rule |
| --- | --- |
| Reviewer correction or approval note | Stage the nonempty human note at the approval gate. Publish it only after the run reaches completed status. |
| Rubric failure | Record the missed checks when a later attempt passes that same check and the run completes. |
| Generated artifact, source document, generic conversation | Excluded from automatic capture. |

The scope is **workspace + run owner + immutable template ID + producing agent step**. A reviewer contributes to the owner's workflow. The service derives scope from the authoritative run snapshot and validates the active lease. A worker cannot supply a different scope. Older runs without a template ID cannot seed or recall lessons. Runs completed before activation are not backfilled.

Flywheel stages notes alongside the state transition in SQLite. A background process delivers completed evidence to PostgreSQL, acknowledges it after commit, and retries after interruption. Unique source keys prevent replay from reinforcing a lesson twice. Within each scope, casing and whitespace variants share one lesson, while each original observation remains available for inspection. Different wordings remain distinct and may require human retirement if they conflict.

## How agents recall

The OptMem influence is a bounded startup context backed by a chronological source ledger. Flywheel keeps up to two reinforced or recent lessons as a compact starting point. Mem0 contributes the idea of filtered, relevance-ranked facts. Flywheel ranks PostgreSQL full-text hits and pgvector cosine neighbors using reciprocal rank fusion, then combines them with the starting context. At most five lessons and 2,400 UTF-8 bytes of lesson text reach a step. Every hint carries a source run ID. The execution history records which lesson IDs the hub supplied to each claim. [OptMem](https://github.com/VictorTaelin/OptMem) · [Mem0](https://github.com/mem0ai/mem0) · [pgvector](https://github.com/pgvector/pgvector)

The broker embeds a bounded excerpt of the brief and step description, plus individual lesson text during indexing. Use an embedding provider appropriate for those data. Credentials, full artifacts and source attachments are excluded from these requests. The worker supplies hints in a structured context field outside the system instruction. A lesson is historical evidence and cannot change permissions, tool registration, budgets or approval rules.

Cosine search uses exact comparisons within the indexed scope and embedding generation. Changing the model, endpoint or dimensions begins reindexing. During an embedding outage the service continues using lexical and starting context. During a memory service outage new claims continue with empty memory and completed observations stay in the durable outbox. Index freshness is eventual. Similarity and recurrence are retrieval signals, not proof of improved task outcomes.

## Verification

The `workflow-memory` CI job starts a real PostgreSQL/pgvector service and uses a deterministic embedding endpoint. It drives the hub and local relay through correction, approval, recall, isolation, degraded service and retirement. To run the same check, build the Flywheel binary, install the memory requirements and set `FLYWHEEL_MEMORY_DSN` to a test database before running `python tests/workflow_memory.py`.

## Repository build feedback

Enable workflow memory on a repository-build template and use that saved template in Jira intake. The assigned reviewer can enter a note for future builds when approving the validated draft revision. The hub stages the note with the reviewed head, base, draft identity, contract digest and regression proofs. The outbox checks the completed run, current head, approved decision, confirmed delivery and matching proofs again before publication. An unresolved draft, failed validation, rejection or superseded head cannot supply a new lesson. The lesson source records the original revision even if the draft changes later.

An active, owner- and target-authorized build worker can request up to five hints (2,400 bytes of text total) for its saved template and producing step. The native supervisor makes them available to the configured build command in `/work/reviewer-notes.json`, outside the checkout. This file contains lesson IDs and plain text. An unavailable memory service yields an empty context. Retirement uses the existing lesson controls in either console. Hosted memory and hub services must point to the same orchestration database and space. Vector retrieval continues to use its own database configuration.

## Metrics

Open **Metrics** in the local or central launcher console. Retrieval and graph measurements belong to the authenticated owner of the source grant or workflow. Agent usage covers the runs you own or review. The run selector lists the 100 newest visible Hermes coding and PR review runs, including runs without receipts.

| Measurement | Interpretation |
| --- | --- |
| Retrievals and hit rate | An authorized lookup, search, file listing, or line read is one retrieval. A successful retrieval is a hit if it returns at least one item. The table shows errors, mean latency and the slowest observation for each operation. |
| Context | Repository packets report serialized bytes, citations and truncation. Lesson recall reports returned UTF-8 lesson text. Budget utilization uses the actual byte counter or the supplied model tokenizer. Counts with different units are displayed separately. |
| Graph indexes | SQLite and embedded HelixDB report builds and reuses. The latest observed generation per backend shows its file sizes, nodes, edges, files and indexed lines when available. The graph is the admitted repository snapshot. A missing index served by text search appears under the requested and serving backends. |
| Workflow lessons | PostgreSQL/pgvector reports the current owner's active, retired and embedded lessons, text bytes and vector datum sizes. Retrieval rows also count lexical, vector and reinforced candidates before deduplication. A failed embedding request can still produce a successful lexical recall. |
| RAM and disk | RAM is the peak resident set size of a reporting process at sampling time, when the OS exposes it. Index bytes are the observed lengths of index files. These figures measure different resources. Older HelixDB generations can lack cardinality metadata. |
| Hermes | Reported token totals, usage coverage, skills and tool calls share the page. Select a run for per-model and per-attempt counts, largest observed request sizes and tool inventory, and sampled byte sizes of the worker's session database, write-ahead log and memory files. Unobserved values appear as **Unreported**. |

The launcher provisions one private SQLite metrics journal per workspace at `.flywheel/context-metrics.sqlite` and connects the workflow-memory service automatically. It records aggregate numbers, the grant owner and a graph generation digest. It never needs a copy of a prompt, lesson, query, source excerpt or tool argument. Windows or restricted workers may omit process RAM. The dashboard groups observations by UTC hour, includes the current partial hour, and refreshes every 30 seconds. Old buckets and generation samples expire on subsequent writes after 30 days. Workspace memory inventory is current regardless of the selected reporting window.

To include an operator-side repository tool or offline HelixDB run, give that trusted process the absolute path to the same journal via `FLYWHEEL_CONTEXT_METRICS_DB`. For example, from the checkout with a running launcher:

```sh
export FLYWHEEL_CONTEXT_METRICS_DB="$PWD/.flywheel/context-metrics.sqlite"
python -m runtime.repository_tools grant.json --sqlite-cache /private/context-cache call relationships '{"symbol":"Supervisor.work"}'
```

Each workspace uses its own journal. A separate offline process needs the same private filesystem to contribute to this dashboard. Keep the journal outside agent sandboxes and repository grants. A missing collector leaves retrieval operational. Live PostgreSQL inventory requires the configured workflow-memory service. For manually managed deployments, configure the same journal on the gateway, memory service and participating operator processes.
