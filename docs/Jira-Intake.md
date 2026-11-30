# Jira story intake

**Design proposal.** A workflow author should be able to say “every five minutes, build each story that is ready for development in the Payments project.” A matching story becomes a durable work item. Flywheel starts one run from the selected workflow and keeps the story, run and resulting PR connected.

## What the author sees

1. In **Workflows → Customize**, add **Intake → Jira stories** above the agent steps. Select a permitted Jira connection, project, Story issue type, and ready status. Optionally narrow the selection with labels. Use Jira IDs behind display names so renaming a status or using a localized Story name is safe.
2. Set **Poll every** to an interval. The proposed default is five minutes, configurable from one minute to 24 hours. Choose the target repository, base branch, execution target, owner and reviewer. The repository and branch come from the workflow configuration. A story supplies the brief.
3. **Preview matches** shows sample issue keys, the mapped brief, target repository and estimated backlog size where available. Distinguish a partial sample from a complete count. Preview is read-only and launches zero runs.
4. **Save workflow** creates an immutable template with its intake definition. **Enable intake** explicitly activates its schedule and asks whether to include stories already matching. Default to starting with future arrivals. Manual launch remains available.
5. In either console, **Work intake** shows the active workflow revision, last successful scan, next poll, connection health and work items. From a story, open its Flywheel run, Jira issue or resulting PR. **Poll now** uses the same poller and deduplication rules as the timer.

For example, if `PAY-142` first appears in *Ready for development*, Flywheel queues the Payments build workflow against `acme/payments`. The run uses its pinned agent runtime, prompt, skills, reviewer and budget. Its PR appears under that repository in **Outcomes** with a link back to `PAY-142`. Editing the title, changing the issue key or seeing the story on a later poll leaves it linked to the original run.

## Workflow definition and activation

Add an optional top-level `intake` property to the Rust `Workflow` type. Existing JSON without this field keeps its current behavior. The designer renders it as a source node. Execution starts at the existing first step and `rework_from` continues to index executable steps. Returning from an approval gate cannot re-poll Jira.

Proposed fragment of a saved template:

```json
{
  "intake": {
    "kind": "jira_story",
    "connection_ref": "jira-payments",
    "filter": {
      "project_id": "10020",
      "issue_type_id": "10001",
      "status_ids": ["10107"],
      "labels_all": ["flywheel"]
    },
    "poll_interval_seconds": 300,
    "acceptance_criteria_field": "customfield_10421",
    "destination": {
      "repository": "acme/payments",
      "base_branch": "main",
      "target": "local",
      "reviewer": "release-reviewer"
    }
  }
}
```

One active subscription binds a **stable intake ID**, a template revision and an authenticated owner. Saving or duplicating a template creates no schedule. **Publish to this intake** explicitly switches the existing subscription to a new revision and preserves its issue ledger. A copied workflow gets an independent ledger only if the author enables a separate intake. Changing the Jira tenant or destination repository requires a new intake identity and a fresh preview. Show the destination and number of pending items when promoting a revision. Already admitted items keep their pinned revision and destination.

## Connection and query

The connection chooses the Jira deployment and authentication mode explicitly. The proposed first implementation targets Jira Cloud with an API token. Data Center PATs fit a separate connector under the same workflow definition.

| Deployment | Server-side authentication | Search and pagination |
| --- | --- | --- |
| Jira Cloud with a scoped API token | Atlassian account email plus token using HTTP Basic over TLS. Store the cloud ID and site browse origin separately. | POST `https://api.atlassian.com/ex/jira/{cloudId}/rest/api/3/search/jql`. Follow `nextPageToken` until the final page. |
| Jira Cloud with a classic unscoped API token | Same Basic credentials, using the configured Jira site origin. Prefer scoped read access when available. | POST `{site}/rest/api/3/search/jql` with the same paging contract. |
| Jira Data Center with a personal access token | Bearer PAT over TLS to the configured instance, including its context path. | POST `{base}/rest/api/2/search` with offset pagination appropriate to the supported Jira version. |

Test the connection with a read-only identity check and a bounded project search. Distinguish authentication failure, insufficient project access and a successful empty result where Jira makes that distinction possible. Some Jira sites hide inaccessible issues. Cloud search results can lag a recent update. [Cloud token authentication](https://developer.atlassian.com/cloud/jira/platform/basic-auth-for-rest-apis/) · [Scoped token routing](https://support.atlassian.com/atlassian-account/docs/manage-api-tokens-for-your-atlassian-account/) · [Cloud issue search](https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-issue-search/) · [Rate limiting](https://developer.atlassian.com/cloud/jira/platform/rate-limiting/) · [Data Center PATs](https://confluence.atlassian.com/enterprise/using-personal-access-tokens-1026032365.html) · [Data Center search](https://developer.atlassian.com/server/jira/platform/rest/v10000/api-group-search/)

The hub holds credentials under a named connection. The development launcher can resolve a secret reference from its environment. A hosted hub can resolve the same reference from its secret store. Rotation replaces the secret for the existing connection. Only the connection owner or an admin can configure credentials and grant use. An editor with a use grant can preview and enable their own intake. The local console forwards these operations to the hub. The scheduler runs once at the hub, including when both browsers are closed.

The connector constructs JQL from the structured filter. It escapes values and requests a stable order with a unique issue-ID tie breaker. Free-form JQL and relative-time predicates can be added once the scheduler has explicit semantics for them. Fetch only the issue ID, key, summary, description, status, project, type, updated timestamp and configured optional fields. The Jira service account needs visibility of the selected project and issues. Granting Flywheel connection use delegates that account’s read access within the connection’s allowed projects. Enforce the project allowlist on the server for previews and polls. Restrict egress to configured HTTPS Jira origins and keep credentials out of templates, snapshots, worker jobs and logs.

## Polling, admission and recovery

Use a paginated scan of the current matching set in v1. For a narrow ready queue this lets an older story enter the workflow when its status changes and avoids timestamp gaps, ties and clock differences. Each intake admits at most one automatic run per observed eligible issue. Repeated scans recover delayed search results while the issue remains eligible. A story that enters and leaves the filter between polls may never be observed.

| Event | Required behavior |
| --- | --- |
| Activation | With **Future arrivals**, complete a baseline scan and mark its observed IDs as already seen. Show *Initializing* until it completes. Items first seen on later scans are eligible. With **Include current matches**, admit first-scan matches as normal. Persist the choice so restarting during initialization cannot launch the baseline. |
| Scheduled poll or Poll now | Claim a leased scan for this subscription. Coalesce overlapping ticks and manual requests. Read a bounded number of pages per slice, persist the continuation and release the worker. Paginate to completion before reporting success. If a cursor expires, restart the scan using the existing ledger. |
| First eligible observation | In one SQLite transaction insert a work item and its minimal Jira snapshot, pinned template ID and trusted destination. Enforce uniqueness on `(intake_id, jira_site_id, jira_issue_id)`. Commit each page together with its cursor. Display keys can change across project moves. |
| Run admission | Recheck owner role, connection grant, reviewer and target eligibility. Use the same launch service as a manual run. In one transaction insert the run and its unique automatic origin link and move the work item to *Launched*. A crash before commit is retryable. A crash after commit finds the linked run. Existing worker leases, cost reservations, approval gates and attempt limits apply. |
| Volume and backpressure | Pace run creation with an owner-configured concurrency limit and backlog cap. Pause paging if the backlog is full, retain the cursor and show *Backlog full*. Do not drop work or turn a slow scan into overlapping scans. An offline local runner leaves the run visibly queued. |
| Retry and pause | A transient network failure retains progress and schedules backoff with jitter. Honor Jira’s rate-limit retry delay. Bad credentials, revoked access or an invalid filter pause the affected intake and surface an actionable error. A lease-generation check prevents a stale poller from committing after pause, replacement or lease expiry. |
| Story edited, removed or failed build | Repeated observations link to the existing item. Never auto-rebuild solely because `updated` changed. **Rebuild** is an explicit authorized action that records a new run and actor, links to the original item and uses an idempotency key for duplicate clicks. Rework inside one run remains part of that run. |

Pausing stops new scans and pending admissions. Existing runs retain their normal lifecycle. Recheck story eligibility and access before launching a work item that waited in the backlog. Mark it *Skipped* if it left the filter or became inaccessible. Show a generic reason for an inaccessible story. A lost grant blocks future reads and launches. Historical snapshots have Flywheel’s run retention and access policy. Disclose the audience of captured Jira content when enabling intake.

## From story to build

For Jira Cloud, extract text from supported Atlassian Document Format nodes, preserving headings, lists and line breaks. Never fetch embedded media or remote links during intake. Snapshot the browse link, immutable issue ID, display key, update time and the fields used to build the brief. Normalize rich-text descriptions and acceptance criteria into delimited plain text. Omit missing optional fields, preserve a link to the source, and truncate the rendered brief deterministically to the engine’s 8,000-byte UTF-8 limit. Treat story text as task data. Repository selection, tool permissions, credentials, spending limits and approval policy stay in trusted Flywheel configuration.

Pass the trusted repository and branch as structured run/job context separate from the brief. A build workflow needs a worker that can access that repository and an adapter that can build, test and return evidence. If the target lacks those capabilities, hold the item with a configuration error. When a publishing step returns a PR URL, use the existing outcomes index and link it to the intake item through its run ID. A workflow requiring approval before publication places the approval gate before the publishing agent. Jira access is read-only in this release.

## Implementation contracts

| Record | Owns |
| --- | --- |
| `jira_connections` and grants | Stable site identity, authorized project IDs, deployment type, origin, credential reference, owner and delegated users |
| `intake_subscriptions` | Active template ID, owner, activation policy, cadence, enabled state, next due time, lease generation, scan cursor and last success |
| `intake_items` | Unique source identity, discovery state, pinned template and destination, snapshot, admission status or reason |
| `intake_runs` | Item/run association, automatic vs. explicit rebuild, actor and request key. Unique automatic association per item. |
| `intake_polls` | Start/end, completion status, pages, new/seen/skipped counts, sanitized error and next eligible poll |

Both consoles use the same authenticated hub endpoints. Proposed calls cover connection create/test/rotate, template intake preview, subscription enable/pause/resume/update/poll, paginated work-item history and explicit rebuild. Connection details and poll diagnostics follow management grants. Run and PR links follow existing run visibility. Authors preview only connections and projects granted to them. The server derives the owner from the authenticated user when enabling intake.

**Delivery sequence.** First ship connection testing, preview, field mapping and a read-only story brief. Then add the workflow source node, activation, durable polling and deduplicated admission. Finally add repository-aware build dispatch, provenance in Runs and Outcomes, and recovery controls in Work intake.

**Acceptance demonstration.** In a Jira test project, move one previously nonmatching story into the chosen status. Observe one intake item, one run and its PR. Poll twice, restart the hub between pages and retry the launch transaction. The automatic run count must remain one. Repeat with a renamed issue key, both initial backlog choices, an expired token, a rate-limited page, a revoked grant and an unavailable runner. Promote a new workflow revision and verify only newly admitted items use it. An explicit rebuild must produce a second traceable run.
