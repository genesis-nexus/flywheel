# Flywheel project design

The implemented execution boundary and owner-only visibility rules are recorded in [Runtime security and deployment](Runtime-Security.md). That decision supersedes the initial sharing and worker placement proposals below.


**A reviewer should be able to open a run, see what the agent produced, understand which checks passed and send precise feedback into the next attempt.** Flywheel uses that interaction as its first end-to-end workflow. The same record is available in the developer’s local console and the central console.

## Architecture

The central hub owns definitions, permissions, reservations, approvals and run state. The developer server serves the UI on loopback, forwards authenticated UI requests, and pulls jobs for its paired user. This lets someone approve a local run remotely without opening an inbound port on a developer machine. A local run needs connectivity to its hub to advance. The development launcher also runs the hub on the laptop, so the two credential-free templates can execute offline after the initial build.

```mermaid
flowchart TD
  L["Developer browser"] --> D["Local server"]
  C["Central browser"] --> H["Central hub"]
  D -->|"User commands and scoped worker claims"| H
  H --> S["SQLite run store"]
  H --> W["Built-in central runner"]
  Q["Fargate dispatcher"] -->|"Read queued demand"| H
  Q --> T["ECS worker task"]
  T -->|"Claim and return receipt"| H
  D --> A["Model or agent adapter"]
  W --> A
  T --> A
```

| Decision | Rationale and consequence |
| --- | --- |
| Rust workspace with a pure transition engine | Both server modes share validation and state transitions. The engine can be tested without network, clocks or storage. Rust performance is a design choice. Capacity and latency still need workload benchmarks. |
| Shared HTML, CSS and JavaScript embedded in the executable | Both UIs support the same review flow. Developers need one binary per platform and no frontend build service. A framework or graph editor can be introduced behind the existing API. |
| One authoritative hub writer | A local and central approval racing for the same gate can produce only one committed transition. A disconnected local UI shows connection loss and requires a fresh server response. |
| SQLite WAL and transactional snapshots | Local setup stays small. Each claim, receipt and decision updates state, cost and evidence together. The initial store suits one hub instance. Multiple hub replicas require a shared transactional database and queue coordination. |
| Agent identity, model protocol and execution location are separate choices | A workflow names an adapter. The operator maps that name to a model endpoint or HTTP sidecar. The run separately selects central, local or Fargate execution. |
| Versioned evidence and bounded feedback | Comparing artifacts and scores across attempts makes a reviewer’s requested change traceable. A per-run attempt limit stops unproductive rework. |

## Requirements and implementation boundary

| Area | Included in the scaffold | Next production increment |
| --- | --- | --- |
| Local and central access | Two consoles with shared state, distinct user and worker credentials, role checks, read grants and assigned reviewers | OIDC device flow, organization membership, workspace switching, role administration UI and credential rotation |
| Workflow authoring | Drag-and-drop step designer with a JSON view, configurable agent, evaluation and approval steps, and a bounded rework edge | Typed conditions, fan-out/join, subflows, schedules and compatibility migrations |
| Bring your own agent | Built-in deterministic agent, configurable OpenAI-compatible adapter, typed HTTP shim, Hermes config and Pi shim example | Published adapter SDK, version negotiation, capability discovery and conformance suite |
| Browser and cloud workers | Playwright acceptance adapter, owner-scoped Fargate queue, one-shot Rust worker, ECS launcher and task-definition scaffold | Browser isolation profiles, durable dispatch scheduling, ECS failure reconciliation, worker heartbeats and fleet quotas |
| Human decisions | Assigned inbox, due reminders in both UIs, approve/revise/reject, AI decision-brief template | Durable notification outbox, deduplicated external reminders, delegation and escalation schedules |
| Cost | Integer-cent step reservations, per-run ceilings, per-owner allowances, fixed adapter charges and retained ambiguous reservations | Provider usage reconciliation, model-specific price cards, infrastructure cost attribution and period-based workspace limits |
| Evaluation and outcomes | Rubric results and evidence per attempt, a repository index with addressable PRs and reviewer feedback sent back to the agent | GitHub App for PR status, signed webhooks, richer graders, artifact storage and candidate-vs-baseline reports |

## Execution and recovery

1. **Launch.** The hub checks the user’s permission, reviewer, adapter names and declared ceilings. It copies the entire workflow into a new run and records its template ID. Each run has one owner, one reviewer, one execution target and one active cursor.
2. **Claim.** An eligible worker requests work. An immediate SQLite transaction checks the remaining run ceiling and the owner’s committed charges plus outstanding reservations across runs. It then issues a unique 120-second lease for one step.
3. **Execute.** The runner sends the brief, instruction, previous artifact, attempt and feedback through the chosen adapter. The worker keeps endpoint credentials. The adapter receives a lease-scoped idempotency key. Authors can select an operator-registered adapter by name.
4. **Commit.** The hub accepts a receipt for the active lease, records the artifact, posts the configured charge and releases unused reservation. The owner’s Fargate and local queues use separate credentials. A stale receipt cannot advance the cursor.
5. **Evaluate.** The evaluator tests minimum text length and all required terms against the latest output. It stores each result with the step and attempt. Failed checks become revision feedback. The run returns to the declared work step until its attempt limit.
6. **Decide.** A gate records its reviewer and reminder deadline. Only its assignee can approve, reject or request changes. The decision includes the observed attempt and cursor. A second decision on the same gate receives a conflict. Rework preserves earlier evidence and charges.
7. **Recover.** Restarting the hub reloads queued runs and pending decisions. A sweeper moves expired work to failed and retains its reservation as an accounted charge for reconciliation. This avoids automatically replaying ambiguous external effects, such as PR creation. A fresh run is an explicit operator action.

```mermaid
stateDiagram-v2
  [*] --> Queued
  Queued --> Running : Claim and reserve
  Queued --> BudgetBlocked : Ceiling exceeded
  Running --> Review : Checks pass at gate
  Running --> Queued : Next agent or rework
  Running --> Failed : Adapter error or attempt limit
  Running --> Completed : Last step finishes
  Review --> Queued : Revise or continue
  Review --> Completed : Approve final gate
  Review --> Failed : Revision limit
  Review --> Rejected : Reject
```

A successful paid step currently uses an operator-defined flat charge. For example, a step may reserve 8 cents and post 5 cents on success. An unknown outcome can retain all 8 cents. Both amounts affect the owner’s allowance while outstanding. The budget is an admission control for workflow charges. Actual token bills, AWS task startup, runtime, storage and network charges require separate metering.

## AI factory and improvement cycle

The template library implements two common workflow patterns: prompt chaining with checks between steps, and evaluator–optimizer loops with bounded revision. A delivery template produces a proposal and evidence, while a research template applies the same execution core to a decision memo. Browser acceptance supplies observed evidence from a real form interaction. Assisted delivery review adds a configurable model that prepares a decision brief for the named reviewer. [Workflow pattern reference](https://www.anthropic.com/engineering/building-effective-agents)

For a new workflow family, define its input brief, intended artifact, deterministic acceptance checks, reviewer, maximum spend and maximum attempts. Choose the least costly worker that can produce the required evidence. Clone the template for changes. The UI tracks the original run’s pinned definition and preserves earlier attempts.

**Proposed promotion policy.** Maintain a fixed set of representative briefs per workflow. Run a candidate template and its baseline against the same set. Compare first-pass acceptance, reviewer reversals, rework rounds, lead time and accounted cost per accepted outcome. Review regressions on individual cases before promoting the candidate. Keep the old template ID available for rollback. The shipped evaluation screen displays observed rubric history. Dataset replay and automated promotion are future services.

## Identity and trust

| Principal | Read scope | Commands |
| --- | --- | --- |
| Admin | All runs in the configured workspace | Import templates, launch runs and decide gates assigned to them |
| Editor | Owned runs, assigned reviews and explicit owner read grants | Import templates, launch runs and decide assigned gates |
| Reviewer | Assigned reviews and explicit owner read grants | Decide assigned gates |
| Viewer | Explicit owner read grants | Read visible evidence and scores |
| Paired worker | Queue for its owner and target | Claim eligible steps and return matching receipts |
| Fargate dispatcher | In this scaffold it uses the owner’s cloud worker credential | Read demand and request ECS tasks with a separate AWS role |

The hub validates each command regardless of which UI issued it. Both servers bind to loopback. A shared installation places a TLS reverse proxy in front of the hub. Tokens are generated locally for development, and provider keys come from the worker environment. Credentials, database files and local evidence belong outside source control. Operator-configured users and grants load at startup.

Before onboarding multiple organizations, add a workspace ID to every domain record, enforce membership in each query, and move browser login to short-lived OIDC sessions. Split dispatch discovery from worker execution privileges. Scope agent tool credentials by project and run. Isolate untrusted jobs with restricted filesystem and egress policies. Human approval for publishing must precede the publishing step in the workflow. An artifact review after an agent creates a PR reviews that existing PR.

## UI and data model

| Workspace view | Primary question | Interaction |
| --- | --- | --- |
| Workflows | Which process should I run? | Inspect or customize a template, enter a brief, choose a target and reviewer |
| Designer | How should this workflow run? | Drag steps into order, configure the selected step and rework target, then save a new template |
| Outcomes | What did our workflows produce for this repository? | Select a repository or PR, inspect the originating attempt and open the external artifact |
| Runs | What happened? | Inspect steps, evidence, artifacts, charged/reserved cost and the event history |
| Approvals | What needs my decision? | Read the latest outcome, compare attempts and send actionable feedback |
| Evaluation | Where did the workflow need rework? | Inspect rubric scores and findings by attempt, then open the source run |

The store has an immutable template table and a run table with indexed owner, reviewer, status, target and committed cents. Each serialized run owns its definition snapshot, lease, ordered events, artifacts and graded attempts. Assigned pending reviews stay discoverable alongside the most recent 100 visible runs. The scaffold polls the hub for updates. Production partitions should separate append-only events, leases, approval requests, ledger entries and artifact metadata, with larger payloads in object storage.

## Delivery milestones and acceptance criteria

| Milestone | Exit condition |
| --- | --- |
| Runnable foundation, included | A local worker completes a draft, a central reviewer requests changes, and both consoles show the same approved second attempt after a restart |
| Shared team pilot | OIDC and admin UI provision users. Access tests cover two independent workspaces. Outbox retries send each approval nudge once per scheduled interval |
| Cloud pilot | A private Fargate task completes a real queued run under its tenant’s identity. Forced termination, cold starts and duplicate dispatch preserve one committed outcome. Peak worker count and monthly cloud spend stay within configured limits |
| Quality and cost | Recorded provider usage reconciles against price cards. Candidate templates replay a frozen dataset, and a reviewer can trace an observed regression to an artifact |
| Scale and operations | Load and failure tests establish supported concurrency, queue latency, restore time and cost. Recovery uses tested backups, migration procedures and audited overrides |

## Reference implementation choices

LoopForge demonstrates reusable agent/script/human-gate workflows and makes review history and delivery artifacts visible. Flywheel adopts those interaction patterns in an original Rust implementation. The local server here is a connected execution peer of the central hub. [Tencent LoopForge](https://github.com/Tencent/LoopForge)

The model boundary targets non-streaming chat completions. An HTTP shim handles providers with a different request or response shape. Fargate execution uses ECS RunTask with a pinned task definition, private network settings and a dispatch idempotency token. [OpenAI chat API](https://platform.openai.com/docs/api-reference/chat/create) · [Amazon ECS RunTask](https://docs.aws.amazon.com/AmazonECS/latest/APIReference/API_RunTask.html)
