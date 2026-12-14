# SEAT-DESIGN: Track A, the refresh half

Line numbers are from `a0dccc5` (tip of `release/2`), read once at the start of the run.

## a) Where the refresh route goes

- `desktop/subscriptions/bridge.js:113-116` holds the status route. The new `POST /<provider>/refresh` sits right after it. It is behind the bearer and `Origin` check at `bridge.js:110-112` and comes before the 404 at `bridge.js:117`.
- Signature: `listen(directory, provider, model, complete, account = null, refresh = null)`. `refresh` is `async (signal) => {expiry, expires_in}`.
- When `refresh` is not a function, the route does not exist and the request falls through to today's 404 `Unknown subscription route`. That keeps the change additive for `copilot`, `copilot-cli` and the VS Code extension (`extension.js`).
- Why the callback is injected rather than imported:
  - `bridge.js` is shared with providers that have no refresh token to rotate.
  - `chatgpt.js:6` already requires `bridge.js`, so `bridge.js` requiring `chatgpt.js` back would create an import cycle.
  - Only the process that holds `serve.lock` should be able to rotate the token, and it does so by passing its own callback.
- `headless.js:169` passes `serve`'s wrapper around `refreshFor(account, refresh)`.
- Discipline:
  - The route uses the same `AbortController`, `active` set, 150 s timer and `finally` as the completion route (`bridge.js:119-150`). It races the callback against the abort, so a hung grant cannot pin a controller in `active`.
  - The route is not metered (`meter` only fires for `completionRoute`, `bridge.js:97`) and is not subject to the 4-in-flight cap (`bridge.js:118`). A refresh is exactly what four stuck completions need.
  - The 200 body is built field by field: `{refreshed:true, expiry, expires_in}`. Nothing from the callback's result is spread into it.

## b) Token lifetime

- **Measured, operator-run, read-only.** On 14 Dec 2026 at 15:24 UTC, `jq .expiry` against each live `credential.json` plus the file's own mtime gives the same answer for all four accounts (a1, a2, a3, a4): `expiry - mtime = 3600 s`. The access token lifetime is one hour, exactly, and it holds across sign-ins that are 19 hours and 6.6 days old.
- The margin is thin: `token()` treats a token as fresh while more than 30 seconds remain (`chatgpt.js:240`), so a completion can start on a token with 31 seconds left and finish on an expired one. That 30 s skew is the entire safety net today.
- Because the lifetime is a full hour, "expiring mid-flight" cannot mean the clock running out inside one request in the common case. It means the provider rejecting a token that still looks fresh: rotation by another process, server-side revocation, or clock skew. A3's single retry after a 401 is the fix for exactly that case; the clock check does not cover it.
- The test fixtures use `expires_in: 3600` (`tests/subscriptions.js:395`, `:608`), which now matches the measured value rather than approximating it.

## c) What breaks if this is wrong

- **Rotation** (`headless.js:13`, lock at `headless.js:142-161`, pinned by `tests/subscriptions.js:521`).
  - The route is only reachable through the descriptor token of the bridge started inside `serve()`, which already holds `serve.lock`.
  - The exported `refreshFor(account)` called *without* a connection takes `lockAccount` first, so a second process gets `already served by process N`.
  - `status`/`check` (`inspect`, `headless.js:178`) are unchanged and still stop at the lock. The lock test stays unchanged.
- **Leakage.**
  - The route sits behind the same `timingSafeEqual` comparison and the same `req.headers.origin` rejection (`bridge.js:111`).
  - The body is built from `expiry` and `expires_in` only. `refresh()` in `chatgpt.js` resolves `{expiry, expires_in}` and never the tokens.
  - Error bodies use fixed text plus a `code`, never `err.message`.
- **Rejection** (`credential()`, `chatgpt.js:124-132`).
  - A refresh grant that succeeds but lacks the plan scope or a positive `expires_in` has already spent the old refresh token (rotation), and the new one is never stored. The seat is dead.
  - So `refresh()` tags that error `needsLogin`, and the route answers **401 `needs_login`**, not 502.
  - The token endpoint answering 400/401/403 (the `invalid_grant`/`invalid_client` family) is also `needs_login`. Everything else (429, 5xx, network, abort) is **502 `provider_error`**.
- **Loops.**
  - `complete()` refreshes at most once per call, then repeats the request at most once. A second 401 propagates.
  - The catalog does the same: one refresh, then `signIn` (which throws `needs a new sign-in` on headless, `headless.js:136`).
- **The dead seat.**
  - A `needsLogin` refresh failure writes `accounts/<account>/session.json` (0600, atomic via `writeJson`, `headless.js:40-44`) with `{needs_login:true, reason, at}`.
  - `serve` then stops the bridge and exits non-zero with one line naming the account and the `start`/`finish` commands.
  - `serve` refuses to start while the marker exists (checked *after* the lock, so the lock test's ordering holds).
  - A successful refresh, or a successful `finish`, removes the marker.

## d) Blast radius

- Writers of `credential.json`, all through atomic tmp-and-rename `writeJson`:
  1. `finish` (sign-in, `headless.js:108`). It does **not** take the lock. That is pre-existing and noted, not changed.
  2. The `serve` process: expiry-driven `token()`, plus the new forced `refresh()` from the route, the 401 retry and the catalog retry. All of these share one single-flight promise.
  3. `status`/`check`: an expiry-driven refresh inside `connect()`, under the lock.
- A run in flight when a refresh lands:
  - Its request already carries the old bearer. If the provider rejects that bearer, A3 retries once with the new one.
  - The descriptor (port and bearer) does not change on refresh. Only `credential.json` changes.
- `flywheel-chatgpt@<account>.service`:
  - A restart kills `serve`, and `stop()` aborts every active controller (`bridge.js:153-158`). In-flight completions fail.
  - The new process writes a new descriptor with a new port and token. A concurrent run keeps the old descriptor (`bridge.js:159-160`) and fails until it re-reads.
  - With the dead-seat exit, a `Restart=on-failure` unit restarts once, hits the marker, exits again, and then hits systemd's start limit. That is the intended "stop rather than serve a corpse".
  - **TODO:** the unit file is not in my file list, so its `Restart=` policy is not verified.

## e) Rollback

- **Data:** `cp -a ~/.flywheel-subscriptions ~/.flywheel-subscriptions.bak-$(date +%s)` before any manual test against a real directory. This run made none: every test uses a `mkdtemp` directory or `FLYWHEEL_SUBSCRIPTIONS_DIR=/tmp/fw-seats`.
- **Code:**
  - *Old client, new bridge:* the route is new, and the completion error body keeps `message` byte-identical with only extra keys. Safe.
  - *New client, old bridge:* `POST /chatgpt/refresh` gets 404 `Unknown subscription route`, which a client must read as "cannot refresh". Safe, because no shipped client in this track calls the route yet.
  - *Reverted Python, new bridge:* `subscription_transport.py` reads `error.message`, which is unchanged. The new keys are ignored. Safe.
  - In `chatgpt.js`, the extra properties on errors (`retryAfterSeconds`, `resetAt`, `providerCode`, `needsLogin`) and the extra `refresh` on `connect()`'s result are additive. No existing message text changes.
