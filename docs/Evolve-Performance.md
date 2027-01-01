# Optimize a pure function

The performance step searches one Python function in a pinned checkout. It runs the repository's tests, checks generated inputs against the original, then measures either wall time or peak Python allocations. The training leader and a predeclared first-attempt baseline are compared on the same private confirmation workloads. A passing result is a proposal for review.

## Try it on Flywheel

The [example](../examples/evolve/performance/step.json) targets `window` in `src/codecontext/generator.py`. It compares two hand-written proposals. The first removes repeated string searches. The second limits subsequent searches to the earliest match so far. Neither uses a model or a coder seat.

Run from the Flywheel checkout with Docker available. Pull the image if it is missing and use its immutable local image ID for the run.

```sh
docker pull python:3.12-slim
./flywheel evolve step examples/evolve/performance/step.json \
  --repo . --revision HEAD \
  --image "$(docker image inspect python:3.12-slim --format '{{.Id}}')" \
  --out .flywheel/window-experiment
```

For a separate allocation stress test, substitute [allocations.json](../examples/evolve/performance/allocations.json) and choose a new output directory. This workload uses long lists of search terms that all match, so the cost of materializing every position is visible. It measures that specific case and does not estimate typical query savings.

Choose a new output directory for each run. The example supplies a focused [contract test](../examples/evolve/performance/checks.py) that runs with the standard library. For a repository experiment, provide the full test command and a pinned image containing its dependencies.

## Set up another target

Use a step like this one. The command paths are relative to the pinned repository. Proposal files are relative to the step file.

```json
{
  "type": "evolve",
  "mode": "performance",
  "program": "src/project/packing.py",
  "function": "pack",
  "tests": ["python3", "-m", "unittest", "discover", "-s", "tests"],
  "benchmark": ["python3", "benchmarks/packing_inputs.py"],
  "metric": "time",
  "train_sizes": [128, 512],
  "confirm_sizes": [256, 1024],
  "repeats": 5,
  "timeout_seconds": 60,
  "proposals": ["first-body.txt", "second-body.txt"],
  "budget": {"candidates": 2}
}
```

- Put `# EVOLVE-BLOCK-START` and `# EVOLVE-BLOCK-END` on separate lines around one complete function or its whole body. With `"mark_body": true`, the operator explicitly selects the function's body by name without adding markers to the source. Only that body changes. The signature and neighboring definitions stay fixed.
- Use a top-level, undecorated, synchronous function with a multiline body and immutable literal defaults. Its inputs must be JSON values. Return deterministic JSON-compatible values or tuples. Inputs must remain unchanged. The checker compares exact Python representations, including types and dictionary order.
- To keep the measurement independent of candidate code, the benchmark command **generates calls**. Flywheel appends `--seed INTEGER --size INTEGER`. Print one JSON list such as `[{"args": [[1, 3, 2]], "kwargs": {"limit": 2}}]`. Each invocation must add fresh cases. Use one to eight distinct workload sizes per split. A separate random size exercises output equivalence without influencing the timing. See [workloads.py](../examples/evolve/performance/workloads.py).
- `tests_file` and `benchmark_file` accept trusted Python scripts beside the step file in place of the respective commands. They run in the same isolated image. This is useful for experiments against a source revision that predates the benchmark.
- Use `"metric": "allocations"` for peak traced bytes over a batch. This excludes allocations outside Python's tracing support. `time` measures elapsed nanoseconds per batch, excluding interpreter startup, imports, input generation, profiling and output comparisons.
- Each proposal is a UTF-8 function body without the signature or markers. Changes to whitespace, comments and docstrings alone do not count as distinct edits. Limit each edit to 80 added plus removed lines relative to the current leader. A candidate may use local variables, safe built-ins and ordinary methods on its inputs. Imports, globals, reflection, nested definitions and generators are rejected. Run ordinary correctness tests as well. Static restrictions alone cannot prove correctness.
- To request model proposals, set `"model_proposals": true` and configure metered model access on the workflow runner. File proposals run first. The remaining candidate budget goes to the model, up to 40 proposals total. Its request includes the current function, training score, baseline profile and recent decisions. It never includes confirmation workloads or scores. Omit `seed` for fresh input seeds. Save the recorded seed for replay. The checked-in seed is for reproducing the demo.

## Interpret the result

Each repeat runs in a fresh process in the pinned, offline image on CPU 0. The probe checks outputs before and after warm-up and measurement. It alternates the pinned and proposed implementations over four timed pairs, with at least 20 ms per batch sample. The score is the median of the three to five repeat ratios. A separate run of the original supplies both the expected output digest and a comparison of the original against itself.

The noise allowance is the larger of the original comparison's deviation from 1 and twice the median absolute deviation of its ratios. The training leader must beat 1 plus this allowance. The held-out ratio must reach **1.2 plus the larger of the training and confirmation noise allowances**. A ratio above 50 requires manual investigation. A timeout, failed test or mismatched output cannot win. A failed confirmation ends the experiment without trying another candidate.

Inspect `metrics.attempts`, `one_shot_ratio`, `training_ratio`, `confirmation_ratio` and `threshold` in the report. When the first proposal also passes the checks, `confirmation_vs_one_shot` compares the leader’s held-out ratio to its ratio. A value of 1 means no demonstrated improvement over the first attempt. This comparator cannot change the winner. The offline example compares two hand-written proposals and provides no evidence about model quality. Reproduce the benchmark on representative inputs before accepting a patch.

Run the offline regression suite with `python3.12 tests/evolve_performance.py`.

## Replay the profiler-guided allocation result

[profiled.json](../examples/evolve/performance/profiled.json) records two independent proposal stages on the same function. The first computes the earliest match without storing all offsets. The training profile then prompted a revision that avoids copying already lowercase ASCII strings and keeps Unicode case folding on the general path. The workload deliberately stresses matching term lists. An allocation ratio on this workload cannot predict latency or typical repository memory use.

```sh
./flywheel evolve step examples/evolve/performance/profiled.json \
  --repo . --image "$image" --out .flywheel/profiled-window
python3.12 examples/evolve/performance/verify_window.py .flywheel/profiled-window \
  --image "$git_image"
```

Set `image` to a local Python image ID. The second command needs `git_image` with both Python and Git installed. It applies the confirmed patch to a temporary copy of the pinned revision and checks the winner hash. The guest runs the complete code-context test script plus 5,000 deterministic comparisons against the original function, including mixed scripts, expanding case folds, empty terms, iterators and truncated results.
