# Release notes

## 0.2.0

The second release. It turns Flywheel from a workflow demo into something that can run a real coding loop unattended: the agent has a budget it can actually spend, the seats it runs on are pooled and survive failures, the harness is a choice rather than a fixed agent, and the self-build loop has a verifier, a rubric and a publisher it can trust.

`release/2` is the branch. This is the first release the repository ships publicly.

### Runs that can finish

Every wall a run used to hit at a fixed time is now derived from the profile, in the order a run meets them.

- The agent step lease renews from the worker heartbeat and is pinned to `agent_seconds`, instead of expiring 20 minutes after the claim (#189, #192).
- The adapter HTTP timeout comes from the profile's `job_seconds` rather than a fixed 1080 seconds, so a run no longer dies at 18 minutes (#198, #200).
- The agent stage runs to `agent_seconds` and stops only when it is idle, instead of a hard 600-second cap (#162).
- The 24,000-byte patch budget is enforced during the run, with one trimmed retry (#196).
- A timed-out run records per-phase timing and the last output it produced, so the failure can be read afterwards (#126).
- A renewal that hits a transient lock is retried once instead of failing the run (#192).

New profile fields, documented in [Coding-Profile](Coding-Profile.md): `agent_seconds` (default 2700), `idle_seconds` (default 600) and `job_seconds` (default `agent_seconds` + 600).

### Subscription seats

- A pool of ChatGPT accounts, each served by its own headless bridge, with sign-in through a paste-back link (#73, #159).
- Least-used selection, a cooldown after repeated provider errors, and the account named in every event and error message (#134, #132, #135).
- A blocked run says which account and which HTTP status it saw, instead of a bare 502 (#133).
- `desktop/subscriptions/accounts-status.py` prints the pool state for an orchestrator without printing credentials (#63).
- A per-reply usage log and a `usage` command (#106), and a header-name probe that records names only, never values (#107).

### Harness choice

- The coding worker takes a harness switch, with adapters for Hermes, pi, opencode, goose and mini-swe-agent (#54, #56).
- An ACP (Agent Client Protocol v1) driver for Hermes, opencode, goose and pi, pinned and tested (#120).
- A benchmark runner that runs one task set across harnesses on the same seat and model, scores with the independent verifier, and records pass/fail, tokens, cost and wall time (#62). Results dashboard with cache hit rate (#139 item 2).

### The self-build loop

- A production verifier image that runs the repository's own tests against the candidate patch (#74, #122, #123).
- A rubric check that scores a patch against scope, cited numbers and size (#172), plus `scope_diff.py` (#103) and `docs_refs.py` (#104) checks.
- A brief template with required sections, pinned by a test (#57, #99).
- Issue-driven branches named `flywheel/<issue>-<slug>` (#75) and a draft PR body generated from the run record (#60).
- A pause switch the intake dispatcher honours (#59, #186), so labelling an issue does not always mean launching.
- Publisher preflight that refuses to publish when the base branch does not match the pinned revision (#101).

### Console

- A light theme with role-named colour tokens, WCAG AA, remembered per browser (#155).
- Run activity grouped by step and attempt, with model and tool usage per run.
- Metrics page: retrieval volume, hit rate, latency, context budgets and fallbacks, plus SQLite and graph sizes.

### Public readiness

- README rewritten around one run and its evidence, with a setup guide and an illustrated walkthrough (#146).
- `SECURITY.md`, `CONTRIBUTING.md`, a pull request template, bug and feature request templates, dependabot (#144, #145), `.gitignore` for local state and secrets.
- MIT licence at the root.
- Python 3.12 is the stated floor everywhere; the earlier 3.9 claim was never tested.

### Known limits

- `release/2` is merged to `main` before the release is tagged; both branches carry the same tree.
- Per-repository memory (#206) and the lesson library (#209) are merged but **off by default**. Memory runs only when a coding profile's `toolsets` lists `memory`; lessons are captured, mounted and pointed at only when the profile sets `lessons: true`. With the defaults, neither creates a directory, mounts anything, changes the instruction or ingests anything. Turning memory on lets a repository's agent write text that a later run of the same repository reads back into its prompt, with Hermes' strict scanner as the only barrier between the two, so enabling it is a deliberate operator decision.
- Rust core changes in this release were reviewed by a second model, not by a person.
- Continuous integration runs the matrix in `.github/workflows/check.yml`; the release archives in this release were built and smoke-tested on the release host, not by CI.
