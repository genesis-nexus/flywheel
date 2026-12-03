"""Run or rescore the offline CAL-7 reference benchmark with the Python standard library."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid

from . import parity
from .helix import HelixUnavailable, PINS, build_helix
from .meter import append_event, metered_send, read_events, score
from .retrieval import build_index, retrieve
from .snapshot import Grant, Snapshot

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "repository-builds"
sys.path.insert(0, str(FIXTURE))
from fixture import create_repository, git


def reference_body(repo, sha, retry):
    # The only readable source is the base tree of the known offline fixture.
    matches = git(repo, "grep", "-l", "-F", "-e", "weekday", sha, "--", "*.py")
    snippets = []
    for match in matches.splitlines():
        path = match.split(":", 1)[1]
        snippets.append({"path": path, "text": git(repo, "show", f"{sha}:{path}")})
    context = {"task": "Exclude weekend days from the business-day count.",
               "base_sha": sha, "source": snippets}
    if retry:
        context["feedback"] = "The previous candidate failed the weekend regression."
    payload = {"model": "recording-fixture", "messages": [
        {"role": "system", "content": "Return a unified patch."},
        {"role": "user", "content": json.dumps(context, sort_keys=True)}]}
    return json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()


def recording_provider(body, patch):
    """Synthetic counts exercise accounting. They are independent of prompt size."""
    if json.loads(body)["model"] != "recording-fixture":
        raise ValueError("Unexpected fixture model")
    return {"id": uuid.uuid4().hex, "choices": [{"message": {"content": patch}}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 24,
                      "prompt_tokens_details": {"cached_tokens": 12}}}


def regression(repo, sha, directory, patch=""):
    git(repo, "worktree", "add", "--detach", str(directory), sha)
    if patch:
        subprocess.run(["git", "apply", "--whitespace=nowarn", "-"], cwd=directory,
                       input=patch.encode(), check=True, capture_output=True)
    git(directory, "apply", str(FIXTURE / "regression.patch"))
    return subprocess.run([sys.executable, "-E", "-s", "-B", "test_weekend.py"],
                          cwd=directory, capture_output=True, text=True, timeout=10)


def run_fixture(output, mode="A-reference", ranking=None, *, count_message_tokens=None):
    if ranking is None and mode in ("C", "D"):
        ranking = parity.RANKING
    if ranking and not (mode == "C" or (mode == "D" and ranking == parity.RANKING)):
        raise ValueError("Ranking is only configurable for a graph arm")
    output.mkdir(parents=True, exist_ok=False)
    usage_path = output / "usage.jsonl"
    outcomes_path = output / "outcomes.jsonl"
    usage_path.touch()
    outcomes_path.touch()
    scenarios = {"first-pass": (True,), "retry": (False, True), "unsolved": (False,)}
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        repo = work / "mirror"
        sha = create_repository(repo)["base_sha"]
        manifest = {"schema_version": 1, "task": "CAL-7", "base_sha": sha,
                    "mode": mode, "usage_source": "synthetic-recording-provider",
                    "trial_ids": list(scenarios)}
        if ranking:
            manifest["ranking"] = ranking
        manifest_path = output / "manifest.json"
        if mode in ("B", "C", "D"):
            grant = Grant("offline-fixture", "fixture/calendar", sha, ("business_days.py",))
            snapshot = Snapshot(repo, grant, owner=grant.owner, repository=grant.repository, sha=sha)
            index = work / (snapshot.key + ".sqlite")
            if mode == "C":
                build_index(snapshot, index, ranking=ranking)
            elif mode == "D":
                index = work / (snapshot.key + ".helix")
                manifest["helix_packages"] = PINS
                try:
                    build_helix(snapshot, index)
                except HelixUnavailable as exc:
                    manifest.update(status="unavailable", reason=str(exc))
                    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
                    return
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        base = regression(repo, sha, work / "base")
        if base.returncode != 1 or "AssertionError: 2 != 1 : Weekend days are excluded" not in base.stderr:
            raise RuntimeError("Base did not reproduce the expected CAL-7 failure")
        fix = (FIXTURE / "known-fix.patch").read_text(encoding="utf-8")
        for trial_id, attempts in scenarios.items():
            start = time.monotonic()
            first_verified = False
            for attempt, supply_fix in enumerate(attempts, 1):
                if mode == "A-reference":
                    body = reference_body(repo, sha, retry=attempt > 1)
                else:
                    packet = retrieve(snapshot, mode, "weekday", index=index)
                    if packet["used"] != mode:
                        raise RuntimeError("Fixture index disappeared during the run")
                    content = packet.pop("content")
                    append_event(output / "retrieval.jsonl", dict(packet, trial_id=trial_id, attempt=attempt))
                    task = "Exclude weekend days from the business-day count."
                    if attempt > 1:
                        task += " The previous candidate failed the weekend regression."
                    body = json.dumps({"model": "recording-fixture", "messages": [
                        {"role": "system", "content": "Return a unified patch."},
                        {"role": "user", "content": task + "\n" + content}
                    ]}, separators=(",", ":"), sort_keys=True).encode()
                def log_usage(event):
                    if event["kind"] == "request" and count_message_tokens is not None:
                        messages = json.loads(body)["messages"]
                        event["local_content_tokens"] = sum(count_message_tokens(m["content"]) for m in messages)
                    append_event(usage_path, event)

                response = metered_send(
                    body, lambda raw: recording_provider(raw, fix if supply_fix else ""),
                    log_usage, trial_id=trial_id, attempt=attempt)
                patch = response["choices"][0]["message"]["content"]
                candidate = regression(repo, sha, work / f"{trial_id}-{attempt}", patch)
                verified = candidate.returncode == 0 and "Ran 1 test" in candidate.stderr
                if attempt == 1:
                    first_verified = verified
                if verified:
                    break
            append_event(outcomes_path, {"trial_id": trial_id, "attempts": attempt,
                         "first_attempt_verified": first_verified, "verified": verified,
                         "base_exit": base.returncode, "candidate_exit": candidate.returncode,
                         "patch_sha256": hashlib.sha256(patch.encode()).hexdigest(),
                         "wall_seconds": time.monotonic() - start,
                         "failure_reason": None if verified else "weekend regression failed"})


def report(directory):
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("status") == "unavailable":
        return {k: manifest[k] for k in ("mode", "status", "reason", "ranking", "helix_packages")}
    result = score(manifest, read_events(directory / "usage.jsonl"), read_events(directory / "outcomes.jsonl"))
    if "ranking" in manifest:
        result["ranking"] = manifest["ranking"]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    fixture = commands.add_parser("fixture")
    fixture.add_argument("directory", type=Path)
    fixture.add_argument("--mode", choices=("A-reference", "B", "C", "D"), default="A-reference")
    fixture.add_argument("--ranking", choices=(parity.RANKING, parity.LEGACY))
    commands.add_parser("score").add_argument("directory", type=Path)
    args = parser.parse_args()
    if args.command == "fixture":
        run_fixture(args.directory, args.mode, args.ranking)
    print(json.dumps(report(args.directory), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
