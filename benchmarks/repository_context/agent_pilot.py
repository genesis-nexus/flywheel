"""Compare the same adaptive agent with map/search/read and optional SQLite."""

import argparse
import importlib.util
import json
import random
import re
from hashlib import sha256
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import monotonic

from runtime.repository_agent import integer, run_agent
from runtime.repository_tools import RepositoryTools

from .meter import append_event, read_events, score
from .paired_score import savings
from .snapshot import Grant, Snapshot, digest

ARMS = ("files", "sqlite")


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def schedule(profile):
    ids = [t["id"] for t in profile["tasks"]]
    for name in [profile["campaign"], *ids]:
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", name):
            raise ValueError("Expected a short campaign or task ID")
    if not ids or len(set(ids)) != len(ids):
        raise ValueError("Expected distinct task IDs")
    rng = random.Random(profile["seed"])
    rng.shuffle(ids)
    offset = rng.randrange(2)
    return [
        {"task": task, "arm": arm, "trial_id": f"{profile['campaign']}/{task}/{arm}"}
        for i, task in enumerate(ids)
        for arm in (ARMS if (i + offset) % 2 == 0 else reversed(ARMS))
    ]


def campaign(root, profile, driver, *, source, driver_digest):
    if source not in ("operator-receipts", "scripted-fixture"):
        raise ValueError("Driver must declare usage_source as operator-receipts or scripted-fixture")
    if not all(callable(getattr(driver, method, None)) for method in ("send_once", "verify")):
        raise ValueError("Operator driver must implement both send_once and verify")
    order = schedule(profile)
    if not all(integer(profile[k], 1) for k in ("max_turns", "max_output_tokens", "total_microusd")):
        raise ValueError("Invalid campaign limits")
    per_trial = profile["total_microusd"] // len(order)
    if per_trial == 0 or not isinstance(profile["model"], str) or not profile["model"].strip():
        raise ValueError("Specify a model revision and a positive allowance for each arm and task")
    tasks, pins = {}, {}
    for task in profile["tasks"]:
        grant = Grant(**task["grant"])
        if not isinstance(task["prompt"], str) or not task["prompt"].strip():
            raise ValueError("Missing task prompt")
        snap = Snapshot(task["mirror"], grant, owner=grant.owner, repository=grant.repository, sha=grant.sha)
        tasks[task["id"]] = (task, grant)
        pins[task["id"]] = {
            "snapshot": snap.identity,
            "generation": snap.key,
            "prompt_digest": digest(task["prompt"]),
            "verification_digest": task["verification_digest"],
        }
        if not re.fullmatch("[0-9a-f]{64}", task["verification_digest"]):
            raise ValueError("Pin the independent verifier or answer key by SHA-256")
    directory = Path(root) / profile["campaign"]
    directory.mkdir(parents=True, exist_ok=False, mode=0o700)
    manifest = {
        "schema": 1,
        "source": source,
        "driver_sha256": driver_digest,
        "tasks": pins,
        "order": order,
        "per_trial_microusd": per_trial,
        **{
            k: profile[k]
            for k in ("campaign", "model", "seed", "max_output_tokens", "max_turns", "total_microusd")
        },
    }
    write_json(directory / "manifest.json", manifest)
    ledger, outcomes = directory / "ledger.jsonl", directory / "outcomes.jsonl"
    ledger.touch()
    outcomes.touch()
    # Every trial gets a fresh message history. Only the SQLite arm can create this scoped cache.
    provider_ids = set()

    def persist(event):
        append_event(ledger, event)
        if event["kind"] == "receipt":
            if event["response_id"] in provider_ids:
                raise ValueError("Duplicate provider receipt across campaign trials")
            provider_ids.add(event["response_id"])

    with TemporaryDirectory(dir=directory, prefix="index-") as cache:
        for row in order:
            task, grant = tasks[row["task"]]
            snap = Snapshot(
                task["mirror"], grant, owner=grant.owner, repository=grant.repository, sha=grant.sha
            )
            context = RepositoryTools(snap, sqlite_cache=cache if row["arm"] == "sqlite" else None)
            start = monotonic()
            candidate, reason, cost = run_agent(
                context,
                task["prompt"],
                model=profile["model"],
                limit_microusd=per_trial,
                max_turns=profile["max_turns"],
                max_output_tokens=profile["max_output_tokens"],
                trial_id=row["trial_id"],
                send_once=driver.send_once,
                emit=persist,
            )
            verified = False
            if candidate is not None:
                verified = driver.verify(
                    task["id"], snap.identity.copy(), task["verification_digest"], candidate
                )
                if type(verified) is not bool:
                    raise ValueError("Independent verifier must return a definite verdict")
            append_event(
                outcomes,
                dict(
                    row,
                    verified=verified,
                    first_attempt_verified=verified,
                    reason=reason,
                    cost_microusd=cost,
                    wall_seconds=monotonic() - start,
                    candidate_sha256=sha256(candidate.encode()).hexdigest()
                    if candidate is not None
                    else None,
                ),
            )
    result = report(directory)
    write_json(directory / "scorecard.json", result)
    return result


def report(directory):
    directory = Path(directory)
    manifest = json.loads((directory / "manifest.json").read_text())
    ledger = read_events(directory / "ledger.jsonl")
    outcomes = read_events(directory / "outcomes.jsonl")
    request_rows, receipt_rows, provider_ids = {}, {}, {}
    trial_ids = {r["trial_id"] for r in manifest["order"]}
    for event in ledger:
        key = event["request_id"]
        if event["kind"] == "request":
            if event["trial_id"] not in trial_ids or request_rows.setdefault(key, event) != event:
                raise ValueError("Conflicting or unassigned request")
        elif event["kind"] == "receipt":
            if key not in request_rows:
                raise ValueError("Unassigned receipt")
            previous = receipt_rows.get(key)
            if previous is not None:
                if (
                    previous["response_id"] != event["response_id"]
                    or previous["cost_microusd"] != event["cost_microusd"]
                    or (
                        previous["usage"] is not None
                        and event["usage"] is not None
                        and previous["usage"] != event["usage"]
                    )
                ):
                    raise ValueError("Conflicting provider receipts")
            if previous is None or event["usage"] is not None:
                receipt_rows[key] = event
            rid = event["response_id"]
            if not rid or provider_ids.setdefault(rid, key) != key or not integer(event["cost_microusd"]):
                raise ValueError("Invalid provider receipt")
        elif (
            event["kind"] != "tool"
            or key not in request_rows
            or event["trial_id"] != request_rows[key]["trial_id"]
        ):
            raise ValueError("Invalid tool event")

    arms, solved = {}, {}
    assigned = {r["trial_id"]: r for r in manifest["order"]}
    done = {}
    for row in outcomes:
        label = assigned.get(row["trial_id"])
        if (
            not label
            or any(row[k] != label[k] for k in ("arm", "task"))
            or done.setdefault(row["trial_id"], row) != row
        ):
            raise ValueError("Conflicting or unassigned outcome")
    for arm in ARMS:
        labels = [r["trial_id"] for r in manifest["order"] if r["arm"] == arm]
        keys = {k for k, r in request_rows.items() if r["trial_id"] in labels}
        arm_events = [e for e in ledger if e["request_id"] in keys and e["kind"] != "tool"]
        finished = [r for key, r in done.items() if key in labels]
        stats = score(
            {"mode": arm, "usage_source": manifest["source"], "trial_ids": labels}, arm_events, finished
        )
        charges = {
            t: sum(
                receipt_rows[k]["cost_microusd"]
                for k in keys & receipt_rows.keys()
                if request_rows[k]["trial_id"] == t
            )
            for t in labels
        }
        if any(value > manifest["per_trial_microusd"] for value in charges.values()):
            raise ValueError("Trial exceeded its ceiling")
        for row in finished:
            if charges[row["trial_id"]] != row["cost_microusd"]:
                raise ValueError("Terminal cost disagrees with receipts")
        verified = stats["verified_trials"]
        stats.update(
            known_cost_microusd=sum(charges.values()),
            cost_per_verified_microusd=sum(charges.values()) / verified
            if stats["complete"] and verified
            else None,
            graph_calls=sum(
                e["kind"] == "tool" and e["name"] == "relationships"
                for e in ledger
                if e["request_id"] in keys
            ),
            wall_seconds=sum(r["wall_seconds"] for r in finished),
        )
        arms[arm] = stats
        solved[arm] = {r["task"]: charges[r["trial_id"]] for r in finished if r["verified"]}
    complete = all(s["complete"] for s in arms.values())
    common = sorted(solved["files"].keys() & solved["sqlite"].keys())
    paired = [savings(solved["sqlite"][k], solved["files"][k]) for k in common]
    paired = [n for n in paired if n is not None]
    live = complete and manifest["source"] == "operator-receipts"
    return {
        "source": manifest["source"],
        "model": manifest["model"],
        "complete": complete,
        "arms": arms,
        "matched_verified_tasks": common,
        "lost_verified_tasks": sorted(solved["files"].keys() - solved["sqlite"].keys()) if complete else None,
        "gained_verified_tasks": sorted(solved["sqlite"].keys() - solved["files"].keys())
        if complete
        else None,
        "actual_cost_per_verified_savings_pct": savings(
            arms["sqlite"]["cost_per_verified_microusd"], arms["files"]["cost_per_verified_microusd"]
        )
        if live
        else None,
        "median_paired_actual_cost_savings_pct": median(paired) if live and paired else None,
        "actual_input_per_verified_savings_pct": savings(
            arms["sqlite"]["input_per_verified"], arms["files"]["input_per_verified"]
        )
        if live
        else None,
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest="cmd", required=True)
    demo = commands.add_parser("demo")
    demo.add_argument("output", type=Path)
    live = commands.add_parser("run")
    live.add_argument("profile", type=Path, help="Private operator configuration")
    live.add_argument("output", type=Path)
    commands.add_parser("score").add_argument("directory", type=Path)
    args = cli.parse_args()
    if args.cmd == "demo":
        from .agent_demo import run_demo

        result = run_demo(args.output)
    elif args.cmd == "score":
        result = report(args.directory)
    else:
        profile = json.loads(args.profile.read_text())
        path = Path(profile["driver"])
        if not path.is_absolute():
            cli.error("Use an absolute path to the trusted operator driver")
        spec = importlib.util.spec_from_file_location("flywheel_operator", path)
        driver = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(driver)
        result = campaign(
            args.output,
            profile,
            driver,
            source=getattr(driver, "usage_source", None),
            driver_digest=sha256(path.read_bytes()).hexdigest(),
        )
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
