# Repository build work packages

Each section is a complete assignment. Paths below the repository root are existing or proposed write areas. Every session also owns its own handoff document. The test commands under each ticket that refer to new files are deliverables of that ticket. Run them from the repository root.

## FW01 — Freeze the build contract and examples
Needs: none
Owns: contracts/build-v1/, tests/build_contract.py

**Deliver.** Define a versioned, language-neutral contract with schemas, examples and a standard-library conformance test. Cover submit, accepted/lookup, ordered progress, cancel/ack, validation, publish intent, per-effect receipt, usage and terminal outcome. Define duplicate, stale, unknown and unsupported responses. Publish a fixture for the owner-visible build view so the UI can develop independently. Existing text adapters keep their current wire format.

**Decisions.** The hub mints an operation ID per authorized logical build revision. Transport retries and worker replacement reuse it. Freeze admitted inputs in a canonical digest. Reusing the ID with another digest is a conflict. Bind principal, repo, source revision, base SHA, image or runtime identity, contract digest, budget and evidence audience. A validated output has its own head SHA. A new head invalidates validation and approval. The backend fences execution attempts. The hub owns business state, the reservation and final decision.

**Acceptance.** Round-trip good examples. Reject mismatched identity, changed digest, stale attempt and a sequence gap presented as complete. Distinguish no change, cancelled, failed, awaiting reconciliation and verified draft PR. Show how a legacy text receipt still decodes. Run `python3 tests/build_contract.py`. Hand off version, fixture paths and one worked retry exchange.

## FW02 — Qualify the backend and choose one pilot route
Needs: none
Owns: docs/build-backends/

**Deliver.** Produce a capability matrix and a recorded selection for the pilot. Evaluate the optional Helios/Eos adapter first. Verify submit-or-lookup by stable operation ID, event replay, cancellation semantics, repo and owner scoping, enforced sub-budget, isolation, pinned build inputs, trusted delivery and lookup after a lost receipt. Cite a versioned interface or a sanitized operator-confirmed transcript for each supported claim. Never infer private endpoint names from the architecture review.

**Fallback.** Where the interface, access or required guarantees cannot be verified, select a Flywheel-owned isolated native worker for this pilot. Record the missing capability and the evidence that would reopen the decision. Choose the route before dispatch. An unreachable backend with an accepted job stays its execution authority while the hub reconciles. Both routes keep the same contract. Helios changes, if needed, are a separate project.

**Acceptance.** A second session can implement one route from the handoff. Supply a capability-to-evidence table, exact adapter boundary, credential holder, destination allowlist and identity of the publisher. A simulator alone earns fixture status. No private walkthrough, credentials or live transcripts containing customer data go in Git.

## FW03 — Build a deterministic Jira and Git test fixture
Needs: none
Owns: tests/fixtures/repository-builds/, tests/build_fixture.py

**Deliver.** Create a synthetic Jira defect with a duplicate observation and a changed revision, two repository users and one reviewer. Generate a tiny disposable Git repository containing a reproducible functional bug and deterministic toolchain. Supply the test patch and known fix separately. Expose base and fixed SHAs from the fixture setup. Provide controllable doubles for GitHub branch creation, draft PR lookup, delayed receipts and a provider usage report.

**Acceptance.** On a clean machine with Git and Python, the same regression test fails for the expected assertion on base and passes on fixed code. The fixture can accept a push or PR then drop its response, and can report a conflicting head. It needs no cloud credentials or paid services. Run `python3 tests/build_fixture.py`. Hand off entry points and fault switches.

## FW04 — Persist build progress, reservations and recovery
Needs: FW01
Owns: apps/flywheel/src/store.rs, apps/flywheel/src/build_store.rs, crates/engine/src/lib.rs, crates/engine/tests/build_lifecycle.rs

**Deliver.** Extend the authoritative SQLite transaction to bind intake/run/step and operation ID to one backend assignment. Serialize budget admission and event application. Persist accepted sequence, cancellation, publish intent, observed receipts, unresolved spend and terminal state. Handle duplicate, missing and out-of-order events. For an owned native worker renew its attempt lease, fence expired attempts and resume only safe pre-delivery work. For delegated execution renew observation or poll by ID and let the backend control its own leases. An observation timeout must never launch a second build.

**Acceptance.** Use a fake clock. Race two claims against one remaining allowance, crash after commit, replay events across restart and send a stale receipt. Assert one assignment/reservation, monotonic progress, zero double settlement, retry only before a side effect and retained unresolved liability. Exercise legacy run snapshots. Run `cargo +1.90.0 test --locked --workspace`. Hand off storage methods, transitions and migration behavior. Any module registration needed for compilation uses the shared-file procedure in the README.

## FW05 — Implement the selected isolated build backend
Needs: FW01, FW02, FW03
Owns: crates/adapters/src/build_backend/, runtime/native-build/, tests/build_backend.py

**Deliver.** Implement the selected FW02 route behind the v1 contract and a fake transport. For Helios, submit once, look up on timeout, resume acknowledged progress and propagate cancellation. For the independent route, run one untrusted job per isolated container/task, pinned checkout and image, with an ephemeral workspace, bounded resources and brokered provider/dependency access. A trusted supervisor owns the narrow grant. A checkout or test process receives no publisher, hub or cloud credentials. Preserve the text-only Wasm path.

**Acceptance.** Exercise cancellation, lost submission acknowledgment, denied repo, unsupported contract version, missing isolation and backend outage. No downgrade to a shell or switch to a second backend on timeout. Native checks run in the restricted image. Delegated checks include a contract replay and identify which guarantees require live qualification. Run `python3 tests/build_backend.py`. Hand off the concrete driver and required deployment settings.

## FW06 — Reconcile publication across lost receipts
Needs: FW01, FW03
Owns: crates/adapters/src/build_delivery/, tests/build_delivery.py

**Deliver.** Implement delivery/reconciliation against FW01 contracts. In delegated mode the authorized backend publishes and Flywheel consumes its verified receipt or requests reconciliation. In Flywheel-owned mode a trusted publisher serializes the target branch, records intention and verifies expected prior and proposed head. Separate branch push and draft PR creation. Use repo, expected head/base refs and operation identity to locate the existing PR. Return confirmed, conflict or unresolved with an assigned operator action. FW04 owns durable hub writes.

**Acceptance.** Stop after intent, after the push and after PR creation. Replay when each response is lost. Count external effects and verify one logical PR, no duplicate opening, no overwrite of a conflicting branch, and correct handling of ambiguous or stale evidence. Cancellation after intent triggers reconciliation. Run `python3 tests/build_delivery.py`. Hand off receipt examples and the identity used for each lookup.

## FW07 — Validate on a fresh checkout and bind the proof to a head
Needs: FW01, FW03
Owns: runtime/build-validation/, tests/build_validation.py

**Deliver.** Consume structured acceptance criteria and operator-approved command profiles. Run validation on an isolated, fresh checkout with pinned test inputs and explicit time/resource limits. For a defect run the same regression test against base and proposed head. Record assertion/exit evidence, head and contract digest, log artifact digest and bounded redacted summary. Verify that base failure exhibits the stated regression. A broken setup is inconclusive. A delegated backend can supply equivalent independently generated evidence.

**Acceptance.** Test a genuine fix, a passing base, an infrastructure error, a narrative claiming success with a failing test, and a head swap. Only valid base-fail/head-pass evidence satisfies the defect gate. The validator cannot publish. Run `python3 tests/build_validation.py`. Hand off a validator receipt and its invalidation rule.

## FW08 — Show the contract and results on the existing intake board
Needs: FW01, FW03
Owns: intake/board.js, intake/board.css, intake/workspace.js, ui/assets/outcomes.js, ui/assets/build-evidence.js, tests/build_cards.py

**Deliver.** Use the existing Jira intake card and outcomes views in both consoles. Render the source revision, confirmed repository and criteria, proposed publication audience, exact head and validation, reviewer decision and reconciler action. Develop against the frozen view fixtures. Use the established lanes. An uncertain delivery appears in Blocked, an actionable decision in In review and a verified terminal run in Done. Give the assigned reviewer only the current evidence allowed by the hub. UI filtering never grants access.

**Acceptance.** Reopen the same card after refresh. Exercise confirmed draft PR, unknown publication and stale head in local and central views. A foreign owner sees no run detail, and a reviewer has no link revealing private history. Browser tests use the fixture projection until FW09 connects the API. Run `python3 tests/build_cards.py`. Hand off selectors and view fields.

## FW09 — Wire the complete pilot and prove recovery offline
Needs: FW04, FW05, FW06, FW07, FW08
Owns: apps/flywheel/src/, crates/adapters/src/lib.rs, crates/engine/src/lib.rs, intake/board.py, intake/gateway.py, intake/store.py, templates/, ui/assets/designer.js, ui/app.js, ui/index.html, tests/build_pilot.py, .github/workflows/check.yml

**Deliver.** Register the approved backend and build, validation and approval steps through normal workflow design, intake, worker, API and UI entry points. Derive owner and repo grants server-side. Persist an accepted Jira snapshot and reuse the receipt on duplicate pulls. Connect the backend, publisher/observer, validator, owner/reviewer projections and final accounting. Keep native builds opt-in and support existing templates, artifacts and historic snapshots. Add the new test commands to CI with their real runtimes and fixtures.

**Acceptance.** Run the end-to-end pilot including actual local Git and sandbox execution for the native route. For the delegated route use the fixture endpoint and mark it simulated. Cover duplicate intake, lost acceptance/PR acknowledgment, cancellation, stale head, cross-owner access via list/direct/event/artifact endpoints, and two jobs racing for one allowance. Verify text-only workflows still complete when the build backend is disabled. Run `python3 tests/build_pilot.py` plus the existing CI matrix. Hand off a machine-readable event trace and PR identity with fixture data. This is the offline milestone.

## FW10 — Qualify one private non-production pilot
Needs: FW09
Owns: docs/build-pilot/

**Deliver.** Use one explicitly designated test repo, Jira source, local console and non-production AWS environment. Record the selected backend, pinned image or deployed version, scoped service identities, cost limit, operator and cleanup. Check entitlement and connectivity first. An unprovisioned account, missing Jira token, unavailable backend owner or unavailable authorized test repo leaves this ticket externally blocked. Attach a sanitized record of the missing prerequisite and keep fixture development available.

**Acceptance.** Run a Jira defect to one draft PR, verify the regression proof and reviewer access in both UIs, lose an acknowledgment, reconnect, and account for the external effect and cost. Verify a second user in that repo cannot read the private run. Demonstrate deny-by-default egress or the corresponding delegated control, cancellation, and a return to text-only operation. Retire test resources and archive sanitized evidence. Only the observed route qualifies. Live testing needs an operator-authorized environment and publication allowance.

## FW11 — Make central orchestration transactional across replicas
Needs: FW09
Owns: apps/flywheel/src/store.rs, apps/flywheel/src/build_store.rs, apps/flywheel/src/central_store/, db/, intake/store.py, tests/central_failover.py

**Deliver.** Add opt-in shared PostgreSQL orchestration storage for hosted hubs. Keep SQLite for local use. Inventory every writer and reader including intake, outcomes, approvals, reservations and outboxes. Migrate and verify historic state, source receipts and owner predicates. Where the memory extension is installed, expose its completed-evidence outbox through the authoritative store interface. Keep pgvector recall separate. Use one writer authority per rollout, a drain point, a backup, parity checks and an explicit rollback boundary.

**Acceptance.** Two hub processes contend for one intake item, last budget slot and approval. Terminate one after commit and fail over. Verify unique admission, a single active assignment, stable accounting, owner isolation and intact history. Rehearse migration and restore on a copy, including a legacy SQLite-only database. Document what must be replayed if production has accepted new writes after cutover. Run `python3 tests/central_failover.py` against a real PostgreSQL service plus local SQLite regression tests.

## FW12 — Add shared SSO and short-lived worker grants
Needs: FW09
Owns: apps/flywheel/src/identity/, apps/flywheel/src/config.rs, tests/build_identity.py

**Deliver.** For hosted hubs, map verified identity-provider issuer/subject to an owner. Issue expiring, audience- and target-bound worker and publisher grants, support rotation and revocation, and audit issuance and use. Keep the isolated worker separate from human and reviewer roles. Preserve developer bootstrap for local use. Apply ownership before lookup and projection across run lists, direct IDs, subscriptions, receipts and evidence downloads. Use the shared-file procedure for route wiring.

**Acceptance.** Test two owners on the same repo, an assigned reviewer, a revoked worker and a valid token minted for the wrong target. Verify denials on both access paths, grant expiry across reconnect, and redaction from transcripts and logs. Run `python3 tests/build_identity.py` with a local signing fixture. Live federation remains an explicit rollout check.

## FW13 — Reserve AWS capacity before launch and settle real costs
Needs: FW11, FW12
Owns: infra/fargate/, apps/flywheel/src/capacity/, tests/build_capacity.py

**Deliver.** Atomically reserve a physical task slot before RunTask in the Flywheel-owned AWS route. Include starting tasks, reconcile AWS task lifecycle after ambiguous responses, and carry one reservation across retries. For a delegated route, reserve a logical allocation and consume the backend's physical capacity receipt. Reconcile actual provider usage separately from infrastructure cost. Expose queue wait, cold starts, utilization, unresolved age and cost per accepted PR with owner-safe aggregation.

**Acceptance.** Race two dispatchers against capacity one, drop the RunTask response, reconcile a task that exits before claiming work and account for a delayed usage record. No double reservation or settlement and no unbounded orphan capacity. Run `python3 tests/build_capacity.py` with the fake AWS client and repeat the dispatch scenarios in the authorized staging account before expansion. Use those measurements to decide on warm pools or Spot.

## FW14 — Track PR checks and bounded follow-ups
Needs: FW09
Owns: apps/flywheel/src/outcomes.rs, apps/flywheel/src/pr_checks/, ui/assets/outcomes.js, tests/build_followups.py

**Deliver.** Index repo/PR/head, current checks, reviewer decision and unresolved actions. Consume authorized GitHub events or polling with durable deduplication, serialize updates to the same branch, and cap follow-up rounds and spend. Revalidate when the head changes. Expose an operator handoff when a cap is reached. The pilot produces drafts. Merge and deploy require a separate product decision.

**Acceptance.** Duplicate and reordered events trigger one follow-up for the matching head. A stale successful check cannot approve a newer head. The run stops at the configured budget or round limit. A second owner sees no additional history. Run `python3 tests/build_followups.py`.

## FW15 — Connect opt-in workflow memory to verified outcomes
Needs: FW09, FW11
Requires file: docs/Workflow-Memory.md, apps/flywheel/src/memory.rs, tests/workflow_memory.py
Owns: apps/flywheel/src/memory.rs, memory/, tests/build_memory.py

**Deliver.** Start after the integrator brings the accepted memory implementation from PR 2 or its successor onto the integration branch, including its tests. Reuse its workspace, owner, immutable workflow template and producing-step scope. Learn a reviewer correction only after confirmed completion and satisfaction of required validation. Preserve evidence, bounded recall, retirement and the existing outbox under both supported orchestration stores.

**Acceptance.** Unknown delivery, rejected work, failed validation and an unverified new head cannot teach a lesson. Replay publishes it once. Deny cross-owner and cross-workflow recall. Build execution continues when memory is unavailable. Run `python3 tests/build_memory.py` and the existing pgvector-backed `python3 tests/workflow_memory.py` with the test DSN. This optional ticket can ship after the build pilot.
