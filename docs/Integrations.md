# Integration guide

## Server commands and credentials

| Command | Required inputs | Behavior |
| --- | --- | --- |
| `flywheel hub` | `FLYWHEEL_CONFIG` | Starts the authority and central UI. `FLYWHEEL_DB` defaults to `.flywheel/hub.sqlite`. |
| `flywheel local` | `FLYWHEEL_CENTRAL_URL` for a remote hub | Serves a local UI and forwards each user's credential to the configured hub. |
| `flywheel runtime` | `FLYWHEEL_CENTRAL_URL`, `FLYWHEEL_WORKER_TOKEN`, worker registry | Polls the queue for the credential’s owner and target. |
| `flywheel task` | `FLYWHEEL_CENTRAL_URL`, `FLYWHEEL_WORKER_TOKEN`, `FLYWHEEL_RUN_ID` | Claims the named run, executes one agent step, returns a receipt and exits. |

`FLYWHEEL_BIND` selects a loopback socket address for either server mode. Serve a remote hub through a TLS reverse proxy on the same host. The user credential in the local browser authorizes UI actions. The separately provisioned worker credential authorizes execution for its assigned owner. Multiple local installations with the same worker token compete for that owner's work. Use separate users for isolation in this version.

The launcher generates a complete example in `.flywheel/hub.json`. For a shared installation, copy its structure to a protected config file and manage it separately from the development launcher. It contains `users` and an `adapters` object. Each user has a unique `id`, `role`, random `token` and integer `budget_cents`. Optional `central_token`, `worker_token` and `cloud_token` pair the central, local and Fargate queues. Legacy `read_owners` entries carry no run visibility. Restart the hub after changing configuration. Local and cloud workers load their own registry from `FLYWHEEL_LOCAL_ADAPTERS` and default to the zero-cost demo adapter.

## OpenAI-compatible endpoints and Hermes

Copy `examples/adapters.json`, set the desired base URL, model ID, credential environment variable and flat charge. Use the provider’s API base, including any `/v1` path. The adapter appends `/chat/completions`, sends system and user messages and reads `choices[0].message.content`. It currently requests up to 1,200 output tokens with `max_tokens`. Providers with different token parameters or response shapes can use the HTTP shim below. HTTPS endpoints and loopback HTTP endpoints are accepted. Keys stay in the worker environment.

```sh
python3 scripts/dev.py --adapters examples/adapters.json
```

Supply `MODEL_API_KEY` in the environment and replace the example model ID before launching **Assisted delivery review**. To use the example Hermes gateway adapter, enable its API server and set `HERMES_API_SERVER_KEY` to the configured server key. The example points at its default API base and advertised model name. Customize a template to use `hermes` and a ceiling at least as large as its flat charge. Check the resulting tool profile and execution permissions on the Hermes side. [Hermes API server](https://hermes-agent.nousresearch.com/docs/user-guide/features/api-server)

## Hermes with your own model or provider key

On the worker that will execute the step, run `hermes model` to choose the provider and model. For a hosted provider, configure your own credential through Hermes. For an unauthenticated local model server such as Ollama, select the custom OpenAI-compatible endpoint, enter the server’s `/v1` URL and choose an installed model. Hermes can use an empty provider key for a local endpoint that accepts unauthenticated requests. Verify the selection with `hermes chat --quiet -q "Reply with OK"`. [Hermes provider configuration](https://hermes-agent.nousresearch.com/docs/integrations/providers)

```sh
python3 scripts/dev.py --trusted-host-fixtures --runtime hermes --hermes-mode cli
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

The runner POSTs this JSON to the registered endpoint. It sends a stable one-way digest of the lease as the `Idempotency-Key` header. The example identifiers below are illustrative.

```json
{
  "protocol": "flywheel.agent.v1",
  "job": {
    "adapter": "my-agent",
    "instruction": "Summarize the proposed change and its evidence.",
    "brief": "Review the inventory fix",
    "attempt": 2,
    "feedback": "Include the regression test result.",
    "previous": {"label":"Previous draft","body":"Earlier evidence","url":null}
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
python3 scripts/dev.py --trusted-host-fixtures --with-browser
```

## Fargate on demand

The repository includes a worker image, task definition, example dispatcher settings and a one-pass reconciliation script. Running the development launcher incurs no AWS usage. Supply the following infrastructure in your own AWS account before enabling dispatch.

1. Add a unique `cloud_token` to the relevant hub user. Store the same credential in Secrets Manager. Point the account’s worker task definition at this secret. The UI now offers **AWS Fargate** to that user.
2. Build the worker image from the repository root using `docker build -f infra/fargate/Dockerfile .`. Push it to your ECR registry and fill in the image digest, execution role, central URL and log group in `task-definition.example.json`. Register and pin the task definition revision. The default image runs the demo adapter. Package an operator-owned registry and inject its provider secrets for other adapters.
3. Provide private subnets, network access to the hub and provider endpoints, a security group, ECR access and CloudWatch Logs access. Scope the ECS execution role to its task dependencies. Give the dispatcher permission for the pinned ECS task and the required `iam:PassRole` resources.
4. Copy `dispatcher.example.json` and supply your cluster, revision, private subnets and security group. Set `FLYWHEEL_CENTRAL_URL` and the owner’s `FLYWHEEL_WORKER_TOKEN` in the dispatcher environment. Queue a Fargate-targeted run. Preview the requests with `python3 infra/fargate/dispatch.py CONFIG.json`.
5. With boto3, AWS credentials and the shared orchestration store configured, `python3 infra/fargate/dispatch.py CONFIG.json --apply` reserves physical slots before submitting tasks. Schedule the command at your desired polling interval. It reuses the stored ECS client token across ambiguous responses. See [capacity and cost accounting](../infra/fargate/Capacity.md). One task claims one step after startup, so image pull time is outside the engine lease. An empty claim exits cleanly.

The scaffold does not provision AWS resources. The dispatcher limit controls requests per pass. A fleet-wide concurrent-task limit and cloud billing reconciliation are production milestones. A duplicate task can still incur startup cost even if it finds no work. [ECS RunTask API](https://docs.aws.amazon.com/AmazonECS/latest/APIReference/API_RunTask.html)

## HTTP surface

All `/api/` endpoints require a bearer credential. The local UI forwards human API requests and the separate runtime connects outbound to the central worker API.

| Method and path | Input or result |
| --- | --- |
| `GET /mode` | Public server mode |
| `GET /api/state` | Current user, available reviewers, adapter tariffs, templates, recent visible runs and pending assigned reviews |
| `GET /api/outcomes` | Visible repository counts and paginated artifact records. Filter by `repo=owner%2Frepo`, `kind=pr` or `kind=all`, `pr` and `offset`. `repo=~` selects unassigned artifacts. Each page contains up to 30 results. |
| `POST /api/templates` | Validated workflow definition. Returns a new immutable template ID |
| `GET /api/runs` | Owner history, newest first. Use the returned `before` cursor to read the next 50 runs. |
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

1. Start Docker or Podman with Linux containers. In the **Local developer**
   console, open **Workflows → Hermes coding → Configure worker**.
2. Use **Browse folders** to pick your Git checkout. Flywheel reads the name
   from the Git origin and pins the current commit. You can edit the repository
   name and commit under **Project folder → Repository and commit**.
   If your checkout no longer contains the pinned commit, use **Use current commit**
   in that section and save, or fetch the original commit to keep the pin.
   If the current branch has no commit, check out a branch with a commit or
   enter an existing SHA in **Pinned commit**.
3. For terminal setup, sign in with `copilot login`, launch with `./run.sh --copilot-cli`,
   and select **GitHub Copilot CLI** under **Model connection**. Restart with the same flag after saving.
   Choose **ChatGPT / Codex** or **GitHub Copilot (VS Code)** under **Model connection** to
   use a plan connected through the [Flywheel VS Code extension](../desktop/subscriptions/README.md).
   **Save worker** uses the model from the selected connection. The subscription is available
   to the local worker's owner and the worker container runs offline. For your own
   OpenAI-compatible URL, choose **Custom model endpoint** and enter the URL,
   model ID, and API key if required. Flywheel chooses the engine, prepares the pinned
   [official Hermes image](https://hermes-agent.nousresearch.com/docs/user-guide/docker),
   and creates the `flywheel-model` bridge network for a custom endpoint if needed. If the endpoint
   runs on a different container network, choose that network under **Advanced
   settings**. A named network alone does not filter destinations.
4. Restart Flywheel after active runs finish to apply the profile. In either
   console, open **Workflows → Hermes coding → Configure run**. Select a local
   or central worker registered for this profile, enter the task, and start.
   The operator's profile determines the repository and base for every task on
   this adapter. A repository mentioned in a brief does not change the target.
5. Inspect the base SHA, patch SHA-256, independent check result, bounded
   output and complete patch in the run's artifact. Passing checks lead to
   reviewer sign-off. Failed checks retain the evidence and end the run.
   A revision starts again from the pinned base with previous evidence and
   reviewer feedback. The configured charge is 10 accounting cents per step.

The default verifier applies the exact patch in a separate offline container and
runs Git’s whitespace and conflict-marker checks. To run your project’s tests,
choose **Advanced settings → Verification mode → Project tests**. Provide an
installed image with the repository's dependencies, POSIX sh, Git, chmod, and
find. Provide an executable under `/opt` that runs the project’s checks from the
checkout and returns nonzero on failure. The verifier runs as UID/GID 65532
with a read-only root filesystem and writable temporary storage.

Flywheel stores the profile and any optional model API key in the private
`.flywheel/hermes-worker.json` file. **Save worker** prepares the worker and shows live progress. To inspect
prerequisites separately, use **Check worker** and expand **Check results**.

For operator-managed setup, copy `examples/hermes-coding.json` and launch with
`./run.sh --hermes-coding /path/to/profile.json`. Install the specified Hermes
image on the engine first. Its `hermes` executable must support
`chat --query-file - --toolsets file --provider custom --model ... --base-url ...`.
An operator profile can name
an environment variable with `key_env` for model authentication. The HTTPS
identity deployment requires operator profiles. The local launcher can use
its saved worker profile with `--github-publisher` or `--subscription`.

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

### Connect a publisher in the local console

Save a project folder under **Workflows → Hermes coding → Configure worker**, then open **GitHub publishing** in the same workflow.

1. Under **Publish using**, choose **Personal access token** or **GitHub App**.
   - For a token, use **Create a fine-grained token**, select the worker repository, and grant **Contents** and **Pull requests** read and write access. Paste the token in Flywheel. GitHub attributes the draft PR to the token owner.
   - For an App, use **Create a GitHub App** to open registration with the publishing permissions preselected. Install the App on the worker repository, enter the **App ID**, and choose the downloaded **.pem** key.
2. Click **Verify and save**. Flywheel checks repository access and selects the repository’s default branch. Token verification reads the repository and pull request list. GitHub enforces write permissions when the reviewer publishes. Set a different branch under **Target branch and webhook updates** if needed.
3. Restart with your usual launcher command and start a new coding run. After approval, the assigned reviewer can select **Open draft PR**. Runs started before publishing was enabled have no publication target.
4. To receive PR status updates or trigger intake from webhook events, enable **Receive GitHub webhook updates**, configure a public HTTPS route to `/webhooks/github`, and use the same signing secret in Flywheel and GitHub. For a PAT, configure a repository webhook. For an App, configure its webhook. Draft creation works with webhooks off.

The local launcher keeps this workspace’s credentials in a private file under `~/.flywheel/publishers/`. **Disconnect** removes the saved connection and takes effect after restart. The Hermes worker remains editable when publishing is configured this way.

### Operator-managed publisher profiles

For a PAT, pass a profile such as the following with `--github-publisher`. Store the token as the only line in a private file on the launcher host outside the worker checkout. Paths are resolved relative to the profile. Add `webhook_secret_env` if you use a signed repository webhook.

```json
{"auth_method":"pat","token_file":"credentials/publisher-token","base_branch":"main"}
```

To configure an operator-managed GitHub App, follow these steps.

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
and GitHub publishing permissions are exercised by their respective live operations.

### Start Hermes from a GitHub issue

The **GitHub issue to draft PR** source connects the built-in Hermes coding
workflow to one repository. Source reads use a read-only GitHub connection.
The signed webhook wakes the source. Flywheel reads the current issue from
GitHub and applies the source’s label, hold, review, and launch-cap settings.
The normal polling schedule also picks up eligible issues after a missed event.

1. Configure the Hermes worker and publisher described above. To receive issue
   updates immediately, subscribe to **Issues** alongside **Pull requests** in
   the repository webhook for a PAT or the App webhook for a GitHub App.
   For an App, also grant read access to **Issues**. Use the webhook URL and
   signing secret configured in Flywheel.
2. In the local console, open **Work intake → Sources → Add connection**. Choose **GitHub**,
   enter the worker repository and a token with read access to its issues and metadata,
   then select the owners and audience. For an operator-managed installation, the equivalent
   launcher command uses the three profiles:

   ```sh
   python3 scripts/dev.py --hermes-coding /path/to/coding.json \
     --github-publisher /path/to/publisher.json --intake-connections /path/to/intake.json
   ```

3. In **Workflows → Hermes coding → Connect GitHub issues**, select the source
   connection and assigned reviewer. The repository comes from the worker
   profile. If you use a ChatGPT / Codex subscription, select **Local**
   (shown as **My local runner** in the **Runner** menu). Set **Launch mode**
   to **Review in inbox** so you can edit the brief before starting Hermes.
   Choose **Preview**, then **Enable source**. Existing eligible issues are
   available for manual backfill.
4. Add the source’s ready label (default `flywheel-ready`) to an open GitHub
   issue in the worker repository. For a fixture with a file named `value`
   containing `old` and a verifier that checks its contents, use this sample ticket:

   > **Update the default value**
   > Change the contents of the file named `value` to `new` followed by a
   > newline. The independent value check must pass.

5. In **Work intake → Sources**, select **Pull now** on the issue source.
   As the source owner, open the issue card on the **Task board**, review or
   edit the **Build brief**, then select **Launch reviewed brief** to start Hermes.
6. When the run reaches review, the assigned reviewer opens the issue under
   **Work intake → Task board → Your issue updates**. Inspect the **Candidate diff**,
   **Independent tests** output and accounted cost. If the patch is ready, select
   **Approve** under **Review decision**, reopen the issue card, then select
   **Open draft PR**. The board shows the PR number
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

### Review an incoming pull request

With the Hermes coding, GitHub publisher and intake profiles configured, grant
the intake connection read access to pull requests in the designated repository.
Choose **Hermes pull request review → Connect pull requests**. Select the label
and human reviewer. Existing matches form a baseline and can be launched from
the inbox. A new base or head revision gets a separate admission receipt.
Signed pull request events wake the source. Scheduled reads also detect changes.

Flywheel captures the PR's base, head and changed files. It rechecks the PR
after fetching the files. The review supports complete textual diffs of up to
50 files and 48 KB. Binary files, incomplete patches and unsupported sizes
are marked for human inspection. Hermes receives the captured diff in a
disposable container with no checkout, publisher credential or host volume.
The assigned reviewer sees functional findings in Flywheel, anchored to added or removed
lines of the captured revision. Follow-up changes appear as separate reviews.
Reviewers can request rework or approve the report in the usual approval inbox.

Set `container_engine` in the coding profile to `docker` (default) or `podman`.
Use Linux containers, the same locally installed Hermes and verifier images,
an egress-controlled model network and a local engine socket. Open **Check
coding setup** for engine, image, network and Git revision checks. The Linux
workflow exercises issue intake through the real hub, container execution,
review and draft publication on each engine using a deterministic edit and
a simulated GitHub service.

### Qualify a release

**Fresh install.** On the staging host, provide the intended account's
read credential as `FLYWHEEL_ACCEPTANCE_TOKEN`. Start the timer before
installing the fresh Flywheel workspace, once external credentials are ready:

```sh
python3 benchmarks/live_acceptance.py --console https://flywheel.example.com \
  --repository example/service --issue 42 --output fresh-install.json
```

A developer completes the setup and a named reviewer approves and publishes
the result. The timer waits for a new matching issue run, checks the recorded
test result and patch digest, and writes the run, PR and elapsed seconds.
Verify the PR against the installed App on GitHub. The target is under 1,800
seconds. The timer reads the console and performs no approvals.

**Matched workflows.** Run `python3 benchmarks/workflows.py prepare /tmp/flywheel-cases`
with a new directory. It creates a reproducible Git repository, ten
ticket briefs, ten PR head references, verifier entry points and an empty
observations file. Use representative design-partner tickets in the same
manifest format for a customer qualification. Keep the manifest and oracle
outside the candidate checkout.

1. Copy `benchmarks/workflows.py` and `benchmarks/check_ticket.py` into the
   verifier image under `/opt/flywheel-bench` and install the generated
   `ticket-checks` directory under `/opt/checks`. Pin the image. For each
   ticket set the worker's check to `/opt/checks/T01` through `T10`. Mirror
   the task base to the authorized sample repository and pin its Git SHA.
2. Give Flywheel/Hermes and a separate OpenHands benchmark installation the
   same brief, base revision, model and budget. Start independent workspaces
   per ticket. Record the actual model cost in one currency, elapsed seconds,
   interventions, run receipt, reviewer and acceptance decision for each attempt.
   A timed-out or rejected task remains in the denominator.
3. Submit the ten known PR revisions to the review workflow. To exercise just
   the Hermes review container against the same captured diffs, use
   `python3 benchmarks/workflows.py review /tmp/flywheel-cases/manifest.json coding.json`.
   Keep ground truth from the reviewer until independent adjudication. Record
   whether a finding was raised and whether it identified the functional defect.
4. Fill the generated observations file and run
   `python3 benchmarks/workflows.py score /tmp/flywheel-cases/manifest.json observations.json`.
   The gate requires eight accepted Flywheel PRs, at most one behind the
   comparison, four correctly identified defective PRs, and at most one clean
   PR flagged. A mismatched model, budget or revision invalidates the comparison.

### Corporate pilot on a private worker

Deploy one Flywheel installation per organization on a dedicated host in
its private network. Keep the two internal Rust listeners, worker adapter,
engine socket, SQLite databases and publisher key accessible only to the
trusted host services. Route the public console through an HTTPS OIDC sign-in
proxy. Configure its upstream to pass the signed access token as
`X-Forwarded-Access-Token` and strip client-supplied identity headers. The
issuer must mint a JWT access token for Flywheel's API audience with immutable
subject and group claims. Supply the corporate origin for browser POSTs.
Route only `POST /webhooks/github` directly to the HMAC receiver. Use
provider-managed sign-in, token refresh and logout at the proxy.

1. Install `enterprise/requirements.txt`. Copy `examples/organization` to
   a protected directory. In `deployment.json` set the dedicated state
   directory, principals and paths. Map immutable issuer subjects to these
   principals and IdP groups to their allowed roles in `identity.json`.
   Configure a trusted HTTPS JWKS endpoint or local public signing keys.
2. Configure a corporate coding profile with the exact repository, private
   model URL, model name, dedicated network, acceptance program and installed
   image digests. Use a worker host with egress restricted to the private
   inference endpoint. Configure separately scoped credentials for each
   read connection, model and GitHub App. In the intake profile set owner
   and audience IDs to the accounts in this installation. Configure a
   read-only Jira connection for the restricted example. To enable the other
   launcher-managed worker, add an authorized editor ID as `local_worker_owner`
   in the deployment and allow the local target in the policy.
3. Edit `standard.json` and `restricted.json` to match the repository and
   approved infrastructure. The standard example allows GitHub, Jira and
   manual starts with one reviewer. The restricted example requires Jira,
   Podman and two distinct authorized reviewers. Configure the Jira source
   with the built-in Hermes coding template. Each run pins its version,
   repository and effective policy in the hub transaction. Repository
   overrides can narrow permissions, lower maximum budget or retention, and
   increase required approvals. Both profiles use the same application.
4. Start the service as the dedicated account. For example:

   ```sh
   python3 scripts/dev.py --corporate /etc/flywheel/deployment.json \
     --hermes-coding /etc/flywheel/coding.json --github-publisher /etc/flywheel/publisher.json \
     --intake-connections /etc/flywheel/connections.json
   ```

5. An administrator opens **Organization** to activate the restricted profile
   or restore a previous version. Existing runs keep their original rules.
   The assigned reviewer approves the tested change. A second authorized
   reviewer uses **Independent approvals** to inspect and endorse the exact
   diff and test evidence. The first reviewer then publishes. A changed
   candidate invalidates the evidence binding. Viewer accounts cannot endorse.
6. Use **Export audit JSON** for attributable admissions, state transitions,
   approvals, independent endorsements, publications and policy changes.
   The org API paginates at 500 events. Use a stopped pilot workspace to
   preview `python3 -m enterprise.retention /var/lib/flywheel`. Add
   `--apply` to expire eligible terminal run evidence, worker receipts and
   old audit events after the pinned maximum retention period. Run IDs,
   version history and published PR links survive. Pending publication
   intents are preserved for reconciliation. Live source feeds, original
   uploaded files, Git repositories, GitHub records and backups require
   separate retention settings in their own stores.

The reference tests use ephemeral signed identity tokens and both policy
profiles. Qualification with the customer's issuer, VPC, connectors and
actual inference endpoint belongs to the deployment acceptance run.

**Tests-only release policy.** To open a draft automatically after independent
tests pass, an operator can explicitly enable the separate
`examples/organization/tests-only.json` profile. Add a dedicated
`release-bot` principal with role `reviewer` to the deployment and set
`auto_reviewer` to its ID. Leave it out of the IdP subject map. Select that
reviewer on the coding source. The service rechecks artifact identity, test
result, repository and target before recording the hub decision, then uses
the same idempotent scoped draft publisher. Admins see retry and intervention
states in **Organization**. PR review continues to use a human reviewer.
The standard and restricted examples keep their human approval requirements.
