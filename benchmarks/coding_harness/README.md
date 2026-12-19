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

## OpenCode on GitHub Copilot, and why the comparison does not use it

A profile can put OpenCode on its own GitHub Copilot provider (`"opencode": {"provider": "github-copilot",
"auth_volume": ...}`; see [docs/Coding-Profile.md](../../docs/Coding-Profile.md)). OpenCode then calls
`api.githubcopilot.com` itself, so the guest has nothing to meter: the run reports `meter: null` and the row
carries `tokens_metered: false`. That is right for real work and wrong for a comparison, so the harness
comparison keeps every harness on the ChatGPT subscription through the shim, where tokens are counted in one
place. `config.opencode-vs-hermes.json` is that comparison: Hermes as the control, OpenCode as the candidate,
same model, same caps, two repeats per task.

```sh
python -m benchmarks.coding_harness run --config benchmarks/coding_harness/config.opencode-vs-hermes.json --out results/opencode-vs-hermes
```

The summary reports pass rate, wall clock, tokens per accepted patch (`tokens_per_pass`) and the runs a person
would have had to pick up (`needs_human`: the stage failed, ran out of time, or left no patch to review).

## Native adapters versus ACP

Hermes, OpenCode, goose and Pi can also be driven over the [Agent Client Protocol](https://agentclientprotocol.com)
(version 1, JSON-RPC over stdio): put `pi@acp`, `opencode@acp`, `goose@acp` or `hermes@acp` in `harnesses` next to
the plain name to compare the two drivers on the same tasks and model. In the profile this is `"driver": "acp"`
(default `"native"`). mini-swe-agent and Freehand have no ACP mode and are rejected.

- The guest is the ACP client. It sends `initialize` (version 1 only; any other answer is a failed run), opens one
  session in `/work` with no MCP servers, sends the task as one `session/prompt`, and ends at the stop reason.
  `end_turn` is a normal run, `max_tokens` and `max_turn_requests` are incomplete (patch checked, never a pass),
  anything else is a failure. The harness timeout sends `session/cancel` and kills the agent.
- The model endpoint is unchanged: the agent is configured (files and env, since ACP has no model flag) to use the
  loopback meter, so tokens and the subscription transport are the same as in native mode.
- One permission policy answers `session/request_permission` for every harness: allow, unless the tool call is a
  network fetch or names a path (from `locations` or common path fields of `rawInput`) outside `/work` and the
  scratch home. Commands inside an allowed `execute` call are not inspected; the container is the boundary. Only
  agents that ask are governed by this: an agent that runs in an auto-approve mode never asks.
- The client advertises no file-system or terminal capabilities, so agents use their own tools.
- `session/update` notifications are summarised into the run record (`acp` in `runs.jsonl` and `results.json`):
  update counts, each tool call with kind, status and paths, permission decisions and denials, the last
  `usage_update`, and the tail of the final message. The summary is capped at 9 KB. A `usage_update` cost in USD
  appears as `reported`. Token totals still come from the meter.
- Pi needs the separate `pi-acp` adapter in its image (it starts `pi`), and Hermes needs its ACP extra. The adapters
  write the model into the agent's config (`pi` settings, Hermes `config.yaml`); the Hermes file format is a guess.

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

### Rebuild the verifier image before a run you intend to trust

`build-verifier` bakes every task's `check/run.sh` into the image under `/opt/checks/<id>`. A cached image from an
earlier commit is missing the checks of tasks added since, and a cell whose check is absent fails for every harness,
which looks like a harness result and is not one. Rebuild it whenever tasks change, and rebuild it before a
comparison:

```sh
python3 -m benchmarks.coding_harness build-verifier --engine podman --tag flywheel-bench-verifier:local
```

`--engine` takes `docker` or `podman`; `--tag` must match `verifier_image` in the config. The run never rebuilds it.

### What a pass is

A pass is the independent check (`tests_passed`), not the production rubric. The rubric scores scope, size and
lessons against a brief's files-in-scope list, and a benchmark cell has no brief, so scoring it here would fail
every cell whatever the patch. Its verdict is still recorded on every row as `rubric_passed` in `results.json`, so a
reader can see it; it is not folded into the pass column. A run the harness stopped short of finishing keeps its
checked patch, shows `patch_verified`, and never counts as a pass.

Config keys: `harnesses`, `model`, exactly one of `subscription` or `base_url` (+ `key_env`, `network`),
`verifier_image`, `images` (agent image per harness), `pricing`, `repeats`, `tasks`, `harness_timeout_seconds`,
`container_engine`, `mini`, `opencode` (only for the `opencode` harness; see the section above).

## Several ChatGPT accounts

`"subscription": {"provider": "chatgpt", "owner": "...", "accounts": ["a1", "a2", "a3", "a4"]}` spreads runs over
accounts, each served by its own bridge (see `desktop/subscriptions/README.md`). Each harness gets the accounts evenly.
A run that hit a plan limit (HTTP 429 from the model endpoint) rests that account for `cooldown_minutes` (default 45)
and repeats on another account; a 401 or 403 marks the account as needing a new sign-in until `accounts.json` is edited.
If every account is resting for longer than `max_wait_minutes` (default 120) the run stops and resumes later.
The account is stored on each row, abandoned attempts go to `attempts.jsonl`, and state to `<out>/accounts.json`.
An account that runs out mid-run still counts toward that harness's allowance and can bias results: use the same
accounts for every harness and `repeats` above 1.

## Results dashboard

`python3 benchmarks/coding_harness/dashboard/serve.py --results ~/results` serves a single page on `127.0.0.1:8765` (loopback only, read-only, no external assets): comparison table per harness and mode (native vs ACP), time and token bars, a per-task pass/fail matrix, and a detail view per run. It reads every `<results>/<set>/runs.jsonl` (plus `accounts.json` and `attempts.jsonl` when present), refreshes every 8 seconds and marks a run in progress when a `runs.jsonl` changed in the last 150 seconds. By default it shows the latest run per harness and task; tick "include superseded runs" to see all. Raw `.json`, `.jsonl`, `.md` and `.txt` files are under `/raw/`. View it from a laptop with `ssh -N -L 8765:127.0.0.1:8765 user@host`. Tested only with the unit test in `tests/results_dashboard.py` and a browser screenshot on one machine.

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
