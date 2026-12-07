"""Share a few ChatGPT plan accounts between coding runs.

One run uses one account at a time. An account that hits its plan limit (429) rests for the cooldown, and one whose
sign-in is rejected (401, 403) stays out until someone clears it. State is a private JSON file shared by every worker
process on the host, under an exclusive file lock.
"""
import contextlib
import fcntl
import json
import os
from pathlib import Path
import sys
import time

COOLDOWN_MINUTES = 45
LEASE_SECONDS = 1500


class AccountsUnavailable(RuntimeError):
    pass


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
    def _state(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(self.path.with_name(self.path.name + ".lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                state = json.loads(self.path.read_text()) if self.path.exists() else {}
            except ValueError:
                state = {}
            yield state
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
        if lease and lease["at"] + self.lease_seconds <= now:
            entry["lease"] = lease = None  # the run that held it is gone
        return name not in skip and not entry["needs_login"] and entry["until"] <= now and not lease

    def acquire(self, lease, skip=()):
        """Take the least-used free account for this lease id, or return None."""
        with self._state() as state:
            now = self.clock()
            free = [n for n in self.names if self._free(state, n, now, skip)]
            if not free:
                return None
            name = min(free, key=lambda n: (state[n]["uses"], self.names.index(n)))
            state[name].update(lease=dict(id=lease, at=now), uses=state[name]["uses"] + 1)
            return name

    def wait_for(self, state, now, skip):
        """Seconds until some usable account frees up, or None when none ever will without help."""
        waits = []
        for n in self.names:
            entry = self._entry(state, n)
            if n in skip or entry["needs_login"]:
                continue
            lease = entry["lease"]
            waits.append(max(entry["until"] - now, lease["at"] + self.lease_seconds - now if lease else 0, 0))
        return min(waits) if waits else None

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

    def acquire_wait(self, lease, skip=(), max_wait=480):
        """Wait up to max_wait seconds for an account. Raise AccountsUnavailable with the reason when none frees up."""
        started = self.clock()
        while True:
            name = self.acquire(lease, skip)
            if name:
                return name
            with self._state() as state:
                now = self.clock()
                wait = self.wait_for(state, now, skip)
                why = self.describe(state, now)
            if wait is None or wait > max_wait - (now - started):
                raise AccountsUnavailable("No ChatGPT account is available: " + (why or "none configured")
                                          + ". The run can be started again once one is free.")
            self.sleep(min(max(wait, 1), 10))

    def release(self, name, lease):
        with self._state() as state:
            entry = self._entry(state, name)
            if entry["lease"] and entry["lease"]["id"] == lease:
                entry["lease"] = None

    def rest(self, name, status):
        """Record a model response status: 429 rests the account, 401 and 403 flag a rejected sign-in."""
        with self._state() as state:
            entry = self._entry(state, name)
            if status == 429:
                entry.update(until=self.clock() + self.cooldown, reason="plan limit (429)")
            elif status in (401, 403):
                entry.update(needs_login=True, reason=f"sign-in rejected ({status})")

    def get(self, name):
        with self._state() as state:
            return dict(self._entry(state, name))

    def clear(self, name):
        with self._state() as state:
            self._entry(state, name).update(until=0, needs_login=False, reason="")


def for_profile(profile, **overrides):
    sub = profile.get("subscription") or {}
    if "accounts" not in sub:
        return None
    return Pool(sub["accounts"], cooldown_minutes=sub.get("cooldown_minutes", COOLDOWN_MINUTES), **overrides)


if __name__ == "__main__":
    usage = "usage: python -m runner.account_pool status | clear ACCOUNT"
    pool = Pool()
    if sys.argv[1:2] == ["status"]:
        with pool._state() as current:
            print(json.dumps({k: {f: v for f, v in e.items() if f != "lease"} | {"busy": bool(e["lease"])}
                              for k, e in current.items()}, indent=2))
    elif sys.argv[1:2] == ["clear"] and len(sys.argv) == 3:
        pool.clear(sys.argv[2])
    else:
        sys.exit(usage)
