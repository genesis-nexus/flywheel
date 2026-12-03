# Run a corporate Jira defect through Flywheel

This guide produces one reviewed draft PR in a designated test repository. It uses the native Linux worker on a dedicated Docker host, a trusted publisher and the hosted identity flow. The five JSON files in this directory are editable templates. Admission starts disabled and the model budget starts at zero.

## Configure the pilot

From the repository root, build the binary with `cargo build --locked --release -p flywheel` (Rust 1.90+) and copy this directory to an operator-controlled path outside the checkout. The examples below use `CFG=/etc/flywheel/pilot`. Run Python commands from the repository root on Linux with Python 3.9+ and Git with `ls-tree --format`. Use the service manager or secret store for each process's environment.

| File | Values to set |
| --- | --- |
| `connections.json` | Connection name, authorized project keys, Jira site including any context path, token environment variable, owner and reviewer audience. Jira Cloud uses email and an API token. Add `cloud_id` for a scoped Cloud token. For Jira Data Center set `deployment` to `data_center`, omit `cloud_id` and `email`, and supply a read-only bearer PAT. |
| `source.json` | One defect in JQL, exact ready status, criteria field (such as `customfield_10042`), polling interval, per-pull cap, reviewer and repository. Leave automatic admission off for the first run. |
| `hub.json` | Owner, reviewer, owner allowance in cents and concurrent step limit. Populate every empty token field with a separate random secret of at least 24 characters from your secret store. The owner's target token enables that target internally. Default target is `central`. |
| `identity.json` | Trusted JWT issuer, audience, key IDs and raw Ed25519 public keys encoded in base64url without padding. Map immutable issuer subjects to the user IDs in the hub file. Provision an unexpired issuer token for the scheduler at `$FLYWHEEL_INTAKE_TOKENS/<owner-id>` and rotate it. |
| `profile.json` | Match the source connection, owner, target and repository. Set the immutable numeric repository ID, exact repository casing from its HTTPS clone URL, App bot login, visibility, Git host, REST API base (including any path prefix), and API version supported by your installation. For GitHub.com use `https://api.github.com` and `https://github.com`. Choose a private test repository for this pilot. The build contract supports private and public repository audiences. Enterprise internal visibility needs a separate audience mapping. The publisher checks repository ID, clone URL and visibility at startup. |

Set `base_ref` and the current full `base_sha` of the authorized test branch. Provision a read-only bare mirror for the worker and a separate writable bare object store for the publisher, both containing that commit. For example, use `git clone --bare <approved-https-clone-url> <directory>` once for each store under the appropriate service identity. Refresh the branch and re-pin the profile before accepting a new baseline.

Install the reviewed worker image by registry digest, then set `image` to its platform-specific local image ID from `docker image inspect --format '{{.Id}}' <pinned-image>`. The image must provide the candidate tool specified in `argv`, the validator tools and the [native worker prerequisites](../../runtime/native-build/README.md). The command runs inside the isolated checkout. For a deterministic first run you can supply an approved candidate patch as `dependency: {"path":"/approved/fix.patch","digest":"sha256:…"}` and set `argv` to `["git","apply","/work/dependencies"]`. For model-assisted changes, configure the optional `provider` object with the private broker's absolute `socket` and `max_cents`. The broker applies its upstream endpoint, model, credential and spend policy. The guest receives the returned patch before running `argv`. Owner, build and broker limits are in cents. Hosting costs are controlled separately in the hosting account.

Supply an independent regression patch on the worker. Set the same `sha256:<hex>` from `sha256sum regression.patch` in its validator profile and criterion. Set the test argv, base failure exit, exact failure line and exact candidate pass line. Copy the assertion verbatim from the Jira issue into both profile entries. The validator runs the tests on fresh base and candidate checkouts.

Give the worker a private journal directory and the publisher its own journal and object store. Make the pack exchange directory writable by the worker and readable by the publisher, with a setgid shared group so the worker's mode-0640 packs inherit the group. Put the publisher socket in a publisher-owned setgid directory accessible to the worker group. The publisher alone receives contents and pull-request write permissions for the test repository. Set its rotating installation token file for both REST calls and HTTPS pushes. For existing deployments using the token environment variable instead, provision a scoped Git credential helper for the verified clone URL. Configure corporate certificate trust for Python, Git and the Rust transport with TLS verification enabled.

## Check and start services

Run the first check on the control host and the second on the worker host. The worker needs only the non-secret build profile from this bundle and its own assets. Both checks run locally without opening a Jira connection or creating a PR.

```sh
python3 scripts/check_build_setup.py "$CFG"
python3 scripts/check_build_setup.py "$CFG" --worker-host
```

Once the checks pass and the run is authorized, set `enabled` to `true` in both the hub and worker copies of the same build profile. Keep the worker's copy stable until the accepted job drains. Start the following foreground commands as separate supervised services. Paths and ports below can be changed together. In the examples `BIN` is the absolute path to the built Flywheel binary.

| Process | Environment for that service | Command |
| --- | --- | --- |
| Hub | `FLYWHEEL_CONFIG=$CFG/hub.json`, `FLYWHEEL_IDENTITY_PROFILE=$CFG/identity.json`, `FLYWHEEL_BUILD_PROFILE=$CFG/profile.json`, `FLYWHEEL_DB=/srv/flywheel/hub/hub.sqlite`, `FLYWHEEL_BIND=127.0.0.1:7500` | `"$BIN" hub` |
| Local console backend | `FLYWHEEL_CENTRAL_URL=http://127.0.0.1:7500`, `FLYWHEEL_BIND=127.0.0.1:7501` | `"$BIN" local` |
| Intake and console gateways | Same config, identity profile and database path as hub, `FLYWHEEL_INTAKE_TOKENS` directory and the named Jira secret (example `CORP_JIRA_TOKEN`) | `python3 -m intake.gateway --connections "$CFG/connections.json" --hub-backend-port 7500 --local-backend-port 7501 --hub-port 7400 --local-port 7401` |
| Publisher | Central hub URL in `FLYWHEEL_CENTRAL_URL`, `FLYWHEEL_PUBLICATION_GRANT_FILE` and `FLYWHEEL_PUBLISHER_TOKEN_FILE` | `python3 apps/flywheel/src/repository_build/publisher.py "$CFG/profile.json"` |
| Worker and independent validator | Same central URL, `FLYWHEEL_WORKER_GRANT_FILE`, build profile, Docker access and optional broker socket | `python3 apps/flywheel/src/repository_build/worker.py "$CFG/profile.json"` |

Run the two console backends and gateway on one control host with exactly one intake scheduler. Put the organization's TLS reverse proxy in front of the loopback gateways (7400 for central and 7401 for local). Set the worker and publisher URL to the **central** gateway's HTTPS origin. Place those two services on a trusted host where they can share the Unix socket and candidate packs. If migrating the control database to PostgreSQL, configure the same DSN and space for every orchestration process using the [shared orchestration guide](../../db/Shared-Orchestration.md).

Before starting the worker and publisher, obtain separate short-lived Flywheel grants. POST to the **central** gateway's `/api/identity/grants` using the owner's issuer bearer. Send `{"audience":"worker","target":"central","ttl_seconds":3600}`, then repeat with audience `publisher`. Write each response's `token` to the respective service-only grant file and retain its `id` for rotation or revocation. Renew before expiry using the prior ID in `replace` and atomically replace the corresponding file. The publisher's GitHub installation token is a separate credential. [Hosted grant reference](../../apps/flywheel/src/identity/README.md)

For example, the following POSIX shell function reads an owner bearer from a private file and sends JSON to the console gateway. Set `CENTRAL` to the HTTPS origin and `OWNER_TOKEN_FILE` to the owner's token path. Run these commands on the trusted control host.

```sh
pilot_post() {
  { printf 'Authorization: Bearer '; tr -d '\r\n' < "$OWNER_TOKEN_FILE"; printf '\n'; } |
    curl --fail --silent --show-error --header @- --header 'Content-Type: application/json' \
      --data-binary "@$2" "$CENTRAL$1"
}

pilot_post /api/intake/preview "$CFG/source.json"
# After checking the returned defect and audience, enable the source once.
pilot_post /api/intake/create "$CFG/source.json"
```

## Run one defect

1. Sign in to the local console as the mapped owner. In **Work intake**, preview the Jira source using the settings from `source.json`. You can use the two API calls above in place of the console source form. Create the source once.
2. Open the matching baseline or review item, confirm its revision and assertion, and launch the reviewed brief. The scheduler submits it to the hub. Check the board in both consoles for the same operation. The worker builds the pinned revision and the validator records the base failure and candidate pass.
3. Verify the draft in the configured GitHub repository. Match its head SHA and PR number to the Flywheel card. Sign in as the assigned reviewer, inspect the evidence and submit the decision for that head. Leave the worker and publisher running until the confirmation appears. Approval completes the Flywheel run. Merging the PR is a separate repository action.
4. Retain the operation ID, Jira revision, base/head SHAs, validation and receipt status, draft number, reviewer decision, and actual spend. For a pending publication, check that the publisher grant, GitHub installation token and repository permissions are current, then resume the same operation. Keep the journals and packs so it can reconcile. For cancellation use the build cancel action and observe the final receipts.
5. Pause the source and disable new admissions on the hub. Drain the worker before changing its profile. Revoke pilot grants, rotate external credentials as appropriate and apply your test repository's branch/PR retention policy. On publisher restart, remove a stale socket only after confirming its previous listener has exited.

For optional post-PR checks, configure `followups` with integer `rounds`, `round_cents` and `budget_cents`, keep the observed head in the mirror and run `python3 apps/flywheel/src/pr_checks/poll.py "$CFG/profile.json"` on a timer. Give this observer a separate read-only checks/repository/PR credential via `FLYWHEEL_CHECKS_TOKEN_FILE` and the same orchestration database.

The native path can run without AWS. The separate [FW13 Fargate draft](https://github.com/genesis-nexus/flywheel/pull/16) contains the optional dispatcher settings, slot and retry limits, usage import and live qualification procedure. Its build task and isolation backend still require staging qualification.
