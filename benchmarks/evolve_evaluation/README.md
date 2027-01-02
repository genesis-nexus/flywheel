# OpenEvolve code-and-tests evaluation: bank and pre-registration

The data for the evaluation of whether OpenEvolve can evolve code and tests on this repository
better than a blind one-shot attempt, hand-written rules, or plain mutation.

## What is here

| File | What it is |
|---|---|
| `preregistration.md` | The rules fixed before any run: the primary seed, one primary run per mode, the minimum decided-task count, the pass rule for each mode, and what counts as a failure. Nothing in it changes after the first run. |
| `provenance.md` | Every one of the 46 verified tasks, with its commit, the test that fails without the fix, the source files it touches, the command that reproduces it, and which bank it landed in. |
| `bank.20.json` | The primary task bank: 16 training and 20 held-out tasks, as a JSON list. sha256 `0dbe76dde855a8b6e45d2c0044bda97c7ecd919785e809c3a5dd1a48e631f542`. |
| `bank.strict.json` | The conservative alternative: 6 training and 20 held-out tasks, with no source or test path shared between the splits. sha256 `104fc11da52654315dbee75fc061fd9adb5124e2664b8f3b9b2d59b101728e4f`. |

## How the tasks were verified

Each task comes from a non-merge commit on this repository between 2026-12-07 and 2027-01-01,
recorded at `0ace71fd`. For every one, `evolve/history.py` reverted the changed source files at
the commit's parent and required the changed test to fail with an assertion, then restored the
fix and required the same test to pass and to run at least one test. Both runs happen on that
commit's own tree, so a task is only recorded when its test discriminates the bug from the fix
on the code of the time.

## The split

Held out are the 20 latest tasks. Training tasks are the earlier ones whose test files are
disjoint from every held-out test file: a held-out test file is never seen during training.

The relaxation is on source paths only. Four source paths appear in both splits:
`runner/hermes_coding.py`, `runner/harness_guest.py`, `runner/harnesses.py` and
`runner/subscription_transport.py`. A source file can therefore be seen in training and tested
again on a different historical bug; the test file that does the discriminating is never shared.

`preregistration.md` also names a conservative alternative, `bank.strict.json`, which follows the
repository's own partition rule with no shared source or test path. It reaches 20 held-out tasks
only by leaving 6 training tasks, and the primary bank is the one the pre-registration fixes for
the run.

Both files come from the same 46-task mining run and differ only in the split rule, so a reviewer
can diff them task by task on the `split` field. The primary bank's rows also carry a `review`
note that the conservative bank's rows do not.

## Using it

The bank is the `bank` input the evolve modes read (see `examples/evolve/` and
`docs/Evolve-Workflows.md`). Nothing here runs on its own: the pre-registration records what a
run is allowed to claim, and it is not a script.

## Depends on #376 landing first

The provenance rule and the six-decided sign test this bank is built for are not in this
branch's own tree: `evolve/history.py` and the gated sign test land with #376. This branch is
recorded against base `0ace71fd`, the head of #376 when the bank was built, and it is data, so
it carries no code of its own.

One held-out task is `0ace71fd` itself. If #376 is squashed or rebased before it lands, that
task's revision no longer exists in the history this bank cites, so both that task and the base
recorded here need re-recording, and the bank's hash changes with them. Landing #376 as it
stands, without a rewrite, keeps both valid.
