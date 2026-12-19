# Coding harness benchmarks

The benchmark and its results dashboard are development tools, not part of a
customer install.

The benchmark compares Hermes (the control), mini-swe-agent, Pi, OpenCode,
Freehand and goose on the same coding tasks, with the same model, limits and
independent verifier. OpenCode is the default coding harness
(`runner/harnesses.DEFAULT_AGENT`) and Hermes stays selectable as the control. For Hermes, Pi, OpenCode and goose, include both the plain
name and its `@acp` variant (for example, `pi` and `pi@acp`) to compare the native
adapter with the Agent Client Protocol (ACP) driver. Results report pass/fail,
wall time, tokens per accepted patch, the runs a person would have had to pick
up, and estimated cost when pricing is configured. See the
[benchmark README](../benchmarks/coding_harness/README.md) for the full matrix,
image setup and subscription configuration.

## Check the tasks and run a benchmark

From the root of a source checkout, run this offline check with Python 3 and a
POSIX shell. Each starter checkout should fail its check and each reference
solution should pass.

```sh
python3 -m benchmarks.coding_harness check-tasks
```

For a first run, use one harness and one task. Create the config and print the
plan without Docker or credentials:

```sh
cat > bench.json <<'EOF'
{
  "harnesses": ["mini-swe-agent"],
  "images": {"mini-swe-agent": "flywheel-mini-swe-agent:2.4.6"},
  "model": "gpt-4.1-mini",
  "base_url": "https://api.openai.com/v1",
  "key_env": "MODEL_API_KEY",
  "verifier_image": "flywheel-bench-verifier:local"
}
EOF
python3 -m benchmarks.coding_harness run --config bench.json --out results/run1 --task slugify --dry-run
```

For the live run, you'll need Git, a running Docker engine, and an OpenAI API key
exported as `MODEL_API_KEY`. For another OpenAI-compatible endpoint, update
`base_url` and `model` in `bench.json` and make sure the container can reach the
endpoint. Keep the key in the environment, not in the config.

```sh
python3 -m benchmarks.coding_harness build-verifier
docker build -t flywheel-mini-swe-agent:2.4.6 runner/images/mini-swe-agent
docker network inspect flywheel-model >/dev/null 2>&1 || docker network create flywheel-model
python3 -m benchmarks.coding_harness run --config bench.json --out results/run1 --task slugify
```

The live run can incur model charges and writes `results.md`, `results.json`
and `runs.jsonl` under `results/run1`.

## Open the results dashboard

On the machine with the results, from the checkout root, start the read-only
dashboard. Pass the parent directory (`results`), not the individual run
directory (`results/run1`): the dashboard looks for `runs.jsonl` in each child
directory.

```sh
python3 benchmarks/coding_harness/dashboard/serve.py --results results
```

The server listens only on `127.0.0.1:8765`. If it runs on a remote host, leave
it running there and forward the port from your laptop, replacing `user@host`
with your SSH login and host:

```sh
ssh -N -L 127.0.0.1:8765:127.0.0.1:8765 user@host
```

Open [http://127.0.0.1:8765/](http://127.0.0.1:8765/) in your local browser.
If the server is already running on your own machine, skip the SSH step.

## Measured results

The numbers below come from the four starter tasks (`slugify`, `duration`, `intervals`, `paginate`), one run per task per configuration, on the same model (`gpt-6.2-sol`) over a ChatGPT subscription transport. Every patch was checked by the independent verifier outside the agent's container.

| Harness | Passed | Wall time (median) | Wall range | Prompt tokens (median) | Prompt range |
| --- | --- | --- | --- | --- | --- |
| `goose@acp` | 4/4 | 22.8s | 21.3-29.5s | 14,306 | 14,028-16,961 |
| `goose` | 4/4 | 26.3s | 20.5-31.9s | 16,066 | 13,665-21,048 |
| `pi` | 4/4 | 31.8s | 28.1-32.4s | 10,757 | 9,773-11,404 |
| `pi@acp` | 4/4 | 33.0s | 28.4-33.7s | 10,046 | 9,731-11,555 |
| `opencode@acp` | 4/4 | 35.6s | 34.2-42.1s | 34,244 | 33,901-34,849 |
| `opencode` | 4/4 | 37.6s | 35.5-39.6s | 34,192 | 34,085-34,831 |
| `hermes@acp` | 4/4 | 63.3s | 61.8-65.2s | 12,328 | 10,535-14,192 |
| `hermes` | 4/4 | 65.0s | 59.4-73.0s | 11,390 | 9,473-17,550 |

What the table says and does not say:

- All eight configurations pass all four tasks. The differences here are time and prompt weight, not correctness.
- `goose` is the fastest; `pi` is a little slower and the leanest on prompt tokens; `opencode` takes about the same time as `pi` but roughly three times the prompt tokens; `hermes` is the slowest and sits between `goose` and `opencode` on prompt tokens.
- Native and ACP are within run-to-run noise for `goose`, `opencode` and `pi` on these tasks.
- Two configurations only look good because they were fixed first. `hermes@acp` ran at 77-111s and 77,000-181,000 prompt tokens before its configuration was cut back to file tools, and 62-65s at 10,500-14,200 after. `pi@acp` failed all four with "did not complete the coding step" after about two seconds in an earlier run, and passes all four after the fix.
- This is four small tasks with one run each. It shows the path works and gives a rough sense of how heavy each harness is. It is not a ranking: one run per task cannot separate a harness from its own run-to-run variance, and the tasks are small enough that a harness's start-up cost dominates the result.
- What would make it a ranking: tasks of realistic size, at least three repeats per task per harness so the spread is visible rather than a single number, the same budget and limits for every harness, and results reported as a distribution instead of a median. Cost would need a transport that reports pricing, which the subscription path does not.
- No cost is reported. The subscription transport returns no price, so `est_cost_usd` is empty for every run in this table.
- `FreeHand` and `mini-swe-agent` have no measured run yet; they are in the matrix above but not in this table.
