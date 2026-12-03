# Flywheel repository builds · execution plan

**Pilot outcome.** A developer admits one Jira defect, confirms its criteria and destination, and receives a draft GitHub PR with a regression test that fails on base and passes on the proposed head. The private intake card shows the exact revision, evidence, spend and required decision. A lost publication receipt leaves a visible reconciliation action. The system can recover without opening a second PR.

**Architecture decision.** Flywheel owns the source snapshot, business run, budget reservation, human decision and completion. One backend owns execution leases, attempts, cancellation, validation evidence and trusted publication for an accepted build. Qualify Helios/Eos first. Choose the Flywheel-owned isolated native route if the delegated guarantees cannot be established. The text-only runtime continues serving existing workflows. A failed submission response is reconciled with the original backend.

[Read the 15 work packages and their acceptance tests](work.md)

## Start a Codex session

The shared integration branch is `integration/repository-builds`. It starts from the isolated runtime in [PR 1](https://github.com/genesis-nexus/flywheel/pull/1) at `e7fea33`. The reviewed main baseline was `d4ee2eb`. [PR 2](https://github.com/genesis-nexus/flywheel/pull/2) adds optional memory and is only a prerequisite for FW15. The integration branch can advance independently of either PR. The integrator reconciles their accepted revisions before promotion to main.

On a machine with Python 3.9+, Git and access to this repository, a fresh clone can use the following commands. In an existing clone, fetch the integration branch and use a separate worktree for it.

```sh
git clone --branch integration/repository-builds https://github.com/genesis-nexus/flywheel.git
cd flywheel
python3 docs/plans/repository-builds/sessions.py board --refresh
python3 docs/plans/repository-builds/sessions.py prompt FW01
```

Give each session one ticket. These three assignments can start immediately.

| Session | Starting assignment | Hand off to |
| --- | --- | --- |
| Contract | [FW01](work.md#fw01--freeze-the-build-contract-and-examples) freezes identities, receipts, schemas and view fixtures. | Storage, backend, delivery, validation and UI |
| Backend qualification | [FW02](work.md#fw02--qualify-the-backend-and-choose-one-pilot-route) selects a verifiable execution route and records gaps. | Backend implementation and the live pilot |
| Test fixtures | [FW03](work.md#fw03--build-a-deterministic-jira-and-git-test-fixture) creates the source, functional bug, Git fixture and lost-response switches. | Backend, delivery, validation and UI |

A copyable instruction for a new Codex session follows. Replace FW01 and the session label for the other two assignments.

> Work in genesis-nexus/flywheel on FW01 from integration/repository-builds. Read docs/plans/repository-builds/README.md. Refresh the board, claim FW01 with your own session label, create the suggested worktree, and implement the output of sessions.py prompt FW01. Run the acceptance checks, include the handoff, and open a PR against integration/repository-builds. If someone already owns FW01, report its branch and stop before editing.

## Claim, hand off and resume

1. Run `python3 docs/plans/repository-builds/sessions.py claim FW01 --session design-session-a` from the plan checkout. Use your normal Git identity. The helper refreshes the shared refs, checks dependencies, and creates `build-plan/FW01` with a unique claim commit. Git accepts the push only if that branch is absent. Two sessions racing for it get one winner. A losing session refreshes the board and selects another ready ticket.
2. Run the two commands printed by the helper to create an isolated worktree. Implement only the ticket and its test. Each card names its write areas. New modules can live inside those areas. For a necessary shared registration in a manifest, lockfile, module declaration, route table or CI file, propose the exact small patch in the ticket PR. The integrator serializes those hunks, picks merge order and checks the combined build. Contract changes go through an explicit contract amendment with affected owners before dependent merges.
3. Add `docs/plans/repository-builds/handoffs/FW01.md` to the ticket PR using the template below. Open that PR against `integration/repository-builds`. Keep a blocked ticket in draft and record the exact external dependency in its PR. The integrator merges the handoff together with the implementation after its acceptance evidence passes. A fixture result and a live result have distinct labels.
4. Run `board --refresh` after merges. **DONE** comes from a ticket-specific handoff on the integration branch. **CLAIMED** comes from its topic branch. **WAIT** names unmerged dependencies or a missing feature. **READY** permits a claim. A ticket PR containing an unmerged handoff leaves dependants waiting. Session restarts reuse the existing branch and PR. The first branch commit records the session label. Only the integrator reassigns abandoned work after checking with the previous owner. Preserve its commits and resume on the same branch.
5. For a Codex environment without shell Git write access, have the designated integrator claim the branch using the same command, then assign that existing branch to one session. The plan can also be read directly on GitHub. No shared checklist needs simultaneous edits.

### PR handoff template

```md
Ticket and branch
Baseline integration SHA and contract version
What another session may now rely on (paths, signatures or fixture IDs)
Acceptance command, environment, exit status and evidence location
Failure cases exercised and observed recovery
Remaining limitations, rollout/rollback notes and downstream tickets
```

## Dependency map

| Milestone | Work that can proceed | Exit evidence |
| --- | --- | --- |
| Foundation | FW01, FW02 and FW03 in parallel | Versioned contract, one backend selection, deterministic fixture |
| Pilot components | FW04 after FW01. FW06, FW07 and FW08 after FW01 + FW03. FW05 also needs the FW02 selection. | Durable events and spend, backend adapter, reconciliation, independent validator, intake and outcomes views |
| Offline pilot | FW09 after FW04–FW08 | Source → run → verified draft PR → decision, including disconnect and privacy tests |
| Live qualification | FW10 after FW09, when staging access is available | One real, capped pilot run and a reconciled lost acknowledgment |
| Shared cloud and ongoing PRs | FW11, FW12 and FW14 can start after FW09 while FW10 awaits access. FW13 follows FW11 + FW12. | Two-replica failover, scoped identity, AWS capacity reservation, cost settlement and bounded follow-ups |
| Optional memory | FW15 after FW09 + FW11 and integration of the accepted memory feature | Only validated completed work teaches the same owner's workflow step |

The readiness calculation uses the `Needs` fields in [work.md](work.md). `python3 docs/plans/repository-builds/sessions.py check` verifies the graph and rejects overlapping declared write areas between tickets that can run concurrently.

## Acceptance and release

The delivery integrator owns cross-ticket validation, merges and release evidence. Keep new functionality behind an opt-in build profile. A user can still launch existing local text workflows with the build backend disabled. Pilot enablement is scoped to a designated owner and test repository. Pooled promotion, automatic merge/deploy and other cloud providers are later product decisions.

| Decision | Required observation |
| --- | --- |
| Accept the offline pilot | FW09 passes against the existing hub and intake entry points. Repeated intake yields one assignment. Replayed progress and receipts settle once. An unauthorized owner cannot enumerate or fetch the private run. A changing head invalidates proof and approval. |
| Enable one staging owner | FW10 has a designated Jira connection, GitHub test repo, model allowance and authorized non-production backend. Inspect identity and isolation boundaries. Demonstrate a real draft PR, a lost acknowledgment and a successful reconciliation. Record external PR visibility separately from private run visibility. |
| Expand to shared cloud | FW10–FW14 have accepted handoffs. Verify failover, owner-scoped ID and evidence authorization, pre-launch capacity reservation, actual cost, and the age/owner of unresolved deliveries. Compare queue and cold-start measurements before paying for warm capacity. |
| Disable or roll back | Disable new build admissions. Drain or fence active attempts, reconcile outstanding publish intents and liabilities, and preserve their audit trail. Restore local text execution immediately. Database rollback requires an observed cutover point and accounting for writes made after it. |

Reference commands used in the existing runtime CI follow. Install the Rust 1.90 toolchain and CI prerequisites for each relevant job. Python fixture tickets add their named commands as part of the work. Linux browser checks use Playwright and Chromium, and sandbox checks use Node 24. Cloud credentials are only required for the explicit staging acceptance.

```sh
cargo +1.90.0 fmt --all -- --check
cargo +1.90.0 clippy --locked --workspace --all-targets -- -D warnings
cargo +1.90.0 test --locked --workspace
cargo +1.90.0 build --locked
python3 tests/smoke.py
python3 tests/intake_smoke.py
python3 tests/sandbox.py
```

Repository entry points include the [engine](../../../crates/engine/src/lib.rs), [transactional store](../../../apps/flywheel/src/store.rs), [runtime boundary](../../Runtime-Security.md), [work intake](../../Work-Intake-Setup.md), [outcome projection](../../../apps/flywheel/src/outcomes.rs), [AWS dispatcher](../../../infra/fargate/dispatch.py) and [CI configuration](../../../.github/workflows/check.yml).
