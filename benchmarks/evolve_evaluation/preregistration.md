# Pre-registration: OpenEvolve code-and-tests evaluation

Recorded 2027-01-01 20:42 +0530 by Instinct, before any experiment run.
Repo base: genesis-nexus/flywheel at 0ace71fd (PR #376 head; sign test gated, engine preflight resolved).

## Fixed before any run

- **Primary seed: 20270101.** It sets `seed` in the performance step and the run order for every mode. It was chosen now, before any run, and does not change.
- **One primary run per mode.** Any further seed is replication: it is reported beside the primary result and never adds evidence to it. Three seeds cannot count as three wins.
- **Unit of evidence is the task, not the repeat.** Repeats on one task collapse to that task's outcome before any sign test (already the code's rule at 0ace71fd).
- **Minimum decided tasks: 6, at p <= 0.05, two-sided.** Six is the fewest that can reach 0.05 at all. Fewer than six decided tasks fails closed, whatever the win rate.
- **Nothing below changes after the first run:** bank file and hash, seed, thresholds, target program, confirmation sizes, and the split.

## Banks

**bank.20.json** (primary): 16 train / 20 held out, sha256 `0dbe76dde855a8b6e45d2c0044bda97c7ecd919785e809c3a5dd1a48e631f542`.
Split rule: the 20 latest tasks are sealed; training tasks are the earlier ones whose test files are disjoint from every sealed test file. Four source paths appear in both splits (runner/hermes_coding.py, runner/harness_guest.py, runner/harnesses.py, runner/subscription_transport.py). That is the deliberate relaxation: a source path may be seen in training and tested again on a different historical bug. The held-out test files are never seen.

**bank.strict.json** (conservative alternative): 6 train / 20 held out, sha256 `104fc11da52654315dbee75fc061fd9adb5124e2664b8f3b9b2d59b101728e4f`.
The repo's own partition rule: no source or test path may appear in both splits. It reaches 20 held out only by leaving 6 training tasks, because 46 verified tasks cluster on 18 test files and 31 source files. Use this one if path-level leakage is judged a real risk for the skill mode.

## Decision rules, per mode

Hardening: held-out mutant kill rate at least 10 points over the blind first suite, at least one newly caught historical regression, no lost coverage, sign test over held-out functions at p <= 0.05 with at least 6 decided.

Performance: held-out speedup at least 1.2x plus measured noise, on confirmation sizes that cannot overlap training sizes. Held-out size count is capped at 8 by `evolve/performance.py`, so the sign test cannot be the gate here; the paired ratio and its noise bound are.

Skill: at least 10 points over both no-skill and the human skill, tokens per solve within 1.2x, sign test p <= 0.05 with at least 6 decided tasks.

Retrieval: at least 10% relative recall on later runs, then paired agent confirmation with at least 6 decided tasks at p <= 0.05.

Review: at least 8 points more historical recall, precision at or above 70% and no worse than baseline, no lost seeded recall, clean false positives no worse. No sign test applies: the unit is a labelled case, and the case count is recorded with the result.

## What counts as failure

- Any mode that fails its rule is reported as failed. No threshold moves after a run, and no mode is re-run on a new seed and reported as if it were the first.
- A run that cannot reach the minimum decided count is reported as undecided, not as a pass and not as a loss.
- The verdict is written from the primary runs only.
