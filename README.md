# Flywheel

**Agent workflows you can audit.** Flywheel runs a coding agent against a scoped brief, records the evidence the run produced, and gives a named reviewer the final say. Publishing is the last step and you decide what it does: today it stops at a draft pull request and the merge stays with the reviewer.

[![Check](https://github.com/genesis-nexus/flywheel/actions/workflows/check.yml/badge.svg?branch=release/2)](https://github.com/genesis-nexus/flywheel/actions/workflows/check.yml)
[![Release](https://img.shields.io/github/v/release/genesis-nexus/flywheel)](https://github.com/genesis-nexus/flywheel/releases)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/hero-dark.png">
  <img src="docs/images/hero-light.png" alt="Flywheel wordmark above a flywheel diagram labelled intake, build, verify and publish">
</picture>

## What it does

- **One brief, one patch, one verifier.** A run takes a scoped brief, the worker produces a candidate patch, and an independent check decides whether it passes. That check includes a rubric over scope, cited numbers and size, and a miss blocks publish rather than warning. A patch that hits its time or step limit still gets checked; it never counts as a pass.
- **A named reviewer decides.** The reviewer reads the candidate diff and the verification output, then approves or asks for changes. The next attempt keeps the earlier evidence, so a revision can be compared with what it replaced.
- **Local and central consoles share one run history.** Follow a run on your machine, review it from the central console, and keep both after a restart.
- **It runs on your own machine, with your own accounts.** The hub, the worker and the consoles are self-hosted, and the coding agent can use a model connection you already pay for. See [model subscriptions](desktop/subscriptions/README.md).
- **It can build itself.** With the self-build loop, a work item labelled `flywheel-ready` becomes a reviewed brief, a verified patch and a published change. See [the self-build guide](docs/Self-Build.md).

## How a run works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/how-a-run-works-dark.png">
  <img src="docs/images/how-a-run-works.png" alt="Six steps from a work item to a published change: work item, brief, run, verify, review, publish, with reviewer feedback looping back as a new attempt">
</picture>

1. **Brief.** Work arrives from whatever intake you connect: a tracker, a ticket queue or a file you upload. Flywheel asks for a build brief that names one change, its acceptance criteria and the files in scope.
2. **Patch.** A coding agent works in a pinned checkout inside a container and returns one candidate patch.
3. **Verify.** An independent check runs against the reconstructed patch, outside the agent's container.
4. **Review.** The assigned reviewer sees the diff and the check result, then approves or requests changes.
5. **Publish.** An approved candidate leaves the run however your publish step is set. Today that is a draft pull request, and the merge is the reviewer's job.

## Start Flywheel

Install Python 3.12. Download a native archive for your platform from [the releases page](https://github.com/genesis-nexus/flywheel/releases), extract it into a writable folder, then open a terminal in that folder. Each release lists the platforms it includes: v0.1.0 shipped macOS archives only, so the Linux and Windows archives for this version are not published yet. If the newest release has no archive for your platform, build from source: check out the release tag and install Rust 1.90 or later, Cargo and a C compiler.

| Platform | Command |
| --- | --- |
| macOS or Linux | `./flywheel status` |
| Windows | `.\flywheel.cmd status` |

`flywheel doctor` checks this machine and this install and names the fix for anything missing.
`flywheel setup` does the whole first run below in one command, and `flywheel start` starts the
consoles. `run.sh` and `run.cmd` still work if you are used to them. Open the **Local developer**
sign-in link printed in the terminal, and keep the terminal running while you use Flywheel. To try
a workflow before connecting any accounts, jump to [Try a delivery review](#try-a-delivery-review).
Every command is in [the command reference](docs/CLI.md).

The repository also ships a standalone tool, `codecontext`, that gives an agent a
short map of where to start in any repository, with no model and no network. It is
not part of a Flywheel run yet: [code context for your repository](docs/Code-Context.md).

### Install with one line

On macOS or Linux with Python 3.12 installed:

```sh
curl -fsSL https://raw.githubusercontent.com/genesis-nexus/flywheel/main/scripts/install.sh | sh
```

While this repository is private, the same command needs a token that can read it:

```sh
curl -fsSL -H "Authorization: token $GITHUB_TOKEN" \
  https://raw.githubusercontent.com/genesis-nexus/flywheel/main/scripts/install.sh | sh
```

That downloads the newest published archive for your platform, checks it against its published
checksum, unpacks it into `~/.local/share/flywheel`, and puts `flywheel` on `PATH` in `~/.local/bin`.
`flywheel upgrade` moves an install onto a newer release and carries the workspace across.

### Set up in one command

With Docker or Podman running, one command clones the repository, writes the Hermes worker, connects the model, pulls the Hermes image, and connects GitHub publishing and intake:

```sh
./flywheel setup --repo owner/repository --github-token "$GITHUB_TOKEN"
```

Pass `--checkout ~/code/your-project` instead of `--repo` to use a folder you already cloned. For a GitHub Copilot seat, use `--model copilot`: the Copilot CLI signs in once, Flywheel uses the model Copilot picks on its own, and `--copilot-model NAME` pins a different one. `--list-models` prints what the signed-in account offers.

It prints the console links when the console is up, and stops with one sentence naming the fix when something is missing. `flywheel setup --check` lists the steps without changing anything, `--model endpoint` uses a model server instead of a ChatGPT plan, and `flywheel setup --help` covers the rest. The click-by-click path is below.

### If macOS refuses to run it

The macOS archives are built without an Apple developer certificate, so the first launch can be blocked. Each case has a one-line fix, run in the terminal from the folder you extracted.

| What you see | What to do |
| --- | --- |
| "cannot be opened because the developer cannot be verified" | `xattr -dr com.apple.quarantine .` then run `./flywheel start` again, or use System Settings → Privacy & Security → Open Anyway |
| "bad CPU type in executable" | Wrong archive: `macos-arm64` is for Apple silicon, `macos-x64` is for Intel |
| `Killed: 9` with no other message on Apple silicon | `codesign --force --sign - bin/flywheel`, then run `./flywheel start` again |
| `Flywheel needs Python 3.12 or newer` | `brew install python`, then open a new terminal |

If none of that works, build it on the machine instead. That needs the Xcode command line tools (`xcode-select --install`) and Rust 1.90 or later (`curl https://sh.rustup.rs -sSf | sh`), then:

```sh
cargo build --release --locked
./flywheel start --bin target/release/flywheel
```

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

Press **Ctrl+C** to stop. Restart from the same folder to resume with your credentials and run history in `.flywheel/`. Use `./flywheel start --help` or `.\flywheel.cmd start --help` for ports, adapters and other launch options.

## Review an incoming pull request

Choose **Hermes pull request review → Connect pull requests** and select the repository, ready label and reviewer. Each review is tied to the captured PR revision. [Pull request review setup](docs/Integrations.md#review-an-incoming-pull-request)

## Run Flywheel on Flywheel

The repository uses its own loop for small, well-scoped changes to Flywheel itself. A human reviews the brief, an independent verifier checks the patch, and a human decides whether to publish it. [Self-build guide](docs/Self-Build.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/self-build-loop-dark.png">
  <img src="docs/images/self-build-loop.png" alt="The self-build loop: a labelled work item becomes a Flywheel run, a verified patch, a publish step, and a human review and merge decision">
</picture>

## Go further

| I want to… | Guide |
| --- | --- |
| What changed in this release | [Release notes](docs/Release-Notes.md) |
| Design workflows, inspect outcomes, or try an offline preview | [Workspace guide](docs/Workspace.md) |
| Connect an agent or isolate a worker | [Agent integrations](docs/Integrations.md) · [Runtime security](docs/Runtime-Security.md) |
| Configure a coding worker or GitHub draft publisher | [Coding profile reference](docs/Coding-Profile.md) |
| Track work from Jira, GitHub or uploaded files by workflow or repository | [Work intake board and sources](docs/Work-Intake-Setup.md) |
| Run or pause Flywheel's own self-build loop | [Self-build guide](docs/Self-Build.md) |
| Evolve tests, hot functions, skills, workflow memory or PR review | [Five evolution workflows](docs/Evolve-Workflows.md) |
| Run a budgeted search over a program's marked regions | [Evolve job guide](docs/Evolve.md) |
| Take a corporate Jira defect through to a reviewed change | [Corporate pilot](examples/corporate-build/README.md) |
| Configure federated sign-in, repository policy and independent approvals for Hermes | [Private organization setup](docs/Integrations.md#corporate-pilot-on-a-private-worker) |
| Reuse reviewer feedback in later runs | [Workflow memory](docs/Workflow-Memory.md) |
| Give an agent scoped file search and optional SQLite relationship lookup at a pinned commit | [Repository tools and SQLite lookup](runtime/native-build/README.md#adaptive-repository-tools-for-a-private-patch-broker) |
| Set Fargate task limits and reconcile reported usage | [Capacity and accounting](infra/fargate/Capacity.md) |
| Build a release archive for your platform | [Building a release](docs/Release.md) |
| Compare coding harnesses and view benchmark results | [Coding harness benchmarks](docs/Benchmarks.md) |

## Status

Flywheel is at its first public release. The core loop is stable: intake, brief, worker patch, independent verifier, reviewer decision, publish. Two parts are off by default and documented as such: [workflow memory](docs/Workflow-Memory.md) needs a Postgres with pgvector and an embeddings provider, and [ACP](docs/Integrations.md) is opt-in behind the native coding path. Work in progress is tracked in the issue list.

## Security

Please do not open a public issue for a vulnerability. [SECURITY.md](SECURITY.md) explains how to report one privately.

## Contributing

Issues and pull requests are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) covers the development setup, the test commands and what a good patch looks like.

## License

[LICENSE](LICENSE)
