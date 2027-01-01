# Run and evaluate the five evolution workflows

Use `./flywheel evolve step` for a reviewable experiment. It pins a Git commit, evaluates a bounded search, then compares the selected candidate with controls on unseen evidence. A passing experiment produces files for human review. Runs leave the checkout, live memory service and published resources unchanged.

| Mode | What the search can change | Confirmation required | Output |
| --- | --- | --- | --- |
| [hardening](Evolve-Hardening.md) | Assertions in a Python test file | Five clean repeats, at least 10 percentage points over the first proposal on held-out mutants, a newly detected historical regression and no lost coverage | Test patch and reusable mutant corpus |
| [performance](Evolve-Performance.md) | One pure Python function body | Repository checks, equivalence, at least 1.2× plus measured noise on hidden workloads | Source patch, profile and measurements |
| [skill](#evolve-a-repository-skill) | One Markdown skill | Four smoke tasks, at least 10 points over both controls, at most 20% more tokens per solve | Versioned skill proposal |
| [retrieval](Evolve-Retrieval.md) | Weights and a bounded packing policy | At least 10% relative recall over tuned weights on later runs and a benefit on paired repairs | Scoped memory policy |
| [review](#evolve-a-review-rubric) | Review instructions | At least 8 points more historical recall at equal or better precision, 70% floor, comment cap, no lost seeded recall or higher clean false-positive rate | Versioned prompt proposal |

The generic [evolve job](Evolve.md) remains available for existing scalar evaluators. These five modes share its budget bounds, account pool and program population library where applicable. Text search uses a local trace-guided loop inspired by GEPA. The ranker searches a small, validated language of policies. It cannot supply arbitrary service code.

## Run locally

Start in a full source checkout with Python 3.12 or newer and Git. Python-only replays can use the following local image. Pick an image with the project's dependencies for real verification.

```sh
docker pull python:3.12-slim
image="$(docker image inspect python:3.12-slim --format '{{.Id}}')"
work="$(mktemp -d)"
python3.12 examples/evolve/hardening/prepare.py "$work/lesson"
./flywheel evolve step "$work/lesson/step.json" --repo "$work/lesson/repo" \
  --image "$image" --out "$work/tests"
./flywheel evolve step examples/evolve/performance/profiled.json --repo . \
  --image "$image" --out "$work/performance"
./flywheel evolve step examples/evolve/retrieval/step.json --repo . --out "$work/retrieval"
```

The last example intentionally returns 2. The policy beats a synthetic replay but lacks paired agent confirmation. Exit 0 indicates a candidate cleared its gates, 2 indicates a completed experiment withheld its candidate, and 1 indicates an error. Each output directory must be new. Inspect `report.json`, including the base revision, spec and input hashes, usage, per-arm measurements and decision. Model usage records include measured prompt and completion counts and response hashes. A model call already in flight may cross the token ceiling. Such a run cannot produce a winner.

Use an operator-owned JSON file with `"type": "evolve"`, one of the modes above and a positive `budget.candidates`. Optional limits default to 60 minutes, 1,000 calls and 4 million total tokens. Use `--revision` for a specific Git ref. An optional full `base_revision` in the step must match. Input paths resolve relative to the JSON. Keep private inputs and run folders outside tracked source. The verifier copies tracked files, including export-ignored tests, into disposable, unprivileged, network-disabled containers. Symlinks and submodules are refused. The guest needs a shell, tar, Python and its test dependencies. Use `--engine podman` with a local digest or full image ID for the alternative engine. The adapter uses Docker.

For live proposals install [the pinned extras](../evolve/requirements.txt) in the launcher's Python environment and supply `--profile /private/hermes-worker.json`. The [worker profile](Coding-Profile.md) must point to the same checkout and commit and have a model and a nonempty ChatGPT `subscription.accounts` pool. Only enable model access for content that may be sent to the configured account. Skill and review evaluations use metered calls even with recorded text proposals. Verification containers receive no account credentials. Creating `.flywheel/PAUSE` stops work at the next checkpoint. Interrupted experiments do not resume automatically.

## Mine historical tasks

```sh
./flywheel evolve mine --repo . --revision HEAD --image "$image" \
  --scan 500 --limit 40 --heldout 0.25 --timeout 30 --out "$work/history"
```

The miner walks non-merge commits touching Python. It executes changed unittest methods, or the test script if it cannot select methods. Each task uses the fixed tree and its own tests. Reverting changed Python source must produce a failing assertion and restoring the fix must pass. The miner currently handles one to six modified source files present at both revisions. Additions, deletions, missing dependencies, timeouts and incompatible commands can reduce coverage. The first qualifying test script supplies the task for that commit.

`bank.verified.jsonl` journals successful checks. `bank.json` reserves the latest cases and removes earlier tasks sharing source or test paths with those held out. `report.json` gives the actual counts and errors. The requested limit is a target. Audit the task descriptions, tests, difficulty and labels before spending a model budget. A changed behavior can be a new feature. Git blame can identify a line's authoring change without establishing defect causation. Keep source-bearing banks private. Use `--single --revision FIX_SHA` for one held-out historical pair in hardening.

## Evolve a repository skill

```sh
cp examples/evolve/skill/step.json examples/evolve/skill/SKILL.md "$work/history/"
./flywheel evolve step "$work/history/step.json" --repo . --revision HEAD \
  --image "$image" --profile "$profile" --out "$work/skill"
```

Set `profile` to the worker profile path first. Replace the example skill with the actual human baseline. The model sees a task description, buggy source and guidance. It returns exact source replacements. A separate container verifies the result against the pinned tests. This is a single-turn repair benchmark. It does not measure a full interactive coding session.

Search starts on a common training minibatch, reflects on traces, retains specialists on a Pareto frontier over instance results and token usage, then halves the field as the batch grows. A duplicate or over-4,000-byte instruction cannot compete. The one training leader faces no-skill and human controls on four toy tasks before any sealed evaluation. The default two paired repeats alternate arm order. A control that solves nothing has no finite cost per solve. In that case the candidate still needs a verified solve and a 10-point gain. The sign test aggregates repeats by task and excludes ties. Treat small samples as exploratory.

## Evolve a review rubric

Reuse the mutant corpus from the first example. The preparation script verifies the origin of a historical Flywheel change and adds two clean controls.

```sh
mkdir "$work/review-input"
cp examples/evolve/review/step.json "$work/review-input/"
cp "$work/tests/mutants.json" "$work/review-input/"
python3.12 examples/evolve/review/prepare.py "$work/review-input/controls.json"
./flywheel evolve step "$work/review-input/step.json" --repo . \
  --profile "$profile" --out "$work/review"
```

For another repository supply your own `corpus` array. Each row contains a unique `id`, `split` (`train` or `heldout`), `kind` (`seeded`, `historical` or `clean`), `files` with `filename` and unified `patch`, and `bugs` with `file`, one-based `line` and optional inclusive `end`. Use one to three newly changed lines per label. Clean controls have empty labels. Both splits require seeded and clean examples. Historical defects are reserved for confirmation. Alternatively provide `bank` alongside the seeded and clean cases to import held-out blame labels. Multiple fixes pointing to the same introduction share one diff. Audit these heuristic labels before interpreting a gain.

Reviewers receive only the diff, instructions and response contract. The PR-review parser checks every anchor. One comment can earn at most one hit and repeated comments still consume precision. Location is a proxy for a correct diagnosis. Manually read the actual reasoning before adoption. The initial prompt defaults to the existing review instruction. Set `rubric` to compare against another file. Increase the call budget for larger corpora. A clean-case regression or malformed confirmation response blocks publication.

## Host the step and review its result

A step JSON is bound on the worker. The [workflow template](../examples/evolve/workflow.json) refers to the registered `evolve` agent and ends in approval. This keeps commands, repository paths, image IDs and spending limits under operator control. Import the template via the existing hub, add the [adapter entry](../examples/evolve/registry.json) to the runtime and the matching tariff to the hub. Use the same private `FLYWHEEL_SHIM_TOKEN` of at least 24 characters on the runtime and shim.

```sh
python3.12 examples/shim.py --enable evolve --port 7411 \
  --evolve-step examples/evolve/performance/profiled.json \
  --evolve-repo . --evolve-revision HEAD --evolve-image "$image"
```

For metered hosting add `--evolve-profile "$profile" --session-db "$hub_db"` and launch the run locally as the subscription owner. Each checkpoint revalidates the owner, lease, active step and profile. Restart the shim after changing the bound spec or profile. Hosted steps allow up to 720 minutes, within a 13-hour runtime deadline with regular heartbeats. A replayed lease uses the existing receipt. The worker keeps full evidence under `.flywheel/evolve/`. The artifact contains the decision and any confirmed proposal. The hub tariff and the measured token ceiling are separate controls.

Inspect `winner.patch` and `rubric.json` for code. Apply through the normal code review process. For a confirmed skill or rubric, inspect the text and `resource.json`. Only the following explicit command publishes to the selected hub. It requires an editor token in `FLYWHEEL_HUB_TOKEN`.

```sh
./flywheel evolve publish "$work/skill" --template templates/hermes-coding.json \
  --index 0 --hub http://127.0.0.1:7400
```

Use `"$work/review"` and `templates/hermes-pr-review.json` for a rubric. Supply `parent` in the step to revise an existing resource. The command checks the body hash, creates the resource, saves a receipt and imports a new pinned template. If template import fails, use the recorded revision and `pinned-template.json` to complete the import. For GitHub intake keep the original workflow identity and set `resource_revision` on a new `issue_to_pr` or `pr_review` source. The built-in template launch endpoint accepts the same field. Omitting the pin preserves the original behavior.

## Verify the implementation

Build the hub with `cargo build --locked`. Run `python3.12 -m unittest discover -s tests -p 'evolve_*.py' -v`. The hub tests use loopback and temporary databases. Set `FLYWHEEL_HARDENING_IMAGE`, `FLYWHEEL_WORKFLOW_IMAGE` and `FLYWHEEL_RETRIEVAL_TEST_IMAGE` to a pinned Python image for actual guest checks. The PostgreSQL retrieval test also needs `memory/requirements.txt` and a disposable pgvector database in `FLYWHEEL_RETRIEVAL_TEST_DSN`. The legacy world image test uses its own `FLYWHEEL_EVOLVE_IMAGE`. Fixture model replies exercise both passing and failing paths without spending seats. See the [pilot results](Evolve-Results.md) for the independent comparisons.
