# Native repository build worker

This is the opt-in implementation of the FW02 `pilot-native` route. The hub uses `flywheel_adapters::build_backend::NativeBackend(LocalSupervisor { ... })` for build-v1 submit, lookup and cancel. The supervisor is a trusted local Python process. Only that process can access its SQLite receipt journal, read-only Git mirror, broker socket and Docker daemon. The existing Wasm and text adapters use their existing registry.

## Configure one assignment

Use Linux, Python 3.9+ with `python3 -m pip install -r runtime/native-build/requirements.txt` (the broker validates build-v1 messages with `jsonschema`), Git with `ls-tree --format` support, and a local Docker Engine with seccomp and cgroup v2 memory, CPU and PID controllers. The local endpoint is `unix:///var/run/docker.sock`. Use an operator-owned directory for the supervisor, profile, grant, receipt database and approved dependencies. The supervisor account needs exclusive access to that directory and the Docker daemon. Anyone able to run commands as that account is trusted. Run the supervisor on a host dedicated to this trust boundary.

Install a reviewed Linux image with Python at `/usr/local/bin/python3`, Git, GNU timeout and the approved build tools. Code and dependencies baked into this image must be suitable for the repository's audience. The acceptance test pulls a multi-architecture Python image by registry digest and binds the resolved local image ID to both admission and execution. Set `runtime_digest` to the matching platform's local image ID (`sha256:...`). Keep that image available locally. Launch uses `--pull=never`.

An illustrative operator profile follows. Substitute the approved values before use. The optional dependency file is addressed by its SHA-256 and delivered as bytes at `/work/dependencies`. The optional provider socket belongs to the trusted broker. Omit both keys for an entirely offline tool invocation.

```json
{
  "enabled": true,
  "principal": "owner-ada",
  "repository": "fixture/calendar",
  "base_ref": "refs/heads/main",
  "mirror": "/srv/flywheel/mirrors/calendar.git",
  "database": "/srv/flywheel/private/native.sqlite",
  "image": "sha256:<approved-local-image-id>",
  "timeout_seconds": 60,
  "argv": ["/opt/tools/build-candidate"],
  "dependency": {"path": "/srv/flywheel/deps/calendar.dat", "digest": "sha256:<blob-digest>"},
  "provider": {"socket": "/run/flywheel/calendar-model.sock", "max_cents": 20}
}
```

The hub writes the grant from its authenticated, committed FW04 assignment. It contains the full v1 `identity`, numeric `attempt` and `reserved_cents`. Issuing the grant binds owner, repo, backend and operation to the canonical digest of the frozen inputs. All profile paths and argv come from operator configuration. A missing or disabled profile refuses new work. The receipt journal is local to the execution backend. The hub remains authoritative for business state, reservations and human decisions.

## Run and recover

```sh
python3 runtime/native-build/supervisor.py --config PROFILE --grant GRANT exchange < submit.json
python3 runtime/native-build/supervisor.py --config PROFILE --grant GRANT work
python3 runtime/native-build/supervisor.py --config PROFILE --grant GRANT exchange < lookup.json
python3 runtime/native-build/supervisor.py --config PROFILE --grant GRANT candidate
```

- `exchange` reads one v1 message on stdin and returns a JSON array. Submission commits acceptance before dispatch. Repeated identical requests recover that assignment. The Rust adapter issues one lookup at the original backend after ambiguous submission. An unavailable authority leaves recovery pending.
- `work` atomically claims a queued assignment. The source broker checks that the frozen SHA belongs to the allowlisted ref's history, then supplies only the base commit, tree and blobs. The guest makes a detached checkout in a private tmpfs. Approved argv runs there with the criteria in `/work/criteria.json`. The supervisor never executes checkout commands on the host. The pilot bounds source inputs to 8 MiB, candidate packs to 4 MiB, memory to 512 MiB, CPUs to one, processes to 64, workspace to 128 MiB and wall time to the configured deadline. It rejects submodules. Bake required tools into the immutable image or supply a vetted offline dependency blob.
- A private model broker can return one patch for this assignment. Its Unix stream protocol takes one line of UTF-8 JSON with `identity`, `max_cents`, frozen `inputs` and base64 `checkout_pack`. Reply with one line containing the same `identity`, base64 `patch` and integer `total_cents`. The operator must authorize source disclosure to that broker. It holds the provider credential, restricts upstream destinations, and enforces the granted sub-budget before spending. The supervisor checks the sub-budget before requesting a patch and checks the cumulative receipt. An ambiguous paid request leaves spend unresolved. It is never automatically repeated.
- `lookup` returns the attempt, watermark and contiguous events after the caller's cursor. `replace` accepts a strictly newer hub-issued fence only while the original operation is still queued and has produced no events. Invoke `recover` after establishing that the executing supervisor was lost. Recovery stops the named container and records failure or finishes cancellation. A daemon outage leaves durable state available for another recovery attempt.
- `cancel` fences a queued or active job before confirming it stopped. After a candidate handoff, its acknowledgment asks the hub and publisher to reconcile any external effects. `candidate` atomically hands off a private JSON object containing `head_sha` and a base64 Git pack of proposed objects relative to the frozen base. The pack is untrusted. FW07 must import and inspect it in a fresh isolated checkout, verify the commit's parent, criteria, and actual head, and produce independent proof. FW06 owns publication. A returned candidate is open for validation.
- This driver uses one trusted supervisor account and one local backend journal. FW09 wires the authorized hub entry points and dispatch loop. FW10 qualifies a real staging owner, model broker and spending cap. Rollback disables admissions and drains or reconciles active containers and outstanding costs before retiring their profile or journal.

Run `python3 tests/build_backend.py` on a Docker host with the listed controllers. `python3 tests/build_backend.py ProtocolTests` exercises the offline control cases separately. The full command requires the real restricted image tests to pass.

## Adaptive repository tools for a private patch broker

For an opted-in coding agent, `runtime.repository_tools.RepositoryTools(snapshot)` supplies the pinned map, paged file listing, literal search and targeted line reads. The operator creates the Snapshot from the authenticated owner, logical repository, base SHA and admitted paths. Passing a private `sqlite_cache` directory adds the `relationships` tool. Its first use builds an immutable generation for that grant. A question answered with ordinary reads incurs no graph build. Static relationship results include cited lines for checking against source.

A local agent can use these tools directly with a private JSON profile containing a local `mirror` path and a `grant` object with `owner`, `repository`, full commit `sha` and the exact list of admitted `paths`.

```sh
python -m runtime.repository_tools "$PROFILE" map
python -m runtime.repository_tools "$PROFILE" call search '{"text":"self.broker("}'
python -m runtime.repository_tools "$PROFILE" call read_lines '{"path":"runtime/native-build/supervisor.py","start":195,"end":205}'
python -m runtime.repository_tools "$PROFILE" --sqlite-cache "$PRIVATE_CACHE" call relationships '{"symbol":"Supervisor.work","query":"broker patch"}'
```

To integrate the tools into an existing authorized Unix-socket broker, call `runtime.repository_agent.build_patch_reply` from its assignment handler. Pass the parsed native request, the independently admitted `identity`, scoped `tools`, operator `authorized_cents`, a persistent private `journal` directory, pinned `model`, `max_turns`, `max_output_tokens` and the operator's metered `send_once` transport. The function returns the native identity, base64 patch and cumulative charge in whole cents. The journal stores private candidate bytes and receipts, returns completed replies on replay, and fences incomplete dispatches for reconciliation. Each operation has one broker profile. An operator can set `provider.timeout_seconds` for a multi-turn session (default 15, range 1–600). Size this within the deployment's dispatch deadline.

The transport returns the request ID, SHA-256 digest of the forwarded bytes, reconciled charge in microdollars and upstream response. The ordinary build validator independently checks the candidate before a production decision.
