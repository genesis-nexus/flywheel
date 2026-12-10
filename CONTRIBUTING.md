# Contributing to Flywheel

Thank you for helping improve Flywheel. This guide covers how to set up a checkout, run the checks CI runs, and send a change.

## Before you start

- For anything larger than a small fix, open an issue first so we can agree on the approach.
- Report security problems privately as described in [SECURITY.md](SECURITY.md), not in an issue.
- By contributing, you agree that your contribution is licensed under the [Apache License 2.0](LICENSE), as described in section 5 of the license.

## Set up a checkout

| Tool | Version | Needed for |
| --- | --- | --- |
| Python | 3.9 or later | Launcher, intake, runner, memory and most tests |
| Rust and Cargo | 1.90 | Hub, engine and adapters |
| Node.js | 24 | Subscription extension tests |
| Docker or Podman | Recent | Container, sandbox and end-to-end build tests |

Start both consoles from the checkout with `./run.sh` (macOS or Linux) or `.\run.cmd` (Windows). Local state is written to `.flywheel/`, which Git ignores.

[AGENTS.md](AGENTS.md) has a short map of the source tree.

## Run the checks

CI runs everything in [.github/workflows/check.yml](.github/workflows/check.yml). Run at least the checks for the area you changed.

Rust:

```sh
cargo fmt --all -- --check
cargo clippy --locked --workspace --all-targets -- -D warnings
cargo test --locked --workspace
```

Python tests are standalone scripts. Install the optional dependencies for the area you touch, then run the matching script:

```sh
python -m pip install -r intake/requirements.txt -r enterprise/requirements.txt
python tests/smoke.py
python tests/intake_sources.py
python tests/issue_to_pr.py -v
```

Subscription extension:

```sh
node --test tests/subscriptions.js
```

Tests that need Docker skip themselves when no Docker daemon is reachable. CI sets `CI=true`, which makes them fail instead of skipping. Set `CI=1` locally to get the same behavior.

## Send a change

1. Branch from `main` and keep each pull request focused on one change.
2. Add or update tests that cover the behavior you changed.
3. Update the README or the relevant guide in `docs/` when a user-visible step changes.
4. Add a line under **Unreleased** in [CHANGELOG.md](CHANGELOG.md) for user-visible changes.
5. Make sure the checks above pass, then open a pull request and fill in the template.

A maintainer reviews every pull request before it is merged.

## Code of conduct

Everyone taking part in this project is expected to follow the [Code of Conduct](CODE_OF_CONDUCT.md).
