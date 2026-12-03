# Integration guide

## Server commands and credentials

| Command | Required inputs | Behavior |
| --- | --- | --- |
| `flywheel hub` | `FLYWHEEL_CONFIG` | Starts the authority, UI and built-in central runner. `FLYWHEEL_DB` defaults to `.flywheel/hub.sqlite`. |
| `flywheel local` | `FLYWHEEL_CENTRAL_URL` for a remote hub | Serves a local UI and forwards each user's credential to the configured hub. Add `FLYWHEEL_WORKER_TOKEN` to poll the paired queue. |
| `flywheel task` | `FLYWHEEL_CENTRAL_URL`, `FLYWHEEL_WORKER_TOKEN`, `FLYWHEEL_RUN_ID` | Claims the named run, executes one agent step, returns a receipt and exits. |

`FLYWHEEL_BIND` selects a loopback socket address for either server mode. Serve a remote hub through a TLS reverse proxy on the same host. The user credential in the local browser authorizes UI actions. The separately provisioned worker credential authorizes execution for its assigned owner. Multiple local installations with the same worker token compete for that owner's work. Use separate users for isolation in this version.

The launcher generates a complete example in `.flywheel/hub.json`. For a shared installation, copy its structure to a protected config file and manage it separately from the development launcher. It contains `users` and an `adapters` object. Each user has a unique `id`, `role`, random `token` and integer `budget_cents`. Optional `worker_token` and `cloud_token` pair separate execution targets. Optional `read_owners` grants access to those owners’ run records. Restart the hub after changing configuration. Local and cloud workers load their own registry from `FLYWHEEL_LOCAL_ADAPTERS` and default to the zero-cost demo adapter.

## OpenAI-compatible endpoints and Hermes

Copy `examples/adapters.json`, set the desired base URL, model ID, credential environment variable and flat charge. Use the provider’s API base, including any `/v1` path. The adapter appends `/chat/completions`, sends system and user messages and reads `choices[0].message.content`. It currently requests up to 1,200 output tokens with `max_tokens`. Providers with different token parameters or response shapes can use the HTTP shim below. HTTPS endpoints and loopback HTTP endpoints are accepted. Keys stay in the worker environment.

```sh
python3 scripts/dev.py --adapters examples/adapters.json
```

Supply `MODEL_API_KEY` in the environment and replace the example model ID before launching **Assisted delivery review**. To use the example Hermes gateway adapter, enable its API server and set `HERMES_API_SERVER_KEY` to the configured server key. The example points at its default API base and advertised model name. Customize a template to use `hermes` and a ceiling at least as large as its flat charge. Check the resulting tool profile and execution permissions on the Hermes side. [Hermes API server](https://hermes-agent.nousresearch.com/docs/user-guide/features/api-server)

## Hermes with your own model or provider key

On the worker that will execute the step, run `hermes model` to choose the provider and model. For a hosted provider, configure your own credential through Hermes. For an unauthenticated local model server such as Ollama, select the custom OpenAI-compatible endpoint, enter the server’s `/v1` URL and choose an installed model. Hermes can use an empty provider key for a local endpoint that accepts unauthenticated requests. Verify the selection with `hermes chat --quiet -q "Reply with OK"`. [Hermes provider configuration](https://hermes-agent.nousresearch.com/docs/integrations/providers)

```sh
python3 scripts/dev.py --runtime hermes --hermes-mode cli
```

Choose **Hermes** in the Flywheel runtime picker. The worker invokes `hermes chat --quiet --query-file -` and sends the step context on stdin. Install a Hermes CLI that supports these flags. The CLI loads its normal user configuration and environment, including `HERMES_HOME` if set. The launcher creates the loopback shim credential. Flywheel does not ask for a model-provider secret. To use a different model from the configured provider for this worker, append `--hermes-model MODEL_ID`. [Hermes CLI reference](https://hermes-agent.nousresearch.com/docs/reference/cli-commands)

With just `--runtime hermes`, Flywheel honors an explicit `hermes` adapter in `--adapters` first. Otherwise an existing `HERMES_API_SERVER_KEY` selects the gateway, and an environment without that variable selects the CLI. Explicit `--hermes-mode cli` selects the CLI even when a gateway key is present. For an existing Hermes HTTP deployment, use `--hermes-mode gateway` and its server key. Flywheel’s configured per-step charge and ceilings apply in either mode.

## Runtime selection and shared instructions

The development launcher accepts repeated `--runtime hermes|pi|opencode` arguments. Hermes supports the local CLI or a configured API gateway. Pi and OpenCode share the launcher's authenticated loopback shim. OpenCode receives a one-shot request through `opencode run --agent plan`; Pi uses its existing print-mode adapter. The worker passes the assembled instruction, brief, previous artifact and reviewer feedback on stdin. Configure provider credentials on the runtime host. A registered runtime shows its configured charge. The operator configures local and cloud worker registries separately. [OpenCode CLI](https://opencode.ai/docs/cli/)

The example registry charges 10 cents for Hermes and 5 cents for Pi or OpenCode per agent step. To change these accounting values or use another endpoint, supply your own registry with `--adapters`. Named runtimes continue to use the normal queue, lease, budget and evidence paths.

`GET /api/resources` returns the workspace's prompt and skill revisions, including archived revisions. Editors and admins publish with `POST /api/resources` and a body containing `kind`, `name` and `body`. To edit, archive or restore a resource, include its latest `revision` as `parent` and set `archived` as desired. A stale parent returns HTTP 409. Both consoles use the central SQLite store.

Agent steps can include a `prompt` revision ID and a `skills` array of revision IDs. The hub resolves the selected prompt, skills in stored order and step-specific instruction before handing a job to a worker. Skills are portable instruction text. Existing templates and historical runs retain their selected IDs. For one-off runtime selection, `POST /api/runs` accepts a `runtimes` map from zero-based agent step position to registered adapter ID. Each override is recorded in that run's workflow snapshot.

## Bring your own agent or provider shim

A workflow step contains an adapter ID, instruction and maximum reservation. Register a trusted `http` adapter with a fixed `endpoint`, optional `key_env` and a `charge_cents` value. The same adapter ID must be configured on the hub and the executing runner. Central execution uses the hub registry. Local workers advertise the adapter IDs they support. A run stays queued until a matching worker is available.

The runner POSTs this JSON to the registered endpoint. It supplies the lease ID in the `Idempotency-Key` header. The example identifiers below are illustrative.

```json
{
  "protocol": "flywheel.agent.v1",
  "job": {
    "run_id": "run-uuid",
    "lease_id": "lease-uuid",
    "adapter": "my-agent",
    "instruction": "Summarize the proposed change and its evidence.",
    "brief": "Review the inventory fix",
    "attempt": 2,
    "feedback": "Include the regression test result.",
    "previous": {"label":"Previous draft","body":"Earlier evidence","url":null},
    "ceiling_cents": 8
  }
}
```

Return HTTP 200 with one artifact. The optional HTTPS URL opens in the run’s evidence panel. Supply the actual PR, trace or report URL returned by your integration.

```json
{
  "artifact": {
    "label": "Inventory fix PR",
    "body": "Describe the change, acceptance evidence and open questions here.",
    "url": "https://github.com/OWNER/REPOSITORY/pull/123"
  }
}
```

The optional artifact field `repository` accepts an `owner/repository` for reports and other outputs. A GitHub.com PR URL automatically supplies both the repository and PR number. A supplied repository must agree with the URL. The hub indexes received artifacts in the same transaction as the step receipt and backfills existing runs on upgrade. Counts represent recorded artifacts, so a PR can have evidence from several runs or attempts.

The runner caps the response at 128 KB and the text artifact at 32 KB. A step request times out after 75 seconds. The hub lease lasts 120 seconds. A custom shim can translate any provider request and normalize its result into this envelope. For operations with side effects, persist the idempotency key and resulting external ID before returning the artifact. Gate publication separately when a workflow requires approval before it can publish.

**Pi.** The included `examples/shim.py --enable pi` route feeds the task to Pi’s one-shot text mode. It uses an in-memory session and disables tools for this review example. Install and authenticate Pi, make its executable available on the shim host, set the same random `FLYWHEEL_SHIM_TOKEN` in the shim and launcher environments, then run the following in two terminals. [Pi CLI](https://docs.pi.dev/latest/cli)

```sh
python3 examples/shim.py --enable pi
python3 scripts/dev.py --adapters examples/adapters.json
```

**Browser acceptance.** Install Playwright and its Chromium binary, then run the paired setup. The example fills and submits the bundled release form and checks the resulting status. The artifact records the title, action, expected result and observed result. The workflow brief cannot select arbitrary browser destinations. Replace the fixture with a registered test journey for your application. Optional `FLYWHEEL_CHROMIUM` selects an installed Chromium executable.

```sh
python3 -m pip install playwright
python3 -m playwright install chromium
python3 scripts/dev.py --with-browser
```

## Fargate on demand

The repository includes a worker image, task definition, example dispatcher settings and a one-pass reconciliation script. Running the development launcher incurs no AWS usage. Supply the following infrastructure in your own AWS account before enabling dispatch.

1. Add a unique `cloud_token` to the relevant hub user. Store the same credential in Secrets Manager. Point the account’s worker task definition at this secret. The UI now offers **AWS Fargate** to that user.
2. Build the worker image from the repository root using `docker build -f infra/fargate/Dockerfile .`. Push it to your ECR registry and fill in the image digest, execution role, central URL and log group in `task-definition.example.json`. Register and pin the task definition revision. The default image runs the demo adapter. Package an operator-owned registry and inject its provider secrets for other adapters.
3. Provide private subnets, network access to the hub and provider endpoints, a security group, ECR access and CloudWatch Logs access. Scope the ECS execution role to its task dependencies. Give the dispatcher permission for the pinned ECS task and the required `iam:PassRole` resources.
4. Copy `dispatcher.example.json` and supply your cluster, revision, private subnets and security group. Set `FLYWHEEL_CENTRAL_URL` and the owner’s `FLYWHEEL_WORKER_TOKEN` in the dispatcher environment. Queue a Fargate-targeted run. Preview the requests with `python3 infra/fargate/dispatch.py CONFIG.json`.
5. With boto3 and AWS credentials configured, `python3 infra/fargate/dispatch.py CONFIG.json --apply` submits the planned tasks. Schedule the command at your desired polling interval. The dispatcher caps launches per pass and derives an ECS client token from run ID, attempt, step and a ten-minute retry window. One task claims one step after startup, so image pull time is outside the engine lease. An empty claim exits cleanly.

The scaffold does not provision AWS resources. The dispatcher limit controls requests per pass. A fleet-wide concurrent-task limit and cloud billing reconciliation are production milestones. A duplicate task can still incur startup cost even if it finds no work. [ECS RunTask API](https://docs.aws.amazon.com/AmazonECS/latest/APIReference/API_RunTask.html)

## HTTP surface

All `/api/` endpoints require a bearer credential. The local UI forwards human API requests and its worker connects outbound to the central worker API.

| Method and path | Input or result |
| --- | --- |
| `GET /mode` | Public server mode |
| `GET /api/state` | Current user, available reviewers, adapter tariffs, templates, recent visible runs and pending assigned reviews |
| `GET /api/outcomes` | Visible repository counts and paginated artifact records. Filter by `repo=owner%2Frepo`, `kind=pr` or `kind=all`, `pr` and `offset`. `repo=~` selects unassigned artifacts. Each page contains up to 30 results. |
| `POST /api/templates` | Validated workflow definition. Returns a new immutable template ID |
| `POST /api/runs` | `template_id`, `brief`, `reviewer` and `target` (`central`, `local`, `fargate`) |
| `GET /api/runs/{id}` | Authorized run, pinned workflow, evidence, costs and events |
| `POST /api/runs/{id}/decision` | `attempt`, `cursor`, `decision` (`approve`, `revise`, `reject`) and `note` |
| `GET /api/worker/demand` | Queue identifiers for the credential’s specific owner and execution target |
| `POST /api/worker/claim` | Supported `adapters` plus optional `run_id`. Returns a job or JSON null |
| `POST /api/worker/{id}/finish` | `lease_id` and either `{"result":{"Ok":{"artifact":{...},"cost_cents":0}}}` or an `Err` string inside `result` |

The hub resolves remote charges from its own registry. A server-side decision conflict returns HTTP 409. The local UI reports a connection error when it cannot reach the hub. Workflow state and pending approvals persist across restarts.

## Hermes coding worker

The **Hermes coding** template creates a candidate patch against one operator-pinned
commit. The existing `hermes` review adapter remains available. The coding
adapter runs the Hermes CLI in its own Docker container with file tools, then
uses a separate, offline verifier to reconstruct and check the exact patch.
It has no GitHub write credential and never pushes the candidate.

1. Use a local Docker daemon running Linux containers and a local Git checkout.
   Install the Hermes image on that daemon. Its `hermes` executable must support
   `chat --query-file - --toolsets file --provider custom --model ... --base-url ...`
   for a noninteractive, OpenAI-compatible inference endpoint. Configure a
   dedicated Docker network with access to that endpoint. Restrict the network's
   egress at deployment time. A named network alone does not filter destinations.
2. Build an operator-owned verifier image with POSIX sh, Git, chmod, find,
   project dependencies and an executable under `/opt` that runs the required
   acceptance checks from the current directory. Make it return nonzero if no
   checks ran or any check failed. For example, a Python project's verifier can
   include an independently maintained test script at `/opt/checks/acceptance`
   which exercises the checked-out code. Both images must run as UID/GID 65532
   with a read-only root filesystem and writable temporary storage.
3. Copy `examples/hermes-coding.json`. Supply the repository name, checkout
   path, full commit SHA, the two installed image references and model endpoint.
   Pin image digests for reproducible runs. If the endpoint requires a key, add
   `"key_env": "MY_MODEL_KEY"` and set that variable on the launcher. Only the
   Hermes container receives it as `OPENAI_API_KEY`. Local or private inference
   gateways can run keyless from the worker. Use a trusted, dedicated worker.
4. Run `python3 scripts/dev.py --hermes-coding /path/to/profile.json`. In either
   console open **Workflows → Hermes coding → Configure run**. Select a local
   or central worker registered for this profile, enter the task, and start.
   The operator's profile determines the repository and base for every task on
   this adapter. A repository mentioned in a brief does not change the target.
5. Inspect the base SHA, patch SHA-256, independent check result, bounded
   output and complete patch in the run's artifact. Passing checks lead to
   reviewer sign-off. Failed checks retain the evidence and end the run.
   A revision starts again from the pinned base with previous evidence and
   reviewer feedback. The configured charge is 10 accounting cents per step.

Phase 1 supports a single SHA-1 Git worktree snapshot, installed dependencies,
and complete patches up to 24 KB with UTF-8 serialized diffs. Submodules and
LFS content hydration are outside this version. The model has up to ten
minutes and the independent check up to three. A coding worker renews its
120-second lease every 35 seconds, up to 20 minutes from claim. The hub retains
the running state if a browser reconnects. The shim stores per-lease receipts
and terminal failures in `.flywheel/hermes-coding.sqlite`, which contains
patches and should follow the same access and retention policy as the hub
database. Retrying the same lease returns its original outcome. An interrupted
invocation remains unresolved and is never automatically sent to the model again. If the worker is lost, the normal
lease expiry and reconciliation rules apply. A hard kill of the shim or Docker
daemon may leave a volume labelled `io.flywheel.hermes-coding=true`; remove
orphan volumes after confirming that no container is using them.

For the Git and profile regression tests run `python3 tests/hermes_coding.py -v`.
On a Linux Docker host, `FLYWHEEL_TEST_CODING_DOCKER=1 python3 tests/hermes_coding.py -v`
also exercises the whole container pipeline using a deterministic stand-in for
the model-driven edit. A live Hermes run requires a configured inference endpoint.

### Steer a run and publish a reviewed draft

Use the development launcher for the local and central consoles. In **Hermes
coding → Configure run → Check coding setup**, inspect the pinned commit, local
images, model network, model configuration and optional publisher. Launch the
workflow, then open its run. The owner can queue up to three follow-ups per
attempt. Hermes receives them on its next turn in the same disposable checkout,
before the verifier freezes the patch. Each extra turn can consume additional
model usage. The activity view survives reconnects and shows when Hermes picks
up a follow-up. **Stop run** is available while queued, executing or awaiting
review. It invalidates the lease, retains any already reserved charge, and the
launcher-managed worker terminates its active container. Approval and stop are
serialized by the hub. A completed approval closes the stop window.

Both consoles show the raw patch, independent check output, base, target and
SHA-256 digest. The named reviewer may publish after approving the final
candidate. The hub binds approval to the evidence recorded for that attempt.
The publisher recomputes the candidate tree and refuses a changed base, patch
or existing branch. Publishing opens a **draft** PR. It has no merge action.
A later change to the PR or base branch remains subject to GitHub's review and
branch protections.

1. Install a GitHub App on the intended GitHub.com repository with repository
   Contents and Pull requests read/write permissions. Subscribe to pull request
   events. Store its private key on the launcher host outside the repository
   and the worker images. Install OpenSSL on that host.
2. Copy `examples/github-publisher.json`. Enter the App ID, installation ID,
   private key path and base branch. Set the named signing-secret variable to
   the same random secret (at least 24 characters) as the App webhook. Route
   HTTPS POST requests for `/webhooks/github` through your reverse proxy to
   the launcher. The receiver checks the webhook HMAC and delivery ID.
3. Start `python3 scripts/dev.py --hermes-coding /path/to/coding.json --github-publisher /path/to/publisher.json`.
   The publisher gets repository-scoped installation credentials only when
   the reviewer requests publication. Run a new coding task with this target
   configured. Earlier evidence without a bound publication target is ineligible.
4. Approve a passing candidate, then select **Open draft PR**. Both consoles
   and **Outcomes** link to the PR. If the response is interrupted, retry the
   same action. Its durable publication intent, deterministic branch and
   GitHub PR lookup reconcile the original write. A changed target branch
   requires a fresh pinned run and a new decision.

The launcher coordinates workers using its hub database. Live controls and
publication evidence are supported for the built-in Hermes coding template
on the launcher-managed local and central runners. The external Fargate
entry point and standalone shim do not provide this shared session channel.
Checks in the setup view validate local prerequisites; the model connection
and GitHub App permissions are exercised by their respective live operations.

### Start Hermes from a GitHub issue

The **GitHub issue to draft PR** source connects the built-in Hermes coding
workflow to one repository. Source reads use a read-only GitHub connection.
The signed webhook wakes the source. Flywheel reads the current issue from
GitHub and applies the source’s label, hold, review, and launch-cap settings.
The normal polling schedule also picks up eligible issues after a missed event.

1. Configure the Hermes worker and publisher described above. On the publisher
   App, grant **Issues: Read-only** and subscribe to **Issues** alongside
   **Pull request** events. Keep the same webhook URL and signing secret.
2. Copy the GitHub entry from `examples/intake-connections.json`. Scope its
   read token to the pinned repository with read access to issues and metadata.
   Set its named token environment variable and configure the appropriate
   owners and audience. Start the launcher with all three profiles:

   ```sh
   python3 scripts/dev.py --hermes-coding /path/to/coding.json \
     --github-publisher /path/to/publisher.json --intake-connections /path/to/intake.json
   ```

3. In **Workflows → Hermes coding → Connect GitHub issues**, select the source
   connection and assigned reviewer. The repository comes from the worker
   profile. The initial settings use the label `flywheel-ready`, one automatic
   launch per pull, and the central Hermes worker. Choose **Preview**, then
   **Enable source**. Existing eligible issues are available for manual backfill.
4. After enabling the source, open an issue in a sample repository and add
   the ready label. For a fixture with a file named `value` containing
   `old` and a verifier that checks its contents, use this sample ticket:

   > **Update the default value**
   > Change the contents of the file named `value` to `new` followed by a
   > newline. The independent value check must pass.

5. The assigned reviewer sees the issue in **Work intake → Task board →
   Your issue updates** when it needs review. Open the update to inspect the
   diff, test output and accounted cost. Approve the candidate, reopen the
   issue card, then select **Open draft PR**. The board shows the PR number
   and link. The draft references the original GitHub issue. Notifications
   in this workflow appear inside Flywheel.

Each owner’s issue-to-PR source admits an issue once. Duplicate webhook
deliveries, scheduled reads and publisher retries reuse the existing receipts.
A delivery during a provider read schedules a further read. Pausing a source
stops new admissions until it is resumed. An admitted issue stays bound to
its original repository if the launcher is restarted with another profile.

Run `python3 tests/issue_to_pr.py -v` for the integration checks. Building the
Flywheel binary first also exercises signed intake through the real hub,
its assigned-reviewer decision, and the scoped publisher with a GitHub fixture.
