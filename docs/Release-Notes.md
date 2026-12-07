# Flywheel release notes

## Release 2

These notes cover the `release/2` branch.

### What’s new

- **ChatGPT account pool.** Local coding runs can use a list of named ChatGPT accounts. The pool assigns one run at a time to each account, puts a rate-limited account on cooldown, and flags rejected sign-ins for reauthentication. If one of those errors stops a run, the worker can retry it on another configured account. [PR #73](https://github.com/genesis-nexus/flywheel/pull/73)
- **mini-swe-agent coding harness.** Use mini-swe-agent in place of Hermes for the agent stage while keeping the pinned checkout, patch collection, and independent verifier. A run stopped by a harness limit can still have its patch checked, but it does not count as a pass. [PR #66](https://github.com/genesis-nexus/flywheel/pull/66)
- **Coding harness benchmark and results dashboard.** Compare harnesses on the same tasks, model, and verifier. The benchmark records pass/fail, tokens, estimated cost, and elapsed time. Its read-only, loopback dashboard shows per-harness comparisons, a per-task pass/fail matrix, and individual run details. See the [benchmark guide](../benchmarks/coding_harness/README.md). [PR #66](https://github.com/genesis-nexus/flywheel/pull/66) · [PR #67](https://github.com/genesis-nexus/flywheel/pull/67)
- **Intake pause switch.** Set `FLYWHEEL_PAUSE=1` in the intake service’s environment or create `.flywheel/PAUSE` under the Flywheel root to stop new launches from intake. Polling can continue and queued work stays queued; already launched runs are not canceled. Clear the pause to resume dispatch. [PR #68](https://github.com/genesis-nexus/flywheel/pull/68)
- **GitHub brief template.** The Flywheel brief asks for one small patch, observable acceptance criteria, a test command that can fail, and explicit scope boundaries. [PR #69](https://github.com/genesis-nexus/flywheel/pull/69)
- **Draft PR body.** Published drafts reference the source issue when available and include file counts, verification status, a run ID, and the verified patch digest. The body names the harness and model, and includes timing and token counts when available. It does not copy raw logs or patch text. Publishing still requires reviewer approval and does not merge the PR. [PR #71](https://github.com/genesis-nexus/flywheel/pull/71)
- **Subscription connections.** The Copilot CLI launcher can request Copilot Fusion at Standard effort (`--copilot-cli fusion`) if the account is eligible. Named ChatGPT accounts can use separate bridges on a headless host. See the [subscription setup guide](../desktop/subscriptions/README.md). [PR #56](https://github.com/genesis-nexus/flywheel/pull/56) · [PR #73](https://github.com/genesis-nexus/flywheel/pull/73)

### Configuration changes

- **Worker profile.** Set `agent` to `mini-swe-agent` and `hermes_image` to the mini-swe-agent image. Set `harness_timeout_seconds` for the agent stage, and use `mini.step_limit`, `mini.cost_limit`, `mini.wall_time_limit_seconds`, and `mini.command_timeout` for mini-swe-agent limits. Hermes remains the default. [PR #66](https://github.com/genesis-nexus/flywheel/pull/66)
- **Subscription profile.** Keep `model`, `subscription.provider`, and `subscription.owner`. For ChatGPT, use `subscription.account` to select one named account or `subscription.accounts` to opt in to pooling, not both. The pool accepts `subscription.cooldown_minutes` and `subscription.max_wait_minutes`. Personal subscription profiles run offline in the worker container and do not use `base_url` or `key_env` in the profile. [PR #73](https://github.com/genesis-nexus/flywheel/pull/73)
- **Publisher base branch.** Set `base_branch` to `release/2` in the operator-managed GitHub publisher profile to target that branch rather than `main`. In console-managed setup, override the repository default under **Target branch and webhook updates**, then restart. Start a new run against the intended base: publishing refuses a draft if the target branch has moved from the verified base. [PR #69](https://github.com/genesis-nexus/flywheel/pull/69) · [PR #71](https://github.com/genesis-nexus/flywheel/pull/71)

### Known gaps and exclusions

- The work tracked in [issue #74](https://github.com/genesis-nexus/flywheel/issues/74) and [issue #75](https://github.com/genesis-nexus/flywheel/issues/75) is still open and is not included in Release 2.
- Real harness installs and live subscription benchmark runs still need qualification. The benchmark tooling is included, but it does not establish comparative performance on live accounts. [PR #66](https://github.com/genesis-nexus/flywheel/pull/66) · [PR #67](https://github.com/genesis-nexus/flywheel/pull/67)
- Headless ChatGPT sign-in still needs live confirmation that the provider accepts the pasted callback. Check inference before relying on a new connection; successful sign-in and model listing alone do not prove inference works. The separate Codex CLI trial adapter is not included. [PR #73](https://github.com/genesis-nexus/flywheel/pull/73)
