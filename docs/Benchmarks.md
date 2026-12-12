# Coding harness benchmarks

The benchmark and its results dashboard are development tools, not part of a
customer install.

The benchmark compares Hermes (the control), mini-swe-agent, Pi, OpenCode,
Freehand and goose on the same coding tasks, with the same model, limits and
independent verifier. For Hermes, Pi, OpenCode and goose, include both the plain
name and its `@acp` variant (for example, `pi` and `pi@acp`) to compare the native
adapter with the Agent Client Protocol (ACP) driver. Results report pass/fail,
wall time, tokens and estimated cost when pricing is configured. See the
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
