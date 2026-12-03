# Flywheel

Flywheel runs a workflow on a developer machine or a shared runner, collects its evidence, and routes the result to a named reviewer. The local and central consoles share one authoritative run history. The included delivery and research examples run without an AI account or cloud credentials.

[Read the project design](docs/Flywheel-Design.md) · [Jira intake proposal](docs/Jira-Intake.md) · [Configure agents and workers](docs/Integrations.md) · [UI design and assets](DESIGN.md)

## Run the two consoles

Install stable Rust 1.90 or newer with Cargo, a native C compiler and linker for bundled SQLite, and Python 3.9 or newer. The UI ships inside the Rust binary. Cargo downloads the locked dependencies on first build.

```sh
python3 scripts/dev.py
```

On Windows use `py -3 scripts/dev.py` with the MSVC build tools. The launcher builds the binary, creates development credentials, starts both servers, and prints private sign-in links. Open **Local developer** and **Central reviewer** in separate tabs. The defaults are ports 7401 and 7400 respectively. The launcher accepts `--local-port`, `--hub-port` and `--bin`.

1. In the local UI, choose **Delivery review → Configure run**. Enter a brief and assign **reviewer**. The local execution target is preselected. Choose **Start run**.
2. In the central UI, open **Approvals → Review outcome**. Inspect the draft and its evaluation. Select **Request changes** with a specific note.
3. Open the second attempt. Its draft includes the note, while the first attempt remains available. Select **Approve**.
4. Open **Evaluation** in either UI to compare attempts. The owner, reviewer and users with read access see the same decision history.

The demo agent produces a deterministic evidence brief. Model-generated output is available through a configured model adapter. Ctrl+C stops the launcher. Restarting it reuses credentials and the SQLite database under `.flywheel/`. Keep the printed sign-in links private.

## Build on the scaffold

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

## Run a coding task with Hermes

Register a pinned repository, a Docker-hosted Hermes CLI and a separate verifier
with `python3 scripts/dev.py --hermes-coding /path/to/profile.json`. Open the
**Hermes coding** workflow to prepare a patch, inspect the independent test
result and send a passing candidate for review.
[Configure the coding worker](docs/Integrations.md#hermes-coding-worker).

A local worker can use its owner’s eligible ChatGPT or GitHub Copilot plan for coding and PR review. Claude Code users can open a run’s review brief in their signed-in client. [Connect a personal subscription](desktop/subscriptions/README.md).

## Agent runtimes, prompts and skills

Open **Agent Hub** in either console to create, revise, archive or restore a shared prompt or skill. Editors and admins can publish revisions. Other signed-in users can browse them and inspect their history. A skill contains reusable Markdown or plain-text instructions. Workflow authors can attach one prompt and up to eight skills per agent step. Previously saved templates keep their pinned versions.

In **Workflows → Customize**, select an agent step and use **Agent runtime** to choose Hermes, Pi, OpenCode, Demo or a registered adapter. Set the step ceiling and run budget for the chosen runtime. **Configure run → Agent runtimes** can override each step for a single run within its existing ceiling.

With your preferred runtimes installed and authenticated, enable them when starting Flywheel:

```sh
python3 scripts/dev.py --runtime hermes --runtime pi --runtime opencode
```

Pass only the flags you need. Hermes can use your own local or hosted model. Run `hermes model` on the worker, then start Flywheel with `python3 scripts/dev.py --runtime hermes --hermes-mode cli`. Supply any hosted provider key through Hermes. A local endpoint can run keyless. Existing Hermes API gateway configurations remain supported. Pi and OpenCode require their executables on `PATH`. The picker marks unregistered runtimes as requiring setup. See [runtime configuration](docs/Integrations.md) for adapter settings and charges.

## Verify

```sh
cargo fmt --all -- --check
cargo clippy --locked --workspace --all-targets -- -D warnings
cargo test --locked --workspace
cargo build --locked
python3 tests/smoke.py
```

The smoke test starts two servers, drives both APIs, tests the OpenAI and custom-agent wire formats against fixture servers, and executes the actual Fargate worker entry point locally. The browser example additionally needs Playwright and Chromium. AWS deployment and live commercial model access require operator configuration.

## Delivery scope

This is a single-workspace, single-hub development scaffold. The hub has config-backed users, a transactional SQLite store and one built-in central worker. External local and Fargate workers can poll independently. The design specifies the next boundaries for OIDC, workspace administration, production accounting, high availability, larger artifacts and workflow promotion.

## Work intake

Start the two consoles with `python3 scripts/dev.py`. Open **Work intake** in the top bar for the live task board. Status columns show build progress, with swimlanes by workflow or repository. Open a card to manage a hold, review a brief or decide an approval. Choose **Sources** to connect a feed, or use **Configure intake** on a workflow. Direct uploads work without provider credentials. Install the optional file readers with `python3 -m pip install -r intake/requirements.txt` for Office, PDF and image support. For token-backed feeds, pass `--intake-connections path/to/connections.json`. The launcher owns the scheduler and both console gateways. Use the launcher to enable intake.

See [Work intake setup](docs/Work-Intake-Setup.md) for provider profiles, scheduling, build routing and recovery.

For the Hermes coding workflow, the run owner can steer or stop an active
attempt. The assigned reviewer can publish its verified patch as a draft PR
when the GitHub App publisher is configured.
[Set up live controls and reviewed publication](docs/Integrations.md#steer-a-run-and-publish-a-reviewed-draft).

With a GitHub intake connection, choose **Hermes coding → Connect GitHub issues**
to turn a labeled issue into a reviewed draft PR. The task board shows the
issue, independent test result, and published PR.
[Set up the issue-to-PR workflow](docs/Integrations.md#start-hermes-from-a-github-issue).

Use **Hermes pull request review** for line-specific functional review of
incoming PRs. Teams can run Hermes on Docker or Podman. The corporate launcher
supports federated sign-in, versioned repository policy, independent approval,
audit export and evidence retention on a single-organization private host.
[Workflow, benchmark and pilot setup](docs/Integrations.md#review-an-incoming-pull-request).
