# Contributing to Flywheel

Thanks for looking. Bug reports and small, well-scoped pull requests are welcome.

## Before you start

- For a bug, open an issue with the version, your OS, and the steps that reproduce it.
- For a change bigger than a fix, open an issue first so the scope is agreed before you write code.
- For a security problem, do not open an issue. Follow [SECURITY.md](SECURITY.md).
- This project follows the [Code of Conduct](CODE_OF_CONDUCT.md). Report unacceptable behaviour privately through the same Security tab channel.

## Development setup

You need:

- Rust 1.90 with Cargo, plus a C compiler.
- Python 3.12 (the version CI runs).
- Node 24, for the subscription bridge, the browser tests and the editor extension.
- Docker or Podman, for the container and sandbox tests.

```sh
rustup toolchain install 1.90.0 --profile minimal --component rustfmt,clippy
cargo +1.90.0 build --locked
```

Python and Node dependencies are per directory. Install the ones you need:

```sh
python -m pip install -r intake/requirements.txt
python -m pip install -r enterprise/requirements.txt
python -m pip install -r memory/requirements.txt
(cd desktop/subscriptions && npm ci)
```

## Run it

```sh
./run.sh              # macOS or Linux
.\run.cmd             # Windows
python scripts/dev.py --help
```

`run.sh` starts the hub and prints the local and central sign-in links. Run history and credentials live in `.flywheel/` next to the launcher.

## Test

These are the commands CI runs in `.github/workflows/check.yml`. Run the ones that cover your change.

```sh
cargo +1.90.0 fmt --all -- --check
cargo +1.90.0 clippy --locked --workspace --all-targets -- -D warnings
cargo +1.90.0 test --locked --workspace
cargo +1.90.0 build --locked

python tests/smoke.py
python tests/sandbox.py
python tests/subscriptions.py -v
node --test tests/subscriptions.js
```

Container tests need a working engine. They are slower and Linux-only:

```sh
FLYWHEEL_TEST_CODING_DOCKER=1 python tests/hermes_coding.py -v
FLYWHEEL_TEST_ENGINE=podman FLYWHEEL_TEST_CODING_DOCKER=1 python tests/hermes_coding.py -v
```

The workflow-memory tests need Postgres with pgvector; `memory/compose.yaml` starts one.

## Where the code lives

| Path | What it owns |
| --- | --- |
| `crates/engine` | The workflow state machine: steps, attempts, budgets, approvals. |
| `crates/adapters` | Adapter transports, the sandbox, the GitHub delivery path. |
| `apps/flywheel` | The hub server, run state, the consoles and their API. |
| `runner/` | The worker: coding agents, harnesses, the account pool, the publisher. |
| `runtime/native-build` | Checkout preparation, the patch broker and worker isolation. |
| `intake/` | Work intake: GitHub, Jira, uploaded files, the board. |
| `memory/` | The optional workflow-memory service (Postgres and pgvector). |
| `enterprise/` | Federated sign-in, policy, retention. |
| `desktop/` | The model subscription bridge and the editor extension. |
| `benchmarks/` | The coding-harness benchmark and the repository-context benchmark. |
| `tests/` | The test suite CI runs. |
| `docs/` | The user and operator guides linked from the README. |

## What a good patch looks like

- One change per pull request, with the reason in the description.
- A test that fails before the change and passes after it. Say what the failure looks like.
- Only the files the change needs. Unrelated rewording or reformatting makes a patch hard to review.
- New behaviour documented in `docs/`, and any link you add checked.
- No secrets, no generated archives, no `.flywheel/` state, no local editor settings.

Draft pull requests are fine. Open one early if you want feedback on the direction.

## Commit and pull request hygiene

- Keep the history readable; squash fixups before you ask for review.
- Describe what you ran to test it, including the command and the result.
- If a change alters a documented command, a configuration key or a console flow, update the docs in the same pull request.

## Issues that Flywheel builds

Issues labelled `flywheel-ready` can be picked up by Flywheel's own self-build loop. Those use the [Flywheel brief](.github/ISSUE_TEMPLATE/flywheel-brief.md) template: one change, acceptance criteria, and the files in scope. A maintainer applies the label; applying it does not start a run on its own.
