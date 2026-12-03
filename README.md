# Flywheel

Run an agent workflow, inspect the evidence it produced, and give a named reviewer the final say. Flywheel’s local and central consoles share one run history, so a reviewer can request a change and see exactly what happened on the next attempt.

![Flywheel workflow library showing the three stages of a delivery review, its zero-dollar ceiling and the Configure run button](docs/images/workflow-library.png)

## Run Flywheel

Install **Python 3.9+**. From the extracted Flywheel package or the root of a source checkout, run one command.

| Operating system | Command |
| --- | --- |
| macOS | `./run.sh` |
| Linux | `./run.sh` |
| Windows (PowerShell or Command Prompt) | `.\run.cmd` |

**Release package.** Choose the archive for your OS and processor from the release assets when available. Extract it into a writable folder. The package includes the native Flywheel binary. [GitHub Releases](https://github.com/genesis-nexus/flywheel/releases)

**Source checkout.** The same command builds Flywheel on first use. Install Rust 1.90+ with Cargo and a native C toolchain first. Use Xcode Command Line Tools on macOS, GCC or Clang with a linker on Linux, or Visual Studio Build Tools with **Desktop development with C++** on Windows.

## Try a delivery review

The built-in demo runs locally and needs no AI account or cloud credentials.

1. Open the private **Local developer** and **Central reviewer** links printed in the terminal.
2. In the local console, select **Delivery review → Configure run**, enter a brief, assign **reviewer**, and start the run.
3. In the central console, open **Approvals → Review outcome**. Request a change, compare the next attempt, then approve it.

Press **Ctrl+C** to stop. Restart from the same folder to resume with your credentials and run history in `.flywheel/`. Use `./run.sh --help` or `.\run.cmd --help` for ports, adapters and other launch options.

## Go further

| I want to… | Guide |
| --- | --- |
| Design workflows, inspect outcomes, or try an offline preview | [Workspace guide](docs/Workspace.md) |
| Connect an agent or isolate a worker | [Agent integrations](docs/Integrations.md) · [Runtime security](docs/Runtime-Security.md) |
| Bring in work from Jira, GitHub, or uploaded files | [Work intake](docs/Work-Intake-Setup.md) |
| Take a corporate Jira defect through to a reviewed draft PR | [Corporate pilot](examples/corporate-build/README.md) |
| Reuse reviewer feedback in later runs | [Workflow memory](docs/Workflow-Memory.md) |

## Run a coding task with Hermes

Register a pinned repository, a Docker-hosted Hermes CLI and a separate verifier
with `python3 scripts/dev.py --hermes-coding /path/to/profile.json`. Open the
**Hermes coding** workflow to prepare a patch, inspect the independent test
result and send a passing candidate for review.
[Configure the coding worker](docs/Integrations.md#hermes-coding-worker).

A local worker can use its owner’s eligible ChatGPT or GitHub Copilot plan for coding and PR review. Claude Code users can open a run’s review brief in their signed-in client. [Connect a personal subscription](desktop/subscriptions/README.md).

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
