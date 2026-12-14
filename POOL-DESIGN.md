# Account pool: reset windows and probing (Track B)

Branch `feat/pool-reset-window`, base `release/2` at a0dccc5. Written after B1-B5 landed, timeboxed to 15 minutes.
Line numbers are at this branch's tip.

## Where the window comes from

The bridge's completion error body (contract, "Error envelope on the completion route") carries
`error.retry_after_seconds` and `error.reset_at` next to the unchanged `message`. `subscription_transport.reset_hint`
reads both and tolerates numbers sent as strings and bodies that are not the envelope. `reset_window` prefers
`retry_after_seconds` because a relative value doesn't depend on the clocks agreeing. Otherwise it uses
`reset_at - now`, rounded. `run()` computes it for every non-2xx answer and passes it to
`Pool.rest(account, status, reset_seconds=window)`. The transport never reads response headers. Track A puts
`Retry-After` into the body, and `desktop()` stays unchanged per the contract.

## Clamp values, and why

- `MIN_REST_SECONDS = 60`. Below a minute, resting just moves the next run into the same limit. One minute is also
  the smallest window that `describe()` can show as a whole number of minutes.
- `MAX_REST_SECONDS = 6 * 3600`. A window longer than six hours is more likely a misread field (milliseconds read
  as seconds, or an epoch read as a duration) than a real plan reset. Six hours still improves on the 45-minute guess
  it replaces, and doesn't park a seat for a day on one bad number.
- A window that is absent, zero or negative (a `reset_at` in the past), NaN, infinite, a bool, or a non-numeric string
  is not a window. The account rests for the profile cooldown with today's reason text. Before the clamp landed (B1
  only), an `inf` window would have rested the account forever. `test_a_bad_window_falls_back_...` pins that case.
- When the provider sent the window, the reason keeps today's text as its prefix and adds the source:
  `plan limit (429), resets in 10 min (provider)`. A clamped window shows the clamped minutes, which is what the pool
  actually does. 401 and 403 ignore any window: the account stays out until cleared, as today.

## Probe cadence

`acquire_wait(..., probe=fn)` only probes when every usable account is resting and none is held by a live run. In
that state it sleeps `min(PROBE_SECONDS=300, rest_wait, left)`. Then, unless that account's rest has already ended,
it asks `probe(name)` about one resting account. It picks accounts not yet asked in this wait first (soonest to
return first), then the one asked least recently. That way an account that always answers False cannot take every
probe. `True` clears the account and the loop takes it. Anything else leaves the window alone.

Once the probe is wired in (not yet, see below), the production wait (`max_wait_minutes`, default 8 and capped at
10 in `hermes_coding._with_account`) gives one waiting run at most two probes: at 5 minutes, then at the deadline. With three seats all resting, the probes go
to two different seats. When every probe fails, the run ends with the same `AccountsUnavailable` text that today's
code raises at that moment. `test_a_probe_that_never_answers_ends_with_todays_message` compares the two messages
byte for byte.

The production probe is `account_pool.bridge_answers(provider, name, model)`. It sends one tiny completion
("Reply with the single word: ok") through `subscription_transport.probe` and counts only a 2xx. A missing
descriptor, a dead bridge or any HTTP error counts as "still out". It never touches `pool.json`.

## Why `reset_seconds=None` and `probe=None` keep today's behaviour exactly

- `rest()`: `_window(None)` is `None`, so the code takes the branch that runs today's
  `entry.update(until=clock() + cooldown, reason=...)` with today's reason strings. The 401 and 403 branch is not
  touched. Existing callers pass only `(name, status)`. `test_cooldown_skips_an_account_then_returns_it` still
  asserts the exact `"plan limit (429)"` reason.
- `acquire_wait()`: with `probe=None`, `probing` is always False. That makes `hopeless and not probing` equal to
  today's `hopeless`, and the sleep is today's `min(2 if busy else max(1, rest_wait), 10, max(left, 1))`. The only
  extra work per loop is building the `resting` dict inside the read lock, and nothing reads it.
  `test_queue_waits_for_a_free_account_and_then_says_why_it_cannot` still asserts `clock.slept == []` for an
  immediate give-up.
- Event: `retry_after_seconds` is added only when there is a future window, so an event without one has today's
  exact key set.

Nothing in production passes a probe yet. The `hermes_coding.py:516` line was backed out because the fake `Pool`
at `tests/hermes_coding.py:580` rejects the keyword, and that file is outside Track B's scope (NOTES-B.md). Once the
line lands, a pooled run whose seats all rest beyond its deadline will wait up to `max_wait_minutes`, probing,
instead of failing at once. Tried here: `test_every_account_limited_fails_with_the_reason` (unchanged) still passed
but took about 60 real seconds.

## TODO (not done in the timebox)

- TODO: probes are not coordinated across processes. N waiting runs on one host send up to N probes per five
  minutes. A `probed_at` field in `pool.json` would cap this, but it changes the file's shape, so it was left out.
- TODO: a probe that gets 401 or 403 does not mark the seat `needs_login`. The seat is found out when its window
  ends and a real run gets the 401.
- TODO: while asleep in a 300 s probe step, the wait does not see an operator's `account_pool clear` for up to
  5 minutes. Today's 10 s poll sees it within 10 s. This only happens when a probe is passed.
- TODO: a probe that answers False cannot hand back a new window. The contract's `probe(name) -> bool` has no room
  for one. Track A's envelope on the probe's own 429 could feed `rest()` if the contract grew a return shape.
