# Verified improvement

Workflow memory learns from reviewer notes and rubric misses. It cannot tell whether a lesson helped. This package adds the missing check: a lesson goes live only after executable evidence produced it, a replay on a frozen task set shows it helps, and a named person approves it.

Status: standalone Python package (`improve/`, standard library only). It is **not yet wired into the Rust hub, the Approval step in a template, or the Postgres memory service**. See "Not done yet".

## The loop

1. **Evidence.** `improve.evidence.from_artifact` accepts an artifact only when the independent verifier set `tests_passed` to `false`. Self-reported results, missing verifier results and passing runs never count. The excerpt is redacted for token-like strings and capped at 2 KB.
2. **Candidate.** A distiller (an operator command, normally an LLM call) turns the evidence into one lesson. `improve.distill.check_lesson` then rejects it if it is over 400 bytes, contains a URL, mentions permissions, approval, budget, credentials, network or tool installation, tries to override instructions, or contains a banned task-specific string. A rejected lesson is recorded and never replayed.
3. **Replay.** `improve.loop.evaluate` runs the frozen set twice, with the active lessons (baseline) and with the candidate added. Every task runs `repeats` times and scores the pass fraction. One cost cap covers both passes. A run is not started if its `ceiling_cents` could cross the cap, and a capped replay ends as `blocked`, never promoted.
4. **Gate.** `improve.gate.decide` promotes only when no task scores lower than baseline (within `tolerance`), the held-out mean rises, the overall mean rises, and every task was scored. A train-only gain is rejected, because the lesson was written from train failures.
5. **Approval.** `improve.loop.decide` records a named reviewer's approve or decline. It only works on a candidate whose gate passed, and the record binds to that replay and the hash of the lesson text.
6. **Promotion.** `improve.loop.promote` re-checks that an approval exists for the current lesson text and a passing replay. Editing the text after approval voids it. `retire` takes a lesson out again. At most 5 active lessons and 2,400 bytes per template, the same limits as workflow memory recall.

Active lessons are plain advisory text. Nothing in the package changes permissions, tools, budgets or approval rules, and the lesson filter blocks text that tries.

## Use

```sh
python -m improve ledger.sqlite propose --artifact failed.json --distiller "python distill.py"
python -m improve ledger.sqlite evaluate 1 --tasks tasks.json --runner "python run_task.py" --budget-cents 500 --repeats 3
python -m improve ledger.sqlite approve 1 --reviewer you@example.com
python -m improve ledger.sqlite promote 1
python -m improve ledger.sqlite active <template-id>
```

`failed.json` holds `artifact`, `run_id`, `attempt`, `step`, `template_id`. `tasks.json` is `{"tasks": [{"id", "split": "train"|"heldout", "ceiling_cents", ...}]}`; pass `--digest` to refuse a set that changed after freezing (`improve.evalset.digest`). The runner command reads `{"task", "lessons"}` on stdin and prints `{"passed": bool, "cost_cents": int}`. A natural runner is the mini-swe-agent worker or the hermes-coding worker against the task's repository and verifier.

## Tests

`python tests/verified_improvement.py` covers the gate (including a harmful lesson that looks fine on train and breaks a held-out task), evidence rules, the lesson filter, the budget cap, the approval chain, a tampered lesson and a CLI round trip. The agent in those tests is scripted: it changes behavior when a lesson mentions its habit's keywords, and the checks run for real. That proves the mechanics, not that a real model improves.

## Not done yet

- No Rust or hub change: a template cannot yet gate a run on this ledger, and the approval is recorded in the ledger, not through the Approval step.
- Promoted lessons are not yet delivered through `Job.memory` or the Postgres lesson store. The export is `improve.loop.active_lessons`.
- No built-in LLM distiller, replay runner or real task set. Real-model results are unmeasured. Replays cost real money, so budget them.
- Small frozen sets give noisy gates. Use more tasks and `repeats` > 1 for real models.
