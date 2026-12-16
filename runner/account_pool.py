"""Share a few ChatGPT plan accounts between coding runs.

One run uses one account at a time. An account that hits its plan limit (429) rests for the cooldown, and one whose
sign-in is rejected (401, 403) stays out until someone clears it. State is a private JSON file shared by every worker
process on the host, under an exclusive file lock. An unreadable or malformed state file stops the pool: it is never
replaced by an empty one, because that would make leased and rejected accounts look free.

A lease belongs to the process that took it. It lasts while that process is alive, up to `lease_seconds` (the ceiling
for a holder that never releases), and is dropped at once when the process is gone.
"""
import contextlib
import http.client
import json
import math
import os
from pathlib import Path
import sys
import time

try:
    from .file_lock import lock as file_lock
except ImportError:  # run as a script by the worker command
    from file_lock import lock as file_lock

COOLDOWN_MINUTES = 45
LEASE_SECONDS = 4 * 3600
# A provider reset window is used as sent, within these bounds. Under a minute the run would only retry into the
# limit; over six hours a window is more likely a misread field than a real plan reset, and six hours still beats
# the 45 minute guess it replaces without parking a paid seat for a day.
MIN_REST_SECONDS = 60
MAX_REST_SECONDS = 6 * 3600
PROBE_SECONDS = 300  # while every account rests, how often acquire_wait asks one whether it answers yet


class AccountsUnavailable(RuntimeError):
    pass


def _window(seconds):
    """A provider reset window clamped to [MIN_REST_SECONDS, MAX_REST_SECONDS], or None when it is absent or not a
    positive finite number (a number written as a string counts), so the caller keeps the cooldown."""
    try:
        seconds = float(seconds) if isinstance(seconds, str) else seconds
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds <= 0:
            return None
    except (ValueError, OverflowError):
        return None
    return min(max(seconds, MIN_REST_SECONDS), MAX_REST_SECONDS)


def default_path():
    return Path.home() / ".flywheel-subscriptions" / "pool.json"


class Pool:
    def __init__(self, names=(), path=None, cooldown_minutes=COOLDOWN_MINUTES, lease_seconds=LEASE_SECONDS,
                 clock=time.time, sleep=time.sleep):
        self.names = list(names)
        self.path = Path(path) if path else default_path()
        self.cooldown = float(cooldown_minutes) * 60
        self.lease_seconds = lease_seconds
        self.clock, self.sleep = clock, sleep

    @contextlib.contextmanager
    def _state(self, write=True):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(self.path.with_name(self.path.name + ".lock"), "a") as lock:
            file_lock(lock)
            try:
                state = json.loads(self.path.read_text()) if self.path.exists() else {}
                if not isinstance(state, dict) or not all(isinstance(v, dict) for v in state.values()):
                    raise ValueError("unexpected shape")
            except ValueError:
                raise AccountsUnavailable(f"The account pool state {self.path} is unreadable. Check it or remove it, "
                                          "then start the run again.") from None
            yield state
            if not write:
                return
            tmp = self.path.with_name(self.path.name + ".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as handle:
                handle.write(json.dumps(state, indent=2) + "\n")
            os.replace(tmp, self.path)

    @staticmethod
    def _entry(state, name):
        return state.setdefault(name, dict(until=0, needs_login=False, reason="", lease=None, uses=0))

    def _free(self, state, name, now, skip):
        entry = self._entry(state, name)
        lease = entry["lease"]
        if lease and self._stale(lease, now):
            entry["lease"] = lease = None  # the run that held it is gone
        return name not in skip and not entry["needs_login"] and entry["until"] <= now and not lease

    def _stale(self, lease, now):
        """A lease is stale when its holder process is gone, or it has outlived the ceiling."""
        if now - lease["at"] >= self.lease_seconds:
            return True
        pid = lease.get("pid")
        if type(pid) is not int:
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except OSError:
            pass  # exists, owned by someone else
        return False

    def acquire(self, lease, skip=(), pid=None):
        """Take the least-used free account for this lease id, or return None."""
        with self._state() as state:
            now = self.clock()
            free = [n for n in self.names if self._free(state, n, now, skip)]
            if not free:
                return None
            name = min(free, key=lambda n: (state[n]["uses"], self.names.index(n)))
            state[name].update(lease=dict(id=lease, at=now, pid=os.getpid() if pid is None else pid), uses=state[name]["uses"] + 1)
            return name

    def outlook(self, state, now, skip):
        """(usable, busy, rest_wait): accounts that could ever serve this run, whether one is held by a live run
        (it can be released at any moment), and seconds until the first resting account returns."""
        usable = busy = 0
        rest_wait = None
        for n in self.names:
            entry = self._entry(state, n)
            if n in skip or entry["needs_login"]:
                continue
            usable += 1
            lease = entry["lease"]
            if lease and not self._stale(lease, now):
                busy += 1
            elif entry["until"] > now:
                rest_wait = entry["until"] - now if rest_wait is None else min(rest_wait, entry["until"] - now)
        return usable, busy, rest_wait

    def describe(self, state, now):
        parts = []
        for n in self.names:
            entry = self._entry(state, n)
            if entry["needs_login"]:
                parts.append(f"{n} needs sign-in ({entry['reason']})")
            elif entry["until"] > now:
                parts.append(f"{n} resting for {(entry['until'] - now) / 60:.0f} more minutes ({entry['reason']})")
            elif entry["lease"]:
                parts.append(f"{n} is busy with another run")
        return "; ".join(parts)

    def acquire_wait(self, lease, skip=(), max_wait=480, probe=None):
        """Wait up to max_wait seconds for an account. Raise AccountsUnavailable with the reason when none frees up.

        With probe, a wait in which every usable account rests and none is busy no longer gives up on a rest that
        outlasts the deadline. It wakes every PROBE_SECONDS (sooner when a rest ends or the deadline comes) and calls
        probe(name) for one resting account: those not yet asked in this wait first, then the soonest to return.
        True means the account answered a real request, so it is cleared and taken; False leaves its window alone."""
        deadline = self.clock() + max_wait
        asked = {}  # account -> when this wait last probed it
        while True:
            name = self.acquire(lease, skip)
            if name:
                return name
            with self._state(write=False) as state:
                now = self.clock()
                usable, busy, rest_wait = self.outlook(state, now, skip)
                why = self.describe(state, now)
                resting = {n: state[n]["until"] for n in self.names
                           if n not in skip and not state[n]["needs_login"] and state[n]["until"] > now}
            left = deadline - now
            probing = probe is not None and usable and not busy and rest_wait is not None and left > 0
            # A busy account can be released at any moment, so keep polling it until the deadline.
            # Resting accounts only return at a known time: give up now if that is past the deadline.
            hopeless = not usable or left <= 0 or (not busy and (rest_wait is None or rest_wait > left))
            if hopeless and not probing:
                raise AccountsUnavailable("No ChatGPT account is available: " + (why or "none configured")
                                          + ". The run can be started again once one is free.")
            if not probing:
                self.sleep(min(2 if busy else max(1, rest_wait), 10, max(left, 1)))
                continue
            self.sleep(min(PROBE_SECONDS, rest_wait, left))
            name = min(resting, key=lambda n: (asked.get(n, -math.inf), resting[n], self.names.index(n)))
            with self._state(write=False) as state:
                now = self.clock()
                if self._entry(state, name)["until"] <= now:
                    continue  # its rest ended while this wait slept: no need to ask
            asked[name] = now
            if probe(name) is True:
                self.clear(name)

    def release(self, name, lease):
        with self._state() as state:
            entry = self._entry(state, name)
            if entry["lease"] and entry["lease"]["id"] == lease:
                entry["lease"] = None

    def rest(self, name, status, reset_seconds=None):
        """Record a model response status: 401 and 403 flag a rejected sign-in, any other status rests the account,
        for the provider's own reset window when it sent one, else for the cooldown."""
        window = _window(reset_seconds)
        with self._state() as state:
            entry = self._entry(state, name)
            if status not in (401, 403):
                reason = "plan limit (429)" if status == 429 else f"repeated {status}"
                if window is None:
                    entry.update(until=self.clock() + self.cooldown, reason=reason)
                else:
                    entry.update(until=self.clock() + window, reason=f"{reason}, resets in {window / 60:.0f} min (provider)")
            elif status in (401, 403):
                entry.update(needs_login=True, reason=f"sign-in rejected ({status})")

    def get(self, name):
        with self._state() as state:
            return dict(self._entry(state, name))

    def summary(self):
        """One line about every account that is not simply free."""
        with self._state(write=False) as state:
            return self.describe(state, self.clock())

    def clear(self, name):
        with self._state() as state:
            self._entry(state, name).update(until=0, needs_login=False, reason="")


def bridge_answers(provider, name, model):
    """The probe the coding path gives acquire_wait: True when the account's bridge answers one tiny completion with
    a 2xx. Any other status, a missing descriptor or a bridge that is not running means the account is still out."""
    try:
        from . import subscription_transport as transport
    except ImportError:  # loaded as a script next to the transport
        import subscription_transport as transport
    try:
        return 200 <= transport.probe(provider, name, model) < 300
    except (OSError, ValueError, http.client.HTTPException):
        return False


def for_profile(profile, **overrides):
    sub = profile.get("subscription") or {}
    if "accounts" not in sub:
        return None
    return Pool(sub["accounts"], cooldown_minutes=sub.get("cooldown_minutes", COOLDOWN_MINUTES), **overrides)


if __name__ == "__main__":
    usage = "usage: python -m runner.account_pool status | clear ACCOUNT"
    pool = Pool()
    try:
        if sys.argv[1:2] == ["status"]:
            with pool._state(write=False) as current:
                print(json.dumps({k: {f: v for f, v in e.items() if f != "lease"} | {"busy": bool(e.get("lease"))}
                                  for k, e in current.items()}, indent=2))
        elif sys.argv[1:2] == ["clear"] and len(sys.argv) == 3:
            pool.clear(sys.argv[2])
        else:
            sys.exit(usage)
    except AccountsUnavailable as exc:
        sys.exit(str(exc))
