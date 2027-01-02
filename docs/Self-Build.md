# How Flywheel builds Flywheel

Use self-build for small, well-scoped changes to Flywheel itself. A human reviews the brief before launch, an independent verifier checks the worker’s patch, and a human decides whether to publish it as a draft pull request.

## Set up the `flywheel-ready` trigger

Set up Hermes and draft PR publishing for the Flywheel repository using the [workspace setup guide](Workspace-Setup.md). In **Setup → Set up intake**, choose **GitHub issue to draft PR**, select the source connection and assign a human reviewer. Confirm the ready label is `flywheel-ready`. Under **Advanced settings → When to start**, select **After inbox review** rather than automatic launch. Choose **Preview**, then **Enable source**.

## Write a brief

Start with the [Flywheel brief issue template](../.github/ISSUE_TEMPLATE/flywheel-brief.md). Fill in all five sections:

- **Why**: Explain the problem and why it needs fixing.
- **What to change**: Describe the smallest change that solves the problem in one patch.
- **Acceptance criteria**: List the observable outcomes, give a test command, and say what should make it fail.
- **Out of scope**: Name related changes the patch should leave alone.
- **Files in scope**: List the repository paths the patch may add or change.

### Good small example

- **Why**: Readers setting up intake have to scroll to find how to pause it.
- **What to change**: Add a link from the trigger setup section to “Pause or resume intake” in the same guide.
- **Acceptance criteria**: Run `git diff --name-only`. It lists only `docs/Self-Build.md`. In the rendered guide, the new link in the setup section jumps to the "Pause or resume intake" heading. A wrong anchor or an edit to another file fails the check.
- **Out of scope**: Changes to intake behavior, workflows, or other guides.
- **Files in scope**: `docs/Self-Build.md` only.

### Too large for self-build

“Rewrite all setup guides, replace the Rust intake core, and redesign security checks in one patch.” This bundles several changes that are unlikely to fit under the 24 KB patch limit. Split the docs work into smaller briefs and route the Rust core and security paths to a human maintainer; those changes are human-led even if the patch would fit.

If your coding worker uses multiple ChatGPT / Codex accounts, see [ChatGPT account pool](Integrations.md#chatgpt-account-pool) for profile settings and what to do when no account is free.

## Launch a reviewed brief

Add `flywheel-ready` to the GitHub issue. The label makes the issue eligible; it does not authorize a run. Select **Pull now** on the enabled source to check immediately, then open the issue in **Intake inbox**. Review or edit the **Build brief** so it asks for one change with clear acceptance criteria. Check the limits below before selecting **Launch reviewed brief**.

## Verify and publish a draft PR

The worker prepares a candidate patch against the pinned base revision. The independent verifier checks the candidate and records its results. The assigned reviewer opens the issue under **Work intake → Task board → In review** and inspects the **Candidate diff** and verification output. If the candidate passes verification and meets the brief and limits, choose **Approve**, reopen the issue card, and choose **Open draft PR**.

Self-build publishes draft PRs only. A human reviews the draft in GitHub and decides whether to merge it. An agent never merges a PR.

## Run the repository's tests in the verifier

With `"verification": "patch"` the verifier only checks that the patch applies cleanly and has no whitespace errors or conflict markers. A patch that breaks the tests still passes, so the run evidence says “Project tests were not run” and the draft PR body shows `tests_passed` as `not run`. To run the repository's tests, build the self-build verifier image and point the self-build coding profile at it:

```sh
docker build -f runner/images/self-build-verifier.Dockerfile -t flywheel-self-build-verifier:<revision> .
```

Build it from the repository root at the revision whose tests you want to pin. Use `podman build` with the same arguments if your profile uses Podman. Then set these coding profile fields:

```json
"verification": "custom",
"verifier_image": "flywheel-self-build-verifier:<revision>",
"check": "/opt/checks/self-build-check.py"
```

- `verification`: `custom` runs `check` instead of the built-in patch check. If you leave it out, the profile uses `custom`.
- `verifier_image`: the image the runner uses to reconstruct the candidate (the base revision plus the submitted patch) and check it. It needs `git`.
- `check`: an executable path under `/opt/` in `verifier_image`. The runner starts it with no arguments, with the reconstructed candidate as the current directory. `/tmp` is the only writable path, up to 512 MB, and programs built there can run. The check has no network, 1 GB of memory, 2 CPUs and 180 seconds. Exit 0 means the tests passed. The first 2000 bytes of its output appear as **Independent check** in the run evidence and the PR body.

The image contains a pinned copy of `tests/` under `/opt/checks/tests/` and the check script, both taken from the revision you built. The check copies the candidate tree into a temporary directory and replaces its `tests/` with the pinned copy. It then runs a fixed set of unit test files there with `python3`. Those tests import the candidate's source, but a candidate can't change or skip them. The fixed set needs no network, Rust hub, built Flywheel binary, container engine or browser. `SUITE` in [`runner/images/self-build-check.py`](../runner/images/self-build-check.py) lists the files.

The pinned copy can't prove new behavior, so test files the patch adds, and `SUITE` files it changes, run a second time from the candidate's own `tests/`. They appear on a separate **New tests** line and must pass too. A new file that runs no tests fails the check. A changed test file outside `SUITE` is listed as `not run here`, because it needs more than this image has.

The check doesn't compile Rust or run browser tests. Those run only in CI, so see [Require CI before a merge](#require-ci-before-a-merge).

The check also runs `docs_refs` and `scope_diff` (pinned copies under `/opt/checks/checks/`) on the candidate patch and the brief; a failure in either fails the check. The output starts with a one-line result, then the names of any failing test cases, then each test file with its status, then a short failure detail.

Rebuild the image when the tests change, and keep the tag tied to the revision so the run evidence shows which tests were pinned.

## Require CI before a merge

Flywheel opens draft PRs and never merges them. If something else merges for you, such as an orchestrating agent or GitHub auto-merge, make GitHub enforce CI, so that a merge can't happen on a review alone:

1. In the repository on GitHub, open **Settings → Rules → Rulesets** and create a branch ruleset for the publisher's `base_branch`.
2. Turn on **Require a pull request before merging** and **Require status checks to pass**.
3. Add the checks from [`check.yml`](../.github/workflows/check.yml): the three `workspace` checks, one for each operating system, and `workflow-memory`.
4. Leave the bypass list empty. An agent that uses an administrator's account can otherwise skip the rule.

## Run self-build against a release branch

1. In the [coding profile](../examples/hermes-coding.json), set `revision` to the full commit SHA at the tip of the release branch (for example, `release/1`). This pins the base for the candidate patch.
2. In the [publisher profile](Integrations.md#operator-managed-publisher-profiles), set `base_branch` to that same branch name (for example, `release/1`). This sets the draft PR target.
3. Restart the console with the updated profiles, then launch and review a new run.

When the reviewer selects **Open draft PR**, the target branch tip must still match the candidate’s pinned base. If they differ, whether because the profiles were out of sync or the branch advanced, the reviewer sees “The target branch moved. Run and review a fresh candidate.” Check that `base_branch` names the intended release branch, update `revision` to its current tip, restart the console, and run and review a fresh candidate.

## Patch limits and human-led changes

- **One brief, one patch.** Keep the full patch under 24 KB and keep each stage within the profile's time limits: `agent_seconds` (default 2700) for the agent and `job_seconds` (default 600 more) for the whole step. See the [coding profile reference](Coding-Profile.md). If a stage has a shorter configured timeout, use that limit. If the work won’t fit, stop and ask a human to narrow the brief rather than raising the limits.
- Do not change [`.github/workflows/check.yml`](../.github/workflows/check.yml) through self-build, even to make a candidate pass.
- Rust core and security code are human-led. Route briefs that touch either area to a human maintainer instead of launching them through self-build.

## Two attempts, then park the brief

Allow two attempts total per brief: the initial attempt and at most one rework attempt. If neither yields an acceptable patch, park the brief: stop retrying and record the reason and run reference on the GitHub issue for human follow-up. Do not relabel or re-pull the issue to reset the count.

## Where run evidence lives

In **Work intake → Launch history**, find the reviewed brief, its **Captured source revision**, and the associated run. Choose **Inspect run** to see activity and run artifacts. The run records the pinned base revision, candidate diff, patch digest, and independent verification output. After publishing, the task card shows the draft PR number and link.

## Pause or resume intake

To pause just the self-build source, open **Work intake → Sources → Connected sources**, find the Flywheel **GitHub issue to draft PR** source, and select **Pause**. Confirm the source shows **Paused**. This disables the intake source, stopping new admissions without deleting history. It does not cancel runs that have already launched. Select **Resume** on the source when you are ready to admit work again.

### Stop everything at once

Create `.flywheel/PAUSE` at the root of the Flywheel checkout, or start the intake launcher with `FLYWHEEL_PAUSE=1`. Either switch blocks new intake dispatch across all sources. It does not cancel running runs or stop the poller from recording items from enabled sources. Unlike the **Pause** button on a source, which disables that source and stops its scheduled polling, the global pause leaves source settings unchanged. To resume dispatch, remove `.flywheel/PAUSE` if it exists and, if the launcher was started with `FLYWHEEL_PAUSE=1`, unset the variable (or set it to `0`) and restart the launcher. If both switches are active, clear both; sources paused individually still need **Resume**.
