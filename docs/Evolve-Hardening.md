# Harden a verifier test suite

Use an `evolve` step with mode `hardening` to add tests to one Python `unittest` file. It works best for deterministic top-level functions with literal inputs and observable return values or exceptions. Review the resulting test file before using it as a verifier. Existing test logic stays in place.

## Run a local replay

The [example](../examples/evolve/hardening/step.json) uses the actual before and after versions of `runner/lessons.py` from Flywheel commit `345e44b`. The old implementation missed Windows-style paths when checking answer-key patterns. The example starts with a deliberately narrow fixture and uses two handwritten proposals. It checks the evaluation pipeline and needs no model account. Its score cannot establish a gain over a real single-shot model or the complete Flywheel test suite.

Use a full checkout that contains the commit, Docker, and a local Python 3.12 image with a shell and tar. From the checkout root, run

```sh
demo="$(mktemp -d)/lesson-replay"
python3.12 examples/evolve/hardening/prepare.py "$demo"
image="$(docker image inspect python:3.12-slim --format '{{.Id}}')"
./flywheel evolve step "$demo/step.json" --repo "$demo/repo" --revision HEAD \
  --image "$image" --out "$demo/results"
```

The preparation script creates a new fixture repository and saves the historical pair outside it. The image runs generated code offline. The step leaves the original repository unchanged.

Run the policy checks with `python3.12 tests/evolve_hardening.py`. Add `FLYWHEEL_HARDENING_IMAGE="$image"` before the command to include the Docker replay.

## Configure a real experiment

Start from the example JSON. Keep the step file, operator probes, bank and output separate from the source snapshot. Point `--repo` and `--revision` at the user project. Use an image containing the project's test dependencies.

- Set `module` to an importable Python file relative to the root. List the functions to mutate or call in `functions`. Include only deterministic functions that are safe to invoke with arbitrary literals.
- Set `program` to a different, existing UTF-8 test file, importable by path. The loader runs the module's `unittest` suite. The file must have at least one runnable test. An empty `EVOLVE-BLOCK` pair can mark where to add cases. Otherwise the step inserts a region before the main guard or at the end.
- Provide up to 100 `probes` such as `subject.fare(5)` and `subject.fare(6)`. Choose cases spanning boundaries and common failures. These calls distinguish useful mutants from changes with no observable effect on the probes. They stay out of proposal prompts.
- Set `bank` to the JSON file produced by the history miner, relative to the step. Confirmation considers held-out rows whose `buggy_files` include this module. Each pair overlays its changed Python sources on the snapshot. Dependencies must be compatible with both versions. A missing applicable regression prevents promotion.
- Remove `proposals` and supply `--profile` to request fresh metered model proposals. The first sees the module and original suite. Subsequent proposals see the current best suite, its training score, at most ten surviving training diffs and the last rejection. The first proposal must pass the clean gate to be a valid comparison.
- Set `budget.candidates` to at least two, counting the blind proposal. Set the model and time ceilings for the run. `timeout_seconds` defaults to 10 per test repeat. A runner that times out, exits non-zero or prints nothing usable cannot count as a kill, and neither can an empty suite. A test that raises inside the suite does count, because the same suite ran clean on the source, but only when most runs agree.
- The default `generation` is `ast`. It shuffles single-token edits with distinct seeds for each split. Set it to `model` for two metered generation calls with different prompts and seeds. Both modes reject invalid syntax, duplicate syntax trees and any edit whose text equals the source. Model edits must keep indentation and stay within a selected function's body. `mutant_count` requests up to 50 total by default. Set `seed` to reproduce the split.

The generator tests each set of probe calls twice in fresh Python processes and filters nondeterministic results. It retains one mutant per distinct vector of return representations or exception types. It then scores each candidate once against the incumbent suite and keeps only the survivors: a mutant the incumbent already kills cannot show whether an added test helps, and a corpus of them pins every arm at the same rate. The killed and the invalid are written to `rejected.json` with the reason each was dropped, and their count and reasons appear in the report as `rejected_mutants` and `rejected_reasons`. A mutant that makes the suite raise counts as killed, because the same suite ran clean on the source, but only when most runs agree: one crash in three says nothing about the mutant. A tree whose runner times out, exits non-zero or prints something unreadable is dropped, and the report says which of the three it was. A probe set can miss actual differences. Apparent equivalence depends on the coverage of these probes. Check the reported train and held-out counts before interpreting a gain.

## Check a winner

The proposer supplies a list of assertions. Only `self.assertEqual(subject.function(...), literal)` and `self.assertRaises(ValueError, subject.function, ...)` or other supported built-in exceptions are accepted. The AST gate permits literal arguments to listed functions. It excludes other calls, file reads, environment lookups and patching. The host renders one test method per assertion, limits the whole change to 80 added plus removed lines per iteration and bounds the generated block to 24,000 UTF-8 bytes.

Five clean repeats are mandatory for every eligible suite. For each mutant, at least two of three fresh processes must report assertion failures. The training objective is kill count with lower median clean runtime breaking ties. The final comparison evaluates the original, blind proposal and selected leader on the sealed mutants. To pass, the leader must

1. Beat the blind proposal by at least 10 percentage points on held-out kill rate and retain every held-out kill the blind proposal already had. The corpus holds only mutants the incumbent suite does not kill, so retention is measured against the blind proposal, not against the original suite.
2. Catch at least one historical failure missed by the original suite, with both suites passing on its fixed version.
3. Preserve historical successes on compatible fixed versions and retain previous regression detections.

The report includes candidate digests, survival evidence, rates, the number of distinct suites, and historical outcomes in the order original/fixed, leader/fixed, original/buggy, leader/buggy. Inspect `mutants.json` for one-based locations, before/after lines, diffs and split assignments. The review workflow can reuse this file. Treat it as private evaluation data and avoid using consumed hold-outs to tune another run.
