# How Flywheel builds Flywheel

Use self-build for small, well-scoped changes to Flywheel itself. A human reviews the brief before launch, an independent verifier checks the worker’s patch, and a human decides whether to publish it as a draft pull request.

## Set up the `flywheel-ready` trigger

Set up Hermes and draft PR publishing for the Flywheel repository using the [workspace setup guide](Workspace-Setup.md). In **Setup → Set up intake**, choose **GitHub issue to draft PR**, select the source connection and assign a human reviewer. Confirm the ready label is `flywheel-ready`. Under **Advanced settings → When to start**, select **After inbox review** rather than automatic launch. Choose **Preview**, then **Enable source**.

## Install the self-build verifier

The built-in patch check only checks Git whitespace and conflict markers. For self-build, use project tests so `tests_passed` also reflects the offline Python checks.

From the root of a **trusted, reviewed Flywheel checkout**, build the verifier on the same container engine the coding worker uses. Never build it from an agent candidate: the image contains the trusted tests and check script.

```sh
docker build -f runner/images/self-build-verifier.Dockerfile -t flywheel-self-build-verifier:local .
```

Use `podman build` instead if the worker uses Podman. In the coding profile, set:

```json
{
  "verification": "custom",
  "verifier_image": "flywheel-self-build-verifier:local",
  "check": "/opt/checks/self-build-check.py"
}
```

For an operator-managed profile, see [coding worker setup](Integrations.md#hermes-coding-worker). In local Hermes settings, choose **Advanced settings → Verification mode → Project tests** and enter the image and check path. The image must already be installed on the worker's engine.

The runner reconstructs the exact candidate in an offline container and launches the image-installed check with the candidate as its initial directory. The check runs its own tests under `/opt/checks`, pointing them at the candidate with `FLYWHEEL_TEST_ROOT`, and reports the suites and any failing cases in the run evidence. Rebuild from a trusted checkout when you want to update the installed tests.

## Launch a reviewed brief

Add `flywheel-ready` to the GitHub issue. The label makes the issue eligible; it does not authorize a run. Select **Pull now** on the enabled source to check immediately, then open the issue in **Intake inbox**. Review or edit the **Build brief** so it asks for one change with clear acceptance criteria. Check the limits below before selecting **Launch reviewed brief**.

## Verify and publish a draft PR

The worker prepares a candidate patch against the pinned base revision. The independent verifier checks the candidate and records its results. The assigned reviewer opens the issue under **Work intake → Task board → In review** and inspects the **Candidate diff** and verification output. If the candidate passes verification and meets the brief and limits, choose **Approve**, reopen the issue card, and choose **Open draft PR**.

Self-build publishes draft PRs only. A human reviews the draft in GitHub and decides whether to merge it. An agent never merges a PR.

## Patch limits and human-led changes

- **One brief, one patch.** Keep the full patch under 24 KB and cap each execution stage at 600 seconds. If a stage has a shorter configured timeout, use that limit. If the work won’t fit, stop and ask a human to narrow the brief rather than raising the limits.
- Do not change [`.github/workflows/check.yml`](../.github/workflows/check.yml) through self-build, even to make a candidate pass.
- Rust core and security code are human-led. Route briefs that touch either area to a human maintainer instead of launching them through self-build.

## Two attempts, then park the brief

Allow two attempts total per brief: the initial attempt and at most one rework attempt. If neither yields an acceptable patch, park the brief: stop retrying and record the reason and run reference on the GitHub issue for human follow-up. Do not relabel or re-pull the issue to reset the count.

## Where run evidence lives

In **Work intake → Launch history**, find the reviewed brief, its **Captured source revision**, and the associated run. Choose **Inspect run** to see activity and run artifacts. The run records the pinned base revision, candidate diff, patch digest, and independent verification output. After publishing, the task card shows the draft PR number and link.

## Pause or resume intake

The stop switch is manual: open **Work intake → Sources → Connected sources**, find the Flywheel **GitHub issue to draft PR** source, and select **Pause**. Confirm the source shows **Paused**. This disables the intake source, stopping new admissions without deleting history. It does not cancel runs that have already launched. Select **Resume** on the source when you are ready to admit work again.
