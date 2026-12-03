# Using the Flywheel workspace

Run the commands in this guide from the repository root.

## Project layout

| Location | Responsibility |
| --- | --- |
| `crates/engine` | Workflow validation, bounded rework, leases, budget admission, rubrics and decisions |
| `crates/adapters` | Deterministic adapter, OpenAI-compatible chat client and custom HTTP agent protocol |
| `apps/flywheel` | Axum APIs, central authority, local relay, worker polling and one-shot cloud task |
| `db/schema.sql` | SQLite WAL schema, run snapshots and queue indexes |
| `ui` | Embedded browser UI for workflows, runs, approvals and evaluation |
| `templates` | Delivery review, research synthesis, browser acceptance and AI-assisted review |
| `examples` | Registry examples, Pi and browser HTTP shims, browser acceptance fixture |
| `infra/fargate` | Worker container, ECS task definition, demand-driven dispatcher and sample configuration |
| `scripts/dev.py` | Two-console development launcher |
| `tests/smoke.py` | End-to-end API and worker checks using temporary credentials and a temporary database |

In **Workflows**, choose **Create workflow** or **Customize**. Drag agent, evaluation and approval steps into execution order, then select each step to configure it. Use the move arrows with a keyboard or touch. Open **Workflow settings** to set the rework agent, budget and attempt limit. The **JSON** tab edits the same definition. **Save template** creates an immutable template you can launch from the library.

Open **Outcomes** to find recorded pull requests by repository. Select a PR number to see the steps and attempts that referenced it. **View evidence** opens the originating run, including its review controls when a decision is due. Use **Copy view link** to share the current repository or PR view, for example `#/outcomes/acme/widgets` or `#/outcomes/acme/widgets/pull/7`. Both consoles apply the originating run's permissions. Choose **All outcomes** to include reports and unassigned artifacts.

To open the same interface offline with sample outcomes, run `python3 scripts/preview.py Flywheel-Preview.html` and open the generated file. Sample runs and reviews last for the current page session.

## Agent runtimes, prompts and skills

Open **Agent Hub** in either console to create, revise, archive or restore a shared prompt or skill. Editors and admins can publish revisions. Other signed-in users can browse them and inspect their history. A skill contains reusable Markdown or plain-text instructions. Workflow authors can attach one prompt and up to eight skills per agent step. Previously saved templates keep their pinned versions.

In **Workflows → Customize**, select an agent step and use **Agent runtime** to choose Hermes, Pi, OpenCode, Demo or a registered adapter. Set the step ceiling and run budget for the chosen runtime. **Configure run → Agent runtimes** can override each step for a single run within its existing ceiling.

Use the [sandboxed runtime](Runtime-Security.md) for workflow inputs. For trusted development fixtures, opt in to running installed native CLIs on your host.

```sh
python3 scripts/dev.py --trusted-host-fixtures --runtime hermes --runtime pi --runtime opencode
```

Pass only the flags you need. Hermes can use your own local or hosted model. Run `hermes model` on the worker, then start Flywheel with `python3 scripts/dev.py --trusted-host-fixtures --runtime hermes --hermes-mode cli`. Supply any hosted provider key through Hermes. A local endpoint can run keyless. Existing Hermes API gateway configurations remain supported. Pi and OpenCode require their executables on `PATH`. The picker marks unregistered runtimes as requiring setup. See [runtime configuration](Integrations.md) for adapter settings and charges.

## Verify

```sh
cargo fmt --all -- --check
cargo clippy --locked --workspace --all-targets -- -D warnings
cargo test --locked --workspace
cargo build --locked
python3 tests/smoke.py
```

The smoke test starts two servers, drives both APIs, tests the OpenAI and custom-agent wire formats against fixture servers, and executes the actual Fargate worker entry point locally. The browser example additionally needs Playwright and Chromium. AWS deployment and live commercial model access require operator configuration.

## Work intake

Start the two consoles with `python3 scripts/dev.py`. Open **Work intake** in the top bar for the live task board. Status columns show build progress, with swimlanes by workflow or repository. Open a card to manage a hold, review a brief or decide an approval. Choose **Sources → Add connection** to connect GitHub or Jira Cloud in a local workspace. Use **Configure intake** on a workflow to route work from a connection. Direct uploads work without provider credentials. Install the optional file readers with `python3 -m pip install -r intake/requirements.txt` for Office, PDF and image support. For operator-managed connections, pass `--intake-connections path/to/connections.json`. The launcher owns the scheduler and both console gateways.

See [Work intake setup](Work-Intake-Setup.md) for provider profiles, scheduling, build routing and recovery.

## Workflow memory

Opt a saved template into memory under **Customize → Workflow settings**. Successful corrections and reviewer notes can then help the same owner's agent step on a later run. The control plane combines a bounded set of reinforced lessons with lexical and semantic search in PostgreSQL/pgvector. [Set up workflow memory and an embedding endpoint](Workflow-Memory.md).

For a Jira-to-draft-PR run in a separate corporate environment, copy the [corporate pilot configuration and runbook](../examples/corporate-build/README.md).
