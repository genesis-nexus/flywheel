"""What this install is configured to do, and whether this machine can do it.

`status` reports facts and never changes anything. `doctor` turns the same facts into a verdict,
with one sentence naming the fix for each problem, because the first question after a setup that
half-worked is always "what is missing".
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import sqlite3
import subprocess

from . import context
from .context import PLAN_MODELS

MINIMUM_DISK_BYTES = 4 * 1024**3
MINIMUM_NODE = (20, 19)


def publisher_profiles():
    """The draft-pull-request connections saved for any workspace on this machine."""
    folder = Path.home() / ".flywheel" / "publishers"
    try:
        return sorted(folder.glob("*.json"))
    except OSError:
        return []


def run_counts():
    """Runs by status, read from the hub database this workspace keeps."""
    database = context.state() / "hub.sqlite"
    if not database.is_file():
        return {}
    try:
        connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
    except sqlite3.Error:
        return {}
    try:
        rows = connection.execute("SELECT status, count(*) FROM runs GROUP BY status ORDER BY count(*) DESC")
        return {status: count for status, count in rows}
    except sqlite3.Error:
        return {}
    finally:
        connection.close()


def worker_summary(worker):
    if not worker:
        return []
    model = worker.get("model") or "unknown"
    subscription = worker.get("subscription") or {}
    if subscription.get("provider"):
        model = f"{subscription['provider']} plan, model {model}"
    elif worker.get("base_url"):
        model = f"model server {worker['base_url']}, model {model}"
    lines = [("repository", worker.get("repository") or "unknown")]
    if worker.get("revision"):
        lines.append(("revision", str(worker["revision"])[:12]))
    lines.append(("model", model))
    lines.append(("engine", f"{worker.get('container_engine') or 'unknown'}, image {worker.get('hermes_image') or 'unknown'}"))
    return lines


def collect(args):
    state = context.state()
    worker = context.read_json(state / "hermes-worker.json")
    hub = context.read_json(state / "hub.json")
    intake = context.read_json(state / "intake-credentials.json") or {}
    publishers = publisher_profiles()
    base_branch = "the default branch"
    for profile in publishers:
        try:
            base_branch = json.loads(profile.read_text(encoding="utf-8")).get("base_branch") or base_branch
        except (OSError, ValueError):
            continue
        break
    return {
        "version": context.version(),
        "install": str(context.ROOT),
        "python": context.python_version(),
        "state": {"path": str(state), "present": state.is_dir(),
                  "paused": (state / "PAUSE").is_file()},
        "worker": worker,
        "users": (hub or {}).get("users", []),
        "intake": sorted(intake),
        "publishers": [str(profile) for profile in publishers],
        "base_branch": base_branch,
        "consoles": {
            "local": {"port": args.local_port, "running": context.console_answers(args.local_port)},
            "central": {"port": args.hub_port, "running": context.console_answers(args.hub_port)},
        },
        "runs": run_counts(),
    }


def status(args):
    facts = collect(args)
    if args.json:
        print(json.dumps(facts, indent=2))
        return 0

    def line(label, value):
        print(f"  {label:<14} {value}")

    print(f"flywheel {facts['version']} at {facts['install']}")
    print()
    print("Install")
    line("python", facts["python"])
    line("state", f"{facts['state']['path']}{'' if facts['state']['present'] else ' (not created yet)'}")
    print()
    print("Worker")
    if facts["worker"]:
        for label, value in worker_summary(facts["worker"]):
            line(label, value)
    else:
        line("not set up", "run: flywheel setup --repo owner/repository --github-token TOKEN")
    print()
    print("Publishing")
    if facts["publishers"]:
        line("draft PRs", f"{len(facts['publishers'])} connection(s), base branch {facts['base_branch']}")
    else:
        line("not set up", "runs will not open draft pull requests")
    print()
    print("Work intake")
    if facts["intake"]:
        for name in facts["intake"]:
            line("source", name)
    else:
        line("not set up", "no work source is enabled")
    print()
    print("Consoles")
    for name, console in facts["consoles"].items():
        state_text = f"running at http://127.0.0.1:{console['port']}/" if console["running"] else "not running"
        line(name, state_text)
    if args.links and facts["users"]:
        print()
        print("Sign-in links")
        for user in facts["users"]:
            role = user.get("role", "member")
            if role in ("editor", "admin"):
                print(f"  {role} (local)  http://127.0.0.1:{args.local_port}/#token={user.get('token', '')}")
            if role in ("reviewer", "admin"):
                print(f"  {role} (central)  http://127.0.0.1:{args.hub_port}/#token={user.get('token', '')}")
    print()
    print("Runs")
    if facts["runs"]:
        for name, count in list(facts["runs"].items())[:6]:
            line(name, str(count))
    else:
        line("no history", "the hub database is empty or has not been created yet")
    if facts["state"]["paused"]:
        print()
        print("New runs are paused. Allow them again with: flywheel resume")
    return 0


def node_version():
    if not shutil.which("node"):
        return None
    try:
        raw = subprocess.run(["node", "-v"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             text=True, timeout=20).stdout.strip().lstrip("v")
        return tuple(int(part) for part in raw.split(".")[:2])
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def doctor(args):
    checks = []

    def check(ok, label, missing=None, fix=None, warn=False):
        checks.append({"ok": bool(ok), "warn": bool(warn), "label": label if ok else (missing or label),
                       "fix": fix})

    if context.python_ok():
        check(True, f"Python {context.python_version()}")
    else:
        check(False, f"Python {context.python_version()}", f"Python {context.python_version()} is too old",
              "Install Python 3.12 or newer, then run this command again.")

    check(bool(shutil.which("git")), "git is installed", "git is missing",
          "Install Git, then run this command again.")

    engine = context.container_engine(args.engine)
    if engine and context.engine_running(engine):
        check(True, f"{engine} is running")
    elif engine:
        check(False, f"{engine} is installed", f"{engine} is installed but not running",
              f"Start {engine}, then run this command again.")
    else:
        check(False, "a container engine is installed", "no container engine found",
              "Install Docker or Podman and start it, then run this command again.")

    worker = context.read_json(context.state() / "hermes-worker.json")
    provider = ((worker or {}).get("subscription") or {}).get("provider")
    if provider is None:
        provider = "endpoint" if (worker or {}).get("base_url") else "chatgpt"
    if provider in PLAN_MODELS:
        version = node_version()
        if version is None:
            check(False, "Node.js is installed", "Node.js is missing, and a plan connection needs it",
                  "Install Node.js 20.19 or newer, or pass --model endpoint with a model server.")
        elif version < MINIMUM_NODE:
            check(False, f"Node.js {version[0]}.{version[1]} is new enough",
                  f"Node.js {version[0]}.{version[1]} is too old for a plan connection",
                  "Install Node.js 20.19 or newer, then run this command again.")
        else:
            check(True, f"Node.js {version[0]}.{version[1]} for the plan connection")

    free = shutil.disk_usage(context.ROOT).free
    check(free >= MINIMUM_DISK_BYTES, f"{free / 1024**3:.0f} GB free for the Hermes image",
          f"only {free / 1024**3:.1f} GB free",
          "Free at least 4 GB for the Hermes image, then run this command again.")

    state = context.state()
    if not state.is_dir():
        check(False, "a workspace is configured", "no workspace configured yet",
              "Run: flywheel setup --repo owner/repository --github-token TOKEN", warn=True)
    else:
        mode = state.stat().st_mode & 0o777
        check(mode == 0o700, f"workspace folder is private ({mode:o})",
              f"workspace folder is readable by other users ({mode:o})", f"Run: chmod 700 {state}", warn=True)
        for name, missing, fix in (
            ("hub.json", "no hub settings yet", "Run: flywheel start"),
            ("hermes-worker.json", "no worker configured yet",
             "Run: flywheel setup --repo owner/repository --github-token TOKEN"),
        ):
            try:
                json.loads((state / name).read_text(encoding="utf-8"))
                check(True, f"{name} is readable")
            except FileNotFoundError:
                check(False, f"{name} is readable", missing, fix, warn=True)
            except (OSError, ValueError):
                check(False, f"{name} is readable", f"{name} is not valid JSON", fix)

    check(bool(publisher_profiles()), "draft pull requests are connected",
          "draft pull requests are not connected",
          "Run: flywheel setup --repo owner/repository --github-token TOKEN", warn=True)
    check(bool(context.read_json(context.state() / "intake-credentials.json")), "a work source is enabled",
          "no work source is enabled",
          "Run: flywheel setup --repo owner/repository --github-token TOKEN", warn=True)

    for port in (args.local_port, args.hub_port):
        if context.console_answers(port):
            check(True, f"port {port} is serving a console")
        elif context.port_free(port):
            check(True, f"port {port} is free")
        else:
            check(False, f"port {port} is free", f"port {port} is taken by something else",
                  f"Stop what holds it, or start Flywheel on another port: flywheel start --local-port {port + 10}")

    print(f"flywheel {context.version()} at {context.ROOT}")
    print()
    for entry in checks:
        mark = "ok  " if entry["ok"] else ("warn" if entry["warn"] else "fail")
        print(f"  {mark}  {entry['label']}")
        if not entry["ok"] and entry["fix"]:
            print(f"        fix: {entry['fix']}")
    problems = [entry for entry in checks if not entry["ok"] and not entry["warn"]]
    warnings = [entry for entry in checks if not entry["ok"] and entry["warn"]]
    print()
    if problems:
        print(f"{len(problems)} problem{'' if len(problems) == 1 else 's'} to fix"
              f"{f' and {len(warnings)} to look at' if warnings else ''}.")
        return 1
    if warnings:
        print(f"No blocking problems. {len(warnings)} step{'' if len(warnings) == 1 else 's'} still to do.")
        return 0
    print("Ready. Start the console with: flywheel start")
    return 0
