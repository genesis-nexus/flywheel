#!/usr/bin/env python3
"""Print the state of every headless ChatGPT account as JSON, for the orchestrator.

    python3 desktop/subscriptions/accounts-status.py [--state PATH] [--root DIR] [--timeout SECONDS]

Accounts are the directories under <root>/accounts/<name>/ written by headless.js, where <root> is
$FLYWHEEL_SUBSCRIPTIONS_DIR or ~/.flywheel-subscriptions (the same directory headless.js and the transport use),
plus any account named in the state file. The state file is the pool state `{name: {until, needs_login, reason}}`:
the benchmark's <out>/accounts.json, or by default the runner's <root>/pool.json (same fields).

Output, one entry per account name:

    {"a1": {"bridge_reachable": true, "state": "ok", "cooldown_until": null},
     "a2": {"bridge_reachable": true, "state": "cooldown", "cooldown_until": "2026-12-10T14:05:00Z"},
     "a3": {"bridge_reachable": false, "state": "needs_login", "cooldown_until": null}}

`state` is `needs_login` when the pool flagged a rejected sign-in or the account has no credential.json, otherwise
`cooldown` while `until` is in the future, otherwise `ok`. `cooldown_until` is the UTC end of a rest still running.

Token contents are never read or printed: credential.json and pending.json are only checked for existence, and the
bridge is probed without its session token (a live bridge answers 401, which proves it is listening). Only the
`port` field is taken from the bridge descriptor chatgpt.json. Standard library only.
"""
import argparse
from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import re
import sys
import time

NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")  # headless.js accountDir()
PROVIDER = "chatgpt"


def default_root():
    return Path(os.environ.get("FLYWHEEL_SUBSCRIPTIONS_DIR") or Path.home() / ".flywheel-subscriptions")


def load_state(path):
    """The pool state, or {} when there is none yet. A malformed file is an error, never an empty pool."""
    path = Path(path)
    if not path.exists():
        return {}
    state = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(state, dict) or not all(isinstance(v, dict) for v in state.values()):
        raise ValueError("unexpected shape")
    return state


def account_names(accounts_dir, state):
    names = set(n for n in state if NAME.fullmatch(n))
    if accounts_dir.is_dir():
        names.update(p.name for p in accounts_dir.iterdir() if NAME.fullmatch(p.name) and p.is_dir())
    return sorted(names)


def bridge_port(directory):
    """The bridge's loopback port from <account>/chatgpt.json. Only `port` is kept."""
    path = directory / (PROVIDER + ".json")
    try:
        if not path.is_file() or path.stat().st_size > 1024:
            return None
        port = json.loads(path.read_bytes()).get("port")
    except (OSError, ValueError, AttributeError):
        return None
    return port if type(port) is int and 0 < port < 65536 else None


def bridge_reachable(directory, timeout):
    port = bridge_port(directory)
    if port is None:
        return False
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        # No Authorization header: the bridge answers 401 to anyone, which is enough to show it is up.
        conn.request("GET", "/" + PROVIDER + "/status")
        conn.getresponse().read(4096)
        return True
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def status(root, state, now, timeout=2.0):
    accounts_dir = Path(root) / "accounts"
    result = {}
    for name in account_names(accounts_dir, state):
        directory = accounts_dir / name
        entry = state.get(name, {})
        until = entry.get("until") or 0
        until = until if isinstance(until, (int, float)) and not isinstance(until, bool) else 0
        signed_in = (directory / "credential.json").is_file()  # existence only; never opened
        if entry.get("needs_login") or not signed_in:
            current = "needs_login"
        elif until > now:
            current = "cooldown"
        else:
            current = "ok"
        result[name] = {"bridge_reachable": bridge_reachable(directory, timeout),
                        "state": current,
                        "cooldown_until": iso(until) if until > now else None}
    return result


def main(argv=None, now=None):
    parser = argparse.ArgumentParser(description="Print ChatGPT account states as JSON.")
    parser.add_argument("--root", type=Path, default=None,
                        help="subscriptions directory (default $FLYWHEEL_SUBSCRIPTIONS_DIR or ~/.flywheel-subscriptions)")
    parser.add_argument("--state", type=Path, default=None,
                        help="pool state file, e.g. <out>/accounts.json (default <root>/pool.json)")
    parser.add_argument("--timeout", type=float, default=2.0, help="seconds to wait for each bridge")
    args = parser.parse_args(argv)
    root = args.root or default_root()
    state_path = args.state or root / "pool.json"
    try:
        state = load_state(state_path)
    except (OSError, ValueError):
        print(f"The account state {state_path} is unreadable. Check it or remove it.", file=sys.stderr)
        return 1
    print(json.dumps(status(root, state, time.time() if now is None else now, args.timeout), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
