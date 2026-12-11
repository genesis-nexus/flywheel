# How Flywheel builds Flywheel

Use self-build for small, well-scoped changes to Flywheel itself. A human reviews the brief before launch, an independent verifier checks the worker’s patch, and a human decides whether to publish it as a draft pull request.

## Configure the self-build verifier

Build the verifier from a **trusted** Flywheel checkout, never from an agent's candidate. From the checkout root, run this on the worker (use `podman` instead of `docker` if that is the configured engine):

```sh
docker build -f runner/images/self-build-verifier.Dockerfile -t localhost/flywheel-self-build-verifier:local .
```

Set these fields on the coding profile:

```json
{
  "verification": "custom",
  "verifier_image": "localhost/flywheel-self-build-verifier:local",
  "check": "/opt/checks/self-build-check.py"
}
```

In the worker setup UI, select **Project tests** for **Verification mode**, then enter the **Test container image** and **Test command** shown above. The image must already be available on the worker; for a published image, prefer a digest reference. Rebuild from a reviewed revision when updating the bundled tests.

The runner reconstructs the submitted patch in a separate offline container and starts the `/opt` check with that checkout as its initial directory. The check runs the Python suites baked into `/opt/checks/tests`, not test entry points from the candidate. It reports the status of each test file and a short result in the PR evidence. The offline subset covers the issue brief template, build capacity and contracts, coding profile and patch reconstruction, and repository-context usage accounting. It is not full CI and needs no Rust hub, external services, or network. In contrast, `verification: patch` only checks that the patch applies and passes Git's whitespace and conflict-marker checks; it does not run tests.

To test the check itself without building an image, run `python3 tests/self_build_verifier.py` from the checkout root.

## Set up the `flywheel-ready` trigger

Set up Hermes and draft PR publishing for the Flywheel repository using the [workspace setup guide](Workspace-Setup.md). In **Setup → Set up intake**, choose **GitHub issue to draft PR**, select the source connection and assign a human reviewer. Confirm the ready label is `flywheel-ready`. Under **Advanced settings → When to start**, select **After inbox review** rather than automatic launch. Choose **Preview**, then **Enable source**.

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
