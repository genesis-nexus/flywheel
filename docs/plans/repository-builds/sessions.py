"""Coordinate repository-build work from a shared Git integration branch."""

import argparse
from pathlib import Path
import re
import subprocess
import sys
from uuid import uuid4


BASE = "origin/integration/repository-builds"
PLAN = "docs/plans/repository-builds"
TICKETS = re.compile(r"^## (FW\d{2}) — (.+)$", re.MULTILINE)


def git(*args, message=None):
    result = subprocess.run(
        ["git", *args], input=message, text=True, capture_output=True
    )
    if result.returncode:
        raise ValueError(result.stderr.strip() or f"git {args[0]} failed")
    return result.stdout.strip()


def field(body, label):
    match = re.search(r"^" + re.escape(label) + r": (.+)$", body, re.MULTILINE)
    return match.group(1) if match else ""


def parse(document):
    matches = list(TICKETS.finditer(document))
    if not matches:
        raise ValueError("No work packages found.")
    tasks = {}
    for i, match in enumerate(matches):
        key, title = match.groups()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(document)
        body = document[match.end():end].strip()
        needs = field(body, "Needs")
        owns = field(body, "Owns")
        if key in tasks or not needs or not owns or "**Acceptance.**" not in body:
            raise ValueError(f"Invalid or duplicate work package {key}")
        required_files = field(body, "Requires file")
        tasks[key] = {
            "title": title, "body": body, "owns": owns.split(", "),
            "needs": [] if needs == "none" else needs.split(", "),
            "files": required_files.split(", ") if required_files else [],
        }
    parents = {}

    def predecessors(key, visiting):
        if key in visiting or key not in tasks:
            raise ValueError(f"Cycle or unknown dependency at {key}")
        if key not in parents:
            found = set(tasks[key]["needs"])
            for other in tasks[key]["needs"]:
                found.update(predecessors(other, visiting | {key}))
            parents[key] = found
        return parents[key]

    for key in tasks:
        predecessors(key, set())
    for i, a in enumerate(tasks):
        for b in list(tasks)[i + 1:]:
            if a in parents[b] or b in parents[a]:
                continue
            for left in tasks[a]["owns"]:
                for right in tasks[b]["owns"]:
                    if (left == right or left.endswith("/") and right.startswith(left)
                            or right.endswith("/") and left.startswith(right)):
                        raise ValueError(f"Parallel write overlap in {a} and {b}: {left}, {right}")
    return tasks


def refresh():
    git("fetch", "--prune", "origin",
        "+refs/heads/integration/repository-builds:refs/remotes/" + BASE,
        "+refs/heads/build-plan/*:refs/remotes/origin/build-plan/*")


def state(base, tasks):
    files = set(git("ls-tree", "-r", "--name-only", base).splitlines())
    claims = git("for-each-ref", "--format=%(refname:strip=4)",
                 "refs/remotes/origin/build-plan/").splitlines()
    done = {k for k in tasks if f"{PLAN}/handoffs/{k}.md" in files}
    board = {}
    for key, task in tasks.items():
        missing = [d for d in task["needs"] if d not in done]
        missing += [f for f in task["files"] if f not in files]
        if key in done:
            board[key] = ("DONE", "")
        elif key in claims:
            board[key] = ("CLAIMED", f"build-plan/{key}")
        elif missing:
            board[key] = ("WAIT", ", ".join(missing))
        else:
            board[key] = ("READY", "staging access required" if key == "FW10" else "")
    return board


def claim(key, base, session):
    if not session.strip() or len(session) > 120 or not session.isprintable():
        raise ValueError("Use a short, printable session label.")
    branch = f"build-plan/{key}"
    ref = f"refs/heads/{branch}"
    # A unique marker distinguishes simultaneous claims made by the same Git user.
    marker = git("commit-tree", f"{base}^{{tree}}", "-p", base,
                 message=f"Claim {key} for {session}\n\nClaim ID {uuid4()}\n")
    # Empty expected value means the remote ref must not exist. No existing branch can move.
    git("push", f"--force-with-lease={ref}:", "origin", f"{marker}:{ref}")
    print(f"Claimed {key} for {session} at {marker[:12]}.")
    print(f"git fetch origin refs/heads/{branch}:refs/remotes/origin/{branch}")
    print(f"git worktree add -b {branch} ../flywheel-{key} origin/{branch}")
    print("Open a draft PR to integration/repository-builds after the first implementation commit.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    subs.add_parser("check", help="validate the local plan, dependencies and parallel write areas")
    board_parser = subs.add_parser("board", help="read integration handoffs and claimed topic refs")
    board_parser.add_argument("--refresh", action="store_true", help="fetch the latest shared refs")
    prompt_parser = subs.add_parser("prompt", help="print a standalone session assignment")
    prompt_parser.add_argument("ticket")
    claim_parser = subs.add_parser("claim", help="atomically reserve a ready topic branch on origin")
    claim_parser.add_argument("ticket")
    claim_parser.add_argument("--session", required=True)
    args = parser.parse_args()
    if args.action == "check":
        tasks = parse(Path(__file__).with_name("work.md").read_text(encoding="utf-8"))
        print(f"{len(tasks)} work packages. Dependencies and parallel write areas pass.")
        return
    if args.action == "claim" or getattr(args, "refresh", False):
        refresh()
    base = git("rev-parse", "--verify", f"{BASE}^{{commit}}")
    tasks = parse(git("show", f"{base}:{PLAN}/work.md"))
    board = state(base, tasks)
    if args.action == "board":
        print(f"{BASE} at {base[:12]}")
        for key, (status, reason) in board.items():
            suffix = f"  [{reason}]" if reason else ""
            print(f"{key}  {status:7}  {tasks[key]['title']}{suffix}")
        return
    key = args.ticket.upper()
    if key not in tasks:
        raise ValueError(f"Unknown work package: {key}")
    status, reason = board[key]
    if args.action == "claim":
        if status != "READY":
            raise ValueError(f"{key} is {status}: {reason}. No branch was created.")
        claim(key, base, args.session)
        return
    print(f"Implement {key} — {tasks[key]['title']} in genesis-nexus/flywheel.")
    print(f"Read {PLAN}/README.md. The current integration snapshot is {base[:12]}.")
    print(f"Board status: {status}. {reason}")
    print("Use the existing claim for your session or atomically claim a ready ticket. "
          "Wait for merged dependencies. Use a separate worktree.")
    print("\n" + tasks[key]["body"])
    print(f"\nRun the acceptance checks. Add {PLAN}/handoffs/{key}.md with results, "
          "interface versions, limitations and follow-ups. Open a PR targeting "
          "integration/repository-builds. Keep secrets and customer data out of evidence.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
