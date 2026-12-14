# NOTES-A: Track A, the refresh half

- Branch `feat/refresh-route`, base `a0dccc5` (origin/release/2), 9 local commits. Nothing pushed, no PR opened (per operator instructions).
- Baseline before any change: `node --test tests/subscriptions.js` gave 16/16 pass.
- The design note is in `SEAT-DESIGN.md`.

## Steps

For each step, I watched the test fail against the code before the change, then pass after it.

| Step | Test | Failed before with | After |
| --- | --- | --- | --- |
| A1 (`dd1c2be`) | `a rejected request keeps the provider reset window on the error` | `retryAfterSeconds` was `undefined` | pass |
| A2 (`7701096`) | `connect exposes a refresh that forces a grant and returns only the lifetime` | `typeof connection.refresh` was `'undefined'` | pass |
| A3 (`deec4fc`) | `a 401 on a completion refreshes once and retries` | `OpenAI declined the request (401).` on the first call | pass |
| A4 (`8d4b569`) | `a 401 on the catalog refreshes before asking anyone to sign in` | `Could not open ChatGPT sign-in.` because `signIn` ran | pass |
| A5 (`508a527`) | `the bridge serves a refresh route that never leaks a token` | 404 instead of 200 | pass |
| A6 (`a83da03`) | `a provider error carries its reset window through the bridge` | `provider_status`, `retry_after_seconds`, `reset_at` absent | pass |
| A7 (`5976bdf`) | `a rejected refresh is recorded and stops the bridge` | `headless.refreshFor is not a function` | pass |
| A8 (`d139bc2`) | `two 401s in flight share one refresh` (simultaneous and staggered) | 2 grants, even in the simultaneous case | pass |

- After A8 the suite passed 4 times in a row, including once with `FLYWHEEL_PROBE_HEADERS=0`.
- The lock test (`tests/subscriptions.js:521`) and all 16 original tests are unchanged: `git diff a0dccc5 -- tests/subscriptions.js` has 0 removed lines.

## Final `node --test tests/subscriptions.js` (FLYWHEEL_SUBSCRIPTIONS_DIR=/tmp/fw-seats)

```
✔ CLI model selection accepts bare Copilot IDs with optional provider metadata (11.692907ms)
✔ CLI offers Fusion Standard from enabled Copilot routing tiers (1.002819ms)
✔ Fusion requests Standard and validates Hermes tool calls from an unformatted turn (41.069019ms)
✔ CLI completions return tool calls to Hermes with host tools disabled (6.440267ms)
✔ ChatGPT replays Hermes instructions, function calls, and tool results using public Responses (1.57238ms)
✔ ChatGPT probes only response header names and can be disabled (64.192445ms)
✔ ChatGPT usage reaches regular and opted-in streaming completions (69.511635ms)
✔ subscription usage logs and reports only metering fields, with one private rotation (451.739831ms)
✔ Copilot passes tool definitions and results through the public language-model API (4.492629ms)
✔ loopback bridge requires its session token, pins the model, and stops on disconnect (21.746641ms)
✔ ChatGPT sign-in exercises PKCE, loopback state, signed identity, consent, and account-specific models (76.44113ms)
✔ models can be switched or reconnected while the previous success notification is open (5.158405ms)
✔ Claude handoff opens the installed interactive client with only the chosen brief (8.786599ms)
✔ headless: lock comes before any credential use; stale locks are replaced; no refresh while served (62.914228ms)
✔ headless: FLYWHEEL_SUBSCRIPTIONS_DIR=. terminates and only touches the normalized base (9.947272ms)
✔ headless sign-in: link, pasted redirect, account separation, private files (20.829445ms)
✔ a rejected request keeps the provider reset window on the error (2.08965ms)
✔ connect exposes a refresh that forces a grant and returns only the lifetime (4.590195ms)
✔ a 401 on a completion refreshes once and retries (8.845273ms)
✔ a 401 on the catalog refreshes before asking anyone to sign in (8.940244ms)
✔ the bridge serves a refresh route that never leaks a token (34.417773ms)
✔ a provider error carries its reset window through the bridge (17.253665ms)
ChatGPT account a1 ready · fixture
ChatGPT account a1 ready · fixture
✔ a rejected refresh is recorded and stops the bridge (63.970289ms)
✔ two 401s in flight share one refresh (31.962207ms)
ℹ tests 24
ℹ suites 0
ℹ pass 24
ℹ fail 0
ℹ cancelled 0
ℹ skipped 0
ℹ todo 0
ℹ duration_ms 1155.651561
```

## Choices a reviewer should check

- **A4: the catalog fallback.**
  - Any failure of the refresh-and-retry falls back to `signIn`, exactly as before, so a 429 on the grant still leads to sign-in.
  - A7's test found that an *expired* credential with a dead refresh token spent two grants at startup: once in `token()`, once in the A4 retry. The fix (folded into the A7 commit) skips the A4 retry when the error already came from a rejected grant (`needsLogin`).
- **What counts as `needs_login`:**
  - The token endpoint answering 400/401/403.
  - A grant that succeeds without the plan scope or without a positive `expires_in`. The old refresh token is already spent in that case.
  - Everything else is `provider_error` (502). The bridge also honours `err.code === 'invalid_grant'`, as the brief's A5 stub has it.
- **The refresh route:**
  - It is not metered and not under the 4-in-flight cap, because a refresh is what four stuck completions need.
  - It races the callback against the controller's abort, so `stop()` cannot hang on a stuck grant. The test pins this.
- **The dead seat (A7):**
  - On a rejected refresh, `serve` waits for `bridge.idle()` (new, additive) for at most 5 s, so the 401 or 400 reply gets out. Then it stops and throws one line: `Account "a1" needs a new sign-in: run \`node headless.js start a1\`, then \`node headless.js finish a1\`.` `main()` turns that into `exitCode = 1`.
  - Other in-flight completions are aborted at that point, which is the intended "stop rather than serve a corpse".
  - `serve` refuses to start while `session.json` says `needs_login`. The check comes *after* the lock, so the lock test's ordering holds.
  - A successful `refreshFor` or `finish` removes the marker. The marker holds `{needs_login, reason, at}` only, with mode 0600, written via the existing atomic `writeJson`.
- **Additive error properties:** `request()` errors now carry `providerCode` (a short code from the body: `error` as a string, or `error.code`/`error.type`) alongside `retryAfterSeconds` and `resetAt`. The marker's reason uses it, e.g. `status 400, invalid_grant`. No existing message text changed. `err.code` is not set by `request()`, so the bridge's `kind` text is unchanged.
- **Brief line numbers:** every one I used matched the code. The brief's line counts are one higher than `wc -l` (no trailing newline).

## Additivity (SEAT-DESIGN §e)

- **Old client against the new bridge: verified.**
  - All 16 original tests pass unchanged.
  - A6's test pins the `message` text byte for byte, with the new keys as extras.
- **New client against the old bridge: not exercised by a real client.**
  - No shipped client calls `/chatgpt/refresh` yet.
  - A5's test does assert that a bridge without the callback answers `POST /copilot/refresh` with 404 `Unknown subscription route`, which is exactly what an old bridge answers.
- **Reverted Python reading the new body: not run.** It is reasoned only: `subscription_transport.py` reads `error.message`, which is unchanged. The Python suites belong to Track B and were not run in this session.

## What I did not do, and why

- **Token lifetime (§2b) is not measured.** This run's rules forbid pointing anything at `~/.flywheel-subscriptions`, including reading `credential.json`. The operator needs to run the two commands in brief §2b. It is marked TODO in `SEAT-DESIGN.md`.
- **The `flywheel-chatgpt@.service` unit's `Restart=` policy is not verified.** The unit file is outside my file list. SEAT-DESIGN §d states the assumption.
- **No push, no PR, no PR body**, per operator instructions. SEAT-DESIGN.md and this file carry what the PR body needs.
- **Not changed, and worth a look:**
  - `finish` does not take `serve.lock` before writing `credential.json` (pre-existing). It now also clears the marker.
  - `status`/`check` (`inspect`) do not write the marker when their own startup refresh is rejected. They still print the existing error.
- **For Track C:** `bridge.stop()` does not delete the `chatgpt.json` descriptor (pre-existing). C's assertion "the descriptor is gone" will need either a fixture-side cleanup or a follow-up in `bridge.js`. I did not change it because that is a behaviour change outside the A steps.
- **Out of scope:** brief §8 extras, and Tracks B, C and D.
- **Rust change required:** none.

TRACK-A-DONE
