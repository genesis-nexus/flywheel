# Hermes 1.0.0 canary and rollback

Issue [#141](https://github.com/genesis-nexus/flywheel/issues/141) qualifies
[Hermes v1.0.0](https://github.com/NousResearch/hermes-agent/releases/tag/v1.0.0)
for the VPS coding worker. The release's waived CI failures leave upstream test
debt unknown; a passing canary is not a clean upstream test result.

Do this on the VPS Docker engine (or an isolated worker using the very same
images and platform), **not** in the change-authoring container. The checked-in
example still uses `latest`, and console setup already has a digest-pinned
fallback for new profiles. Neither tells you what a deployed worker actually
uses. Do not change those defaults, the live profile, or the verifier as part
of this qualification.

## 1. Capture and preserve the running baseline

Identify the worker's active profile and Docker context. Set `LIVE_IMAGE` to its
actual `hermes_image` (expected `docker.io/nousresearch/hermes-agent:latest`);
if it differs, use the actual value. Inspect the installed image **before** any
pull or build. Do not pull or retag `latest`.

```sh
set -eu
: "${LIVE_IMAGE:?set from the active profile}"
old_id=$(docker image inspect --format '{{.Id}}' "$LIVE_IMAGE")
docker image inspect --format 'ID={{.Id}} RepoDigests={{json .RepoDigests}} Platform={{.Os}}/{{.Architecture}}' "$old_id"
rollback="flywheel-hermes:rollback-${old_id#sha256:}"
docker image tag "$old_id" "$rollback"
test "$(docker image inspect --format '{{.Id}}' "$rollback")" = "$old_id"

# Match the worker's unprivileged, ephemeral home and avoid contacting a model.
hermes_probe() {
  docker run --rm --pull=never --network none --read-only --cap-drop=ALL \
    --security-opt=no-new-privileges --user 65532:65532 \
    --tmpfs /tmp:rw,size=512m,mode=1777 --env HOME=/tmp --env HERMES_HOME=/tmp/hermes \
    --entrypoint hermes "$@"
}
hermes_probe "$rollback" --version
```

Record this output in the run receipt, including the old profile reference, the
local image ID and registry digest(s) (`[]` if absent), platform, raw version
output and rollback tag. If the image is missing or its version cannot be
identified, stop and investigate rather than pulling `latest`. Keep the
rollback tag and image on the worker; protect it from cleanup during rollout.
Keep a private copy of the live profile for comparison.

## 2. Build a separate, pinned candidate

Confirm the registry artifact corresponds to the linked release and includes
the worker's platform. Resolve the digest **once** from the versioned image;
all subsequent Docker operations use that digest, not a moving tag. If the
versioned artifact is absent or cannot be tied to the release, stop. Do not
substitute `latest`, a guessed digest, or an unpinned ACP dependency.

```sh
upstream=docker.io/nousresearch/hermes-agent
platform=$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$old_id")
docker buildx imagetools inspect "$upstream:v1.0.0"
# Set HERMES_DIGEST from the verified Digest line in the inspect output.
: "${HERMES_DIGEST:?set the verified sha256 digest}"
printf '%s\n' "$HERMES_DIGEST" | grep -Eq '^sha256:[0-9a-f]{64}$'
base="$upstream@$HERMES_DIGEST"
candidate="flywheel-hermes:1.0.0-canary-${HERMES_DIGEST#sha256:}"
docker pull --platform "$platform" "$base"
docker build --platform "$platform" --build-arg HERMES_DIGEST="$HERMES_DIGEST" \
  -t "$candidate" runner/images/hermes
candidate_id=$(docker image inspect --format '{{.Id}}' "$candidate")
docker image inspect --format 'ID={{.Id}} RepoDigests={{json .RepoDigests}} Platform={{.Os}}/{{.Architecture}}' "$candidate_id"
hermes_probe "$candidate_id" --version
hermes_probe "$candidate_id" chat --help
hermes_probe "$candidate_id" acp --help
```

Record the base manifest digest, candidate image ID and version output. Require
version `1.0.0`; the tag alone is not proof. If ACP is missing, do not promote:
qualify a revised candidate with an ACP dependency pinned for that release and
rerun the gate. Preserve the fixed local candidate ID on this engine (use it
as the canary's `hermes_image`), or publish to an approved registry and use the
resulting `repository@sha256:...` for all runs and promotion. A remote worker
must not rely on a tag or ID only present on the build host.

Check the exact `runner/subscriptions.py:hermes_command` and
`runner/harnesses.py:_hermes` invocation: `chat --quiet --query-file - --toolsets
file --provider custom --model MODEL --base-url URL`. Native subscription mode
appends `--base-url` inside its guest. Verify flags in the `chat --help` output
and behavior with the native canary, including stdin, model routing, and `file`.
`_hermes` uses the same flags against the loopback meter; if that mode is being
promoted too, repeat the tiny task with `metered: true` before enabling it.
If the profile also serves PR review, check its additional `--max-turns` flag
and smoke-test that route before rolling out there. Help output alone does not
verify that Hermes honors a flag or that `hermes acp` can complete a turn.

## 3. Run and gate the canary

Use an isolated Flywheel instance with separate state and ports, no intake or
publisher, and a clean owner with no selected skills, plugins or MCP servers.
Use the normal leased **Hermes coding** workflow (which installs the observer
and retains activity); a direct CLI or benchmark invocation alone does not
qualify the plugin. Start the instance with `./run.sh --bin /path/to/flywheel
--hermes-coding /path/to/canary.json` and the isolated instance's port options.
For a dev workspace the launcher keeps state under the checkout's `.flywheel`;
use a separate checkout for a parallel instance. Restart only this instance
between profile changes.

Make private copies of the operator profile with a throwaway, pinned checkout
and a usage-reporting endpoint (including usage for streaming responses). Keep
the model, endpoint, auth path, network, verifier and limits fixed across
baseline and candidate where possible. Do not use Copilot bridges to qualify
non-zero usage; they intentionally do not provide it. If a different endpoint
or transport is needed for metering, record the difference and confirm the live
transport separately before promotion. Set `agent: "hermes"`, `toolsets:
"file"`, `driver: "native"`, `metered: false` and the pinned candidate reference
as `hermes_image` in the native copy. For the ACP copy change only `driver` to
`"acp"`; this uses the existing `hermes acp` stdio driver and loopback meter.
Use a fresh run/lease for each, not a retry of a prior lease.

For instance, pin a repo with `def greeting(): return "hello"` in `greeting.py`
and ask: “Use file tools to read `greeting.py` and change only the returned
string from `hello` to `hello, canary`.” Prefer an independent check that asserts
that exact edit; if using the built-in patch check, inspect the exact one-line
change as well. Run this once in native mode and once in ACP mode. Compare to
retained evidence from the old image for the same fixture and driver or collect
matching baseline runs before evaluation. Record unsupported baseline modes or
other gaps; do not represent them as matches.

Both candidate runs must pass all of the following:

- In Run Activity (`GET /api/runs/<run-id>/activity`, as owner or reviewer),
  verify the current attempt has `observer`, `request`, `response`, `tool_start`
  and `tool_end`, with named, successful file reads/edits. Check the timeline,
  not just `observed: true`. On successful model calls verify real, non-zero
  observer `input`, `output` and `total` for the turn; absent/all-zero usage is a
  failure even if events are present. For ACP also require protocol v1,
  `end_turn` and positive guest-meter input/output. The guest meter does not
  substitute for observer usage.
- Check the offered tool names against the file-only allowlist (inspect tool
  names at the controlled model endpoint without retaining prompts or args;
  compare observer `tools_offered` against that list). Check actual tool calls
  in the Activity timeline and the ACP summary. No shell, browser, skills,
  delegation or MCP tools may be offered or used. A task that happens not to
  call an exposed non-file tool is not a pass.
- The independent verifier succeeds and `tests_passed` is true. Compare the
  receipt shape and labels against the corresponding baseline driver, allowing
  normal value changes and ACP's existing evidence section. The artifact must
  carry the same repository/base, patch SHA-256, independent check result and
  complete `Patch:` diff format; confirm the expected edit and patch hash and
  keep the run/verification IDs. Do not change the artifact schema to record
  rollout data; attach the operator's receipt below to the canary evidence.
- Compare effective step/turn caps, automatic prompt caching and compaction on
  both images under comparable configuration. Inspect versioned defaults and
  effective settings in a fresh home; note observed cache usage, request and
  turn counts, and any compaction signals. A tiny task may not trigger caching
  or compaction; say so, and distinguish defaults from what was exercised.
  Document changes and review their benchmark impact before promotion. If
  equivalence is not established, do not compare benchmark results as the same
  baseline.

## 4. Promote or roll back

Missing evidence, a failed gate or unexplained baseline drift means no switch.
After approval, let active jobs finish and change **only** `hermes_image` in
the live profile to the exact digest or the verified local candidate ID that
passed; leave `verifier_image` and the driver unchanged. Check any image
allowlist first. Reload/restart the worker using the same launch settings and
verify it resolves the candidate ID/digest on the actual engine. Check the
first live run's activity and receipt against the same gate.

If that check fails or a regression appears, pause new work, drain or cancel
active attempts, set `hermes_image` back to the preserved rollback tag (or the
recorded old digest once verified to resolve to the same ID), and restart.
Check the image ID and `hermes --version` and confirm a fresh tiny run. Do not
pull `latest` as rollback: it may no longer name the captured image.

## Operator run receipt (attach to canary evidence)

| Field | Operator fills in |
| --- | --- |
| UTC date, operator, worker/context and platform | |
| Live profile reference, old image inspect ID and RepoDigests, `hermes --version` output | |
| Preserved rollback ref and matching image ID | |
| Release URL, base digest, candidate ID / deployed digest, `hermes --version` output | |
| Fixture revision, verifier, driver(s), model and transport (no secrets) | |
| Old/candidate run IDs and attempts, verification IDs, patch hashes and schema comparison | |
| CLI/ACP flag and session checks, stop reason, offered and used tool names | |
| Observer event counts and input/output/total, ACP guest meter in/out | |
| Old vs new step caps, caching and compaction defaults/observations, benchmark impact | |
| Upstream waived CI failures | Test debt unknown |
| Pass/fail, gaps, approver, promotion or rollback time and first-live verification | Pending until executed |
