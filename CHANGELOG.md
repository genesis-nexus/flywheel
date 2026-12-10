# Changelog

All notable user-visible changes to Flywheel are recorded here. Versions follow [Semantic Versioning](https://semver.org/). Until 1.0, minor versions may include breaking changes.

## Unreleased

### Changed

- Flywheel is now licensed under the Apache License 2.0.
- PDF intake uses `pypdf` instead of PyMuPDF. Reinstall `intake/requirements.txt` after upgrading.

## 0.1.0

First public preview.

### Added

- Local developer and central reviewer consoles that share one run history. A named reviewer approves each run or requests changes, and the next attempt's evidence is shown side by side.
- A built-in **Delivery review** demo that runs offline with no AI account or cloud credentials.
- Hermes coding and pull request review workflows, with candidate diffs, verification output and draft pull requests that are opened only after approval.
- Work intake from GitHub issues, Jira Cloud and uploaded files, with preview before enabling a source and an intake inbox for reviewed briefs.
- Live **Agent activity**, with model and tool usage for Hermes workers that have observer hooks.
- Workflow memory that reuses reviewer feedback, and a **Metrics** page for retrieval, context budgets, graph sizes and token usage.
- Importing skills, Hermes plugins and MCP servers from GitHub into **Agent Hub**, pinned to a commit.
- Model access through GitHub Copilot CLI, or through ChatGPT and GitHub Copilot plans via the included VS Code extension.
- Native archives for Linux x64, macOS arm64, macOS x64 and Windows x64.

### Known limitations

- **ChatGPT through VS Code:** sign-in and model listing work, but inference returned HTTP 502 during release testing. Check with a one-line request before starting a coding run.
- **Corporate and private-worker deployments:** federated sign-in, repository policy and Fargate dispatch are included, but each deployment needs operator qualification before production use.
- MCP server imports need their runtime and dependencies to already be in the Hermes worker image.
