# Flywheel

Run an agent workflow, inspect the evidence it produced, and give a named reviewer the final say. Flywheel’s local and central consoles share one run history, so a reviewer can request a change and see exactly what happened on the next attempt.

See the [Release 2 notes](docs/Release-Notes.md#release-2) for what changed, how to configure it, and what’s still open.

## Start Flywheel

Install Python 3.9 or later. Download a native archive for your platform if one is listed, extract it into a writable folder, then open a terminal in that folder. To build from source, check out the release tag and install Rust 1.90 or later, Cargo and a C compiler. [Download Flywheel 0.1.0](https://github.com/genesis-nexus/flywheel/releases/tag/v0.1.0)

| Platform | Start command |
| --- | --- |
| macOS or Linux | `./run.sh` |
| Windows | `.\run.cmd` |

Open the **Local developer** sign-in link printed in the terminal. Keep the terminal running while you use Flywheel. To try a workflow before connecting any accounts, jump to [Try a delivery review](#try-a-delivery-review).

## Set up your first coding workflow

1. **Connect Hermes.** Start Docker or Podman. In the local console, choose **Setup → Set up Hermes**. Select your local Git checkout and choose the **AI model** connection. Choose **Save Hermes settings**. [Model subscription setup](desktop/subscriptions/README.md)
2. **Connect work intake.** Open **Setup → Set up intake → Add connection**. For GitHub, save a token or installed App and select a repository from the list Flywheel loads. For Jira Cloud, connect your site and choose a project and ready status. Use **Preview** to check what will be picked up before enabling a source.
3. **Enable draft PRs.** From Hermes setup, choose **Set up draft pull requests**. Select the GitHub connection for the checkout and choose **Verify and save**. Restart Flywheel from the same folder to activate the saved settings.
4. **Try one GitHub issue.** In work intake, choose **GitHub issue to draft PR**. Set the issue label and reviewer. For a manual first run, open **Advanced settings**, choose **My local runner** for a personal subscription and **After inbox review** under **When to start**. Preview and enable the source. Label an issue, choose **Pull now**, then open **Intake inbox**, check the brief and select **Launch reviewed brief**.
5. **Follow and publish.** Open the issue card on the **Task board** and follow **Agent activity**. In the **In review** lane, the assigned reviewer checks the candidate diff and verification output, chooses **Approve**, then reopens the card and selects **Open draft PR**.

The illustrated guide covers GitHub tokens and Apps, Jira, publishing and the activity log. [Step-by-step setup with screenshots](docs/Workspace-Setup.md)

![Flywheel setup with options for Hermes and work intake](docs/images/setup/01-setup.png)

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

Open a run or a running task on the intake board to follow **Agent activity**. The log groups actions by workflow step and attempt. Select a step to follow one agent. Scroll back to inspect earlier work and choose **Jump to latest** to resume following. Hermes coding and PR review workers with observer hooks also report model requests, tool calls, durations and results. For example, a failed tool call followed by another call to the same tool shows a retry pattern. Expand **Model and tool usage** for token coverage and totals. Other adapters report the stages their workers can observe. Older runs show the events recorded when they ran. [Illustrated run walkthrough](docs/Workspace-Setup.md#follow-your-first-run)

## Try a delivery review

The built-in demo runs locally and needs no AI account or cloud credentials.

1. Open the private **Local developer** and **Central reviewer** links printed in the terminal.
2. In the local **Workflow library**, select **Delivery review**. The panel shows the run ceiling, attempt limit and workflow steps. Choose **Configure run**, enter a **Run brief**, select `reviewer` under **Assigned reviewer**, and choose **Start run**.
3. In the central console, open **Approvals → Review outcome**. Enter a **Reviewer note** and choose **Request changes**. Open the next attempt to inspect the revised evidence, then **Approve**.

Press **Ctrl+C** to stop. Restart from the same folder to resume with your credentials and run history in `.flywheel/`. Use `./run.sh --help` or `.\run.cmd --help` for ports, adapters and other launch options.

## Review an incoming pull request

Choose **Hermes pull request review → Connect pull requests** and select the repository, ready label and reviewer. Each review is tied to the captured PR revision. [Pull request review setup](docs/Integrations.md#review-an-incoming-pull-request)

## Go further

| I want to… | Guide |
| --- | --- |
| Design workflows, inspect outcomes, or try an offline preview | [Workspace guide](docs/Workspace.md) |
| Connect an agent or isolate a worker | [Agent integrations](docs/Integrations.md) · [Runtime security](docs/Runtime-Security.md) |
| Track work from Jira, GitHub or uploaded files by workflow or repository | [Work intake board and sources](docs/Work-Intake-Setup.md) |
| Run or pause Flywheel’s own issue-to-draft-PR loop | [Self-build guide](docs/Self-Build.md) |
| Take a corporate Jira defect through to a reviewed draft PR | [Corporate pilot](examples/corporate-build/README.md) |
| Configure federated sign-in, repository policy and independent approvals for Hermes | [Private organization setup](docs/Integrations.md#corporate-pilot-on-a-private-worker) |
| Reuse reviewer feedback in later runs | [Workflow memory](docs/Workflow-Memory.md) |
| Give an agent scoped file search and optional SQLite relationship lookup at a pinned commit | [Repository tools and SQLite lookup](runtime/native-build/README.md#adaptive-repository-tools-for-a-private-patch-broker) |
| Set Fargate task limits and reconcile reported usage | [Capacity and accounting](infra/fargate/Capacity.md) |
