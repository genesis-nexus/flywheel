# NOTES-B: account-pool reset windows

Branch `feat/pool-reset-window`, base `origin/release/2` at a0dccc5, worktree `/home/flywheel/claude-work/fw-b`.
Committed locally only: no push, no PR, no merge (operator instruction). Baseline before any change:
`python3 tests/account_pool.py` gave 21 tests, OK.

## Steps (test name, seen failing before, seen passing after)

- B1 `3d307f9`: `test_a_429_rest_uses_the_reset_window_the_provider_sent` failed before (rested 2700 s, not 600) and
  passes after. `test_the_reset_hint_tolerates_what_a_bridge_might_send` failed before (no `reset_hint`) and passes
  after.
- B2 `a12644e`: `test_the_reset_window_is_clamped_and_the_reason_names_its_source` failed before (no
  `MIN_REST_SECONDS`) and passes after. `test_a_bad_window_falls_back_to_the_cooldown_instead_of_resting_forever`
  failed before (an `inf` window rested forever) and passes after.
- B3 `0aca8e2`: `test_the_pool_probes_while_every_account_rests_and_stops_once_one_is_free` and
  `test_a_probe_that_never_answers_ends_with_todays_message` both failed before (no `probe` keyword) and pass after.
- B4 `7fe6ec7`, partly backed out in `7819c82`: `test_the_probe_asks_the_bridge_and_reports_the_status` failed before
  (no `subscription_transport.probe`) and passes after. **The `hermes_coding.py:516` wiring is NOT on the branch**
  (see "Not done").
- B5 `fe8649d`: `test_the_subscription_event_carries_the_reset_window` failed before (key absent) and passes after.
- Design note `34860b1`: POOL-DESIGN.md. Written after B1-B5 in about 10 minutes, then two paragraphs corrected for
  the B4 back-out.

## The exact-key event assertion

Not widened, not touched. `retry_after_seconds` is added only when the bridge sent a window that is still in the
future. The existing `set(events[0]) == {...}` in `test_the_subscription_event_names_the_account` checks a 200 event,
so it holds unchanged. The new B5 test pins both exact key sets: with a window, and without one (empty body,
envelope with nulls, a past `reset_at`).

## Final `python3 tests/account_pool.py`

```
Ran 29 tests in 19.798s

OK
```

(The `-v` run lists all 29 as `ok`: the 21 originals plus 8 new.) Also
`HOME=<scratch> FLYWHEEL_SUBSCRIPTIONS_DIR=<scratch>/fw-seats python3 tests/hermes_coding.py -v` gave 26 tests,
`OK (skipped=1)`. The skip is `test_docker_receipts`, which needs a Linux Docker daemon. I used a scratch HOME
because `account_pool.default_path()` would otherwise resolve to the real `~/.flywheel-subscriptions`.

## Not done, and why

- **B4 wiring at `runner/hermes_coding.py:516`.** I made the one-line change
  (`probe=lambda name: account_pool.bridge_answers(sub["provider"], name, profile["model"])`). It broke
  `tests/hermes_coding.py::test_an_empty_diff_is_not_retried_on_another_account_but_a_coding_error_is` with
  `TypeError: ...Pool.acquire_wait() got an unexpected keyword argument 'probe'`. The cause is the test's fake `Pool`
  at `tests/hermes_coding.py:580`: `def acquire_wait(self, lease, skip, max_wait)`. That file is outside Track B's
  list, and making production code duck-type around a test fake would be a workaround, so I backed the line out.
  The finished B4 is two lines, for the operator to approve:
  1. `tests/hermes_coding.py:580` becomes `def acquire_wait(self, lease, skip, max_wait, probe=None):`
  2. `runner/hermes_coding.py:516` becomes
     `account = pool.acquire_wait(lease, skip=tried, max_wait=wait, probe=lambda name: account_pool.bridge_answers(sub["provider"], name, profile["model"]))`

  With line 2 in, I saw `tests/account_pool.py` pass at `7fe6ec7`, including a wiring assertion (restore it from
  there). I never ran line 1 plus line 2 against `tests/hermes_coding.py`, because I may not edit that file. `test_every_account_limited_fails_with_the_reason` then takes about 60 s of real time, because its
  `max_wait_minutes=1` run probes for that minute instead of failing at once. Its assertions are unchanged.
- **Operator extra: `headless.js finish` writes `credential.json` without `serve.lock`.** Not done. The fix
  belongs in `desktop/subscriptions/headless.js` and its test in `tests/subscriptions.js`, and both are outside
  Track B's file list (Track A owns them). Nothing within my files can take or test that lock. Hand it to Track A.
- **`Bridge` response headers.** The brief says to extend the fake `Bridge` with headers. I added a JSON body and
  request capture but no headers. Per the contract, `desktop()` is unchanged and returns no headers, and the window
  travels in the body, so a header on the fake would not be read by anything.
- **"About eleven minutes" in the B3 test.** The probe sleeps before its first ask, so an account a run rested a
  moment ago is not probed straight into the same 429. With answers False, False, True the test returns at
  15 minutes (`max_wait=900`, three 300 s steps). Accounts are asked in rotation (a1, a2, a3), not always the
  soonest one, so an account that always fails cannot take every probe.
- **Cross-process probe coordination, 401 on a probe, a probe returning a new window.** Marked TODO in
  POOL-DESIGN.md.
- **Track A's envelope is read from the contract, not the tree.** The B1 tests feed the fake bridge the contract's
  shape. Nothing here has run against Track A's real bridge yet; that is Track C's end-to-end run.

TRACK-B-DONE
