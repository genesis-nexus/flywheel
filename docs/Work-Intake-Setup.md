# Work intake setup

The development launcher serves both consoles and starts one scheduler for the hub. Python 3.9+ and the existing Rust toolchain or a compatible Flywheel binary are required. Intake persists in the hub SQLite database. Use one launcher per database.

For a first connection, follow the [illustrated Hermes and work intake setup guide](Workspace-Setup.md).

## Try a file

1. Run `python3 scripts/dev.py` and sign in using either developer link. Open **Work intake → Sources**. Select **Uploaded definitions**, a workflow and a repository. Choose a different runner or reviewer under **Advanced settings** if needed. Click **Enable source**.
2. Import a CSV with the columns `ID,Title,Criteria`. The source also accepts different column names through **Workbook mapping**. Open the inbox row, inspect the original, edit the brief and select **Launch reviewed brief**.
3. Refresh **Launch history** and inspect the run. The normal run dialog offers **View captured source** to users who can read that run. Reimporting the same keyed row produces one launch under the default first-match policy.
4. For a build that changes or compiles code, register an HTTP build adapter, import a workflow that uses it, and bind the source to that workflow. The destination and source revision accompany the job brief. Configure the adapter's checkout and allowed repositories server-side. The bundled Delivery workflow prepares a proposal.

XLSX/XLS, DOCX, PDF and raster images use `intake/requirements.txt`. Install Tesseract to extract image text with bounding boxes and antiword for legacy DOC. Scanned PDF pages and images with no readable text can be described during review. Export diagrams as an image or PDF. File size is limited to 8 MiB. Select one or more imported candidates to merge or split them into reviewed briefs. Each derived candidate retains the source locations.

## Connect a provider

In a local workspace, sign in as a developer and open **Work intake → Sources → Add connection**. For GitHub, save a personal access token or installed App and select a repository from the list. For Jira Cloud, enter the site, account email, project keys and API token. To share reviews, select the reviewers under **Name and reviewer access**. Save the connection, select a workflow and complete the source form. Use **Preview** to check access before choosing **Enable source**.

Use **Edit** under **Provider connections** to replace a token or change reviewer access. The launcher keeps these credentials in the private `.flywheel/intake-credentials.json` file. The app stores the token on the launcher host and never displays it after saving.

For corporate deployments, Jira Data Center, QMetry, or GitHub Projects node ID allowlists, copy `examples/intake-connections.json`, retain the providers you use, replace sample resource identifiers, and set the named token variables in the launcher's environment. Restart the launcher after changing environment tokens. Source definitions, candidate history and receipts survive rotation. For a source paused after a 401, use **Resume**.

```sh
python3 scripts/dev.py --intake-connections ./connections.json
```

| Provider | Configuration |
| --- | --- |
| Jira Cloud | Supply the site, allowlisted project keys, account email and API token. Include the cloud ID for a scoped API token. Enter a JQL condition such as `issuetype = Story`, the actual ready status, and the acceptance-criteria field ID. Flywheel observes other statuses in the selected collection so a later transition can trigger a build. |
| QMetry in Jira Cloud | Configure the regional QMetry site and an Open API key. Define a named collection for each read operation, such as cases within a project or executions within a cycle. Verify its search path, method, project/cycle parameters, pagination, result list and field paths against your tenant's Open API response. The example mapping is illustrative. Set the ready value to the exact mapped status. Use a unique execution ID for an execution collection and include cycle, failure, steps or expected results in its evidence mapping. |
| GitHub Issues | Choose a repository from a connection with Issues read access. A blank ready label brings every open issue into intake for review or launch. To limit intake to labeled issues, select a ready label. Pull requests are excluded. |
| Dependabot and code scanning | Grant the token or App read access to the corresponding alert type. Select the repository, severity and optional ecosystem for Dependabot or ref, tool and rule for code scanning. Alerts retain their typed IDs and evidence. |
| GitHub Projects | Allowlist the ProjectV2 node ID and use a token that can read the board and its underlying issues. Select its status field and ready option. Enter additional text, numeric, date, single-select or iteration fields by name. Board drafts enter review. |

Only the configured owners can use a connection. Its audience must cover the run owner and assigned reviewer. Check the audience in **Preview** before enabling a source. The private network readers use only operator-specified connections. Provider secrets stay out of the run and worker processes.

## Scheduling and admission

Under **Advanced settings**, choose a polling interval or a daily time and IANA time zone. **Preview** performs a read without creating a source. **Enable source** takes a baseline. Existing matches can be selected for backfill. Later matches enter review or launch automatically. The per-pull cap leaves excess eligible work queued. A paused source retains its history. **Pull now** refreshes observations, and the dispatcher sends admitted work only for enabled sources.

Each source pins a template ID and a logical workflow family. To promote a new template, pause the old source and enable a new one with the same family. Automatic launch uniqueness spans sources within the same owner and family. Issues and Projects share issue node IDs. On-change mode fingerprints mapped build inputs. SQLite stores the accepted snapshot before dispatch and records the resulting run ID within the Rust hub's insert transaction. An ambiguous response can be retried using the same receipt. The normal runner enforces the template and owner budgets.

Each poll reconciles a bounded collection. A failed page leaves the previous observations intact. Pull errors record the latest error and next retry. Narrow large collections before enabling them. QMetry profiles support page and size field names, initial value, stride, page size, total field and dot-separated response field mappings. Supply a separately scoped profile for each connection audience.

### Stop everything at once

Create `.flywheel/PAUSE` at the root of the Flywheel checkout, or start the intake launcher with `FLYWHEEL_PAUSE=1`. Either switch blocks new intake dispatch across all sources. It does not cancel running runs or stop the poller from recording items from enabled sources. Unlike the **Pause** button on a source, which disables that source and stops its scheduled polling, the global pause leaves source settings unchanged. To resume dispatch, remove `.flywheel/PAUSE` if it exists and, if the launcher was started with `FLYWHEEL_PAUSE=1`, unset the variable (or set it to `0`) and restart the launcher. If both switches are active, clear both; sources paused individually still need **Resume**.

## Retrying a failed or blocked issue

Once GitHub Issue-to-PR intake has launched a run, editing the issue body or removing and re-adding `flywheel-ready` won’t start another run for the same issue number. [`Intake.pull()`](../intake/service.py#L171) passes observations to [`observe()`](../intake/store.py#L153), which matches them by source and a key built from the repository ID, item kind and issue number. [`Intake.create()`](../intake/service.py#L73) disables rebuild-on-change for Issue-to-PR, so a body edit doesn’t create a new build revision.

To start a new run, open a fresh issue in the same repository, link to the original, and apply the ready label. A Hermes patch over 24,000 bytes can leave the run `blocked`; if it does, split the brief into smaller issues and label each when it’s ready.

Use **Retry launch** only if dispatch failed before a run was created. [`Intake.action()`](../intake/service.py#L330) clears the dispatch error only when there’s no run ID; it doesn’t rerun a failed build.

## Verification

```sh
cargo build --locked
python3 tests/smoke.py
python3 tests/intake_smoke.py
python3 tests/intake_sources.py
```

The intake smoke test uses a Jira response fixture, an actual Flywheel hub and a local adapter that builds and executes a Python application archive. It checks restart recovery, duplicate pulls, run evidence permissions and repeated uploads. Live provider acceptance requires credentials and a representative collection.

## Task board

**Work intake** opens the task board in either console. Columns show progress and rows group tasks by workflow. Use **Swimlanes** to group by repository or see all tasks together. Search accepts a title, source key, repository, workflow or reviewer. Cards refresh every five seconds while the board is visible. An open task keeps its draft brief or reviewer note during refresh.

| Column | What puts a task here |
| --- | --- |
| Backlog | The source is waiting for eligibility or an existing match is available for backfill. |
| Ready | The item is queued for admission, waiting for launch, or the hub has queued a run for a worker. |
| In progress | A worker has claimed the run. The card shows the current workflow step and attempt. |
| In review | A brief needs intake review or an active run is waiting at an approval gate. The card identifies which review is needed. |
| Blocked | A task is on hold, its source paused before launch, dispatch failed, or the engine reported failure, rejection or a budget limit. |
| Done | The hub recorded completion of the workflow, including its configured gates. |

Open a card to inspect its source, current step and latest artifact. Owners can launch or skip reviewable briefs and record or release a pre-launch hold. A hold covers matching observations of the same build input across that workflow family. Release restores the normal intake rule. An owner who is also the assigned reviewer can decide from the card. Other assigned reviewers use Approvals. The hub validates the step and attempt at decision time. Skipped, combined and out-of-scope observations are available through **Include inactive**.

Issues and Projects can observe the same task. The board uses the same identity as launch admission so a single build has a single card. When rebuild-on-change is enabled, each distinct build input retains its own revision and run result. The board reads existing history on first load. The signed-in owner sees their source candidates and admitted runs.
