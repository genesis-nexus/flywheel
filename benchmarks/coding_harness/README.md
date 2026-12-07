# Coding harness benchmark

Runs the same coding tasks through Hermes (control), mini-swe-agent, Pi, OpenCode, Freehand and goose, with one
model, one set of limits and the same independent verifier, and reports pass/fail, tokens, estimated cost and
wall time per harness.

Each run is one call of `runner.hermes_coding.coding_artifact`, the production coding path: a pinned checkout, the
agent container (600 second stage cap, `harness_timeout_seconds` default 570 so a patch is still collected),
the 24,000 byte patch cap, then the verifier image runs the task's hidden check against the reconstructed patch.
A harness passes only when that check passes (`tests_passed`). A harness that hit its time or step limit still
has its patch checked, shows `patch_verified`, and never counts as a pass.

## How a harness reaches the model

All five non-Hermes harnesses run under `runner/harness_guest.py`. It serves an OpenAI-compatible Chat
Completions endpoint on loopback and points the harness at it:

- **Subscription profile** (`"subscription": {"provider": "chatgpt", "owner": ...}`): the container is offline and the
  guest forwards each completion through the existing desktop subscription transport, so every harness uses the same
  seat and the same desktop-selected model as Hermes. The container never sees a token. The ChatGPT login features
  of Pi, OpenCode, Freehand and goose are not used.
- **API-key profile** (`base_url` plus `key_env`): the guest forwards to `base_url` with the key from the environment.

Because every request passes the guest, tokens are counted the same way for every harness (`usage` in the
endpoint's responses, so the endpoint must return it). Streaming responses are counted only if the endpoint includes
usage in the stream. Hermes is run through the same guest when the profile has `"metered": true`, which the
benchmark sets. Cost is an estimate from `pricing` in the config (per million tokens, same table for every
harness); subscription runs do not bill per token. `reported` in `results.json` keeps what a harness printed itself.

## Run it

```sh
python -m benchmarks.coding_harness check-tasks            # offline: base fails, reference solution passes
python -m benchmarks.coding_harness build-verifier         # image with every task's check under /opt/checks/<id>
# build the agent images in runner/images/<harness>/ (pin exact versions), then:
cp benchmarks/coding_harness/config.example.json bench.json   # fill in model, owner, images, pricing
python -m benchmarks.coding_harness run --config bench.json --out results/run1 --dry-run
python -m benchmarks.coding_harness run --config bench.json --out results/run1
```

Output: `results/run1/results.md` (summary and per-task tables), `results.json` (config, summary and every run) and
`runs.jsonl` (appended per run, so an interrupted run resumes). One task and harness runs at a time, in turn per
task, so plan limits and time of day hit every harness alike. Set `repeats` above 1 for variance; four tasks with one
attempt each only separate harnesses that differ a lot.

Config keys: `harnesses`, `model`, exactly one of `subscription` or `base_url` (+ `key_env`, `network`),
`verifier_image`, `images` (agent image per harness), `pricing`, `repeats`, `tasks`, `harness_timeout_seconds`,
`container_engine`, `mini`.

## Add a task

Create `tasks/<id>/` with:

- `task.json`: `{"id": "<id>", "title": "...", "instruction": "..."}`. The instruction is all the agent is told.
- `repo/`: the starting files. They become a one-commit git repository (the pinned revision). Keep them small:
  the patch the agent produces must stay under 24,000 bytes.
- `check/run.sh`: the hidden check. It runs with the candidate checkout as the working directory and must exit 0
  only on success. Put helper files next to it in `check/`. It is copied into the verifier image, never into the agent.
- `solution/`: files overlaid on `repo/` that make the check pass. `check-tasks` uses it to prove the check is
  satisfiable and fails on the starting repo.

Rebuild the verifier image after adding or changing a check. Needs only Python and git in the image; add packages to
`verifier.Dockerfile` if a check needs more. Specify behavior in the instruction precisely enough that the hidden
check is fair.

## Not verified

Written against each harness's published docs, not against real installs or real subscription runs. See the pull
request for the list. Pin versions in the images and expect to adjust an adapter's flags or config file in
`runner/harnesses.py` when a harness's CLI differs.
