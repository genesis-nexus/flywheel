# Flywheel workflow improvements

## Delivery order

Keep each feature independently reviewable. Use a small pilot repository and the existing demo workflow to qualify changes before expanding use. The stages below are proposed engineering work, independent of the initial release.

| Priority | First deliverable | Acceptance for the feature |
| --- | --- | --- |
| 1. Compare review attempts | Record the attempt and approval step that a reviewer sent back. Show the note and changed evidence when the run returns to that step. For Hermes coding, compare the prior reviewed candidate with the current one using their pinned Git base and independent check results. | A reviewer can find the corrected line and tell whether the check passed from the approval screen. Unrelated users cannot query the comparison. A decision from an older attempt is rejected. A UI workflow pairs screenshots from the same journey on the two revisions. |
| 2. Save a successful run as a recipe | Export an approved outcome as a versioned manifest containing workflow and skill revisions, trigger type, runner requirements, verifier and reviewer role. Import it disabled. Bind the destination repository, reviewer, credentials and budget at import. | A second operator can preview a sample input, inspect the proposed run and enable the recipe. Preview creates zero runs and zero PRs. Replaying the same event after activation admits one run. The exported file contains no credentials, run evidence or private notes. |
| 3. Conditional checks and targeted rework | Add an optional route based on a structured changed-files result. Start with a browser check for UI files and a join at the existing approval step. Record which steps ran or were skipped. Then allow a reviewer to select an eligible rework step. | Existing ordered templates still execute identically. A UI change triggers the browser check. A docs-only change skips it. Retrying a check revalidates its dependent evidence, preserves the budget and cannot reuse an approval for changed output. |
| 4. Trial a workflow revision | Compare current and proposed prompt or skill revisions with the existing paired benchmark. Pin the source, model, allowance and verifier. Start with the ten coding fixtures and report acceptance, reviewer intervention, elapsed time and cost per accepted fix. | The report counts every failed or retried trial, identifies missing usage, and links each result to its evidence. The owner can promote a candidate or roll back future runs. Existing runs retain their original revisions. Use PR #43’s richer telemetry where available. |
| 5. Add an Agent Client Protocol adapter | Put one ACP subprocess adapter in the worker. Implement initialization, turns, progress events, cancellation and declared capability checks. Qualify one additional agent against the same issue and verifier used for Hermes. | The second runtime produces reviewable evidence on a pinned task. Cancellation terminates it, the run budget is enforced, missing metering is visible, and the existing reviewer and publisher retain control of publication. |

## First implementation and remaining pilot work

This change implements the review note, artifact text comparison, grade comparison and a Git tree diff for Hermes coding rework. The worker reconstructs both candidates in an offline helper and stores the diff alongside the new candidate. It reuses the proof from the last reviewer-requested attempt even if an automatic retry intervened. If the base changed or comparison fails, the current evidence remains reviewable. Snapshots that predate the new review record gain a baseline on their next request for changes.

The launcher's browser worker now records PNG evidence for the release-preparation journey. Each capture identifies the revision, viewport and submitted form step. Set `FLYWHEEL_BROWSER_CHECKOUT` to an operator-controlled Git checkout containing `examples/acceptance.html`. The worker resolves `FLYWHEEL_BROWSER_REF` (default HEAD) to a commit before reading the page. Without a checkout, the bundled page is identified by its content hash. This pilot covers a self-contained HTML page; network dependencies are blocked. The owner and current assigned reviewer can view authorized evidence through the console.

Run `python tests/browser_rework.py` after building Flywheel and installing Playwright Chromium. The pilot drives the real launcher, worker and approval screen through three commits. The first hides the confirmation and has a yellow button. The second fixes the confirmation and leaves the button yellow. The third fixes the button. The regression checks the displayed PNG pixels, baseline changes and access after approval. Human decision time and reviewer usability still need an operator session.

## Conditional browser checks and targeted rework

Start the launcher with Playwright Chromium installed. Set `FLYWHEEL_BROWSER_CHECKOUT` to an operator-controlled Flywheel checkout and `FLYWHEEL_BROWSER_BASE` to the base commit or ref. `FLYWHEEL_BROWSER_REF` selects the candidate and defaults to HEAD.

```sh
FLYWHEEL_BROWSER_CHECKOUT="$PWD" FLYWHEEL_BROWSER_BASE=main \
  python scripts/dev.py --with-browser --trusted-host-fixtures
```

Choose **Review UI changes** in Workflows. The first step resolves both commits and records the files that differ between their trees. The included journey watches `examples/acceptance.html`. In the designer, the browser step accepts exact repository paths and directory prefixes ending in `/`, one per line. The approval history shows the routing decision and candidate commit. Large or unrepresentable file lists run the check conservatively.

**Retry browser check on this revision** reuses the original Git comparison and opens a fresh attempt and approval for the same commit. **Request changes** recomputes the Git comparison and can pick up a new candidate. Each browser execution uses the normal lease, attempt limit and remaining run budget. This first route covers the built-in release form and a single browser step between Git comparison and approval.

## Implementation references

- Review transitions and approvals live in `crates/engine/src/lib.rs` and `apps/flywheel/src/store.rs`. The consoles share `ui/app.js`. Hermes sessions and independent verification live under `runner/`.
- Recipes can build on the workflow template registry and `intake/` source preview and admission. Conditions belong in the workflow schema and engine, with migration coverage for saved templates.
- Revision trials can reuse `benchmarks/workflows.py`. ACP should enter through the adapter contract and worker lease so all runtimes share verification and approval.
- [LoopForge workflow routing](https://github.com/Tencent/LoopForge/blob/87e0b5cf59ca79b0f019053111cac537c7cbcdf8/docs/sop-conditional-routing.md) · [LoopForge revision trials](https://github.com/Tencent/LoopForge/blob/87e0b5cf59ca79b0f019053111cac537c7cbcdf8/docs/rsi-workbench.md) · [OpenHands ACP support](https://github.com/OpenHands/openhands/blob/2c4f474509b1d9c7ce89f3420dcd33bbf3269396/docs/ACP_AGENTS.md) · [Flywheel PR #43](https://github.com/genesis-nexus/flywheel/pull/43)
