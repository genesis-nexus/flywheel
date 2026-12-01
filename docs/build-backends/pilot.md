# Repository build pilot backend decision

Select the Flywheel-owned isolated native worker (`pilot-native`) for the first repository-build pilot. Record this choice in the hub assignment before dispatch. The default build allowlist is empty. This decision authorizes implementation and offline qualification. A staging operator must supply the destination and enable one owner in FW10.

## What could be verified

At integration revision `fa6974091d891b93f93e3e6c29b871df6b7c2617`, the repository references Helios/Eos in the execution plan and ticket descriptions. The connected repository search for each name under genesis-nexus returned no matches. No deployed interface version or sanitized operator transcript was available in those sources. Delegated capabilities below therefore remain unverified. Reopen the choice for **new operations** when the backend owner supplies a versioned interface and evidence for every row. Keep each accepted operation with its original authority.

| Guarantee | Evidence available at selection | Evidence needed to qualify Helios/Eos |
| --- | --- | --- |
| Submit or look up a stable operation | The Flywheel design requires one assignment per revision. [Plan](../plans/repository-builds/README.md) | Submit, lose the response, repeat with the same digest and observe one assignment. A changed digest conflicts. |
| Ordered replay and fencing | Flywheel's existing text receipt is lease-bound. [Engine](../../crates/engine/src/lib.rs) | Replay from a saved cursor across replacement, detect a gap, and reject a stale attempt. |
| Cancellation and uncertain effects | The execution plan distinguishes stopping from reconciliation. [FW06](../plans/repository-builds/work.md#fw06--reconcile-publication-across-lost-receipts) | Cancel before intent and after a dropped publication acknowledgment. Resolve each external effect. |
| Owner, repository and evidence scope | The existing runtime scopes its queue by owner and execution target. [Trust boundaries](../Runtime-Security.md#what-crosses-the-boundary) | Show server-side owner/repo and artifact denials plus current-evidence-only reviewer access. |
| Enforced sub-budget and usage | The existing text adapter checks a configured charge against the step ceiling. [Adapter](../../crates/adapters/src/lib.rs) | Reject the next charge before crossing the build cap, then reconcile cumulative provider usage exactly once. |
| Job isolation | The existing Wasm guest transforms text with zero host imports. [Runtime](../Runtime-Security.md#isolation-decision) | Show one disposable native build boundary per job, bounded resources, controlled egress and absence of ambient credentials. |
| Pinned build inputs and proof | FW07 specifies a fresh checkout and proof bound to the head. [FW07](../plans/repository-builds/work.md#fw07--validate-on-a-fresh-checkout-and-bind-the-proof-to-a-head) | Demonstrate pinned image, base, contract and test bundle, then invalidate proof on a head change. |
| Trusted publication | The current text adapter returns an artifact. [Adapter](../../crates/adapters/src/lib.rs) | Identify the publisher principal and show destination/branch enforcement outside the job. |
| Lookup after a lost receipt | FW06 requires separate branch and draft PR receipts. [FW06](../plans/repository-builds/work.md#fw06--reconcile-publication-across-lost-receipts) | Lose each acknowledgment, find the exact prior effect and confirm one logical PR without overwriting a conflicting head. |

The local links identify the inspected baseline or a design requirement. They provide no deployed Helios/Eos assurance. A simulator can supply offline fixture evidence only.

## Native adapter boundary for FW05

Implement the selected driver in `crates/adapters/src/build_backend/` and the isolated job launcher in `runtime/native-build/`. Use FW01's accepted build-v1 messages. The following operations describe the internal adapter boundary; they do not imply network routes.

| Operation | Caller and result |
| --- | --- |
| submit(frozen inputs, identity) | Hub to supervisor. Verify grant, allowlist, pinned inputs, isolation and reservation before launch. Atomically accept or return the existing assignment for an identical retry. |
| lookup(identity, after sequence) | Hub to the assigned supervisor. Return its attempt fence, watermark and contiguous replay. After a timeout resume here. An outage leaves the assignment pending. |
| cancel(identity, reason) | Hub to supervisor. Stop or fence the job, then acknowledge. Once a publish intent exists, route outstanding effects to the trusted publisher for observation. |
| observe(authorized assignment) | Supervisor to hub through authenticated progress, validation, per-effect receipt, cumulative usage and outcome messages. FW04 owns the authoritative hub transaction and idempotent settlement. |
| publish or reconcile(persisted intent) | Supervisor to a separate trusted publisher under FW06. Verify operation, allowed repository, expected prior/base/proposed heads and PR identity. Return branch and draft PR observations separately. |

FW05 must reject unsupported versions, unconfigured isolation, mismatched destinations, insufficient allowance and unavailable execution before launch. Keep one job in one ephemeral container/task, with digest-pinned image, immutable base, resource/deadline limits and no host socket, privileged mount or ambient secrets. In an isolated worker replacement, resume only eligible pre-delivery work under a higher fence. An unavailable or ambiguously accepted job remains assigned to its backend. FW07 validates on an independently prepared checkout under an approved immutable test profile.

## Principals and destinations

| Principal | Credential and allowed destination |
| --- | --- |
| Hub | Owns the run, owner authorization, backend assignment, reservation and human decision. The build profile binds one designated owner to one canonical GitHub repository and base ref. |
| Trusted supervisor and brokers | The supervisor holds an owner/repo/operation-scoped worker grant. A broker holds provider credentials, admits requests under the remaining cap before spending, and permits only operator-configured model origins and dependency mirrors. A read-only checkout broker supplies pinned objects. A disabled or incomplete profile rejects admission. |
| Build or test process | Receives pinned source, test inputs and a bounded workspace. No general network, provider token, GitHub token, hub credential or cloud task role. Broker requests are scoped to this job. |
| Trusted publisher | A dedicated Flywheel GitHub App installation for the designated test repository holds narrowly scoped contents and pull-request write access. Keep its installation token outside the build job, validator and worker filesystem. Bind repository ID, full name, allowed base ref and the dedicated per-operation head ref at admission. Permit that head and draft creation/lookup only. Refuse fork targets, destination changes, overwrites of unexpected heads, and merges. Record the actual installation ID and bot login during staging qualification. |
| Validator and reviewer | Validator may submit proof for a pinned head only. The assigned reviewer receives the authorized current proof and may decide against that same revision. |

For fixture tests use synthetic owner `owner-ada`, repository `fixture/calendar`, base `refs/heads/main` and head `refs/heads/flywheel/<operation-id>`. This example grants no live destination. FW10 needs explicit real owner, immutable repo ID, allowed refs, scoped identities, provider limit and non-production environment before a live run. Rollback disables new admissions while the original supervisor and publisher finish reconciliation and accounting for existing assignments.
