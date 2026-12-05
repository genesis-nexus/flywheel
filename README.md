# Flywheel

Run an agent workflow, inspect the evidence it produced, and give a named reviewer the final say. Flywheel’s local and central consoles share one run history, so a reviewer can request a change and see exactly what happened on the next attempt.

![Workflow library with Delivery review selected. The template list includes Hermes coding and Hermes pull request review. The selected workflow shows its budget, attempt limit and three steps.](docs/images/workflow-library.png)

On a phone, **Choose workflow** opens the template picker. Select a template marked **Setup needed** to see which runtime it requires.

## Run Flywheel

Install **Python 3.9+**. From the extracted Flywheel package or the root of a source checkout, run one command.

| Operating system | Command |
| --- | --- |
| macOS | `./run.sh` |
| Linux | `./run.sh` |
| Windows (PowerShell or Command Prompt) | `.\run.cmd` |

**Release package.** Choose the archive for your OS and processor from the release assets when available. Extract it into a writable folder. The package includes the native Flywheel binary. [GitHub Releases](https://github.com/genesis-nexus/flywheel/releases)

**Source checkout.** The same command builds Flywheel on first use. Install Rust 1.90+ with Cargo and a native C toolchain first. Use Xcode Command Line Tools on macOS, GCC or Clang with a linker on Linux, or Visual Studio Build Tools with **Desktop development with C++** on Windows.

## Inspect memory and agent metrics

Open **Metrics** in either launcher console. Choose 24 hours, 7 days or 30 days to see retrieval volume, hit rate, latency, context budgets and fallbacks. The page shows observed SQLite and HelixDB graph sizes, workflow lesson and vector storage, and Hermes token, skill and tool usage. Select a run to inspect its live activity and context measurements. [Metric definitions and collector setup](docs/Workflow-Memory.md#metrics)

## Add GitHub extensions to Hermes

In **Agent Hub → GitHub extensions**, paste a GitHub folder link, or enter the repository and package directory. Supply the install name and optional branch, tag or commit. For a branch containing slashes, enter its full name in the ref field. Choose **Import revision**, inspect its source link, then **Enable for my runs**. Each new Hermes coding or PR review run records your selection. Changing it affects future runs. A retry uses the original commit.

| Package | What to import |
| --- | --- |
| Skill | A directory containing `SKILL.md` and its supporting files. |
| Hermes plugin | A native package with `plugin.yaml` and `__init__.py`, or a portable package with `plugin.json`. Enter the plugin's registered toolset if it provides tools. |
| MCP server | A stdio server directory and a relative Python or Node entry file. Its runtime and dependencies must already be in the Hermes worker image. |

Editors can import skills. Administrators can also import executable plugins and MCP servers. Imports are available to the workspace. For a private repository, the operator can set `FLYWHEEL_EXTENSION_GITHUB_REPOS` to an exact comma-separated list of repositories approved for workspace-wide sharing and `FLYWHEEL_EXTENSION_GITHUB_TOKEN` to a read-only contents token for them. Only administrator imports use that credential. Packages are fetched at import time. The worker receives a read-only bundle and keeps its existing network policy.

Open **Agent activity** in the run or review detail to see skill loads, tool calls and model usage as they arrive. The meter shows the received totals, input, output, cache reads/writes and reasoning tokens, with model and attempt breakdowns. Input estimates and the count of calls that supplied a total show where coverage is partial. Tool activity identifies calls and duration. Providers meter model requests, so individual tool calls have no separate token charge in this view. Use a Hermes image with the API-request, tool-call and skill-lifecycle plugin hooks. Old runs without those receipts display an empty history.

## Try a delivery review

The built-in demo runs locally and needs no AI account or cloud credentials.

1. Open the private **Local developer** and **Central reviewer** links printed in the terminal.
2. In the local **Workflow library**, select **Delivery review**. The panel shows the run ceiling, attempt limit and workflow steps. Choose **Configure run**, enter a **Run brief**, select `reviewer` under **Assigned reviewer**, and choose **Start run**.
3. In the central console, open **Approvals → Review outcome**. Enter a **Reviewer note** and choose **Request changes**. Open the next attempt to inspect the revised evidence, then **Approve**.

Press **Ctrl+C** to stop. Restart from the same folder to resume with your credentials and run history in `.flywheel/`. Use `./run.sh --help` or `.\run.cmd --help` for ports, adapters and other launch options.

## Work with a repository

**Hermes coding** prepares a patch against a pinned commit. A separate verifier checks it before review. The run owner can steer or stop an attempt. With a GitHub publisher configured, the assigned reviewer can publish the verified patch as a draft PR. Open **Hermes coding → Configure worker** from the local console, choose a Git checkout, and select a connected subscription or custom model endpoint. Flywheel prepares the container image and built-in patch check when you save. Restart Flywheel to activate the profile. [Worker setup](docs/Integrations.md#hermes-coding-worker) · [Run controls and publication](docs/Integrations.md#steer-a-run-and-publish-a-reviewed-draft)

| Starting point | What to open |
| --- | --- |
| Publish an approved patch | **Hermes coding → GitHub publishing**. Connect a GitHub App or personal access token for the worker repository. [Connect a publisher](docs/Integrations.md#connect-a-publisher-in-the-local-console) |
| A labeled GitHub issue | **Hermes coding → Connect GitHub issues**. Track the issue, test result and draft PR on the **Work intake** board. [Issue-to-PR setup](docs/Integrations.md#start-hermes-from-a-github-issue) |
| An incoming pull request | **Hermes pull request review → Connect pull requests**. The reviewer sees findings attached to changed lines in the captured revision. [PR review setup](docs/Integrations.md#review-an-incoming-pull-request) |
| A personal model subscription | In local VS Code, run **Flywheel: Connect a model subscription** to use an eligible ChatGPT or GitHub Copilot plan. Claude Code users can open the review brief in their signed-in client. [Subscription setup](desktop/subscriptions/README.md) |

## Go further

| I want to… | Guide |
| --- | --- |
| Design workflows, inspect outcomes, or try an offline preview | [Workspace guide](docs/Workspace.md) |
| Connect an agent or isolate a worker | [Agent integrations](docs/Integrations.md) · [Runtime security](docs/Runtime-Security.md) |
| Track work from Jira, GitHub or uploaded files by workflow or repository | [Work intake board and sources](docs/Work-Intake-Setup.md) |
| Take a corporate Jira defect through to a reviewed draft PR | [Corporate pilot](examples/corporate-build/README.md) |
| Configure federated sign-in, repository policy and independent approvals for Hermes | [Private organization setup](docs/Integrations.md#corporate-pilot-on-a-private-worker) |
| Reuse reviewer feedback in later runs | [Workflow memory](docs/Workflow-Memory.md) |
| Give an agent scoped file search and optional SQLite relationship lookup at a pinned commit | [Agent tools](docs/plans/repository-context/handoffs/RC05.md) · [Offline benchmark](docs/plans/repository-context/README.md) · [Supervised issue trial](scripts/issue21_trial.py) |
| Set Fargate task limits and reconcile reported usage | [Capacity and accounting](infra/fargate/Capacity.md) |
