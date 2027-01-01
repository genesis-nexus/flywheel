# Run an evolve job

An evolve job is one budgeted search over one or more marked regions of one Python program. An evaluator reduces each candidate's result to one number. A candidate that would take the lead must pass a gate; only the winner goes to independent verification and human review. This is not a second way to ship issues: most work has no single number to optimise. Use [self-build](Self-Build.md) for a small, reviewed change with ordinary acceptance criteria.

For historical task mining and end-to-end test, performance, skill, retrieval or review experiments, see [the five workflow modes](Evolve-Workflows.md).

## Before the first job

Use the launcher from a Flywheel source checkout, with its saved worker profile in `.flywheel/hermes-worker.json`. Use `./flywheel` from the checkout root if the launcher is not on your PATH. If the profile is missing, run setup with the target repository and a GitHub token. Without a repository, setup stops and asks for `--repo`.

**Setup can enable GitHub intake and start the console.** Intake work can spend seats from the same pool; count it alongside the evolve budget.

```sh
flywheel setup --repo owner/repository --github-token "$GITHUB_TOKEN"
```

The base install does not include the optional OpenEvolve extra, and setup does not install it. Install OpenEvolve separately into the Python environment the launcher uses.

- Have the worker operator prepare the checkout at the saved profile's revision and connect its ChatGPT coder accounts. Configure a non-empty `subscription.accounts` list as described in the [coding profile reference](Coding-Profile.md); a single `subscription.account` is not enough. If your worker is on the VPS, prepare the checkout, commands and images there; the CLI runs on the worker host, not through the hub.
- Prepare an evaluator image pinned by digest. For a local build, pin its image ID from `docker image inspect --format '{{.Id}}'`; Podman prints the ID without the `sha256:` prefix the spec needs. Each evaluation runs the evaluator command inside that image, with no network and only the candidate and an output directory mounted, so paths in the command are paths in the image.
- Have the worker operator configure the self-build verifier image and its custom check before launching. Setup saves a patch-only profile, which does not run the pinned tests.
- Prepare a trusted gate that checks correctness independently of the score. It runs on this machine in a temporary directory containing only the candidate at the spec's `program` path, not a repository checkout. It gets a scrubbed environment, not a sandbox, so a gate must not execute generated code.

### Mark the regions

In the pinned program, put `# EVOLVE-BLOCK-START` and `# EVOLVE-BLOCK-END` on their own lines. Use at least one pair. Every start needs an end on a later line. An end without an open start is refused, and regions cannot nest. The search changes only the text between the markers and preserves the markers and surrounding code.

Choose the number of regions to suit the target. The measured code-context example used three narrow regions: one region spanning most of the file would put markers around the whole implementation instead of limiting what the search can change.

The proposer caps each mutation at 80 added plus removed lines relative to its parent, counted across all regions together, not per region. If a rewrite exceeds the cap, the proposer returns the unchanged parent.

## Write a spec

Save a UTF-8 JSON object. [`evolve/spec.py`](../evolve/spec.py) defines the fields and limits.

- `repository` is `owner/name`; `base_revision` is the full 40-character lowercase hexadecimal commit SHA. Both must match the saved profile (`repository` and `revision`) so the job starts from the intended source.
- `program` is a repository-relative `.py` path with no `..` segments. Name a regular file in the pinned tree so the winner can be reconstructed from that tree.
- `direction` must be `maximize`. Define the score so higher is better.
- `evaluator.image` must be an image name followed by `@sha256:` and exactly 64 hexadecimal characters. A tag can move between runs; a digest identifies the same image. A tag alone or a digest of the wrong length is refused.
- `evaluator.command` is a non-empty array of non-empty argument strings. The runner appends `--program` and `--out` with absolute paths. The command must write `score.json` under the output path with a finite `combined_score`, a `unit`, and a `cases` list. Each case has a string `id` and integer `found` and `tokens` values.
- `evaluator.unit` is `o200k_base_tokens` or `utf8_bytes`. Use the same unit in `score.json` so the job doesn't compare scores measured under different caps.
- `evaluator.timeout_seconds` is an integer from 1 to 3,600 and applies to each repeat and to the gate. `evaluator.repeats` is an integer from 1 to 5. The timeout bounds a stuck check; repeats let the median dampen noise.
- `gate.command` is a non-empty array of non-empty argument strings. It runs as written, with no appended arguments. Exit zero to pass. `gate.required` must be `true`: a higher score cannot excuse a correctness failure.
- `confirm` is optional. `confirm.command` runs once in the evaluator image on the winning program, with `--program` and `--out` appended, and should score cases the search never saw. The command owns the pass rule: the winner is handed off only if its `score.json` also has `"passed": true`.
- `budget` must set at least one ceiling. Set positive integers and use only these keys: `candidates` (up to 500, including the seed), `wall_clock_minutes` (up to 1,440), `max_model_calls` (up to 10,000), and `max_total_tokens` (up to 50,000,000, prompt plus completion). Ceilings keep a search from spending seats indefinitely. They are checked between candidates, so a candidate can take the job past its time or token ceiling.

### Example spec

This is a complete example, not a ready-to-run spec. Before saving it as `evolve-job.json`, substitute your saved profile's repository and revision, your marked program, and the paths to the evaluator and gate executables the operator provides. If you use `src/codecontext/generator.py`, pin a revision that contains the markers. Have the evaluator report the benchmark case IDs and locations found at a fixed cap, and have the gate check the candidate at the listed program path.

Substitute your evaluator's own image digest below. The 64 zeros pass validation, but no registry serves that placeholder.

```json
{
  "repository": "genesis-nexus/flywheel",
  "base_revision": "0123456789abcdef0123456789abcdef01234567",
  "program": "src/codecontext/generator.py",
  "evaluator": {
    "image": "ghcr.io/example/evolve-evaluator@sha256:0000000000000000000000000000000000000000000000000000000000000000",
    "command": ["/opt/evolve/evaluate-code-context"],
    "unit": "o200k_base_tokens",
    "timeout_seconds": 180,
    "repeats": 3
  },
  "gate": {
    "command": ["/opt/evolve/check-code-context"],
    "required": true
  },
  "direction": "maximize",
  "budget": {
    "candidates": 10,
    "wall_clock_minutes": 90,
    "max_total_tokens": 350000
  }
}
```

## Run it

**This spends coder seats.** Check the ceilings against the night's available pool before launching. Pass the path to your prepared spec to `flywheel evolve run <spec>`:

```sh
flywheel evolve run evolve-job.json
```

The [CLI](../cli/main.py) prints the stop reason, candidate count and best ordinal and score (or `Best: none`) when the search returns normally. It prints the verification and scores paths, the patch path if a patch was written, and the verifier's first line if present. A launch or search exception can print an error instead; a refused hand-off exits with an error even if it wrote a patch.

| Stop reason | What it means |
| --- | --- |
| `budget` | A configured ceiling was reached. |
| `no_improvement` | Ten proposals in a row failed to improve the best score with a passing gate. |
| `drift` | The evaluator reported a different unit than the spec. |
| `pause` | The install's global pause file was present at a candidate boundary. |
| `error` | The job ended with an exception. |

There is no `completed` reason. To stop the search, set the global pause from the same install:

```sh
flywheel pause
```

The CLI checks `.flywheel/PAUSE` between candidates, so the global pause stops the search within one candidate. It does not interrupt the current candidate or skip the winner hand-off.

Clearing the global pause does not restart the stopped job. **It can let intake launch other work that spends seats.**

```sh
flywheel resume
```

## Read the experiment log

The SQLite log defaults to `.flywheel/evolve/jobs.sqlite` in the install. Use `--log` to select a different database. [`evolve/log.py`](../evolve/log.py) writes two tables:

- `evolve_jobs` records the repository, base revision, program, unit, spec, budget, timestamps and stop reason. `evaluator_digest` hashes the pinned image reference together with the hash of the first command element's file, if that file exists at the path given. It identifies the recorded instrument, not every dependency of the evaluator command.
- `evolve_candidates` records the job-local ordinal, parent ordinal, status, score, repeat scores (`scores_json`), per-case rows (`cases_json`), block before and after, usage, evaluation time and any note. Ordinal 1 is the unchanged seed. The score is the median of the repeats; the case rows come from the median-ranked repeat (the lower middle repeat when there are two middle scores). Compare the repeats to see noise, and compare cases to see which locations were gained or lost.

`best()` returns the highest-scoring `accepted` row, breaking ties in favour of the earliest ordinal. It returns no row if none was accepted. A `gate_failed` row can have a higher score and still be ineligible. Not every `accepted` row passed the gate: the seed and non-leading scores are logged without running it.

`block_before` and `block_after` hold every region with its marker lines, in file order, separated by one blank line. `block_hash` is the SHA-256 of `block_after` as stored: it covers the editable regions as a unit, including their markers, but not the surrounding code. The seed has no `block_before` text. A proposal whose markers do not parse or whose region count differs from the seed is logged as `out_of_scope` and never scored. If the markers do not parse, `block_after` holds the raw proposal instead.

For an evaluated candidate, `patch_hash` is the SHA-256 of the exact full program sent to the evaluator, not the hash of the Git diff. The log writer takes the program as `patch` but stores only its hash, not a `patch` column.

**A gate must not print credentials.** On gate failure or timeout, the last 2,000 bytes of combined stdout and stderr are persisted in the candidate row's `note`, alongside the failure reason, just as the evaluator's stderr tail is kept on evaluation failure. Treat anything a gate prints as something that can land on disk. A successful gate does not leave an output tail on the row.

## What the winner still has to pass

1. **Gate.** A mutation must pass the required gate before it can take the lead. The gate is not in the verifier's pinned test suite, and the hand-off does not rerun it. The seed is scored without the gate but cannot be handed off as an improvement.
2. **Independent verifier.** [`evolve/winner.py`](../evolve/winner.py) first compares the winner with the seed. Their case IDs must match, the winning score must exceed the seed's by more than two points, and a case may lose one location only if it has at least three benchmark labels. A spec with `confirm` replaces the margin and per-case rules: the winner must score above the seed and then pass `confirm.command`, or no patch is written. The spec must be the one logged for the job, so a rule can't change after the search. The hand-off splices the winner's logged `block_after` into the pinned program and checks it against `patch_hash` so the verifier gets the exact text scored. An unchanged patch or a patch at or over 24,000 bytes is refused. Before launching, have the worker operator make the [self-build verifier image](../runner/images/self-build-verifier.Dockerfile) available locally and configure its custom check as described in the [self-build guide](Self-Build.md#run-the-repositorys-tests-in-the-verifier). Patch-only verification does not run those pinned tests.
3. **Rubric.** The hand-off checks scope, citations and size. An emitted `winner.patch` alone does not mean the verifier or rubric passed. Review it with `verify.txt` and `scores.json` in `.flywheel/evolve/<job-id>` (or the directory selected by `--out`). The scores file includes the job and candidate rows and any recorded case deltas and rubric results.
4. **Human review.** Only after the gate, verifier and rubric have passed does a person review the diff and evidence and decide whether to open a draft PR. A score never publishes.

## Cost and the seats

**Plan one job against one night's seats.** On 24 December 2026, a measured 40-candidate job on `src/codecontext/generator.py` used 1.1 to 1.2 million prompt tokens, about 28,000 to 30,000 per mutation call, because each mutation carries the whole 28,000-character file.

Two measured runs on that target found 35 to 37 locations out of 48, and 26 to 28 out of 48 with the context cap nearly twice as tight. The measured noise floor was about one location; don't read a one-location gain as a reliable improvement. These are observations, not promises.

The [proposer](../evolve/proposer.py) works on one candidate at a time and leases one desktop ChatGPT account at a time from the saved profile's `subscription.accounts`. Use coder accounts only. A 502 releases the lease and puts that seat on rest for the provider's reset window if usable, or the default 45-minute cooldown otherwise. The proposer can try another coder seat for that proposal. If none can be obtained within its wait limit, the job stops with an error.

The pool has returned 502s after about 5 million prompt tokens in one night. Don't budget to that number as if it were a quota. Subtract other coding work and leave headroom for completions, retries and a candidate that crosses the token ceiling. For this target, divide the remaining prompt allowance by about 30,000 to estimate a mutation count, then set a candidate ceiling (count the seed too) and a total-token ceiling that fits the pool. Start smaller on an unmeasured target; use the logged usage to size the next job. **A second job spends another share of the pool.**

## What it cannot do yet

- There is no evolve job kind in the hub.
- There is no automatic publish step.
- There is no baseline check in the spec. The search scores the seed and the hand-off compares against it, but you cannot set a baseline threshold in the spec.
- There is no entry in Flywheel's run history. Use the local experiment log and hand-off files.
