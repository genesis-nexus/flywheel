# Track A2: two hardening fixes on the seat code

Branch `fix/seat-hardening`, on top of Track A (`1aea7c0`). Two commits, one per fix. Nothing pushed, no PR.

## Fix 1: `finish()` takes the account lock (`e4878f2`)
- `desktop/subscriptions/headless.js` `finish()` now calls `lockAccount(account)` right after the account name is validated, runs the rest of its existing body inside `try`, and calls `unlock()` in `finally`. Messages and checks are unchanged.
- The lock is taken **before** `pending.json` is read. A finish refused because a bridge is serving the account fails with `Account "a1" is already served by process <pid>`, the same wording `lockAccount` uses for serve/status/check. It writes no credential, makes no code exchange and leaves the waiting sign-in in place, so the same pasted URL works once the bridge stops.
- Side effect: `lockAccount` creates the account directory (0700) if it is missing, so running `finish` on an account that never ran `start` now leaves an empty private directory behind. It still fails with "No sign-in is waiting". The existing sign-in test still passes with this.
- Test: **`headless: finish refuses while a bridge serves the account`**. It holds the lock with `lockAccount('a1')` the way `serve` does, then asserts:
  - the exact refusal message;
  - no `credential.json`, no grant call;
  - the holder's lock is untouched and `pending.json` is unchanged.
  
  After releasing the lock it asserts that `finish` succeeds with the same URL, stores the credential and removes `serve.lock`, and that a later failing `finish` also releases the lock. This test fails without the fix.

## Fix 2: `stop()` deletes the descriptor (`1fd7968`)
- `desktop/subscriptions/bridge.js` `stop()` now also deletes `<provider>.json`. This is best-effort: errors are swallowed, a file that is already gone is fine, and `stop()` still resolves.
- The delete happens **only if the file still holds this bridge's own token**. If it deleted without checking, it would break the desktop extension: `extension.js:63-68` starts the new bridge for a model switch (which replaces the descriptor) *before* stopping the old one, so the old bridge's `stop()` would delete the live bridge's descriptor. The bridge.js comment about concurrent runs keeping their own port and token describes the same case. The check is a read followed by an unlink, not atomic. A run that replaces the file in the gap between the two can still lose its descriptor. That gap is microseconds and I accepted it for a best-effort cleanup.
- The `listen()` failure path is unchanged. It still calls `stop()` and removes its temporary file. With the token check, that `stop()` never removes a descriptor this run did not write.
- `const filename` moved above `stop()` so `stop()` can use it. No other change.
- Test: **`stop() deletes its own descriptor and a failed descriptor write leaves no temporary file`**. It covers four cases:
  - after `stop()` the descriptor is gone, and a second `stop()` still resolves;
  - with two bridges on the same provider, stopping the older one keeps the newer one's descriptor byte-for-byte, and stopping the newer one removes it;
  - a `listen()` whose descriptor rename fails (`chatgpt.json` is a directory) rejects and leaves no `*.tmp` file;
  - after that failed `listen()`, the existing `chatgpt.json` is left untouched.
  
  The test fails without the fix. It also fails against a version that deletes without the token check, which confirms that the two-bridge case is actually tested.

## Suite
`node --test tests/subscriptions.js`: 26 tests (the 24 existing plus these 2), all passing. No existing assertion changed.

```
✔ CLI model selection accepts bare Copilot IDs with optional provider metadata (17.383472ms)
✔ CLI offers Fusion Standard from enabled Copilot routing tiers (1.62994ms)
✔ Fusion requests Standard and validates Hermes tool calls from an unformatted turn (58.188693ms)
✔ CLI completions return tool calls to Hermes with host tools disabled (14.084222ms)
✔ ChatGPT replays Hermes instructions, function calls, and tool results using public Responses (2.455555ms)
✔ ChatGPT probes only response header names and can be disabled (90.383038ms)
✔ ChatGPT usage reaches regular and opted-in streaming completions (100.415065ms)
✔ subscription usage logs and reports only metering fields, with one private rotation (706.617484ms)
✔ Copilot passes tool definitions and results through the public language-model API (15.752346ms)
✔ loopback bridge requires its session token, pins the model, and stops on disconnect (28.006414ms)
✔ stop() deletes its own descriptor and a failed descriptor write leaves no temporary file (23.31678ms)
✔ ChatGPT sign-in exercises PKCE, loopback state, signed identity, consent, and account-specific models (79.441652ms)
✔ models can be switched or reconnected while the previous success notification is open (5.252054ms)
✔ Claude handoff opens the installed interactive client with only the chosen brief (7.2638ms)
✔ headless: lock comes before any credential use; stale locks are replaced; no refresh while served (83.658127ms)
✔ headless: FLYWHEEL_SUBSCRIPTIONS_DIR=. terminates and only touches the normalized base (8.299867ms)
✔ headless sign-in: link, pasted redirect, account separation, private files (30.572998ms)
✔ headless: finish refuses while a bridge serves the account (19.691455ms)
✔ a rejected request keeps the provider reset window on the error (3.730333ms)
✔ connect exposes a refresh that forces a grant and returns only the lifetime (9.976869ms)
✔ a 401 on a completion refreshes once and retries (10.681665ms)
✔ a 401 on the catalog refreshes before asking anyone to sign in (9.352941ms)
✔ the bridge serves a refresh route that never leaks a token (34.764278ms)
✔ a provider error carries its reset window through the bridge (20.262375ms)
ChatGPT account a1 ready · fixture
ChatGPT account a1 ready · fixture
✔ a rejected refresh is recorded and stops the bridge (86.721879ms)
✔ two 401s in flight share one refresh (40.272437ms)
ℹ tests 26
ℹ suites 0
ℹ pass 26
ℹ fail 0
ℹ cancelled 0
ℹ skipped 0
ℹ todo 0
ℹ duration_ms 1689.086064
```

TRACK-A2-DONE
